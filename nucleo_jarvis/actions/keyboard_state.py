"""keyboard_state.py — Estado de las teclas de bloqueo del teclado.

Por qué existe: pyautogui.write() manda la tecla física, no el carácter. Con
Bloq Mayús activo, escribir 'a' produce 'A', así que todo el código que VIERNES
teclea sale en mayúsculas y el ejercicio no compila (`if` pasa a `IF`, los
nombres de variables cambian, etc.). Y al contrario: con Bloq Mayús activo, un
carácter que se escribe con Shift sale en minúscula.

La solución es apagar el bloqueo antes de teclear y devolverlo como estaba al
terminar, para no cambiarle la configuración al usuario a sus espaldas.

Solo hace algo en Windows; en el resto de sistemas las funciones devuelven None
o False y quien llama sigue su camino sin enterarse.
"""

from __future__ import annotations

import time
from contextlib import contextmanager

_VK_CAPITAL = 0x14      # Bloq Mayús
_VK_NUMLOCK = 0x90      # Bloq Num
_KEYEVENTF_KEYUP = 0x0002


def _user32():
    try:
        import ctypes
        return ctypes.windll.user32
    except Exception:
        return None


def _activo(vk: int) -> bool | None:
    """¿Está encendido ese bloqueo? None si no se puede saber.

    GetKeyState devuelve el estado de conmutación en el bit bajo (1 = encendido),
    a diferencia del bit alto que indica si la tecla está pulsada ahora mismo.
    """
    u = _user32()
    if u is None:
        return None
    try:
        return bool(u.GetKeyState(vk) & 1)
    except Exception:
        return None


def _pulsar(vk: int) -> bool:
    """Pulsa y suelta una tecla de bloqueo para conmutarla."""
    u = _user32()
    if u is None:
        return False
    try:
        u.keybd_event(vk, 0x45, 0, 0)
        time.sleep(0.03)
        u.keybd_event(vk, 0x45, _KEYEVENTF_KEYUP, 0)
        time.sleep(0.05)
        return True
    except Exception:
        return False


def caps_activo() -> bool | None:
    """¿Está activo Bloq Mayús? None si no se puede consultar."""
    return _activo(_VK_CAPITAL)


def num_activo() -> bool | None:
    """¿Está activo Bloq Num? None si no se puede consultar."""
    return _activo(_VK_NUMLOCK)


def set_caps(encendido: bool) -> bool:
    """Deja Bloq Mayús como se pide. True si quedó en ese estado."""
    estado = caps_activo()
    if estado is None:
        return False
    if estado == bool(encendido):
        return True
    if not _pulsar(_VK_CAPITAL):
        return False
    return caps_activo() is bool(encendido)


def set_num(encendido: bool) -> bool:
    """Deja Bloq Num como se pide. True si quedó en ese estado."""
    estado = num_activo()
    if estado is None:
        return False
    if estado == bool(encendido):
        return True
    if not _pulsar(_VK_NUMLOCK):
        return False
    return num_activo() is bool(encendido)


@contextmanager
def teclado_limpio(log=None):
    """Teclea dentro de este bloque con Bloq Mayús apagado.

    Lo apaga solo si estaba encendido y lo devuelve a como estaba al salir,
    incluso si algo falla dentro. Es la diferencia entre `if (numero % 2 == 0)`
    y `IF (NUMERO % 2 == 0)`.

    Bloq Num no se toca: pyautogui escribe los dígitos con la fila de números,
    no con el teclado numérico, así que da igual cómo esté.
    """
    caps_previo = caps_activo()

    if caps_previo:
        if set_caps(False):
            if log:
                log("⌨ Bloq Mayús estaba activo: lo apago para escribir.")
        elif log:
            log("⚠ No pude apagar Bloq Mayús; el texto puede salir en mayúsculas.")

    try:
        yield
    finally:
        # Devolver el teclado como lo tenía el usuario.
        if caps_previo and set_caps(True) and log:
            log("⌨ Bloq Mayús restaurado.")
