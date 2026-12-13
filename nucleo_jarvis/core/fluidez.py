"""
core/fluidez.py — Cero silencios muertos mientras VIERNES trabaja.

Cuando una herramienta tarda (buscar, mirar la pantalla, crear un documento…) el modelo
se queda callado esperando el resultado. Para quien habla con VIERNES, ese silencio se
siente como que no lo escuchó. Aquí se llena con el estilo de VIERNES:

  · a los 0,7 s, si la herramienta sigue y VIERNES no ha dicho nada: una confirmación
    corta y formal grabada con SU voz ("Enseguida, señor.", "Consultando.")
  · un tono suave de "sistema procesando" mientras espera
  · a los 7 s y a los 16 s: avances ("Sigue en curso, señor. Unos segundos más.")

Las frases se graban una sola vez (herramientas/generar_frases_espera.py o solas en segundo
plano al arrancar) y se reproducen por la misma cola de audio que la voz del modelo, así
nunca se montan encima de lo que él diga. Si no hay frases grabadas, solo suena el tono.

Todo se puede apagar en config/api_keys.json:  "fluidez": false
"""

import array
import asyncio
import json
import math
import random
import threading
import time
import wave
from pathlib import Path
from typing import Dict, List, Optional

SAMPLE_RATE = 24000          # igual que la voz del modelo (RECEIVE_SAMPLE_RATE)
TROZO = 2400                 # 100 ms por trozo: si interrumpen, se corta enseguida

# Estilo VIERNES: sereno, preciso, formal, con humor seco. Frases propias (no de películas).
FRASES: Dict[str, List[str]] = {
    "confirmar": [
        "Enseguida, señor.",
        "Consultando.",
        "Un momento, verifico los datos.",
        "Accediendo al sistema.",
        "Procesando su solicitud.",
        "Permítame un instante.",
        "Revisando, señor.",
    ],
    "progreso": [
        "Sigue en curso, señor. Unos segundos más.",
        "Casi listo. Estoy terminando de reunir la información.",
        "La tarea avanza. Un momento más, por favor.",
        "Estoy en ello, señor. Ya casi.",
    ],
    "lento": [
        "La red está algo perezosa hoy, señor.",
        "El servidor se está tomando su tiempo. Paciencia.",
        "Esto requiere un poco más de lo habitual. Sigo trabajando.",
    ],
    # Confirmaciones específicas: dicen QUÉ está haciendo, como lo haría una
    # persona ("Buscando en internet…") en vez de un "Procesando" genérico.
    "tool_web_search": ["Buscando en internet, señor.", "Déjeme buscarlo.", "Consultando la red."],
    "tool_noticias": ["Reviso los titulares.", "Consultando las noticias, señor."],
    "tool_gmail_control": ["Revisando su correo.", "Entrando a su bandeja, señor."],
    "tool_google_maps": ["Abriendo el mapa.", "Ubicando el lugar, señor."],
    "tool_weather_report": ["Consultando el clima.", "Reviso el pronóstico."],
    "tool_openrouter_agent": ["Déjeme investigarlo.", "Investigando, un momento."],
    "tool_google_calendar": ["Revisando su agenda."],
    "tool_youtube_video": ["Buscándolo en YouTube."],
}
ESTILO = ("Habla como una inteligencia artificial elegante y muy competente: voz serena, precisa, "
          "formal y segura, con un tono amable y un toque de ironía fina. Frase corta, natural, "
          "sin exagerar ni sonar robótica: ")


def _carpeta(base: Path, voz: str, modelo: str = "") -> Path:
    """Una carpeta por VOZ y por MODELO.

    [AUDITORÍA] La misma voz ("Charon") suena distinta en cada modelo (medido:
    ~110 Hz en 2.5, ~126 Hz en 3.8). Las frases grabadas con el modelo viejo
    sonaban como OTRA persona en medio de las respuestas del nuevo.
    """
    m = (modelo or "").split("/")[-1]
    if not m or m.startswith("gemini-2.5"):
        return base / "assets" / "frases_espera" / voz
    return base / "assets" / "frases_espera" / f"{voz}__{m}"


def _leer_wav(ruta: Path) -> Optional[bytes]:
    try:
        with wave.open(str(ruta), "rb") as w:
            if w.getframerate() != SAMPLE_RATE or w.getsampwidth() != 2 or w.getnchannels() != 1:
                return None
            return w.readframes(w.getnframes())
    except Exception:
        return None


def tono_procesando(volumen: float = 0.10) -> bytes:
    """Dos notas suaves y cortas ("tu-tun") de sistema trabajando. Generado, sin archivos."""
    muestras = array.array("h")
    for freq, dur in ((880.0, 0.07), (1318.5, 0.11)):
        n = int(SAMPLE_RATE * dur)
        for i in range(n):
            env = math.sin(math.pi * i / n)                     # sube y baja: sin clics
            muestras.append(int(32767 * volumen * env * math.sin(2 * math.pi * freq * i / SAMPLE_RATE)))
        muestras.extend([0] * int(SAMPLE_RATE * 0.04))
    return muestras.tobytes()


class Fluidez:
    """Se engancha a JarvisLive. `jarvis` debe tener: audio_in_queue, ui, _hubo_respuesta,
    _herramientas_activas y _ultimo_audio_recibido (todos ya existen en main.py)."""

    DEMORA_CONFIRMAR = 0.7
    AVANCES = (7.0, 16.0)
    TONOS = (2.5, 11.0)

    def __init__(self, jarvis, base_dir: Path, voz: str, activo: bool = True, modelo: str = ""):
        self.j = jarvis
        self.base = Path(base_dir)
        self.voz = voz or "Aoede"
        self.modelo = modelo or ""
        self.activo = activo
        self.clips: Dict[str, List[bytes]] = {}
        self._ultimo: Dict[str, int] = {}
        self._tarea: Optional[asyncio.Task] = None
        self._tono = tono_procesando()
        self.cargar()

    # ---------- frases grabadas ----------
    def cargar(self):
        carpeta = _carpeta(self.base, self.voz, self.modelo)
        self.clips = {}
        for tipo in FRASES:
            for ruta in sorted(carpeta.glob(f"{tipo}_*.wav")):
                pcm = _leer_wav(ruta)
                if pcm:
                    self.clips.setdefault(tipo, []).append(pcm)
        n = sum(len(v) for v in self.clips.values())
        print(f"[FLUIDEZ] {n} frases de espera con la voz {self.voz}" + ("" if n else " (solo tono hasta grabarlas)"))

    def _elegir(self, tipo: str) -> Optional[bytes]:
        lista = self.clips.get(tipo) or []
        if not lista:
            return None
        opciones = [i for i in range(len(lista)) if i != self._ultimo.get(tipo)] or [0]
        i = random.choice(opciones)
        self._ultimo[tipo] = i
        return lista[i]

    # ---------- reproducir por la misma cola que la voz del modelo ----------
    def _puede_sonar(self) -> bool:
        ui = getattr(self.j, "ui", None)
        if not self.activo or ui is None:
            return False
        if getattr(ui, "muted", False) or not getattr(ui, "tts_enabled", True):
            return False
        return getattr(self.j, "audio_in_queue", None) is not None

    def _encolar(self, pcm: bytes):
        cola = self.j.audio_in_queue
        paso = TROZO * 2
        for i in range(0, len(pcm), paso):
            try:
                cola.put_nowait(pcm[i:i + paso])
            except Exception:
                return

    def _habla_el_modelo(self, desde: float) -> bool:
        """¿El modelo ya dijo algo (audio real) desde `desde`?"""
        return bool(getattr(self.j, "_hubo_respuesta", False)) or \
            float(getattr(self.j, "_ultimo_audio_recibido", 0.0) or 0.0) > desde

    def _sigue_trabajando(self) -> bool:
        return int(getattr(self.j, "_herramientas_activas", 0) or 0) > 0

    def _lo_interrumpieron(self, desde: float) -> bool:
        """[AUDITORÍA] El usuario habló encima (barge-in) después de empezar: no rellenar más."""
        return (float(getattr(self.j, "_descartar_audio_hasta", 0.0) or 0.0) > desde
                or float(getattr(self.j, "_ultima_interrupcion", 0.0) or 0.0) > desde)

    # ---------- silencio mientras el modelo PIENSA (sin herramientas) ----------
    # Antes solo se rellenaba el silencio de las herramientas lentas. Pero el hueco
    # que más se nota es otro: el usuario calla y el modelo tarda en empezar a
    # hablar (2-13 s medidos en los registros), sin ninguna herramienta de por
    # medio. Ahí no sonaba nada. Tiempos contados desde que el usuario calla:
    # por debajo de ~2 s el modelo suele contestar solo, así que no se toca.
    PENSAR = ((2.2, "tono"), (4.5, "confirmar"), (9.5, "progreso"), (16.0, "lento"))

    def _respuesta_llego(self, t0: float) -> bool:
        j = self.j
        if self._habla_el_modelo(t0) or getattr(j, "_is_speaking", False):
            return True
        # _t_fin_habla se pone a None con el primer audio de la respuesta
        if getattr(j, "_t_fin_habla", None) is None:
            return True
        # El usuario volvió a hablar: la cuenta empieza de nuevo en otro lado.
        return float(getattr(j, "_ultima_voz_usuario", 0.0) or 0.0) > t0

    def esperando_respuesta(self, desde_silencio: float = 0.0):
        """Llamar cuando el usuario acaba de callar y aún no hay respuesta."""
        if not self._puede_sonar():
            return
        t = getattr(self, "_tarea_pensar", None)
        if t is not None and not t.done():
            t.cancel()
        try:
            t0 = time.monotonic() - max(0.0, desde_silencio)
            self._tarea_pensar = asyncio.get_event_loop().create_task(self._acompanar_pensar(t0))
        except Exception:
            self._tarea_pensar = None

    def cancelar_espera(self):
        t = getattr(self, "_tarea_pensar", None)
        if t is not None and not t.done():
            t.cancel()
        self._tarea_pensar = None

    async def _acompanar_pensar(self, t0: float):
        try:
            for cuando, que in self.PENSAR:
                espera = t0 + cuando - time.monotonic()
                if espera > 0:
                    await asyncio.sleep(espera)
                # Si arrancó una herramienta, su propio acompañamiento se encarga.
                if self._respuesta_llego(t0) or self._sigue_trabajando() \
                        or self._lo_interrumpieron(t0) or not self._puede_sonar():
                    return
                if que == "tono":
                    self._encolar(self._tono)
                else:
                    clip = self._elegir(que)
                    self._encolar(clip if clip else self._tono)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            print(f"[FLUIDEZ] {e}")

    # ---------- enganche principal ----------
    # Herramientas que SIEMPRE tardan (red, disco, otro modelo): la confirmación va
    # antes. Las instantáneas (hora, abrir una app...) no llevan relleno nunca.
    LENTAS = {"web_search", "noticias", "gmail_control", "google_maps", "weather_report",
              "openrouter_agent", "google_calendar", "morning_brief", "document_creator",
              "code_agent", "sismos", "youtube_video", "image_generation", "git_control"}
    INSTANTANEAS = {"hora_del_sistema", "sleep_mode", "save_memory", "jarvis_ui_control",
                    "ask_user", "shutdown_jarvis"}
    # Tope: tras esto se deja el resto al vigilante de main.py.
    TOPE = 22.0

    def herramienta_llamada(self, nombres: List[str]):
        """Llamar justo cuando el modelo pide herramientas (antes de despacharlas)."""
        # El modelo ya respondió con una herramienta: el relleno de "pensando" sobra.
        self.cancelar_espera()
        if not self._puede_sonar():
            return
        nombres = [n for n in (nombres or []) if n]
        if nombres and all(n in self.INSTANTANEAS for n in nombres):
            return
        if self._habla_el_modelo(time.monotonic() - 0.05):
            return  # ya estaba hablando ("voy a revisar…"): no hace falta rellenar
        if self._tarea and not self._tarea.done():
            return
        try:
            self._tarea = asyncio.get_event_loop().create_task(
                self._acompanar(time.monotonic(), nombres))
        except Exception:
            pass

    def _clip_confirmar(self, nombres: List[str]) -> Optional[bytes]:
        """Frase de la herramienta concreta ("Buscando en internet, señor.") o una genérica."""
        for n in nombres:
            clip = self._elegir(f"tool_{n}")
            if clip:
                return clip
        return self._elegir("confirmar")

    def _respuesta_empezo(self, t0: float) -> bool:
        """¿Llegó ya la voz del MODELO (no la de un relleno) después de t0?"""
        return float(getattr(self.j, "_ultimo_audio_recibido", 0.0) or 0.0) > t0 or \
            bool(getattr(self.j, "_hubo_respuesta", False))

    async def _acompanar(self, t0: float, nombres: List[str] = ()):
        """Rellena el silencio desde que el modelo pide la herramienta hasta que
        EMPIEZA A CONTESTAR — no solo mientras la herramienta corre.

        [AUDITORÍA] Medido con gemini-3.8: tras devolver la herramienta el modelo
        tarda ~1 s más en hablar. Antes el relleno se cortaba en cuanto la
        herramienta terminaba, y ese segundo quedaba en silencio.
        """
        try:
            lenta = any(n in self.LENTAS for n in nombres)
            await asyncio.sleep(0.35 if lenta else self.DEMORA_CONFIRMAR)
            if self._respuesta_empezo(t0) or self._lo_interrumpieron(t0) or not self._puede_sonar():
                return
            # Una herramienta rápida que ya terminó: el modelo está por hablar, no
            # hace falta meterle una frase delante.
            if not lenta and not self._sigue_trabajando():
                return
            clip = self._clip_confirmar(nombres)
            self._encolar(clip if clip else self._tono)
            print(f"[FLUIDEZ] relleno a los {time.monotonic() - t0:.2f}s mientras corre {', '.join(nombres)}")
            eventos = sorted([(t, "tono") for t in self.TONOS] + [(t, "avance") for t in self.AVANCES])
            n_avance = 0
            for cuando, que in eventos:
                if cuando > self.TOPE:
                    break
                espera = t0 + cuando - time.monotonic()
                if espera > 0:
                    await asyncio.sleep(espera)
                if self._respuesta_empezo(t0) or self._lo_interrumpieron(t0) or not self._puede_sonar():
                    return
                if que == "tono":
                    self._encolar(self._tono)
                else:
                    n_avance += 1
                    clip = self._elegir("progreso" if n_avance == 1 else random.choice(["progreso", "lento"]))
                    self._encolar(clip if clip else self._tono)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            print(f"[FLUIDEZ] {e}")


# ---------- grabación de las frases (una sola vez) ----------
def grabar_frases(base_dir: Path, voz: str, claves: List[str], modelo: str = "gemini-2.5-flash-preview-tts",
                  imprimir=print) -> int:
    """Graba las frases que falten con la voz de VIERNES. Rota entre las llaves si una no tiene cupo."""
    from google import genai
    from google.genai import types

    carpeta = _carpeta(Path(base_dir), voz)
    carpeta.mkdir(parents=True, exist_ok=True)
    claves = [k for k in claves if k]
    if not claves:
        imprimir("[FLUIDEZ] No hay llaves de Gemini para grabar las frases.")
        return 0
    k = 0
    hechas = 0
    for tipo, frases in FRASES.items():
        for i, texto in enumerate(frases, 1):
            ruta = carpeta / f"{tipo}_{i:02d}.wav"
            if ruta.exists():
                continue
            for _intento in range(len(claves) + 1):
                try:
                    cli = genai.Client(api_key=claves[k % len(claves)])
                    r = cli.models.generate_content(
                        model=modelo, contents=ESTILO + texto,
                        config=types.GenerateContentConfig(
                            response_modalities=["AUDIO"],
                            speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
                                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voz))),
                        ),
                    )
                    pcm = r.candidates[0].content.parts[0].inline_data.data
                    with wave.open(str(ruta), "wb") as w:
                        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SAMPLE_RATE); w.writeframes(pcm)
                    hechas += 1
                    imprimir(f"[FLUIDEZ] Grabada: {texto}")
                    break
                except Exception as e:
                    msg = str(e)
                    if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                        k += 1  # esta llave sin cupo de voz: la siguiente
                        continue
                    imprimir(f"[FLUIDEZ] No se pudo grabar «{texto}»: {msg[:120]}")
                    break
            time.sleep(2)
    return hechas


def grabar_frases_live(base_dir: Path, voz: str, claves: List[str], modelo_live: str,
                       imprimir=print) -> int:
    """Graba las frases con el MISMO modelo de voz en vivo que usa VIERNES.

    El TTS aparte (gemini-2.5-flash-preview-tts) tiene el timbre del modelo 2.5:
    con el modelo 3.8, "Enseguida, señor" sonaba con otra voz. Pedírselas al
    propio modelo en vivo garantiza que es exactamente la misma voz.
    """
    import numpy as np
    from google import genai
    from google.genai import types

    carpeta = _carpeta(Path(base_dir), voz, modelo_live)
    carpeta.mkdir(parents=True, exist_ok=True)
    claves = [k for k in claves if k]
    if not claves:
        return 0
    conf = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voz))),
        system_instruction=("Eres un locutor. Cuando te den una frase entre comillas, la dices "
                            "EXACTAMENTE, una sola vez, en español, tono sereno y formal, sin "
                            "añadir ni una palabra antes ni después."),
    )

    async def _una(cli, texto) -> bytes:
        async with cli.aio.live.connect(model=modelo_live, config=conf) as s:
            await s.send_client_content(
                turns=[types.Content(role="user", parts=[types.Part(text=f"«{texto}»")])], turn_complete=True)
            buf, t0 = b"", time.monotonic()
            async for r in s.receive():
                if r.data:
                    buf += r.data
                if (r.server_content and r.server_content.turn_complete) or time.monotonic() - t0 > 20:
                    break
            return buf

    def _recortar(pcm: bytes) -> bytes:
        x = np.frombuffer(pcm, np.int16)
        voz_ = np.nonzero(np.abs(x) > 600)[0]
        if not len(voz_):
            return b""
        a, b = max(0, voz_[0] - 1200), min(len(x), voz_[-1] + 2400)   # 50 ms antes, 100 ms después
        return x[a:b].tobytes()

    async def _todas() -> int:
        hechas, k = 0, 0
        for tipo, frases in FRASES.items():
            for i, texto in enumerate(frases, 1):
                ruta = carpeta / f"{tipo}_{i:02d}.wav"
                if ruta.exists():
                    continue
                for _ in range(len(claves) + 1):
                    try:
                        cli = genai.Client(api_key=claves[k % len(claves)], http_options={"api_version": "v1beta"})
                        pcm = _recortar(await asyncio.wait_for(_una(cli, texto), 30))
                        # Una frase de espera dura 1-4 s; más es que el modelo añadió cosas.
                        if not pcm or len(pcm) / 2 / SAMPLE_RATE > 6:
                            raise RuntimeError("grabación vacía o demasiado larga")
                        with wave.open(str(ruta), "wb") as w:
                            w.setnchannels(1); w.setsampwidth(2); w.setframerate(SAMPLE_RATE); w.writeframes(pcm)
                        hechas += 1
                        imprimir(f"[FLUIDEZ] Grabada ({modelo_live.split('/')[-1]}): {texto}")
                        break
                    except Exception as e:
                        msg = str(e)
                        if "429" in msg or "RESOURCE_EXHAUSTED" in msg or "quota" in msg.lower():
                            k += 1
                            continue
                        imprimir(f"[FLUIDEZ] No se pudo grabar «{texto}»: {msg[:100]}")
                        break
                await asyncio.sleep(1)
        return hechas

    return asyncio.run(_todas())


def grabar_en_segundo_plano(base_dir: Path, voz: str, claves: List[str], al_terminar=None,
                            modelo_live: str = ""):
    """Si faltan frases, las graba en un hilo aparte sin frenar el arranque."""
    faltan = any(not (_carpeta(Path(base_dir), voz, modelo_live) / f"{t}_{i:02d}.wav").exists()
                 for t, fr in FRASES.items() for i in range(1, len(fr) + 1))
    if not faltan or not claves:
        return
    usar_live = bool(modelo_live) and not modelo_live.split("/")[-1].startswith("gemini-2.5")

    def _hilo():
        time.sleep(20)  # que VIERNES arranque primero
        try:
            if usar_live:
                n = grabar_frases_live(base_dir, voz, claves, modelo_live)
            else:
                n = grabar_frases(base_dir, voz, claves)
            if n and al_terminar:
                al_terminar()
        except Exception as e:
            print(f"[FLUIDEZ] Grabación en segundo plano: {e}")

    threading.Thread(target=_hilo, name="fluidez-grabar", daemon=True).start()
