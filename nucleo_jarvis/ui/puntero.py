"""puntero.py — Flecha neón (contorno brillante del color del tema) que sigue al mouse
mientras VIERNES lo controla. Sustituye a la bolita de antes.

Ventana tkinter sin bordes, siempre encima, con un color transparente y atravesable
por el ratón (WS_EX_TRANSPARENT), en su propio hilo.
"""
import ctypes
import threading

_TAM = 44
_FLECHA = [(4, 4), (4, 34), (12, 26), (18, 40), (24, 37), (18, 24), (29, 24)]   # punta en (4, 4)
_estado = {"cuenta": 0, "hilo": None}
_lock = threading.Lock()


def _hex(rgb, f=1.0) -> str:
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(c * f))) for c in rgb[:3])


def _bucle() -> None:
    import tkinter as tk
    try:
        from ui.screen_glow import colores_tema
        base, brillo = colores_tema()
    except Exception:
        base, brillo = (0, 170, 255), (120, 220, 255)
    raiz = tk.Tk()
    raiz.overrideredirect(True)
    raiz.attributes("-topmost", True)
    raiz.config(bg="#010101")
    raiz.attributes("-transparentcolor", "#010101")
    lienzo = tk.Canvas(raiz, width=_TAM, height=_TAM, bg="#010101", highlightthickness=0)
    lienzo.pack()
    puntos = [c for p in _FLECHA for c in p]
    for ancho, f in ((7, 0.25), (5, 0.45), (3, 0.75)):      # halo: trazos anchos y oscuros debajo
        lienzo.create_polygon(puntos, outline=_hex(base, f), fill="", width=ancho, joinstyle="round")
    lienzo.create_polygon(puntos, outline=_hex(brillo), fill="", width=1.6, joinstyle="round")
    raiz.update_idletasks()
    hwnd = ctypes.windll.user32.GetParent(raiz.winfo_id()) or raiz.winfo_id()
    ex = ctypes.windll.user32.GetWindowLongW(hwnd, -20)
    ctypes.windll.user32.SetWindowLongW(hwnd, -20, ex | 0x20 | 0x80 | 0x08000000)  # atravesable, sin barra, sin foco

    def seguir():
        if _estado["cuenta"] <= 0:
            raiz.destroy()
            return
        x, y = raiz.winfo_pointerxy()
        raiz.geometry(f"{_TAM}x{_TAM}+{x - 4}+{y - 4}")
        raiz.after(16, seguir)

    seguir()
    raiz.mainloop()
    del lienzo, raiz          # liberar Tk en su propio hilo (si no: Tcl_AsyncDelete al salir)
    import gc
    gc.collect()


def mostrar() -> None:
    with _lock:
        _estado["cuenta"] += 1
        h = _estado["hilo"]
        if h is None or not h.is_alive():
            _estado["hilo"] = threading.Thread(target=_bucle, daemon=True, name="puntero-viernes")
            _estado["hilo"].start()


def ocultar() -> None:
    with _lock:
        _estado["cuenta"] = max(0, _estado["cuenta"] - 1)


if __name__ == "__main__":
    import time
    mostrar(); time.sleep(4); ocultar(); time.sleep(0.2)
    assert _estado["cuenta"] == 0
    print("ok")
