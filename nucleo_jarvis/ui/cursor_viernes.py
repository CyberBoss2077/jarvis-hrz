"""cursor_viernes.py — Bolita de VIERNES que sigue al puntero mientras ella usa el ratón.

Usa la misma técnica que la aurora (`screen_glow.py`): una ventana por capas, atravesable por el ratón,
siempre encima, que no toma el foco y que no sale en las capturas (así la visión no la ve). El color es el
del tema de la esfera de Configuración. Se dibuja en pixeles grandes con un halo que late.

    with a_la_vista():
        ... mover el ratón ...
"""

from __future__ import annotations

import contextlib
import ctypes
import math
import threading
import time
from ctypes import wintypes

import numpy as np

from ui import screen_glow as sg

_CLASE = "ViernesCursor"
_LADO = 64           # px de la ventana
_PIXEL = 4           # tamaño de cada «pixel» del dibujo
_MAX_SEG = 150.0     # tope por si un ocultar() se pierde

_user32 = sg._user32
_user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]


def _pintar(color: tuple, brillo: tuple, fase: float) -> bytes:
    """Bolita pixelada (núcleo claro, cuerpo del color del tema, halo suave) en BGRA premultiplicado."""
    n = _LADO // _PIXEL
    y, x = np.mgrid[0:n, 0:n].astype(np.float32)
    c = (n - 1) / 2
    d = np.hypot(x - c, y - c) / c                       # 0 en el centro, 1 en el borde
    radio = 0.42 + 0.05 * math.sin(fase)                 # late un poco
    cuerpo = np.clip((radio - d) / 0.08, 0, 1)
    halo = np.clip(1 - d, 0, 1) ** 2 * 0.55
    nucleo = np.clip((radio * 0.45 - d) / 0.08, 0, 1)
    a = np.maximum(cuerpo, halo)
    rgb = np.empty((n, n, 3), np.float32)
    for i in range(3):
        rgb[..., i] = color[i] * (1 - nucleo) + brillo[i] * nucleo
        rgb[..., i] = rgb[..., i] * (1 - nucleo * 0.5) + 255 * nucleo * 0.5
    img = np.empty((n, n, 4), np.uint8)
    img[..., 0] = (rgb[..., 2] * a).astype(np.uint8)      # B, ya premultiplicado
    img[..., 1] = (rgb[..., 1] * a).astype(np.uint8)
    img[..., 2] = (rgb[..., 0] * a).astype(np.uint8)
    img[..., 3] = (a * 255).astype(np.uint8)
    img = img.repeat(_PIXEL, 0).repeat(_PIXEL, 1)        # el aspecto pixelado
    return np.ascontiguousarray(img).tobytes()


class _Cursor:
    def __init__(self):
        self._pedidos = 0
        self._lock = threading.Lock()
        self._hilo = None
        self._desde = 0.0

    def mostrar(self) -> None:
        with self._lock:
            self._pedidos += 1
            self._desde = time.monotonic()
            if self._hilo is None or not self._hilo.is_alive():
                self._hilo = threading.Thread(target=self._bucle, daemon=True, name="cursor-viernes")
                self._hilo.start()

    def ocultar(self) -> None:
        with self._lock:
            self._pedidos = max(0, self._pedidos - 1)

    def _activo(self) -> bool:
        with self._lock:
            return self._pedidos > 0 and time.monotonic() - self._desde < _MAX_SEG

    def _bucle(self) -> None:
        hwnd = hdc = mem = bmp = viejo = None
        try:
            wc = sg._WNDCLASSEX()
            wc.cbSize = ctypes.sizeof(sg._WNDCLASSEX)
            wc.lpfnWndProc = sg._PROC_REF
            wc.hInstance = sg._kernel32.GetModuleHandleW(None)
            wc.lpszClassName = _CLASE
            _user32.RegisterClassExW(ctypes.byref(wc))      # si ya existe (1410) sirve igual
            hwnd = _user32.CreateWindowExW(
                sg._WS_EX_LAYERED | sg._WS_EX_TRANSPARENT | sg._WS_EX_TOPMOST | sg._WS_EX_NOACTIVATE
                | sg._WS_EX_TOOLWINDOW, _CLASE, "VIERNES cursor", sg._WS_POPUP,
                0, 0, _LADO, _LADO, None, None, wc.hInstance, None)
            if not hwnd:
                return
            _user32.SetWindowDisplayAffinity(hwnd, sg._WDA_EXCLUDEFROMCAPTURE)
            hdc = _user32.GetDC(None)
            mem = sg._gdi32.CreateCompatibleDC(hdc)
            bmi = sg._BITMAPINFO()
            h = bmi.bmiHeader
            h.biSize, h.biWidth, h.biHeight = ctypes.sizeof(sg._BITMAPINFOHEADER), _LADO, -_LADO
            h.biPlanes, h.biBitCount, h.biSizeImage = 1, 32, _LADO * _LADO * 4
            bits = ctypes.c_void_p()
            bmp = sg._gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
            viejo = sg._gdi32.SelectObject(mem, bmp)
            color, brillo = sg.colores_tema()
            _user32.ShowWindow(hwnd, sg._SW_SHOWNOACTIVATE)
            pt, msg = wintypes.POINT(), wintypes.MSG()
            fx = fy = None
            t0 = time.monotonic()
            while self._activo():
                while _user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, sg._PM_REMOVE):
                    _user32.DispatchMessageW(ctypes.byref(msg))
                _user32.GetCursorPos(ctypes.byref(pt))
                # La bolita persigue al puntero con un poco de retraso: se ve que «lo lleva» alguien.
                fx = pt.x if fx is None else fx + (pt.x - fx) * 0.35
                fy = pt.y if fy is None else fy + (pt.y - fy) * 0.35
                datos = _pintar(color, brillo, (time.monotonic() - t0) * 5)
                ctypes.memmove(bits, datos, len(datos))
                destino = wintypes.POINT(int(fx) - _LADO // 2 + 14, int(fy) - _LADO // 2 + 14)  # junto a la punta
                mezcla = sg._BLENDFUNCTION(sg._AC_SRC_OVER, 0, 255, sg._AC_SRC_ALPHA)
                _user32.UpdateLayeredWindow(hwnd, hdc, ctypes.byref(destino), ctypes.byref(wintypes.SIZE(_LADO, _LADO)),
                                            mem, ctypes.byref(wintypes.POINT(0, 0)), 0, ctypes.byref(mezcla),
                                            sg._ULW_ALPHA)
                sg._user32.SetWindowPos(hwnd, sg._HWND_TOPMOST, 0, 0, 0, 0,
                                        sg._SWP_NOMOVE | sg._SWP_NOSIZE | sg._SWP_NOACTIVATE)
                time.sleep(1 / 60)
        except Exception as e:
            print(f"[CURSOR] {type(e).__name__}: {e}")
        finally:
            try:
                if mem and viejo:
                    sg._gdi32.SelectObject(mem, viejo)
                if bmp:
                    sg._gdi32.DeleteObject(bmp)
                if mem:
                    sg._gdi32.DeleteDC(mem)
                if hdc:
                    _user32.ReleaseDC(None, hdc)
                if hwnd:
                    _user32.DestroyWindow(hwnd)
            except Exception:
                pass
            with self._lock:
                self._pedidos = 0


_CURSOR = _Cursor()


@contextlib.contextmanager
def a_la_vista():
    """Muestra la flecha neón (ui.puntero) mientras dura el bloque. Si algo falla al dibujarla, el bloque corre igual."""
    try:
        from ui import puntero; puntero.mostrar()
    except Exception:
        pass
    try:
        yield
    finally:
        from ui import puntero; puntero.ocultar()
