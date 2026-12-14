"""prompt_widget.py — Ventana emergente para pedirle un dato al usuario.

Para qué: en modo segundo plano VIERNES no tiene ventana de chat a la vista. Si
para completar una acción le falta un dato —una URL, un texto largo, una clave—
la única vía era dictarlo por voz, que para una dirección web es un suplicio:
"hache te te pe dos puntos barra barra...". Y abrir la interfaz grande rompe la
idea del modo discreto.

Con esto aparece un cuadro pequeño, del mismo estilo que el widget flotante, con
la pregunta y un campo donde escribir. El usuario teclea, pulsa Enter y VIERNES
sigue con lo que estaba haciendo.

Detalles que importan:
  - La ventana se crea en el hilo de webview, igual que el widget: pywebview solo
    soporta ventanas creadas desde ahí.
  - La espera es con threading.Event y CON TIMEOUT. Sin timeout, si el usuario se
    va y deja el cuadro abierto, la herramienta se queda colgada para siempre y
    con ella el turno del modelo.
  - Enter envía, Escape cancela. Cancelar devuelve None, no cadena vacía, para
    que quien llama distinga "no quiso" de "escribió nada".
"""

from __future__ import annotations

import threading

import webview

_ANCHO = 380
_ALTO = 208
_ALTO_MULTILINEA = 268

# Cuánto se espera una respuesta antes de rendirse. Tres minutos: de sobra para
# escribir o pegar algo, y lo bastante corto para no dejar el turno colgado si el
# usuario se levantó de la silla.
TIMEOUT_POR_DEFECTO = 180.0


class _PromptApi:
    """API que el HTML llama vía window.pywebview.api."""

    def __init__(self, dueño: "PromptWidget"):
        self._d = dueño

    def listo(self):
        """El HTML terminó de cargar: se le manda la pregunta."""
        self._d._pintar()
        return {"ok": True}

    def responder(self, texto):
        self._d._resolver(str(texto or ""))
        return {"ok": True}

    def cancelar(self):
        self._d._resolver(None)
        return {"ok": True}

    # ---- Arrastre (la ventana no tiene marco) ----
    def drag_start(self):
        try:
            win = self._d.window
            self._d._origen = (win.x, win.y)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def drag_move(self, dx, dy):
        try:
            ox, oy = self._d._origen or (self._d.window.x, self._d.window.y)
            self._d.window.move(int(ox + float(dx)), int(oy + float(dy)))
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def drag_end(self):
        self._d._origen = None
        return {"ok": True}


class PromptWidget:
    """Cuadro emergente que pide un dato y espera la respuesta.

    Se usa una sola vez por pregunta: se crea, se espera y se destruye. No se
    reutiliza la ventana porque pywebview no permite recrear el contenido de una
    ventana cerrada de forma fiable.
    """

    def __init__(self, ui):
        self.ui = ui
        self.window: webview.Window | None = None
        self._origen = None
        self._evento = threading.Event()
        self._respuesta: str | None = None
        self._pregunta = ""
        self._ayuda = ""
        self._placeholder = ""
        self._multilinea = False
        self._cerrando = False

    # ---- Comunicación con el HTML ----
    def _pintar(self):
        """Manda la pregunta al HTML ya cargado."""
        if self.window is None:
            return
        try:
            self.window.evaluate_js(
                "if(window.pSetPregunta) pSetPregunta("
                f"{_js(self._pregunta)}, {_js(self._ayuda)}, "
                f"{_js(self._placeholder)}, {str(self._multilinea).lower()});"
            )
        except Exception:
            pass

    def _resolver(self, valor: str | None):
        """Guarda la respuesta y despierta a quien esté esperando."""
        if self._evento.is_set():
            return
        self._respuesta = valor
        self._evento.set()
        self._cerrar()

    def _cerrar(self):
        if self._cerrando:
            return
        self._cerrando = True
        try:
            if self.window is not None:
                self.window.destroy()
        except Exception:
            pass
        self.window = None

    def _al_cerrar(self):
        """La ventana se cerró por la X del sistema o por destroy().

        Si nadie había respondido, cuenta como cancelación: hay que despertar al
        hilo que espera, o se queda bloqueado hasta el timeout.
        """
        self.window = None
        if not self._evento.is_set():
            self._respuesta = None
            self._evento.set()

    # ---- Uso ----
    def preguntar(self, pregunta: str, ayuda: str = "", placeholder: str = "",
                  multilinea: bool = False,
                  timeout: float = TIMEOUT_POR_DEFECTO) -> str | None:
        """Muestra el cuadro y BLOQUEA hasta que el usuario responda.

        Devuelve el texto escrito, o None si canceló o se agotó el tiempo.

        Ojo: bloquea, así que hay que llamarla desde un hilo de trabajo, nunca
        desde el hilo de webview (se quedaría en un abrazo mortal: la ventana
        necesita ese hilo para dibujarse y recibir eventos).
        """
        self._pregunta = pregunta or "¿Qué necesitas?"
        self._ayuda = ayuda or ""
        self._placeholder = placeholder or ""
        self._multilinea = bool(multilinea)
        self._evento.clear()
        self._respuesta = None
        self._cerrando = False

        if not self._crear():
            return None

        # Espera con tope: si el usuario se fue, no se cuelga la herramienta.
        if not self._evento.wait(timeout):
            print("[PROMPT] Sin respuesta a tiempo; cierro el cuadro.")
            self._cerrar()
            return None

        return self._respuesta

    def _crear(self) -> bool:
        try:
            from ui.ui import _assets_dir
            html = str((_assets_dir() / "prompt.html").absolute())
        except Exception:
            from pathlib import Path
            html = str((Path(__file__).parent.parent / "assets" / "prompt.html").absolute())

        alto = _ALTO_MULTILINEA if self._multilinea else _ALTO
        x, y = _centrado(_ANCHO, alto)
        try:
            self.window = webview.create_window(
                "VIERNES pregunta",
                url=html,
                js_api=_PromptApi(self),
                width=_ANCHO,
                height=alto,
                x=x,
                y=y,
                min_size=(_ANCHO, alto),   # pywebview agranda si no se fija
                frameless=True,
                easy_drag=False,           # el arrastre se hace a mano
                on_top=True,               # tiene que verse sobre lo demás
                resizable=False,
                shadow=True,
                text_select=True,          # hay que poder escribir y pegar
            )
            try:
                self.window.events.closed += self._al_cerrar
            except Exception:
                pass
            return True
        except Exception as e:
            print(f"[PROMPT] No se pudo abrir el cuadro: {e}")
            self.window = None
            return False


def _js(valor: str) -> str:
    """Serializa una cadena para incrustarla en JS sin romper nada."""
    import json
    return json.dumps(valor or "", ensure_ascii=False)


def _centrado(ancho: int, alto: int) -> tuple:
    """Centrado horizontal, algo por encima del medio de la pantalla.

    No se centra del todo en vertical a propósito: así no tapa lo que el usuario
    tenga en el centro y queda a la altura natural de la mirada.
    """
    try:
        import ctypes
        u = ctypes.windll.user32
        sw, sh = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
        return max(0, (sw - ancho) // 2), max(0, int(sh * 0.32))
    except Exception:
        return 700, 320
