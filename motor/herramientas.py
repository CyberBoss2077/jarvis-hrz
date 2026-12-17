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

from . import actividad, entrada, lecciones, metricas, verificar

_EJECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="herramienta")


class _Ocupado(Exception):
    pass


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
        # Herramientas que mueven el mouse o el teclado: una a la vez (motor/entrada.py). Lo llena el núcleo.
        self.usan_entrada: frozenset = frozenset()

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
        real, rargs = actividad.real(fc)
        turno_entrada = 0
        estado = ""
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
                    tope = h.timeout_s or self._tope
                    if real in self.usan_entrada:
                        fin = time.monotonic() + 10.0           # otra acción con el mouse: se espera un poco, no más
                        while not (turno_entrada := entrada.tomar(real, json.dumps(rargs, default=str), tope)):
                            if time.monotonic() > fin:
                                raise _Ocupado(entrada.ocupado_msg())
                            await asyncio.sleep(0.1)
                    if asyncio.iscoroutinefunction(h.fn):
                        r = await asyncio.wait_for(h.fn(args), timeout=tope)
                    else:
                        loop = asyncio.get_running_loop()
                        r = await asyncio.wait_for(loop.run_in_executor(_EJECUTOR, entrada.con_turno, turno_entrada,
                                                                        h.fn, args), timeout=tope)
                    resultado = str(r if r is not None else "Hecho.")
                    # El candado sigue puesto mientras se comprueba: si no, un «abre X» repetido abría otra instancia
                    # antes de que apareciera la ventana de la primera.
                    estado, motivo = await asyncio.get_running_loop().run_in_executor(
                        _EJECUTOR, verificar.verificar, real, rargs, resultado)
                    resultado = verificar.texto(estado, motivo, resultado)
                    if estado not in ("FAILED", "CANCELLED", "TIMEOUT") and not resultado.lstrip().startswith(
                            ("[NO PUDE]", "[ELEGIR]", "[ERROR]", "[CANCELADO]", "[OCUPADO]")):
                        self._turno[firma] = resultado      # solo los éxitos: un fallo cacheado impedía reintentar
        except _Ocupado as e:
            resultado = str(e)
        except asyncio.TimeoutError:
            resultado = (f"[ERROR] {nombre} tardó demasiado y se canceló. Puede que el efecto haya llegado tarde "
                         "(p. ej. la música empezó igual): compruébalo antes de reintentar y díselo al usuario en una frase.")
        except Exception as e:                      # la respuesta al modelo es SIEMPRE obligatoria
            if type(e).__name__ == "FailSafeException":     # «para» cortó el mouse (entrada.conectar_parar)
                resultado = "[CANCELADO] El usuario pidió parar: la acción se detuvo a medias. No digas que está hecha."
            else:
                resultado = f"[ERROR] {nombre} falló: {type(e).__name__}: {str(e)[:200]}"
        finally:
            if turno_entrada:                       # también al vencer el tope: el hilo colgado ya no es dueño
                entrada.soltar(turno_entrada)
        seg = time.monotonic() - t0
        extra: dict = {}
        if nombre == "usar_herramienta":                # la herramienta REAL detrás de la puerta del catálogo
            extra["real"] = str(args.get("nombre") or "")
        # Los fallos quedan registrados CON su texto: antes solo se guardaba nombre y segundos, y un documento que no
        # se creaba (argumentos rotos, falta de contenido…) no dejaba ningún rastro de por qué.
        if str(resultado).lstrip().startswith(("[ERROR]", "[PLAN]")):
            extra["error"] = str(resultado).strip()[:400]
        extra["estado"] = estado or verificar.estado_de(resultado)
        if not dedupe:
            real = extra.get("real") or nombre
            lecciones.anotar(real, args, resultado)
            if str(resultado).lstrip().startswith(("[ERROR]", "[NO PUDE]")):
                resultado = str(resultado) + lecciones.pista(real)
        metricas.registrar("herramienta", nombre=nombre, seg=seg, dedupe=dedupe, **extra)
        return types.FunctionResponse(id=getattr(fc, "id", None), name=nombre, response={"result": resultado})
