"""motor/entrada.py — un solo dueño del mouse y el teclado a la vez.

Antes dos herramientas (p. ej. visual_click y computer_control pedidas en paralelo) podían mover el mouse al mismo
tiempo. Aquí: quién lo tiene, para qué y en qué ventana; las demás esperan un poco o reciben [OCUPADO]. Se suelta
solo al terminar (o al vencer su tope), y «para» corta cualquier movimiento de pyautogui al instante.
"""
from __future__ import annotations

import ctypes
import itertools
import threading
import time

_lock = threading.Lock()
_ids = itertools.count(1)
_actual: dict = {}          # {"id", "dueno", "accion", "ventana", "desde", "vence"}; vacío = libre


def _ventana_activa() -> str:
    try:
        u = ctypes.windll.user32
        h = u.GetForegroundWindow()
        b = ctypes.create_unicode_buffer(256)
        u.GetWindowTextW(h, b, 256)
        return b.value
    except Exception:
        return ""


def tomar(dueno: str, accion: str, tope_s: float) -> int:
    """id del turno si quedó libre (o el anterior ya venció); 0 si otro lo tiene."""
    with _lock:
        if _actual and time.monotonic() < _actual["vence"]:
            return 0
        _actual.clear()
        _actual.update(id=next(_ids), dueno=dueno, accion=accion[:80], ventana=_ventana_activa()[:60],
                       desde=time.monotonic(), vence=time.monotonic() + tope_s + 2)
        return _actual["id"]


def soltar(id_: int = 0) -> None:
    """Suelta si `id_` sigue siendo el dueño (uno vencido no suelta al nuevo). id_=0: suelta a quien sea («para»)."""
    with _lock:
        if _actual and (not id_ or _actual["id"] == id_):
            _actual.clear()


def estado() -> dict:
    with _lock:
        return dict(_actual)


def ocupado_msg() -> str:
    e = estado()
    if not e:
        return ""
    return (f"[OCUPADO] El mouse y el teclado los está usando «{e['dueno']}» ({e['accion']}) en «{e['ventana']}». "
            "No se ejecutó. Espera a que termine o dile al usuario que hay otra acción en curso.")


def conectar_parar(evento: threading.Event) -> None:
    """Con «para» activo, toda llamada de pyautogui (mouse y teclado) lanza FailSafeException antes de moverse."""
    try:
        import pyautogui
    except Exception:
        return
    original = pyautogui.failSafeCheck

    def _check():
        if evento.is_set():
            raise pyautogui.FailSafeException("cancelado por el usuario")
        original()
    pyautogui.failSafeCheck = _check     # _genericPyAutoGUIChecks lo busca en el módulo en cada llamada


if __name__ == "__main__":
    a = tomar("visual_click", "clic en Aceptar", 5)
    assert a and not tomar("computer_control", "x", 5) and "visual_click" in ocupado_msg()
    soltar(999); assert estado()            # un id viejo no suelta al dueño actual
    soltar(a); assert not estado()
    b = tomar("raton", "y", -3)             # tope ya vencido: el siguiente se lo puede quedar
    assert tomar("computer_control", "z", 5) and not soltar(b) and estado()["dueno"] == "computer_control"
    soltar(); assert not estado()
    ev = threading.Event(); conectar_parar(ev); ev.set()
    import pyautogui
    try:
        pyautogui.position(); pyautogui.moveRel(0, 0); raise SystemExit("no cortó")
    except pyautogui.FailSafeException:
        pass
    print("entrada ok")
