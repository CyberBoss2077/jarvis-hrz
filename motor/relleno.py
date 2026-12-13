"""motor/relleno.py — que VIERNES nunca se quede en silencio muerto mientras una herramienta trabaja («Un momento, reviso»).

Problema que resuelve: al buscar en internet, leer el correo o crear un documento, el modelo calla hasta tener el resultado, y
para quien habla eso se siente como «no me oyó». V3 lo resolvió con frases grabadas con la voz de VIERNES (`core/fluidez.py`); aquí se
porta al motor V4 con las mismas reglas, ya medidas allí:
  · herramienta LENTA (red, correo, documentos…): confirmación a los 0,35 s («Buscando en internet, señor.», específica por herramienta);
    el resto, a los 0,7 s y solo si todavía sigue trabajando. Las instantáneas (hora, memoria, reposo…) nunca llevan relleno.
  · un tono suave de «procesando» a los 2,5 s y 11 s, y avances hablados a los 7 s y 16 s; tope de 22 s.
  · jamás se monta sobre el modelo: en cuanto llega SU voz, el relleno se corta (se alimenta en trozos de 100 ms); tampoco suena si el
    usuario interrumpió, si está silenciado/en reposo, o si el modelo ya había dicho «voy a revisar…» justo antes.
Las frases son de la MISMA voz y modelo que el resto de las respuestas (una carpeta por voz+modelo, grabadas con el modelo en vivo para
que el timbre sea idéntico). Sin frases solo suena el tono. Mide `silencio_herramienta` (de la orden a lo primero que se oye).
Constitución 7: este módulo solo RELLENA con audio; las decisiones de turno siguen siendo de `turnos`. Apagable: `relleno.activo`.
"""
from __future__ import annotations

import asyncio
import random
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

from . import legado, metricas

SR = 24000
TROZO_BYTES = 2400 * 2            # 100 ms a 24 kHz, int16: si hay que callar, queda como mucho un trozo por sonar

# Herramientas que SIEMPRE tardan (red, disco, otro modelo): la confirmación va antes. (De `core/fluidez.py` + las de red de V4.)
LENTAS = {"web_search", "noticias", "gmail_control", "google_maps", "weather_report", "openrouter_agent", "google_calendar",
          "morning_brief", "document_creator", "code_agent", "sismos", "youtube_video", "image_generation", "git_control",
          "flight_finder", "google_drive", "terminal_agent", "codebase", "whatsapp", "social_media", "perfil_persona"}
INSTANTANEAS = {"hora_del_sistema", "sleep_mode", "jarvis_ui_control", "ask_user", "shutdown_jarvis", "modo_privado"}


def carpeta_frases(voz: str, modelo: str) -> Path:
    """Una carpeta por VOZ y por MODELO: la misma voz suena distinta en cada modelo (medido en V3: ~110 Hz en 2.5, ~126 Hz en 3.8)."""
    m = (modelo or "").split("/")[-1]
    return legado.CARPETA / "assets" / "frases_espera" / (f"{voz}__{m}" if m else voz)


class Relleno:
    def __init__(self, cfg: dict, voz: str, modelo: str, reproducir: Callable[[bytes], None], *,
                 puede_sonar: Callable[[], bool], t_audio_modelo: Callable[[], float], t_interrupcion: Callable[[], float],
                 trabajando: Callable[[], bool], log: Callable[[str], None] = print):
        r = cfg.get("relleno") or {}
        self.activo = bool(r.get("activo", True))
        self.demora_lenta = float(r.get("demora_lenta_s", 0.35))
        self.demora = float(r.get("demora_s", 0.7))
        self.avances = tuple(r.get("avances_s", (7.0, 16.0)))
        self.tonos = tuple(r.get("tonos_s", (2.5, 11.0)))
        self.tope = float(r.get("tope_s", 22.0))
        self.volumen_tono = float(r.get("volumen_tono", 0.10))
        # Tras DEVOLVER la herramienta, cuánto se sigue rellenando a la espera de la voz del modelo (medido en V3: ~1 s).
        # Pasado eso no se dicen más «sigo en ello»: la herramienta ya terminó y seguir hablando solo tapaba un error
        # rápido (p. ej. document_creator rechazado en 0,06 s y VIERNES diciendo «estoy en ello» durante 16 s).
        self.gracia_fin = float(r.get("gracia_fin_s", 1.5))
        self._t_fin = 0.0                     # cuándo devolvió el motor la(s) herramienta(s) del turno en curso
        self._reproducir, self._puede_sonar, self._t_audio_modelo = reproducir, puede_sonar, t_audio_modelo
        self._t_interrupcion, self._trabajando, self._log = t_interrupcion, trabajando, log
        self.voz, self.modelo = voz, modelo
        self.clips: Dict[str, List[bytes]] = {}
        self._ultimo: Dict[str, int] = {}
        self._tarea: Optional[asyncio.Task] = None
        self._t_llamada = 0.0                 # cuándo pidió el modelo la herramienta del turno en curso
        self._primer_sonido: Optional[float] = None
        self._tono = b""
        self.cargar()

    # ------------------------------------------------------------------ frases
    def cargar(self) -> int:
        from core.fluidez import FRASES, _leer_wav, tono_procesando       # tras legado.preparar()
        self._tono = tono_procesando(self.volumen_tono)
        self.clips = {}
        carpeta = carpeta_frases(self.voz, self.modelo)
        for tipo in FRASES:
            for ruta in sorted(carpeta.glob(f"{tipo}_*.wav")):
                pcm = _leer_wav(ruta)
                if pcm:
                    self.clips.setdefault(tipo, []).append(pcm)
        n = sum(len(v) for v in self.clips.values())
        self._log(f"[RELLENO] {n} frases de espera con la voz {self.voz}" + ("" if n else " (solo tono hasta grabarlas)"))
        return n

    def faltan_frases(self) -> bool:
        return not self.clips.get("confirmar")

    def _elegir(self, tipo: str) -> Optional[bytes]:
        lista = self.clips.get(tipo) or []
        if not lista:
            return None
        opciones = [i for i in range(len(lista)) if i != self._ultimo.get(tipo)] or [0]
        i = random.choice(opciones)
        self._ultimo[tipo] = i
        return lista[i]

    def _clip_confirmar(self, nombres: List[str]) -> Optional[bytes]:
        """Frase de la herramienta concreta («Buscando en internet, señor.») o una genérica."""
        for n in nombres:
            clip = self._elegir(f"tool_{n}")
            if clip:
                return clip
        return self._elegir("confirmar")

    # ------------------------------------------------------------------ el modelo habló / hubo interrupción
    def audio_modelo(self) -> None:
        """Lo llama el motor cuando llega voz del MODELO: es el primer sonido real tras la orden (se mide)."""
        if self._t_llamada and self._primer_sonido is None:
            self._primer_sonido = time.monotonic()
            metricas.registrar("silencio_herramienta", seg=self._primer_sonido - self._t_llamada, con_relleno=False)
            self._t_llamada = 0.0

    def _respuesta_empezo(self, t0: float) -> bool:
        return self._t_audio_modelo() > t0

    def _lo_interrumpieron(self, t0: float) -> bool:
        return self._t_interrupcion() > t0

    def _parar(self, t0: float) -> bool:
        return self._respuesta_empezo(t0) or self._lo_interrumpieron(t0) or not self._puede_sonar()

    def herramienta_terminada(self) -> None:
        """Lo llama el motor al devolver las herramientas al modelo: a partir de ahí el relleno solo cubre la gracia."""
        self._t_fin = time.monotonic()

    def _ya_respondio(self) -> bool:
        """La herramienta ya terminó hace más de `gracia_fin`: no hay nada que «seguir esperando»."""
        return bool(self._t_fin) and not self._trabajando() and time.monotonic() - self._t_fin > self.gracia_fin

    # ------------------------------------------------------------------ sonar
    async def _sonar(self, pcm: bytes, t0: float) -> None:
        """Alimenta la salida en trozos de 100 ms y se detiene en cuanto llega la voz del modelo o interrumpen."""
        for i in range(0, len(pcm), TROZO_BYTES):
            if self._parar(t0):
                return
            self._reproducir(pcm[i:i + TROZO_BYTES])
            await asyncio.sleep(0.095)

    def _marcar_sonido(self, t0: float, tipo: str, tool: str) -> None:
        ahora = time.monotonic()
        if self._primer_sonido is None:
            self._primer_sonido = ahora
            metricas.registrar("silencio_herramienta", seg=ahora - t0, con_relleno=True)
            self._t_llamada = 0.0
        metricas.registrar("relleno", tipo=tipo, tool=tool, seg=ahora - t0)

    # ------------------------------------------------------------------ enganche principal
    def herramienta_llamada(self, nombres: List[str], silenciosas: frozenset = frozenset()) -> None:
        """Llamar justo cuando el modelo pide herramientas (antes de ejecutarlas)."""
        self._t_llamada, self._primer_sonido = time.monotonic(), None
        self._t_fin = 0.0                               # hay herramienta trabajando otra vez
        nombres = [n for n in (nombres or []) if n]
        if not self.activo or not nombres:
            return
        if all(n in INSTANTANEAS or n in silenciosas for n in nombres):
            self._t_llamada = 0.0                       # esas no se miden: son inmediatas por diseño
            return
        if not self._puede_sonar():
            return
        ahora = time.monotonic()
        if ahora - self._t_audio_modelo() < 3.0:        # ya estaba diciendo «voy a revisar…»: no hace falta rellenar
            return
        if self._tarea is not None and not self._tarea.done():
            return
        try:
            self._tarea = asyncio.get_running_loop().create_task(self._acompanar(ahora, nombres))
        except RuntimeError:
            self._tarea = None

    async def _acompanar(self, t0: float, nombres: List[str]) -> None:
        """Rellena desde que se pide la herramienta hasta que el MODELO empieza a contestar (medido en V3 con gemini-3.8: tras
        devolver la herramienta el modelo tarda ~1 s más en hablar; cortar el relleno al terminar la herramienta dejaba ese segundo mudo)."""
        tool = ",".join(nombres)
        try:
            lenta = any(n in LENTAS for n in nombres)
            await asyncio.sleep(self.demora_lenta if lenta else self.demora)
            if self._parar(t0):
                return
            if not lenta and not self._trabajando():    # herramienta rápida que ya terminó: el modelo está por hablar
                return
            clip = self._clip_confirmar(nombres)
            self._marcar_sonido(t0, "confirmar" if clip else "tono", tool)
            await self._sonar(clip or self._tono, t0)
            eventos = sorted([(t, "tono") for t in self.tonos] + [(t, "avance") for t in self.avances])
            n_avance = 0
            for cuando, que in eventos:
                if cuando > self.tope:
                    break
                espera = t0 + cuando - time.monotonic()
                if espera > 0:
                    await asyncio.sleep(espera)
                if self._parar(t0) or self._ya_respondio():
                    return
                if que == "tono":
                    self._marcar_sonido(t0, "tono", tool)
                    await self._sonar(self._tono, t0)
                else:
                    n_avance += 1
                    clip = self._elegir("progreso" if n_avance == 1 else random.choice(["progreso", "lento"]))
                    self._marcar_sonido(t0, "avance" if clip else "tono", tool)
                    await self._sonar(clip or self._tono, t0)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            self._log(f"[RELLENO] {type(e).__name__}: {e}")

    def cancelar(self) -> None:
        if self._tarea is not None and not self._tarea.done():
            self._tarea.cancel()
        self._tarea = None
