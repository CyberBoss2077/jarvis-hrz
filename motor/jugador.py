"""motor/jugador.py — el «player» que las herramientas de V3 esperan recibir (`player=...`), sin la interfaz de V3.

Problema que resuelve: casi todas las herramientas de V3 reciben la interfaz y la usan para unas pocas cosas (medido sobre
`actions/`: `write_log` 29 veces, `_eval_js` 10, `set_state` 6, y media docena más de usos sueltos). No necesitan la interfaz
entera. Este objeto da `write_log` (va al registro del motor) y deja lo demás como «no hacer nada» seguro, hasta que en la
etapa de interfaz se conecte la ventana real.
"""
from __future__ import annotations


class _Nada:
    """Cualquier método/atributo que no exista: llamable, devuelve None, y es «falso» (no engaña a `if player.algo:`)."""

    def __call__(self, *a, **k):
        return None

    def __bool__(self):
        return False

    def __getattr__(self, nombre):
        return self


class Jugador:
    muted = False                    # el micrófono lo gobierna el motor, no las herramientas

    def __init__(self, log=print, ui=None):
        self._log = log
        self._ui = ui
        # (clase, datos) -> True si el TELÉFONO es el que se está usando (entonces el PC no abre su versión).
        # Lo pone el motor cuando hay teléfono (motor/telefono.py · Telefono.tarjeta).
        self.al_tarjeta = None

    def set_ui(self, ui) -> None:
        self._ui = ui

    def tarjeta(self, clase: str, datos: dict) -> bool:
        """Tarjeta visual (clima, noticias, perfil, pantalla) para el teléfono. Devuelve True si el usuario está
        usando el teléfono ahora mismo: en ese caso la herramienta NO abre la ventana del PC."""
        f = self.al_tarjeta
        if f is None:
            return False
        try:
            return bool(f(clase, datos))
        except Exception as e:
            self._log(f"[JUGADOR] no pude mandar la tarjeta «{clase}» al teléfono: {e}")
            return False

    def _eval_js(self, codigo: str) -> None:
        u = self._ui
        if u is not None:
            if hasattr(u, "_eval_js"):
                try:
                    u._eval_js(codigo)
                    return
                except Exception as e:
                    self._log(f"[JUGADOR] error en _eval_js: {e}")
            inner = getattr(u, "ui", None)
            if inner is not None and hasattr(inner, "_eval_js"):
                try:
                    inner._eval_js(codigo)
                    return
                except Exception as e:
                    self._log(f"[JUGADOR] error en ui._eval_js: {e}")

    def write_log(self, texto="", *a, **k) -> None:
        try:
            self._log(str(texto))
        except Exception:
            pass
        u = self._ui
        if u is not None and hasattr(u, "write_log"):
            try:
                u.write_log(str(texto))
            except Exception:
                pass

    def __getattr__(self, nombre):
        if nombre.startswith("__"):
            raise AttributeError(nombre)
        u = self._ui
        if u is not None:
            if hasattr(u, nombre):
                return getattr(u, nombre)
            inner = getattr(u, "ui", None)
            if inner is not None and hasattr(inner, nombre):
                return getattr(inner, nombre)
        return _Nada()
