"""motor/aviso_vista.py — franja fija, siempre encima, mientras VIERNES capta la pantalla o la cámara.

La enciende y la apaga el propio hilo de captura (vision._bucle): está visible exactamente mientras ese hilo
tiene abierta la captura, sin depender de la interfaz ni de la configuración. Píldora oscura como la de
«DI VIERNES»: al tocar el orbe se detiene. Pantalla = orbe del color del tema; cámara = orbe ámbar y otro texto. Ventana tkinter en su propio hilo (como ui/puntero).
"""
import ctypes
import threading
from typing import Callable, Optional

# modo: (texto, color del orbe o None = el del tema). Cámara en ámbar para que no se confunda con la pantalla.
_ESTILO = {"pantalla": ("VIERNES ESTÁ VIENDO TU PANTALLA", None),
           "camara": ("VIERNES ESTÁ USANDO TU CÁMARA", "#ffab40")}
_FONDO, _ALTO = "#0b0e14", 40
_lock = threading.Lock()
_estado = {"id": 0, "modo": None, "al_detener": None, "hilo": None, "hwnd": 0, "zona": None}


def _color_tema() -> str:
    try:
        from ui.screen_glow import colores_tema
        return "#%02x%02x%02x" % tuple(int(c) for c in colores_tema()[1][:3])
    except Exception:
        return "#4fc3f7"


def _ventana() -> None:
    import tkinter as tk
    u = ctypes.windll.user32
    raiz = tk.Tk()
    raiz.overrideredirect(True)
    raiz.config(bg=_FONDO)
    lienzo = tk.Canvas(raiz, height=_ALTO, bg=_FONDO, highlightthickness=0, cursor="hand2")
    lienzo.pack()
    r, cx, cy = 11, _ALTO // 2 + 2, _ALTO // 2
    halo = lienzo.create_oval(cx - r - 3, cy - r - 3, cx + r + 3, cy + r + 3, outline="", width=2)
    anillo = lienzo.create_oval(cx - r, cy - r, cx + r, cy + r, outline="", width=2)
    texto = lienzo.create_text(cx + r + 14, cy - 1, anchor="w", fill="#e8ecf2",
                               font=("Segoe UI Semibold", 10, "bold"))
    pista = lienzo.create_text(0, cy, anchor="w", fill="#6b7686", font=("Segoe UI", 8), text="toca el orbe para detener")
    for item in (halo, anillo):                     # el orbe detiene la captura
        lienzo.tag_bind(item, "<Button-1>", lambda e: _detener())
    lienzo.bind("<Button-1>", lambda e: _detener() if e.x <= cx + r + 6 else None)
    raiz.update_idletasks()
    hwnd = u.GetParent(raiz.winfo_id()) or raiz.winfo_id()
    ex = u.GetWindowLongW(hwnd, -20)
    u.SetWindowLongW(hwnd, -20, ex | 0x80 | 0x08000000)   # sin barra de tareas, no roba el foco
    _estado["hwnd"] = int(hwnd)
    visto = {"modo": None, "fase": 0, "color": "#4fc3f7"}

    def vigilar():
        modo = _estado["modo"]
        if modo is None:            # se esconde, no se destruye: un Tk recreado en otro hilo salía sin pintar
            if visto["modo"] is not None:
                raiz.withdraw()
                visto["modo"] = None
            raiz.after(300, vigilar)
            return
        frase, color = _ESTILO.get(modo, _ESTILO["pantalla"])
        if modo != visto["modo"] or _estado["zona"] != visto.get("zona"):
            if visto["modo"] is None:
                raiz.deiconify()
            visto["modo"], visto["color"] = modo, color or _color_tema()
            lienzo.itemconfig(texto, text=frase)
            x2 = lienzo.bbox(texto)[2]
            lienzo.coords(pista, x2 + 12, cy)
            ancho = lienzo.bbox(pista)[2] + 20
            lienzo.config(width=ancho)
            visto["zona"] = z = _estado["zona"]
            x0, y0, w = (z["left"], z["top"], z["width"]) if z else (0, 0, raiz.winfo_screenwidth())
            raiz.geometry(f"{ancho}x{_ALTO}+{x0 + (w - ancho) // 2}+{y0 + 8}")
            raiz.update_idletasks()
            u.SetWindowRgn(hwnd, ctypes.windll.gdi32.CreateRoundRectRgn(0, 0, ancho + 1, _ALTO + 1, _ALTO, _ALTO), True)
        visto["fase"] = (visto["fase"] + 1) % 4         # el orbe late: se nota que está en vivo
        lienzo.itemconfig(anillo, outline=visto["color"], width=2 + (visto["fase"] in (1, 2)))
        lienzo.itemconfig(halo, outline=visto["color"] if visto["fase"] == 2 else _FONDO)
        # que ninguna ventana la tape (con Win32: el «-topmost» de tk la devolvía a la esquina 0,0)
        u.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)  # NOSIZE|NOMOVE|NOACTIVATE
        raiz.after(300, vigilar)

    vigilar()
    raiz.mainloop()
    _estado["hwnd"] = 0
    del lienzo, raiz          # liberar Tk en su propio hilo (si no: Tcl_AsyncDelete al salir)
    import gc
    gc.collect()


def _bucle() -> None:
    while True:
        try:
            _ventana()
        except Exception as e:      # sin franja no se tapa el error: queda en el registro
            print(f"[VISION] no pude mostrar la franja de aviso: {type(e).__name__}: {e}")
            with _lock:
                _estado["hilo"] = None
            return
        with _lock:                 # si la volvieron a encender mientras se cerraba, se abre otra
            if _estado["modo"] is None:
                _estado["hilo"] = None
                return


def _detener() -> None:
    f = _estado["al_detener"]
    if f:
        threading.Thread(target=f, daemon=True, name="aviso-vista-detener").start()   # no congela la franja


def mostrar(modo: str, al_detener: Optional[Callable[[], None]] = None, zona: Optional[dict] = None) -> int:
    """Enciende la franja; devuelve un turno para apagarla (un hilo viejo no apaga la de uno nuevo)."""
    with _lock:
        _estado["id"] += 1
        _estado["modo"], _estado["al_detener"], _estado["zona"] = modo, al_detener, zona   # zona: monitor de mss
        if _estado["hilo"] is None:
            _estado["hilo"] = threading.Thread(target=_bucle, daemon=True, name="aviso-vista")
            _estado["hilo"].start()
        return _estado["id"]


def ocultar(turno: int) -> None:
    with _lock:
        if turno == _estado["id"]:
            _estado["modo"], _estado["al_detener"] = None, None


def visible() -> bool:
    """La franja existe y Windows la está mostrando (para pruebas)."""
    h = _estado["hwnd"]
    return bool(h) and bool(ctypes.windll.user32.IsWindowVisible(h))


if __name__ == "__main__":
    import time
    t = mostrar("pantalla", lambda: print("detener"))
    time.sleep(1.5)
    assert visible()
    t2 = mostrar("camara")
    ocultar(t)                    # turno viejo: no la apaga
    time.sleep(0.8)
    assert visible()
    ocultar(t2)
    time.sleep(0.8)
    assert not visible()
    t3 = mostrar("pantalla")      # se apaga y se vuelve a encender enseguida: debe quedar visible
    time.sleep(1.2)
    ocultar(t3)
    time.sleep(0.45)
    mostrar("pantalla")
    time.sleep(1.5)
    assert visible(), "la franja no volvió tras apagar y encender rápido"
    ocultar(_estado["id"])
    time.sleep(0.8)
    print("aviso_vista ok")
