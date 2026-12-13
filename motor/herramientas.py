"""motor/herramientas.py — registro de herramientas con tope de tiempo, respuesta garantizada y dedupe.

Problema que resuelve: en V3 cada herramienta era una rama de un `elif` gigante y el modelo podía repetir la
misma llamada varias veces en un turno (medido: `web_search` idéntica 2–3 veces). Aquí:
  · Toda herramienta se registra con su esquema, su función y su tope de tiempo.
  · `ejecutar()` SIEMPRE devuelve una respuesta al modelo (si no, se queda esperando para siempre).
  · Misma herramienta + mismos argumentos en un turno -> se devuelve el resultado anterior sin ejecutar otra vez.
  · Las funciones de V3 (`actions/*`) se enchufan con `desde_v3()` sin tocarlas (F2).
"""
from __future__ import annotations

import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Optional

from google.genai import types

from . import metricas

_EJECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="herramienta")


@dataclass
class Herramienta:
    nombre: str
    esquema: dict                       # declaración de función (formato Gemini)
    fn: Callable[[dict], Any]           # síncrona o `async def`; recibe los argumentos
    timeout_s: float = 45.0
    silenciosa: bool = False            # True: no genera aviso/relleno (p. ej. hora)


class Registro:
    def __init__(self, tope_s: float = 45.0):
        self._h: dict[str, Herramienta] = {}
        self._tope = tope_s
        self._turno: dict[str, str] = {}        # firma -> resultado, dentro del turno actual
        # Plan del usuario (Free / Premium / de por vida): (nombre, args) -> None si puede, o el mensaje si NO puede.
        # Lo pone el núcleo; se comprueba en CADA llamada, la pida por voz o por chat.
        self.permiso: Optional[Callable[[str, dict], Optional[str]]] = None

    def registrar(self, h: Herramienta) -> None:
        self._h[h.nombre] = h

    def declaraciones(self) -> list[dict]:
        return [h.esquema for h in self._h.values()]

    def silenciosas(self) -> frozenset:
        """Nombres de las herramientas marcadas `silenciosa` (instantáneas: nunca llevan frase de espera)."""
        return frozenset(n for n, h in self._h.items() if h.silenciosa)

    def nuevo_turno(self) -> None:
        self._turno.clear()

    def desde_v3(self, nombre: str, esquema: dict, fn_v3: Callable, timeout_s: float = 45.0, **extra) -> None:
        """Enchufa una función de `actions_v3` (forma `f(parameters: dict, player=None, ...)`) sin modificarla."""
        def _envuelta(args: dict):
            return fn_v3(parameters=args, player=None, **extra)
        self.registrar(Herramienta(nombre, esquema, _envuelta, timeout_s))

    async def ejecutar(self, fc) -> types.FunctionResponse:
        nombre = getattr(fc, "name", "?")
        args = dict(getattr(fc, "args", None) or {})
        h = self._h.get(nombre)
        t0 = time.monotonic()
        dedupe = False
        try:
            bloqueo = None
            if h is not None and self.permiso is not None:
                try:
                    bloqueo = self.permiso(nombre, args)
                except Exception as e:                  # ante la duda se deniega (como `_plan_permite` de V3)
                    bloqueo = f"[PLAN] No pude comprobar tu plan ({type(e).__name__}). Díselo al usuario."
            if h is None:
                resultado = f"[ERROR] La herramienta «{nombre}» no existe."
            elif bloqueo:
                resultado = bloqueo
            else:
                firma = nombre + json.dumps(args, sort_keys=True, default=str)
                if firma in self._turno:
                    dedupe = True
                    resultado = (self._turno[firma] + "\n[Ya lo pediste en este turno: ese es el resultado. "
                                 "Responde con él y no vuelvas a llamar a la herramienta.]")
                else:
                    if asyncio.iscoroutinefunction(h.fn):
                        r = await asyncio.wait_for(h.fn(args), timeout=h.timeout_s or self._tope)
                    else:
                        loop = asyncio.get_running_loop()
                        r = await asyncio.wait_for(loop.run_in_executor(_EJECUTOR, h.fn, args),
                                                   timeout=h.timeout_s or self._tope)
                    resultado = str(r if r is not None else "Hecho.")
                    self._turno[firma] = resultado
        except asyncio.TimeoutError:
            resultado = f"[ERROR] {nombre} tardó demasiado y se canceló. Díselo al usuario en una frase."
        except Exception as e:                      # la respuesta al modelo es SIEMPRE obligatoria
            resultado = f"[ERROR] {nombre} falló: {type(e).__name__}: {str(e)[:200]}"
        seg = time.monotonic() - t0
        extra: dict = {}
        if nombre == "usar_herramienta":                # la herramienta REAL detrás de la puerta del catálogo
            extra["real"] = str(args.get("nombre") or "")
        # Los fallos quedan registrados CON su texto: antes solo se guardaba nombre y segundos, y un documento que no
        # se creaba (argumentos rotos, falta de contenido…) no dejaba ningún rastro de por qué.
        if str(resultado).lstrip().startswith(("[ERROR]", "[PLAN]")):
            extra["error"] = str(resultado).strip()[:400]
        metricas.registrar("herramienta", nombre=nombre, seg=seg, dedupe=dedupe, **extra)
        return types.FunctionResponse(id=getattr(fc, "id", None), name=nombre, response={"result": resultado})
