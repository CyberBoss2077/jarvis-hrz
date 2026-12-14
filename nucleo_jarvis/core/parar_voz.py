"""
core/parar_voz.py — Reconoce EN LOCAL (Vosk) si el usuario dijo "para", "detente",
"basta", "cállate", "silencio" o "Viernes" mientras VIERNES habla.

Por qué: con parlantes, el micrófono oye a VIERNES casi tan fuerte como al usuario.
Un detector de volumen solo puede decir "hay algo más fuerte que el eco"; si el
usuario dice un «para» corto, la palabra termina antes de que se pueda confirmar
por volumen y VIERNES sigue leyendo la noticia. Aquí se reconoce la PALABRA en el
audio de ese instante, con una gramática mínima y distractores (para que el eco de
la voz de VIERNES no se fuerce hacia una palabra de parar).

Se usa solo cuando el detector de volumen ya sospecha una interrupción: no corre
todo el tiempo.
"""
from __future__ import annotations

import json
import threading
from typing import Callable, Optional

# Palabras que cortan. "para" sola es muy frecuente en el habla normal de VIERNES
# ("para usted", "para mañana"), pero aquí solo se evalúa el audio en el que el
# detector ya notó voz NUEVA encima del eco, así que el riesgo es bajo.
PARAR = ("para", "párale", "detente", "basta", "cállate", "cállate", "silencio", "alto",
         "stop", "espera", "viernes", "biernes", "friday", "fraidei",
         "pare", "espere", "cállese")
# Palabras que VIERNES dice él mismo todo el rato ("para usted", "espera un momento…"): su eco
# las activaba solas y le cortaban la respuesta. Solo cuentan si lo reconocido es CORTO (1-2
# palabras, o sea una orden suelta), no si van dentro de una frase larga de su propia voz.
# "viernes" va aquí por la misma razón que "para": es el día de la semana y
# aparece en cualquier frase ("el viernes te aviso"). Solo corta dicho solo.
_AMBIGUAS = {"para", "pare", "espera", "espere", "alto", "silencio",
             "viernes", "biernes", "friday", "fraidei"}
_DISTRACTORES = ("el", "la", "de", "que", "en", "y", "los", "un", "una", "es", "se", "por",
                 "con", "no", "su", "al", "lo", "como", "más", "pero", "sus", "le", "ya",
                 "o", "fue", "este", "ha", "sí", "porque", "esta", "son", "entre", "cuando",
                 "muy", "sin", "sobre", "también", "me", "hasta", "hay", "donde", "quien",
                 "desde", "todo", "nos", "durante", "todos", "uno", "les", "ni", "contra",
                 "otros", "ese", "eso", "ante", "ellos", "e", "esto", "mí", "antes", "algunos",
                 "qué", "unos", "yo", "otro", "otras", "otra", "él", "tanto", "esa", "estos",
                 "mucho", "quienes", "nada", "muchos", "cual", "poco", "ella", "estar", "estas",
                 "algunas", "algo", "nosotros", "señor", "noticia", "noticias", "hoy", "dólar",
                 "precio", "presidente", "colombia", "gobierno", "país")
_GRAMATICA = json.dumps(sorted(set(PARAR) | set(_DISTRACTORES)) + ["[unk]"], ensure_ascii=False)


class DetectorParar:
    def __init__(self, model_dir, sample_rate: int = 16000, log: Callable[[str], None] = print):
        self._rec = None
        self.ultimo_texto = ""
        self._lock = threading.Lock()
        self._log = log
        try:
            import vosk
            vosk.SetLogLevel(-1)
            self._modelo = vosk.Model(str(model_dir))
            self._sr = sample_rate
            self._rec = vosk.KaldiRecognizer(self._modelo, sample_rate, _GRAMATICA)
        except Exception as e:
            log(f"[PARAR] Reconocimiento local no disponible: {e}")

    @property
    def disponible(self) -> bool:
        return self._rec is not None

    def palabra(self, pcm: bytes) -> Optional[str]:
        """Devuelve la palabra de parar reconocida en `pcm` (16 kHz int16) o None."""
        if self._rec is None or not pcm:
            return None
        with self._lock:
            try:
                self._rec.Reset()
                self._rec.AcceptWaveform(pcm)
                texto = json.loads(self._rec.FinalResult()).get("text", "")
                self.ultimo_texto = texto
            except Exception:
                return None
        tokens = texto.split()
        for w in tokens:
            if w in PARAR and (w not in _AMBIGUAS or len(tokens) <= 2):
                return w
        return None

    def analizar_en_hilo(self, pcm: bytes, si_para: Callable[[str], None]):
        """Igual que `palabra` pero sin bloquear el hilo del micrófono."""
        def _t():
            w = self.palabra(pcm)
            if w:
                si_para(w)
        threading.Thread(target=_t, name="parar-voz", daemon=True).start()
