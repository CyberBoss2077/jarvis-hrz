"""motor/voz_jarvis.py — texto -> audio con la voz REAL de VIERNES.

La voz que eliges en Configuración es una voz de Gemini Live (Algenib, Charon…) y su timbre depende del modelo en vivo.
El TTS aparte de Gemini o edge-tts suenan a OTRA persona. Por eso, igual que las frases de espera
(nucleo_jarvis/core/fluidez.grabar_frases_live), se le pide al MISMO modelo en vivo, con la MISMA voz, que lea el texto.
Se abre una conexión corta, aparte de la conversación (no la interrumpe).
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Iterable

FRECUENCIA = 24000          # el audio de Gemini Live sale en PCM 16 bits, mono, 24 kHz

_INSTRUCCION = ("Eres un locutor. Te darán un texto entre comillas: léelo EXACTAMENTE, completo y una sola vez, en "
                "español, con tono natural, sereno y seguro. No añadas ni una palabra antes ni después, no saludes, "
                "no comentes y no contestes al texto: solo léelo.")


# Abreviaturas de chat -> palabra hablada. Solo palabras sueltas (\b…\b), sin distinguir mayúsculas.
_ABREV = {
    "q": "que", "k": "que", "xq": "porque", "pq": "porque", "porq": "porque",
    "tb": "también", "tmb": "también", "tbn": "también", "tambn": "también", "xfa": "por favor", "porfa": "por favor",
    "plis": "por favor", "pls": "por favor", "bn": "bien", "msj": "mensaje", "msjs": "mensajes", "dnd": "donde",
    "cdo": "cuando", "ntp": "no te preocupes", "tqm": "te quiero mucho", "tkm": "te quiero mucho", "salu2": "saludos",
    "ps": "pues", "hno": "hermano", "hna": "hermana", "aki": "aquí", "aqui": "aquí", "ok": "okey", "oki": "okey",
    "grax": "gracias", "graxs": "gracias", "mñn": "mañana", "mñna": "mañana", "hrs": "horas",
    "q tal": "qué tal",
}
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\U0000FE0F\U0000200D\U00002B00-\U00002BFF]+")
_URL = re.compile(r"(https?://|www\.)\S+", re.I)
_HORA = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(a\.?\s?m\.?|p\.?\s?m\.?)(?=\W|$)", re.I)


def _hora(m: re.Match) -> str:
    h, mins, pm = int(m.group(1)), m.group(2), m.group(3).lower().startswith("p")
    hora = f"{h}:{mins}" if mins and mins != "00" else str(h)
    if pm:
        parte = "del mediodía" if h == 12 else "de la tarde" if h < 7 else "de la noche"
    else:
        parte = "de la noche" if h == 12 else "de la madrugada" if h < 6 else "de la mañana"
    return f"{hora} {parte}"


def preparar_texto(texto: str) -> str:
    """Texto tecleado (chat) -> texto para LEER en voz alta. El modelo en vivo lee lo que le das tal cual: «5pm» sonaba
    «cinco pe eme», «xq» «equis», un enlace eran 13 s deletreando «slash slash…», y sin puntuación leía acelerado y
    más fuerte. Lo que dicta VIERNES por voz ya viene así de limpio, por eso esa nota sonaba bien y la del botón no."""
    t = _URL.sub(" el enlace ", texto or "")
    t = _EMOJI.sub(" ", t)
    t = _HORA.sub(_hora, t)
    for corta, larga in sorted(_ABREV.items(), key=lambda kv: -len(kv[0])):
        t = re.sub(rf"(?<![\w@#]){re.escape(corta)}(?![\w@])", larga, t, flags=re.I)
    t = re.sub(r"([!?¡¿.,])\1+", r"\1", t)                         # «!!!» -> «!»
    # Saltos de línea = pausas: cada línea suelta termina en punto.
    lineas = [ln.strip() for ln in t.splitlines() if ln.strip()]
    t = " ".join(ln if ln[-1] in ".!?…,;:" else ln + "." for ln in lineas)
    t = re.sub(r"\s+", " ", t).strip()
    letras = [c for c in t if c.isalpha()]
    if len(letras) > 8 and all(c.isupper() for c in letras):         # TODO EN MAYÚSCULAS: el modelo lo grita
        t = t.lower()
    t = re.sub(r"(^|[.!?…]\s+)([a-záéíóúñ])", lambda m: m.group(1) + m.group(2).upper(), t)   # mayúscula al empezar frase
    if t and t[-1] not in ".!?…":
        t += "."
    return t


def pcm(texto: str, voz: str, modelo: str, llaves: Iterable[str]) -> bytes:
    """Devuelve el PCM (s16le, 24 kHz, mono). Prueba las llaves en orden si alguna no tiene cupo."""
    from google import genai
    from google.genai import types

    texto = preparar_texto((texto or "").strip())
    if not texto:
        raise ValueError("No hay texto que leer.")
    claves = [k for k in llaves if k]
    if not claves:
        raise RuntimeError("No hay llave de Gemini para generar la voz.")
    conf = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voz))),
        system_instruction=_INSTRUCCION,
    )
    tope = 25 + len(texto) / 12            # ~12 caracteres por segundo de habla, con margen

    async def _una(cli) -> bytes:
        async with cli.aio.live.connect(model=modelo, config=conf) as s:
            await s.send_client_content(
                turns=[types.Content(role="user", parts=[types.Part(text=f"«{texto}»")])], turn_complete=True)
            buf, t0 = bytearray(), time.monotonic()
            async for r in s.receive():
                if r.data:
                    buf += r.data
                if (r.server_content and r.server_content.turn_complete) or time.monotonic() - t0 > tope:
                    break
            return bytes(buf)

    ultimo = None
    for k in claves:
        try:
            cli = genai.Client(api_key=k, http_options={"api_version": "v1beta"})
            datos = asyncio.run(asyncio.wait_for(_una(cli), tope + 10))
            if len(datos) < FRECUENCIA:                       # menos de medio segundo: no habló
                raise RuntimeError("el modelo no devolvió audio")
            return _nivelar(_recortar(datos))
        except Exception as e:
            ultimo = e
            continue                                          # otra llave (cupo, 1011…)
    raise RuntimeError(f"No pude generar la voz de VIERNES: {str(ultimo)[:160]}")


def _nivelar(datos: bytes, objetivo_rms: float = 3800.0, techo: float = 0.89) -> bytes:
    """Mismo volumen en todas las notas (medido: entre 2750 y 5700 de RMS según el texto). Solo sobre la voz,
    sin pasar del 89 % del máximo para no saturar."""
    import numpy as np
    x = np.frombuffer(datos, np.int16).astype(np.float32)
    voz = x[np.abs(x) > 500]
    if len(voz) < FRECUENCIA // 10:
        return datos
    g = objetivo_rms / max(1.0, float(np.sqrt(np.mean(voz ** 2))))
    g = min(g, techo * 32767 / max(1.0, float(np.abs(x).max())), 2.5)
    return np.clip(x * g, -32768, 32767).astype(np.int16).tobytes()


def _recortar(datos: bytes) -> bytes:
    """Quita el silencio del principio y del final."""
    import numpy as np
    x = np.frombuffer(datos, np.int16)
    voz = np.nonzero(np.abs(x) > 500)[0]
    if not len(voz):
        return datos
    a, b = max(0, voz[0] - 2400), min(len(x), voz[-1] + 4800)     # 100 ms antes, 200 ms después
    return x[a:b].tobytes()
