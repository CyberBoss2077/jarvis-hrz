"""motor/audio_io.py — micrófono, altavoz y cancelación de eco pensados para ALTAVOZ (caso Alexa).

Problema que resuelve: en V3, con el altavoz del portátil, el micrófono oía a VIERNES más fuerte que al usuario
(RMS 0,04–0,22 contra 0,005–0,02 de la voz normal), así que había que parchear con umbrales y reconocimiento de
palabras. Aquí el altavoz y el micrófono son UNA pieza: lo que va a sonar se entrega también como *referencia*
al cancelador de eco WebRTC (AEC3), que lo resta de lo que recoge el micrófono.

Diseño:
  · Salida por *callback* de 10 ms: sabemos exactamente qué suena y cuándo, y en ese mismo instante se encola su
    versión a 16 kHz como referencia (mejor alineada que medirla al escribir).
  · Entrada por *callback* de 10 ms (frame exigido por WebRTC): por cada frame se consume una referencia, se
    cancela el eco, se aplica una ganancia que solo SUBE y se entrega el bloque limpio.
  · Cortar/pausar con desvanecido de `fade_corte_ms` (evita el clic del corte seco).
  · El módulo NO decide interrupciones: solo entrega niveles. Las decisiones de tiempo son de `turnos.py`.
"""
from __future__ import annotations

import collections
import threading
import time
from typing import Callable, Optional

import numpy as np
import sounddevice as sd
from scipy.signal import resample_poly

SR_MIC = 16000
SR_OUT = 24000
BLOQUE_MIC = 160          # 10 ms a 16 kHz (frame de WebRTC)
BLOQUE_OUT = 240          # 10 ms a 24 kHz
B_OUT = BLOQUE_OUT * 2    # bytes por bloque de salida
B_REF = BLOQUE_MIC * 2    # bytes por frame de referencia


def _rms(x: np.ndarray) -> float:
    if x.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(x.astype(np.float32))))) / 32768.0


class Ganancia:
    """Ganancia automática que solo SUBE (la voz normal en este micrófono es muy baja). Se limita más mientras
    VIERNES habla, para no amplificar el residuo de eco."""

    def __init__(self, objetivo: float, gmax: float, gmax_hablando: float = 4.0):
        self.objetivo, self.gmax, self.gmax_h = objetivo, gmax, gmax_hablando
        self.g = 1.0
        self.piso = 0.0015

    def procesar(self, x: np.ndarray, rms: float, hablando: bool) -> np.ndarray:
        if rms < self.piso * 1.5:
            self.piso = max(0.0005, 0.98 * self.piso + 0.02 * rms)     # el piso aprende del silencio (con suelo)
        elif rms > max(self.piso * 4.0, 0.008):                        # voz clara (nunca el ruido entre palabras)
            deseada = min(self.gmax, max(1.0, self.objetivo / max(rms, 1e-4)))
            self.g += (deseada - self.g) * 0.005                        # lento: sin "bombeo" de volumen
        tope = self.gmax_h if hablando else self.gmax
        g = min(self.g, tope)
        if g <= 1.001:
            return x
        y = x.astype(np.float32) * g
        pico = float(np.max(np.abs(y))) if y.size else 0.0
        if pico > 29000:                                                # limitador: nunca saturar (distorsiona la voz)
            y *= 29000 / pico
        return y.astype(np.int16)


class AudioIO:
    def __init__(self, cfg: dict, on_bloque: Callable[[bytes, float, float, bool], None],
                 on_eco: Optional[Callable[[float, float], None]] = None):
        """on_bloque(pcm16k, nivel_limpio, nivel_crudo, hablando) — se llama desde el hilo de audio: debe ser ligero."""
        self.cfg = cfg
        self.on_bloque = on_bloque
        self.on_eco = on_eco
        self._lock = threading.Lock()
        self._resto_lock = threading.Lock()
        self._buf_out = bytearray()
        self._buf_ref = bytearray()
        self._resto = b""
        self._ref_q: collections.deque[bytes] = collections.deque(maxlen=16)
        self._g = 1.0                 # ganancia de salida (desvanecidos)
        self._g_obj = 1.0
        self._cortar_al_llegar_a_cero = False
        fade_ms = max(10.0, float(cfg.get("fade_corte_ms", 60)))
        self._paso_fade = 10.0 / fade_ms
        self._jitter_ms = float(cfg.get("jitter_ms", 80))
        self._jitter_bytes = int(self._jitter_ms * (SR_OUT * 2 / 1000.0))  # 80ms * 48 = 3840 bytes
        self._prebuffering = True     # True mientras acumula el buffer inicial anti-entrecortado
        self._t_rampa = np.linspace(0.0, 1.0, BLOQUE_OUT, dtype=np.float32)
        self._curva = 0.5 * (1.0 - np.cos(np.pi * self._t_rampa))
        self._rr_rampa = np.linspace(0.0, 1.0, BLOQUE_MIC, dtype=np.float32)
        self._in = None
        self._out = None
        self._ap = None
        self._gan = Ganancia(float(cfg.get("ganancia_objetivo", 0.045)), float(cfg.get("ganancia_max", 12.0)))
        self.nivel_salida = 0.0
        self.nivel_entrada = 0.0
        self.eco_activo = False
        self.retardo_ms = 0
        self.silenciado = False       # el usuario apagó el micrófono
        self._ult_out_t = 0.0
        self._acum_eco = [0.0, 0.0, 0]
        self._t_eco = time.monotonic()
        self.errores = 0
        self.api_usada = "?"
        self._t_ult_consumo = 0.0     # última vez que se entregó voz REAL al dispositivo
        self.cola_eco_s = float(cfg.get("cola_eco_s", 0.25))  # tras sonar, el micrófono sigue "ocupado" este tiempo (latencia + reverberación)
        self.subdesbordes = 0         # veces que el dispositivo avisó de corte/underflow en la salida
        self.llamadas_out = 0
        # Vigilancia: última vez que cada callback de PortAudio terminó bien. Si Windows invalida el dispositivo
        # (micrófono USB en suspensión selectiva, cambio de dispositivo predeterminado, reposo del equipo), PortAudio
        # deja de llamar a los callbacks SIN avisar: VIERNES queda sordo (no oye ni «Viernes») hasta reiniciar.
        self._t_ult_in = 0.0
        self._t_ult_out = 0.0

    # ------------------------------------------------------------------ ciclo de vida
    def iniciar(self) -> str:
        c = self.cfg
        # WASAPI necesita COM inicializado en ESTE hilo. Desde el hilo del motor fallaba al arrancar la primera vez
        # («Unanticipated host error / WdmSyncIoctl») y se caía a DirectSound, que tiene 260 ms de retardo y peor eco.
        try:
            import ctypes
            ctypes.windll.ole32.CoInitializeEx(None, 0x0)      # COINIT_MULTITHREADED
        except Exception:
            pass
        if c.get("eco_activo", True):
            try:
                from aec_audio_processing import AudioProcessor
                ap = AudioProcessor(enable_aec=True, enable_ns=False, enable_agc=False, enable_vad=False)
                ap.set_stream_format(SR_MIC, 1)
                ap.set_reverse_stream_format(SR_MIC, 1)
                self._ap = ap
                self.eco_activo = True
            except Exception as e:
                print(f"[AUDIO] Cancelación de eco no disponible ({type(e).__name__}: {e}). Sigo SIN ella.")
        self._abrir_streams()
        lat = float(self._out.latency or 0.0) + float(self._in.latency or 0.0)
        self.retardo_ms = int(c["retardo_ms"]) if c.get("retardo_ms") is not None else int(lat * 1000 + 10)
        if self._ap is not None:
            self._ap.set_stream_delay(self.retardo_ms)
        return (f"api={self.api_usada} entrada='{sd.query_devices(self._in.device)['name']}' "
                f"salida='{sd.query_devices(self._out.device)['name']}' "
                f"eco={'WebRTC' if self.eco_activo else 'NO'} retardo={self.retardo_ms}ms")

    def _abrir_streams(self) -> None:
        """Abre entrada y salida por la API de audio configurada (WASAPI por defecto) y, si falla, por la del sistema."""
        c = self.cfg
        # Orden de intentos: la API configurada (WASAPI), luego DirectSound y MME, y por último la predeterminada.
        # Cada intento ABRE y ARRANCA los dos flujos: un fallo al arrancar (visto: «WDM-KS error» con un
        # dispositivo que Windows acababa de cambiar) pasa solo al siguiente en vez de dejar a VIERNES sin audio.
        preferida = str(c.get("api_audio", "WASAPI")).upper()
        orden = ([preferida] if preferida != "AUTO" else []) + ["WASAPI", "DIRECTSOUND", "MME"]
        vistas, intentos = set(), []
        for api in orden:
            for h in sd.query_hostapis():
                if api in h["name"].upper() and h["name"] not in vistas:
                    vistas.add(h["name"])
                    d_in = c.get("dispositivo_entrada")
                    d_out = c.get("dispositivo_salida")
                    if d_in is not None and sd.query_devices(d_in)["hostapi"] != sd.query_hostapis().index(h):
                        d_in = None                        # el índice guardado es de otra API: se usa el predeterminado
                    if d_out is not None and sd.query_devices(d_out)["hostapi"] != sd.query_hostapis().index(h):
                        d_out = None
                    d_in = h["default_input_device"] if d_in is None else d_in
                    d_out = h["default_output_device"] if d_out is None else d_out
                    extra = sd.WasapiSettings(auto_convert=True) if "WASAPI" in h["name"].upper() else None
                    intentos.append((d_in, d_out, extra, h["name"]))
                    break
        intentos.append((None, None, None, "predeterminada"))
        ultimo = None
        for vuelta in range(3):
            for d_in, d_out, extra, nombre in intentos:
                out = ent = None
                try:
                    out = sd.RawOutputStream(samplerate=SR_OUT, channels=1, dtype="int16", blocksize=BLOQUE_OUT,
                                             device=d_out, callback=self._cb_out, extra_settings=extra)
                    ent = sd.RawInputStream(samplerate=SR_MIC, channels=1, dtype="int16", blocksize=BLOQUE_MIC,
                                            device=d_in, callback=self._cb_in, extra_settings=extra)
                    out.start()
                    ent.start()
                    self._out, self._in, self.api_usada = out, ent, nombre
                    self._t_ult_in = self._t_ult_out = time.monotonic()
                    return
                except Exception as e:
                    ultimo = e
                    print(f"[AUDIO] No pude abrir el audio por {nombre}: {type(e).__name__}: {str(e)[:110]}")
                    for s_ in (out, ent):
                        try:
                            if s_ is not None:
                                s_.close()
                        except Exception:
                            pass
            time.sleep(0.8)                               # Windows a veces tarda en asentar un cambio de dispositivo
        raise RuntimeError(f"no se pudo abrir el audio: {ultimo}")

    def parar(self) -> None:
        for s in (self._in, self._out):
            try:
                if s is not None:
                    s.stop()
                    s.close()
            except Exception:
                pass
        self._in = self._out = None

    def sin_audio_s(self) -> float:
        """Segundos desde que el callback más atrasado (entrada o salida) trabajó bien por última vez."""
        return time.monotonic() - min(self._t_ult_in, self._t_ult_out)

    def reabrir(self) -> str:
        """Cierra los flujos muertos y los abre de nuevo (bloquea: llamar desde un hilo propio, no desde el bucle)."""
        try:
            import ctypes
            ctypes.windll.ole32.CoInitializeEx(None, 0x0)      # WASAPI necesita COM en este hilo (ver iniciar)
        except Exception:
            pass
        for s in (self._in, self._out):
            try:
                if s is not None:
                    s.abort()                 # abort, no stop: un flujo invalidado puede tardar en drenar
                    s.close()
            except Exception:
                pass
        self._in = self._out = None
        self._ref_q.clear()
        self._abrir_streams()
        if self._ap is not None and self.cfg.get("retardo_ms") is None:
            lat = float(self._out.latency or 0.0) + float(self._in.latency or 0.0)
            self.retardo_ms = int(lat * 1000 + 10)
            self._ap.set_stream_delay(self.retardo_ms)
        return (f"api={self.api_usada} entrada='{sd.query_devices(self._in.device)['name']}' "
                f"salida='{sd.query_devices(self._out.device)['name']}' retardo={self.retardo_ms}ms")

    # ------------------------------------------------------------------ salida
    def reproducir(self, pcm24: bytes) -> None:
        """Encola audio del modelo (int16, 24 kHz). Guarda también su versión a 16 kHz como referencia de eco."""
        if not pcm24:
            return
        # Extracción y decodificación de resto fuera del lock principal
        with self._resto_lock:
            datos = self._resto + pcm24
            n = (len(datos) // 6) * 6           # múltiplo de 3 muestras: la conversión 24k→16k es exacta
            self._resto = datos[n:]
            trozo24 = bytes(datos[:n])
        # Conversión 24k→16k exacta (3:2) ultrarrápida (vectorizada, sin jitter en bucle asyncio)
        x = np.frombuffer(trozo24, dtype=np.int16)
        x3 = x.reshape(-1, 3)
        y = np.empty((x3.shape[0], 2), dtype=np.int16)
        y[:, 0] = x3[:, 0]
        y[:, 1] = ((x3[:, 1].astype(np.int32) + x3[:, 2].astype(np.int32)) >> 1).astype(np.int16)
        ref16 = y.tobytes()

        with self._lock:
            self._buf_out += trozo24
            self._buf_ref += ref16
            if len(self._buf_out) >= self._jitter_bytes:
                self._prebuffering = False
            self._ult_out_t = time.monotonic()

    @property
    def pendiente_s(self) -> float:
        with self._lock:
            return len(self._buf_out) / 2 / SR_OUT

    @property
    def reproduciendo(self) -> bool:
        """Hay voz sonando o a punto de sonar (y no está pausada)."""
        with self._lock:
            ahora = time.monotonic()
            return ((len(self._buf_out) > 0 and self._g_obj > 0.0)
                    or (ahora - self._ult_out_t < 0.25 and self._g > 0.05)
                    or (ahora - self._t_ult_consumo < self.cola_eco_s and self._g_obj > 0.0))

    @property
    def pausado(self) -> bool:
        return self._g_obj == 0.0 and not self._cortar_al_llegar_a_cero

    def pausar(self) -> None:
        """Silencia con desvanecido conservando lo pendiente (por si era falsa alarma)."""
        with self._lock:
            self._g_obj = 0.0

    def reanudar(self) -> None:
        with self._lock:
            self._cortar_al_llegar_a_cero = False
            self._g_obj = 1.0

    def cortar(self) -> None:
        """Silencia con desvanecido y descarta TODO lo pendiente."""
        with self._resto_lock:
            self._resto = b""
        with self._lock:
            if self._g == 0.0:
                self._buf_out.clear()
                self._buf_ref.clear()
                self._cortar_al_llegar_a_cero = False
                self._g_obj = 1.0
                self._prebuffering = True
            else:
                self._g_obj = 0.0
                self._cortar_al_llegar_a_cero = True
                self._prebuffering = True

    def _cb_out(self, outdata, frames, tinfo, status):
        self.llamadas_out += 1
        if status:
            self.subdesbordes += 1
        try:
            with self._lock:
                g0 = self._g
                if self._g < self._g_obj:
                    self._g = min(self._g_obj, self._g + self._paso_fade)
                elif self._g > self._g_obj:
                    self._g = max(self._g_obj, self._g - self._paso_fade)
                g1 = self._g

                # Jitter buffer: si está pre-almacenando, esperar a tener suficiente audio acumulado
                # o permitir reproducir si han pasado más de 120 ms sin nuevos paquetes de red
                if self._prebuffering:
                    if len(self._buf_out) >= self._jitter_bytes or (len(self._buf_out) > 0 and time.monotonic() - self._ult_out_t > 0.12):
                        self._prebuffering = False

                consumir = not (g0 == 0.0 and g1 == 0.0) and not self._prebuffering
                if consumir and len(self._buf_out) > 0:
                    self._t_ult_consumo = time.monotonic()
                if consumir and len(self._buf_out) >= B_OUT:
                    voz = bytes(self._buf_out[:B_OUT]); del self._buf_out[:B_OUT]
                    ref = bytes(self._buf_ref[:B_REF]); del self._buf_ref[:B_REF]
                elif consumir and len(self._buf_out) > 0:       # cola corta: se rellena con silencio
                    voz = bytes(self._buf_out) + b"\x00" * (B_OUT - len(self._buf_out)); self._buf_out.clear()
                    ref = bytes(self._buf_ref) + b"\x00" * (B_REF - len(self._buf_ref)); self._buf_ref.clear()
                else:
                    voz, ref = b"\x00" * B_OUT, b"\x00" * B_REF
                    if len(self._buf_out) == 0 and (time.monotonic() - self._ult_out_t > 0.25):
                        self._prebuffering = True
                if self._cortar_al_llegar_a_cero and g1 == 0.0:
                    self._buf_out.clear(); self._buf_ref.clear()
                    self._cortar_al_llegar_a_cero = False
                    # Corte completado: la salida queda LISTA para el próximo audio (entra con desvanecido).
                    self._g_obj = 1.0
                    self._prebuffering = True
            if g0 != 1.0 or g1 != 1.0:
                rampa = g0 + (g1 - g0) * self._curva
                x = (np.frombuffer(voz, np.int16).astype(np.float32) * rampa).astype(np.int16)
                voz = x.tobytes()
                rr = g0 + (g1 - g0) * self._rr_rampa
                ref = (np.frombuffer(ref, np.int16).astype(np.float32) * rr).astype(np.int16).tobytes()
            outdata[:] = voz
            self._ref_q.append(ref)
            self.nivel_salida = _rms(np.frombuffer(voz, np.int16))
            self._t_ult_out = time.monotonic()
        except Exception:
            self.errores += 1
            try:
                outdata[:] = b"\x00" * B_OUT
            except Exception:
                pass

    # ------------------------------------------------------------------ entrada
    def _cb_in(self, indata, frames, tinfo, status):
        try:
            raw = bytes(indata)
            try:
                ref = self._ref_q.popleft()
            except IndexError:
                ref = b"\x00" * B_REF
            while len(self._ref_q) > 10:              # deriva entre relojes: se descarta lo más viejo con margen
                self._ref_q.popleft()
            if self._ap is not None:
                self._ap.process_reverse_stream(ref)
                limpio = self._ap.process_stream(raw)
            else:
                limpio = raw
            x_raw = np.frombuffer(raw, np.int16)
            x = np.frombuffer(limpio, np.int16)
            n_raw, n_limpio = _rms(x_raw), _rms(x)
            hablando = self.reproduciendo
            y = self._gan.procesar(x, n_limpio, hablando)
            self.nivel_entrada = n_limpio
            if hablando and self.on_eco is not None:
                a = self._acum_eco
                a[0] += n_raw; a[1] += n_limpio; a[2] += 1
                if time.monotonic() - self._t_eco > 2.0 and a[2] > 50:
                    self.on_eco(a[0] / a[2], a[1] / a[2])
                    self._acum_eco = [0.0, 0.0, 0]
                    self._t_eco = time.monotonic()
            elif not hablando:
                self._acum_eco = [0.0, 0.0, 0]
                self._t_eco = time.monotonic()
            self._t_ult_in = time.monotonic()       # antes de la compuerta de silencio: silenciado NO es «muerto»
            if not self.silenciado:
                self.on_bloque(y.tobytes(), n_limpio, n_raw, hablando)
        except Exception:
            self.errores += 1

    def umbral_voz(self) -> float:
        """Nivel (ya sin eco, antes de la ganancia) a partir del cual el micrófono oye VOZ: 3x el piso de ruido
        aprendido, con un mínimo. Fijo (0,006) no servía: la voz normal en este micrófono ronda 0,005."""
        return max(0.0025, 3.0 * self._gan.piso)

    # ------------------------------------------------------------------ utilidades
    @staticmethod
    def dispositivos(api: str = "WASAPI") -> dict:
        ent, sal = [], []
        try:
            apis = sd.query_hostapis()
            for i, d in enumerate(sd.query_devices()):
                if api.upper() != "AUTO" and api.upper() not in apis[d["hostapi"]]["name"].upper():
                    continue
                if d["max_input_channels"] > 0:
                    ent.append((i, d["name"]))
                if d["max_output_channels"] > 0:
                    sal.append((i, d["name"]))
        except Exception:
            pass
        return {"entrada": ent, "salida": sal}
