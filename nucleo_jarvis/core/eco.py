"""
core/eco.py — Cancelación de eco acústico (AEC) y detección de "me hablan encima".

El problema que resuelve: con los parlantes del portátil, el micrófono oye a
VIERNES casi tan fuerte como al usuario. Antes, para saber si el usuario le
hablaba encima, se comparaba el VOLUMEN crudo del micrófono con el eco
aprendido al principio: había que gritar ~3 veces más fuerte que el parlante,
sostenido ~0,3 s. En la práctica: "no se deja interrumpir".

Aquí VIERNES usa lo que sabe de sobra —lo que él mismo está reproduciendo— como
señal de referencia, y un filtro adaptativo en frecuencia (FDAF por bloques
particionado, overlap-save, normalizado) aprende cómo suena esa voz al volver
por el micrófono y la RESTA. Lo que queda (el residuo) es, sobre todo, la voz
del usuario. Sobre ese residuo se decide si hay voz encima.

Coste: dos FFT por lote de particiones cada 16 ms (numpy vectorizado), ~0,2 ms
por bloque. Solo trabaja mientras hay referencia reciente (VIERNES hablando o
recién callado); el resto del tiempo no hace nada.

Uso (desde main.py):
    eco.referencia(pcm_24k_int16, t_inicio)     # el reproductor, tras cada write
    res = eco.procesar(mic_int16, t_fin_bloque)  # el micrófono, cada bloque
    eco.detector.observar(...)                   # decide la interrupción
"""
from __future__ import annotations

import threading
import time
from typing import Optional

import numpy as np

FS = 16000             # frecuencia del micrófono (SEND_SAMPLE_RATE)
FS_REF = 24000         # frecuencia de la voz de VIERNES (RECEIVE_SAMPLE_RATE)
N = 256                # tamaño de bloque = CHUNK_SIZE del micrófono (16 ms)
PARTICIONES = 32       # 32 x 16 ms = 512 ms de camino de eco cubiertos
ADELANTO = 0.08        # s: margen por si la marca de tiempo de la referencia va tarde
MU = 0.8               # paso de adaptación normalizado (medido: ~18-20 dB de cancelación)
BUFFER_S = 4.0         # segundos de referencia guardados
ACTIVO_TRAS = 1.2      # s: se sigue cancelando el eco residual tras callar VIERNES


class _Referencia:
    """Línea de tiempo de lo que suena por el parlante, a 16 kHz.

    Índice de muestra i <-> instante t_base + i / FS (reloj time.monotonic).
    Lo que no se escribió (silencios) vale 0.
    """

    def __init__(self):
        self._n = int(BUFFER_S * FS)
        self._buf = np.zeros(self._n, dtype=np.float32)
        self._t_base = time.monotonic()
        self._hasta = 0          # índice absoluto (no módulo) de lo último escrito
        self._ultimo_t = 0.0     # instante en que termina de sonar lo último escrito
        self._lock = threading.Lock()

    def escribir(self, pcm24: bytes, t_inicio: float):
        x = np.frombuffer(pcm24, dtype=np.int16).astype(np.float32) / 32768.0
        if x.size < 3:
            return
        # 24 kHz -> 16 kHz (3:2) con interpolación lineal: basta para un AEC de voz.
        m = int(x.size * 2 // 3)
        y = np.interp(np.arange(m) * 1.5, np.arange(x.size), x).astype(np.float32)
        i0 = int(round((t_inicio - self._t_base) * FS))
        with self._lock:
            if i0 > self._hasta:                       # hueco de silencio: a cero
                self._poner(self._hasta, np.zeros(min(i0 - self._hasta, self._n), np.float32))
            self._poner(i0, y)
            self._hasta = max(self._hasta, i0 + m)
            self._ultimo_t = max(self._ultimo_t, t_inicio + m / FS)

    def _poner(self, i0: int, datos: np.ndarray):
        if datos.size == 0:
            return
        if datos.size > self._n:
            i0 += datos.size - self._n
            datos = datos[-self._n:]
        j = i0 % self._n
        k = min(datos.size, self._n - j)
        self._buf[j:j + k] = datos[:k]
        if k < datos.size:
            self._buf[:datos.size - k] = datos[k:]

    def leer(self, t_fin: float, n: int) -> np.ndarray:
        """Las `n` muestras que terminaban de sonar en `t_fin`."""
        i1 = int(round((t_fin - self._t_base) * FS))
        i0 = i1 - n
        out = np.zeros(n, dtype=np.float32)
        with self._lock:
            a, b = max(i0, self._hasta - self._n), min(i1, self._hasta)
            if b > a:
                idx = np.arange(a, b) % self._n
                out[a - i0:b - i0] = self._buf[idx]
        return out

    @property
    def ultimo_t(self) -> float:
        return self._ultimo_t


class _FDAF:
    """Filtro adaptativo por bloques en frecuencia, particionado (overlap-save)."""

    def __init__(self):
        self.W = np.zeros((PARTICIONES, N + 1), dtype=np.complex64)
        self.X = np.zeros((PARTICIONES, N + 1), dtype=np.complex64)
        self._x_prev = np.zeros(N, dtype=np.float32)
        self._pot = np.full(N + 1, 1e-6, dtype=np.float32)
        self._ventana = np.concatenate([np.ones(N), np.zeros(N)]).astype(np.float32)
        self._malos = 0

    def reiniciar(self):
        self.W[:] = 0
        self.X[:] = 0
        self._x_prev[:] = 0
        self._malos = 0

    def procesar(self, x: np.ndarray, d: np.ndarray, adaptar: bool) -> tuple[np.ndarray, np.ndarray]:
        """x: referencia del bloque, d: micrófono. Devuelve (residuo, eco_estimado)."""
        Xb = np.fft.rfft(np.concatenate([self._x_prev, x])).astype(np.complex64)
        self._x_prev = x
        self.X = np.roll(self.X, 1, axis=0)
        self.X[0] = Xb
        y = np.fft.irfft((self.W * self.X).sum(axis=0))[N:].astype(np.float32)
        e = d - y
        # Guarda de divergencia: si "restar el eco" deja mucha MÁS energía que la
        # que había, el filtro se desvió. Ese bloque sale sin tocar y el filtro se
        # encoge; si se repite, se empieza de cero.
        # (Solo ante lo absurdo: en las pausas de la voz es normal que el residuo
        # supere un poco al micrófono, y encoger el filtro ahí le impedía aprender.)
        en_d, en_e = float(np.dot(d, d)), float(np.dot(e, e))
        if en_e > 50.0 * en_d + N * 0.05:
            self.W *= 0.5
            self._malos += 1
            if self._malos > 8:
                self.reiniciar()
            return d.copy(), np.zeros_like(d)
        self._malos = 0
        if adaptar:
            E = np.fft.rfft(np.concatenate([np.zeros(N, np.float32), e]))
            # Normalización por la potencia REAL de toda la historia del filtro
            # (suma de |X|^2 de las particiones, como el MDF de Speex). Con un
            # promedio solo del último bloque, un bloque fuerte tras una pausa daba
            # un paso enorme y el filtro divergía.
            pot = (np.abs(self.X) ** 2).sum(axis=0).astype(np.float32)
            reg = pot + 1e-2 * float(pot.mean()) + 1e-6
            G = np.conj(self.X) * (E * (MU / reg))[None, :]
            # Restricción de gradiente: el filtro sigue siendo causal y de N taps
            # por partición (sin esto, el overlap-save deja de ser lineal).
            g = np.fft.irfft(G, axis=1) * self._ventana[None, :]
            self.W += np.fft.rfft(g, axis=1).astype(np.complex64)
        return e, y


class DetectorVozEncima:
    """Decide si el usuario habla por encima de VIERNES, mirando el RESIDUO del AEC.

    Dos pruebas a la vez, para no confundir eco con voz:
      1) el residuo supera claramente su propio piso (el eco que no se pudo
         restar, aprendido mientras nadie habla);
      2) el residuo es una parte grande de lo que oye el micrófono: con eco
         puro el filtro resta la mayor parte, con voz del usuario no puede.
    Hace falta que se cumpla en la mayoría de una ventana corta (~190 ms).
    """

    VENTANA = 10       # bloques de 16 ms
    NECESARIOS = 7     # de esos 10 (~110-160 ms de voz)

    def __init__(self, factor: float = 2.2, minimo: float = 0.006):
        self.factor = factor
        self.minimo = minimo
        self.piso = 0.004
        self.erle = 1.0                       # atenuación lograda (energía mic / residuo)
        self._hist: list[bool] = []
        self._aprendidos = 0
        self.sospecha = False

    def reiniciar_ventana(self):
        self._hist = []

    def observar(self, rms_mic: float, rms_res: float, rms_ref: float, rms_eco: float = 0.0) -> bool:
        convergido = self.erle >= 4.0 and self._aprendidos >= 90   # >= 6 dB y ~1,5 s de eco oído
        # Antes de converger el residuo todavía es casi todo eco: se exige mucho más.
        factor = self.factor if convergido else self.factor * 2.2
        # El eco que se escapa crece con el volumen de VIERNES en ESE momento: el
        # umbral lo sigue (eco estimado / cancelación lograda), no solo el piso medio.
        esperado = max(self.piso, rms_eco / max(1.0, self.erle) ** 0.5)
        umbral = max(self.minimo, esperado * factor)
        # La voz del usuario SUMA al micrófono: el residuo no puede superar con
        # holgura a lo que el micrófono oyó. Cuando pasa, es el filtro prediciendo
        # un eco que aún no llegó (arranque de una frase de VIERNES), no una persona.
        voz = rms_res > umbral and rms_res < 1.3 * rms_mic + self.minimo
        # Con la mitad del umbral ya se congela el filtro en el bloque siguiente:
        # si siguiera adaptándose mientras el usuario empieza a hablar, aprendería
        # a cancelar también SU voz y la interrupción no se detectaría nunca.
        # (Solo ya convergido: antes, el residuo es casi todo eco y congelar el
        # filtro le impediría aprender.)
        self.sospecha = convergido and rms_res > 0.6 * umbral and rms_res < 1.3 * rms_mic + self.minimo
        self._hist.append(voz)
        if len(self._hist) > self.VENTANA:
            self._hist.pop(0)
        decide = sum(self._hist) >= self.NECESARIOS
        if rms_ref > 1e-3:
            self._aprendidos += 1
            # El piso (eco que no se pudo restar) se aprende mientras suena VIERNES y
            # no parece que hablen encima; antes de converger, siempre.
            if not convergido or not voz:
                self.piso += (rms_res - self.piso) * (0.03 if rms_res > self.piso else 0.08)
            if rms_res > 0 and not decide:
                inst = (rms_mic / rms_res) ** 2
                self.erle += (min(inst, 1000.0) - self.erle) * 0.03
        # Mientras el filtro no aprendió el eco de la sala (~1 s de voz de VIERNES,
        # solo la primera vez en la sesión: después queda aprendido) no se decide.
        if not convergido:
            return False
        return decide


class CanceladorEco:
    def __init__(self, factor: float = 2.2, lat_entrada: float = 0.03):
        self.ref = _Referencia()
        self.fdaf = _FDAF()
        self.detector = DetectorVozEncima(factor=factor)
        self.lat_entrada = lat_entrada
        self.ultimo_residuo: Optional[np.ndarray] = None
        self._fin_cola = 0.0
        self.rms_eco = 0.0
        self._errores = 0
        self.desactivado = False

    # -- lado del reproductor ------------------------------------------------
    def referencia(self, pcm24: bytes, t_inicio: float):
        if self.desactivado:
            return
        try:
            self.ref.escribir(pcm24, t_inicio)
        except Exception:
            pass

    def referencia_encolada(self, pcm24: bytes, t_llamada: float, lat_salida: float):
        """Anota un lote que se acaba de mandar al parlante (llamar ANTES de write).

        El dispositivo es una cola: el lote empieza a sonar cuando termina lo que
        ya estaba en cola, o —si estaba vacía— tras la latencia del dispositivo.
        Modelarlo así acierta el instante en los dos casos (write que bloquea
        porque hay cola llena, y write que vuelve al momento tras un silencio).
        """
        dur = (len(pcm24) // 2) / FS_REF
        inicio = max(t_llamada + lat_salida, self._fin_cola)
        self._fin_cola = inicio + dur
        self.referencia(pcm24, inicio)

    def cortar_cola(self):
        """Se vació la reproducción (interrupción): lo encolado ya no va a sonar."""
        self._fin_cola = 0.0

    # -- lado del micrófono --------------------------------------------------
    def activo(self, ahora: Optional[float] = None) -> bool:
        ahora = time.monotonic() if ahora is None else ahora
        return (not self.desactivado) and (ahora - self.ref.ultimo_t) < ACTIVO_TRAS

    @property
    def convergido(self) -> bool:
        return self.detector.erle >= 4.0

    def procesar(self, mic_i16: np.ndarray, t_fin: Optional[float] = None,
                 hablando: bool = False) -> Optional[tuple[np.ndarray, float, float, float]]:
        """Resta el eco de un bloque. Devuelve (residuo_int16, rms_mic, rms_res, rms_ref)
        o None si no hay nada que cancelar. `hablando`: el detector cree que hay voz
        encima (se congela la adaptación para que el filtro no aprenda la voz del usuario)."""
        if self.desactivado or mic_i16.size != N:
            return None
        ahora = time.monotonic() if t_fin is None else t_fin
        if not self.activo(ahora):
            return None
        try:
            d = mic_i16.astype(np.float32) / 32768.0
            x = self.ref.leer(ahora - self.lat_entrada + ADELANTO, N)
            rms_ref = float(np.sqrt(np.mean(x * x)))
            e, y = self.fdaf.procesar(
                x, d, adaptar=(rms_ref > 1e-3 and not hablando and not self.detector.sospecha))
            if not np.all(np.isfinite(e)):
                self.fdaf.reiniciar()           # divergió: se empieza de cero
                return None
            rms_mic = float(np.sqrt(np.mean(d * d)))
            rms_res = float(np.sqrt(np.mean(e * e)))
            self.rms_eco = float(np.sqrt(np.mean(y * y)))
            res = np.clip(e * 32768.0, -32768, 32767).astype(np.int16)
            self.ultimo_residuo = res
            return res, rms_mic, rms_res, rms_ref
        except Exception as ex:
            self._errores += 1
            if self._errores >= 20:
                self.desactivado = True
                print(f"[ECO] Cancelación de eco desactivada tras errores: {ex}")
            return None
