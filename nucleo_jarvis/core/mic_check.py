"""mic_check.py — Diagnóstico del micrófono de entrada.

Por qué existe
--------------
Con el micrófono silenciado en Windows, VIERNES se comportaba exactamente igual
que si estuviera roto: arrancaba, decía "Mic stream open" y se quedaba callado
para siempre. No hay ningún error, ninguna excepción y ningún aviso, porque desde
dentro todo funciona: el flujo de audio está abierto y llegan bloques. Lo que
llega es el goteo de un micrófono muteado (del orden de 0,0001 de RMS, unas 100
veces por debajo del umbral de la palabra clave), así que «VIERNES» nunca se
detecta y nada sale hacia la nube.

Desde fuera eso se ve como "es lento", "no me responde" o "a veces me oye y a
veces no", y se pierde un rato largo buscando el problema en el sitio equivocado.
Este módulo convierte ese silencio en un aviso concreto.

Cubre las cuatro causas que dan el mismo síntoma:
  1. Micrófono silenciado en Windows (o por el botón físico del propio micro).
  2. Nivel de entrada puesto muy bajo.
  3. Dispositivo equivocado elegido en Configuración (una entrada que no capta).
  4. Micrófono desconectado después de arrancar.
"""

from __future__ import annotations

import contextlib
import threading

# COM se inicializa una sola vez por hilo (ver _volumen_microfono).
_local = threading.local()

# Por debajo de este RMS se considera que NO está entrando señal real. El ruido
# de una sala normal con un micrófono abierto queda muy por encima; un micrófono
# muteado queda muy por debajo. Medido: un DGM20 USB silenciado da 0,000067.
RMS_SOSPECHOSO = 0.0008

# Segundos que se tolera ese silencio antes de avisar. Suficiente para no saltar
# porque el usuario simplemente no estaba hablando al arrancar.
SEGUNDOS_PARA_AVISAR = 25.0


@contextlib.contextmanager
def _volumen_microfono():
    """Da acceso al control de volumen del micrófono predeterminado.

    El orden de limpieza NO es un detalle: hay que soltar los punteros COM ANTES
    de `CoUninitialize()`. Si se cierra el apartamento con los objetos todavía
    vivos, el recolector de Python llama después a su `Release()` sobre un
    apartamento ya cerrado y Windows lanza una violación de acceso
    ("access violation writing 0x1"). Python la reporta como "Exception ignored
    in __del__" y sigue, pero es corrupción de memoria de verdad: en un proceso
    que corre horas, como VIERNES, acaba en caídas sin explicación.

    Anular las referencias y forzar el recolector NO alcanza: pycaw retiene por
    dentro alguno de los objetos, así que siempre queda algo que se libera más
    tarde. La solución que sí funciona es no cerrar el apartamento: se inicializa
    COM una vez por hilo y se deja abierto mientras el hilo viva. Windows lo
    libera solo al terminar el hilo, así que no se filtra nada, y cualquier
    `Release()` posterior encuentra el apartamento vivo.
    """
    from ctypes import POINTER, cast

    from comtypes import CLSCTX_ALL, CoInitialize
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

    # CoInitialize hace falta porque esto se llama desde hilos que no son el
    # principal (el del micrófono, el de asyncio). Es idempotente: si el hilo ya
    # tenía COM inicializado devuelve S_FALSE y no pasa nada.
    if not getattr(_local, "com_listo", False):
        CoInitialize()
        _local.com_listo = True

    mic = AudioUtilities.GetMicrophone()
    iface = mic.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    vol = cast(iface, POINTER(IAudioEndpointVolume))
    yield vol


def estado_microfono() -> dict:
    """Lee del sistema si el micrófono está silenciado y a qué nivel está.

    Devuelve `{"ok": bool, "muteado": bool|None, "nivel": float|None,
    "error": str}`. Nunca lanza: es un diagnóstico, no puede tumbar el arranque.
    """
    salida: dict = {"ok": False, "muteado": None, "nivel": None, "error": ""}
    try:
        with _volumen_microfono() as vol:
            salida["muteado"] = bool(vol.GetMute())
            salida["nivel"] = float(vol.GetMasterVolumeLevelScalar())
            salida["ok"] = True
    except Exception as e:
        salida["error"] = str(e)
    return salida


def desmutear() -> dict:
    """Quita el silencio del micrófono predeterminado.

    No se llama nunca por iniciativa propia: el mute del micrófono es una
    decisión de privacidad del usuario. Solo se ejecuta si lo pide expresamente.
    """
    try:
        with _volumen_microfono() as vol:
            vol.SetMute(0, None)
            if vol.GetMasterVolumeLevelScalar() < 0.5:
                vol.SetMasterVolumeLevelScalar(1.0, None)
            return {"ok": True, "muteado": bool(vol.GetMute())}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def diagnostico(pico_medido: float) -> str:
    """Explica por qué no entra audio, a partir del pico de nivel observado.

    `pico_medido` es el RMS más alto visto en la ventana de observación. Devuelve
    un mensaje listo para mostrar, o cadena vacía si no hay nada que avisar.
    """
    if pico_medido >= RMS_SOSPECHOSO:
        return ""

    st = estado_microfono()
    if st["ok"] and st["muteado"]:
        return (
            "Tu micrófono está SILENCIADO en Windows, así que no te oigo nada. "
            "Si tu micro tiene botón o zona táctil de silencio, revisalo; si no, "
            "quitá el silencio en Configuración de Windows > Sonido > Entrada."
        )
    if st["ok"] and st["nivel"] is not None and st["nivel"] < 0.15:
        return (
            f"El nivel de tu micrófono está al {st['nivel'] * 100:.0f}% y no "
            "llega señal. Subilo en Configuración de Windows > Sonido > Entrada."
        )
    return (
        "No me está llegando audio del micrófono aunque está abierto. "
        "Revisá que sea el dispositivo correcto en Configuración y que no "
        "esté silenciado o desconectado."
    )


class VigilanteMicrofono:
    """Observa el nivel del micrófono y avisa UNA vez si nunca entra señal.

    Se alimenta desde el callback del micrófono, que ya calcula el RMS, así que
    no cuesta nada: solo se guarda el máximo y se compara contra un reloj.
    """

    def __init__(self, avisar):
        # `avisar` recibe el texto del diagnóstico (para el log y el chat).
        self._avisar = avisar
        self._pico = 0.0
        self._desde = None
        self._ya_avise = False

    def reiniciar(self) -> None:
        """Vuelve a empezar (el usuario cambió de dispositivo o reactivó el micro)."""
        self._pico = 0.0
        self._desde = None
        self._ya_avise = False

    def observar(self, rms: float) -> None:
        """Un bloque más de audio. Barato a propósito: se llama ~60 veces/s."""
        if self._ya_avise:
            return
        if rms > self._pico:
            self._pico = rms
        # Ya entró señal de verdad: no hay nada que diagnosticar.
        if self._pico >= RMS_SOSPECHOSO:
            self._ya_avise = True
            return

        import time
        ahora = time.monotonic()
        if self._desde is None:
            self._desde = ahora
            return
        if (ahora - self._desde) < SEGUNDOS_PARA_AVISAR:
            return

        self._ya_avise = True
        mensaje = diagnostico(self._pico)
        if mensaje:
            try:
                self._avisar(mensaje)
            except Exception:
                pass
