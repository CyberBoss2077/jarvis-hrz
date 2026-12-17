"""screen_glow.py — Aurora de luz alrededor de TODA la pantalla.

Para qué sirve
--------------
Cuando VIERNES mira la pantalla o se pone a investigar, no hay forma de saberlo si
la ventana principal está oculta (modo segundo plano): el widget flotante es una
barra de 300x56 en una esquina y el aviso se pierde. Esto enciende un halo
azulado en los cuatro bordes y las cuatro esquinas del monitor, como el efecto
que usan los agentes que operan el escritorio. Se ve venga de donde venga la
orden y sin tapar nada.

Por qué NO es una ventana pywebview con el CSS que ya existe
------------------------------------------------------------
En `assets/interfaz_nueva.css` ya estaba escrito `.screen-glow-overlay`, pero no
sirve para esto por dos motivos de fondo:

  1. Vive DENTRO de la página, así que se dibuja en el recuadro de la ventana, no
     en el monitor. En segundo plano la ventana principal está oculta.
  2. WebView2 pinta un fondo opaco #202020 e ignora `transparent=True` (está
     documentado en ui/widget.py). Una ventana web a pantalla completa taparía el
     escritorio con un rectángulo gris en vez de dejar ver lo que hay debajo.

La única forma de tener transparencia REAL por píxel en Windows es una ventana
por capas actualizada con `UpdateLayeredWindow`, que es lo que se hace aquí. El
mapa de bits se dibuja con numpy (ya es dependencia del proyecto), así que no
hace falta añadir nada.

Decisiones que importan
-----------------------
  - `WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`: la ventana es ATRAVESABLE por el
    ratón y no roba el foco. Sin esto, un panel a pantalla completa dejaría el
    equipo inservible mientras está encendido.
  - `WS_EX_TOOLWINDOW`: no aparece en Alt+Tab ni en la barra de tareas.
  - Se mide la PANTALLA VIRTUAL (SM_*VIRTUALSCREEN), no la primaria, así que el
    halo cubre cualquier resolución, cualquier proporción y varios monitores sin
    tocar nada. Si cambia la geometría (se enchufa un monitor, cambia la
    resolución) se detecta y se vuelve a dibujar.
  - `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)`: el halo se EXCLUYE de las
    capturas de pantalla. Es importante de verdad: la herramienta que mira la
    pantalla captura con mss, que compone el escritorio entero, así que sin esto
    el modelo vería su propio halo azul metido en la imagen que está analizando.
    Requiere Windows 10 2004+; si no está, se sigue sin él.
  - El latido NO redibuja el mapa de bits. Se vuelve a llamar a
    `UpdateLayeredWindow` con `hdcSrc = NULL` cambiando solo
    `SourceConstantAlpha`, que Windows multiplica por el alpha de cada píxel. Es
    una sola llamada por fotograma en vez de recomponer millones de píxeles: el
    efecto sale suave sin gastar CPU.
  - Hay un tope de duración (`_MAX_SEG`). La herramienta que mira la pantalla
    puede tardar hasta 180 s, así que si un `ocultar()` se perdiera por un error,
    el halo se apagaría solo en vez de quedarse encendido para siempre.
"""

from __future__ import annotations

import colorsys
import ctypes
import math
import threading
import time
from ctypes import wintypes

import numpy as np

# ── Constantes de Win32 ────────────────────────────────────────────────────
_WS_POPUP = 0x80000000
_WS_EX_LAYERED = 0x00080000
_WS_EX_TRANSPARENT = 0x00000020      # el ratón la atraviesa
_WS_EX_TOPMOST = 0x00000008
_WS_EX_NOACTIVATE = 0x08000000       # nunca toma el foco
_WS_EX_TOOLWINDOW = 0x00000080       # fuera de Alt+Tab y barra de tareas

_SW_HIDE = 0
_SW_SHOWNOACTIVATE = 4

_AC_SRC_OVER = 0x00
_AC_SRC_ALPHA = 0x01
_ULW_ALPHA = 0x02
_DIB_RGB_COLORS = 0

_PM_REMOVE = 0x0001

# SM_XVIRTUALSCREEN / SM_YVIRTUALSCREEN / SM_CXVIRTUALSCREEN / SM_CYVIRTUALSCREEN
_SM_VIRTUAL = (76, 77, 78, 79)

_WDA_EXCLUDEFROMCAPTURE = 0x00000011

_HWND_TOPMOST = -1
_SWP_NOMOVE = 0x0002
_SWP_NOSIZE = 0x0001
_SWP_NOACTIVATE = 0x0010

_CLASE = "JarvisAuroraPantalla"

# ── Firmas de las funciones nativas ────────────────────────────────────────
# CRÍTICO: hay que declararlas. Sin `argtypes`, ctypes convierte cada argumento
# al tipo que adivina (c_int, 4 bytes) y los handles de Windows en 64 bits no
# caben: la llamada revienta con "int too long to convert". Y como el valor de un
# handle varía en cada ejecución, el fallo aparecía solo A VECES, que es la peor
# clase de error posible.
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_HANDLE = ctypes.c_void_p      # HDC, HBITMAP, HGDIOBJ: del tamaño de un puntero


def _declarar_firmas() -> None:
    _user32.GetDC.restype = _HANDLE
    _user32.GetDC.argtypes = [wintypes.HWND]
    _user32.ReleaseDC.restype = ctypes.c_int
    _user32.ReleaseDC.argtypes = [wintypes.HWND, _HANDLE]

    _user32.CreateWindowExW.restype = wintypes.HWND
    _user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, _HANDLE, _HANDLE, _HANDLE,
    ]
    _user32.DestroyWindow.restype = wintypes.BOOL
    _user32.DestroyWindow.argtypes = [wintypes.HWND]
    _user32.ShowWindow.restype = wintypes.BOOL
    _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.IsWindowVisible.restype = wintypes.BOOL
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.SetWindowPos.restype = wintypes.BOOL
    _user32.SetWindowPos.argtypes = [
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]
    _user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
    _user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    _user32.RegisterClassExW.restype = wintypes.WORD
    _user32.GetSystemMetrics.restype = ctypes.c_int
    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]

    # hdcDst/hdcSrc/pptDst/pptSrc/pblend van como c_void_p para poder pasar NULL
    # (así se anima el latido sin volver a subir el mapa de bits).
    _user32.UpdateLayeredWindow.restype = wintypes.BOOL
    _user32.UpdateLayeredWindow.argtypes = [
        wintypes.HWND, _HANDLE, ctypes.c_void_p, ctypes.c_void_p,
        _HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD,
    ]

    _gdi32.CreateCompatibleDC.restype = _HANDLE
    _gdi32.CreateCompatibleDC.argtypes = [_HANDLE]
    _gdi32.CreateDIBSection.restype = _HANDLE
    _gdi32.CreateDIBSection.argtypes = [
        _HANDLE, ctypes.c_void_p, wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p), _HANDLE, wintypes.DWORD,
    ]
    _gdi32.SelectObject.restype = _HANDLE
    _gdi32.SelectObject.argtypes = [_HANDLE, _HANDLE]
    _gdi32.DeleteObject.restype = wintypes.BOOL
    _gdi32.DeleteObject.argtypes = [_HANDLE]
    _gdi32.DeleteDC.restype = wintypes.BOOL
    _gdi32.DeleteDC.argtypes = [_HANDLE]

    _kernel32.GetModuleHandleW.restype = _HANDLE
    _kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]


_declarar_firmas()

# ── Color: el MISMO que la esfera de VIERNES ────────────────────────────────
# Se calcula igual que en assets/temas_esfera.js en vez de fijar un color aquí.
# El motivo: la aurora tiene que verse como VIERNES, y el usuario elige el tono de
# la esfera en Configuración. Con un azul fijo (el `rgb(37,99,235)` del CSS
# antiguo) la aurora era de un azul distinto al cian tecnológico de la esfera y
# parecía de otra aplicación.
#
# Tabla copiada de DEF en temas_esfera.js: tono, saturación y luz de cada tema.
_DEF_TEMAS = {
    "cyan":      (180, 100, 50),
    "azul":      (210, 90, 56),
    "indigo":    (245, 85, 62),
    "violeta":   (278, 85, 66),
    "magenta":   (310, 95, 58),
    "rosa":      (342, 95, 74),
    "rojo":      (4, 88, 54),
    "coral":     (11, 100, 68),
    "naranja":   (30, 95, 54),
    "oro":       (52, 95, 52),
    "lima":      (82, 85, 52),
    "verde":     (136, 80, 56),
    "esmeralda": (158, 90, 34),
    "hielo":     (200, 45, 86),
    "acero":     (214, 18, 58),
    "arena":     (34, 30, 70),
    "grafito":   (220, 6, 80),
}
_TEMA_DEFECTO = "cyan"


def _hsl(h: float, s: float, l: float) -> tuple:
    """HSL -> RGB, misma fórmula que `_hsl` en temas_esfera.js.

    Se replica en vez de aproximar a ojo para que la aurora y la esfera den
    exactamente el mismo color y no se vean como dos azules distintos.
    """
    h = ((h % 360) + 360) % 360
    s = max(0.0, min(100.0, s)) / 100.0
    l = max(0.0, min(100.0, l)) / 100.0
    c = (1 - abs(2 * l - 1)) * s
    x = c * (1 - abs(((h / 60) % 2) - 1))
    m = l - c / 2
    if h < 60:
        r, g, b = c, x, 0.0
    elif h < 120:
        r, g, b = x, c, 0.0
    elif h < 180:
        r, g, b = 0.0, c, x
    elif h < 240:
        r, g, b = 0.0, x, c
    elif h < 300:
        r, g, b = x, 0.0, c
    else:
        r, g, b = c, 0.0, x
    return (round((r + m) * 255), round((g + m) * 255), round((b + m) * 255))


def _hsl_de_hex(clave: str):
    """(tono, saturación, luz) de un acento personalizado '#rrggbb', o None."""
    if len(clave) != 7 or clave[0] != "#":
        return None
    try:
        r, g, b = (int(clave[i:i + 2], 16) / 255 for i in (1, 3, 5))
    except ValueError:
        return None
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    return h * 360, s * 100, l * 100


def _tema_configurado() -> str:
    """Tema de esfera elegido en Configuración (misma clave que usa la interfaz)."""
    try:
        from config.paths import read_config
        clave = str((read_config() or {}).get("sphere_theme") or "").strip().lower()
        if clave in _DEF_TEMAS or _hsl_de_hex(clave):
            return clave
    except Exception:
        pass
    return _TEMA_DEFECTO


def colores_tema(clave: str = "") -> tuple:
    """Par (base, brillo) para la aurora, tomado del tema de la esfera.

    `base` es el color «activo» de la esfera y `brillo` su color «hablando», que
    en temas_esfera.js es el mismo tono con más luz. Usar esa pareja hace que el
    barrido de la aurora se lea como la misma luz que emite la esfera.
    """
    if clave not in _DEF_TEMAS and not _hsl_de_hex(clave):
        clave = _tema_configurado()
    h, s, l = _DEF_TEMAS.get(clave) or _hsl_de_hex(clave)
    base = _hsl(h, s, l)
    brillo = _hsl(h, s * 0.88, min(90.0, l + 14))
    return base, brillo

_FPS = 30.0
_PERIODO_LATIDO = 2.4        # segundos por respiración completa
_ALPHA_MIN, _ALPHA_MAX = 0.62, 1.0
_FUNDIDO_SEG = 0.28          # entrada y salida suaves
_MAX_SEG = 200.0             # tope de seguridad (la tool más lenta son 180 s)


def _metricas_pantalla_virtual() -> tuple:
    """(x, y, ancho, alto) de TODOS los monitores juntos, en píxeles.

    Se usa la pantalla virtual y no la primaria para que el halo cubra el
    escritorio completo tal como esté montado, sea 16:9, 21:9, vertical o tres
    monitores en fila.
    """
    try:
        x, y, w, h = (int(_user32.GetSystemMetrics(m)) for m in _SM_VIRTUAL)
        if w > 0 and h > 0:
            return x, y, w, h
        return (0, 0, int(_user32.GetSystemMetrics(0)),
                int(_user32.GetSystemMetrics(1)))
    except Exception:
        return 0, 0, 1920, 1080


def _pintar_aurora(w: int, h: int, base: tuple, alto: tuple) -> bytes:
    """Dibuja el halo y lo devuelve como BGRA con alpha PREMULTIPLICADO.

    `UpdateLayeredWindow` con AC_SRC_ALPHA exige premultiplicado: cada canal de
    color ya multiplicado por su alpha. Si no se hace, los bordes salen con un
    halo blanco sucio.

    La forma se construye con dos caídas exponenciales:
      · `halo` depende de la distancia al borde MÁS CERCANO, así que ilumina los
        cuatro lados por igual y se apaga hacia el centro, que queda invisible.
      · `esquina` depende de la SUMA de las distancias a los dos ejes, así que
        solo sube donde se está cerca de dos bordes a la vez: las cuatro
        esquinas. Es lo que da la sensación de aurora en vez de marco plano.
    """
    ancho_f = np.arange(w, dtype=np.float32)
    alto_f = np.arange(h, dtype=np.float32)
    # Distancia de cada columna/fila al borde más próximo en su eje.
    dx = np.minimum(ancho_f, (w - 1) - ancho_f)
    dy = np.minimum(alto_f, (h - 1) - alto_f)

    lado_corto = float(min(w, h))
    grosor = max(20.0, lado_corto * 0.075)      # hasta dónde llega el halo
    radio_esq = max(100.0, lado_corto * 0.32)   # alcance del brillo de esquina

    # Halo de los cuatro lados.
    alpha = np.exp(-np.minimum(dx[None, :], dy[:, None]) / grosor)
    alpha *= np.float32(0.55)
    # Refuerzo en las esquinas.
    alpha += np.exp(-(dx[None, :] + dy[:, None]) / radio_esq) * np.float32(0.62)
    np.clip(alpha, 0.0, 1.0, out=alpha)

    # Filo nítido pegado al borde: sin esto el efecto se lee como una mancha
    # difusa y no como una pantalla "encendida" por los cantos.
    filo = max(2, int(round(lado_corto * 0.0022)))
    for corte in (np.s_[:filo, :], np.s_[-filo:, :], np.s_[:, :filo], np.s_[:, -filo:]):
        np.maximum(alpha[corte], np.float32(0.95), out=alpha[corte])

    # Barrido de color: mezcla los dos azules según la posición, para que el halo
    # no sea de un solo tono plano y parezca luz de verdad.
    t = (ancho_f / max(1, w - 1))[None, :] * np.float32(0.65)
    t = t + (alto_f / max(1, h - 1))[:, None] * np.float32(0.35)
    mezcla = np.sin(t * np.float32(2.0 * math.pi * 1.5))
    mezcla *= np.float32(0.5)
    mezcla += np.float32(0.5)

    salida = np.empty((h, w, 4), dtype=np.uint8)
    # Windows espera los canales en orden B, G, R, A.
    for i, canal in enumerate((2, 1, 0)):
        c0 = np.float32(base[canal])
        c1 = np.float32(alto[canal])
        color = mezcla * (c1 - c0) + c0
        color *= alpha                      # premultiplicado
        salida[:, :, i] = color.astype(np.uint8)
        del color
    salida[:, :, 3] = (alpha * np.float32(255.0)).astype(np.uint8)
    return salida.tobytes()


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


# LRESULT es del tamaño de un puntero (8 bytes en 64 bits). Declararlo como
# c_long (4 bytes) hacía que el callback reventara con "int too long to convert"
# en cuanto Windows mandaba un mensaje con LPARAM grande, que es cualquier
# mensaje que lleve un puntero o coordenadas.
_LRESULT = ctypes.c_ssize_t

_WNDPROC = ctypes.WINFUNCTYPE(
    _LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)

# Hay que fijar las firmas a mano: sin argtypes, ctypes convierte los argumentos
# a c_int y desborda con los valores de 64 bits.
_user32.DefWindowProcW.restype = _LRESULT
_user32.DefWindowProcW.argtypes = [
    wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
]


def _proc_ventana(hwnd, msg, wparam, lparam):
    """Comportamiento por defecto: la ventana no interactúa con nada.

    El contenido lo pone `UpdateLayeredWindow`, así que no hace falta atender
    WM_PAINT ni WM_ERASEBKGND.
    """
    return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)


# Referencia viva del callback a nivel de módulo. Si se guardara solo en la
# instancia y el recolector la soltara, Windows llamaría a memoria liberada y el
# proceso se caería sin traza.
_PROC_REF = _WNDPROC(_proc_ventana)


class _WNDCLASSEX(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", _WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


class AuroraPantalla:
    """Halo por capas alrededor del escritorio. Se enciende y se apaga sola.

    Toda la vida de la ventana ocurre en UN hilo propio: Windows exige que el
    bucle de mensajes corra en el mismo hilo que creó la ventana, y así además no
    se toca el hilo de webview ni el bucle de asyncio de la sesión.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._hilo: threading.Thread | None = None
        self._parar = threading.Event()
        self._encendido = threading.Event()   # lo pide quien llama
        # Clave del tema pedido ("" = seguir el de la esfera) y el par de colores
        # ya resuelto con el que está pintado el mapa de bits actual.
        self._tema = ""
        self._color_pintado: tuple | None = None
        self._geometria: tuple | None = None
        self._pedido_ts = 0.0
        # Recursos GDI, solo tocados desde el hilo propio.
        self._hwnd = None
        self._hdc_pantalla = None
        self._hdc_mem = None
        self._hbmp = None
        self._hbmp_viejo = None
        self._bits = None
        self._wndproc_ref = None   # hay que conservarlo o Python lo recicla
        self._clase_lista = False
        self._disponible = True

    # ---- API pública ----
    def mostrar(self, tema: str = "") -> bool:
        """Enciende el halo. Sin `tema`, usa el color de la esfera de VIERNES."""
        if not self._disponible:
            return False
        with self._lock:
            self._tema = tema if tema in _DEF_TEMAS or _hsl_de_hex(str(tema)) else ""
            self._pedido_ts = time.monotonic()
            self._encendido.set()
            self._asegurar_hilo()
        return True

    def ocultar(self) -> None:
        """Apaga el halo con un fundido. No destruye la ventana: volver a
        encenderla es instantáneo y el mapa de bits queda cacheado."""
        self._encendido.clear()

    def cerrar(self) -> None:
        """Solicita liberar la ventana GDI sin bloquear al hilo que cierra la aplicación."""
        self._encendido.clear()
        self._parar.set()
        # El hilo es daemon y destruye sus recursos al observar `_parar`. Esperarlo aquí
        # congelaba la interfaz hasta 1,5 s; Windows termina de liberar GDI al salir.

    @property
    def visible(self) -> bool:
        return self._encendido.is_set()

    # ---- Interno ----
    def _asegurar_hilo(self) -> None:
        if self._hilo is not None and self._hilo.is_alive():
            return
        self._parar.clear()
        self._hilo = threading.Thread(
            target=self._bucle, daemon=True, name="aurora-pantalla"
        )
        self._hilo.start()

    def _registrar_clase(self) -> bool:
        if self._clase_lista:
            return True
        try:
            self._wndproc_ref = _PROC_REF

            wc = _WNDCLASSEX()
            wc.cbSize = ctypes.sizeof(_WNDCLASSEX)
            wc.style = 0
            wc.lpfnWndProc = _PROC_REF
            wc.cbClsExtra = 0
            wc.cbWndExtra = 0
            wc.hInstance = _kernel32.GetModuleHandleW(None)
            wc.hIcon = None
            wc.hCursor = None
            wc.hbrBackground = None
            wc.lpszMenuName = None
            wc.lpszClassName = _CLASE
            wc.hIconSm = None

            if not _user32.RegisterClassExW(ctypes.byref(wc)):
                err = ctypes.get_last_error()
                # 1410 = ERROR_CLASS_ALREADY_EXISTS: sirve igual.
                if err not in (0, 1410):
                    print(f"[AURORA] No pude registrar la clase de ventana ({err}).")
                    return False
            self._clase_lista = True
            return True
        except Exception as e:
            print(f"[AURORA] Fallo registrando la clase: {e}")
            return False

    def _crear_ventana(self, x: int, y: int, w: int, h: int) -> bool:
        try:
            estilo_ex = (_WS_EX_LAYERED | _WS_EX_TRANSPARENT | _WS_EX_TOPMOST
                         | _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW)
            self._hwnd = _user32.CreateWindowExW(
                estilo_ex, _CLASE, "VIERNES Aurora", _WS_POPUP,
                x, y, w, h, None, None,
                _kernel32.GetModuleHandleW(None), None,
            )
            if not self._hwnd:
                print(f"[AURORA] CreateWindowEx falló ({ctypes.get_last_error()}).")
                return False

            # Que el halo no salga en las capturas de pantalla. Si el modelo va a
            # analizar la pantalla, no puede ver encima su propio efecto.
            try:
                if not _user32.SetWindowDisplayAffinity(
                    self._hwnd, _WDA_EXCLUDEFROMCAPTURE
                ):
                    print("[AURORA] Sin exclusión de captura (Windows anterior a "
                          "10 2004); el halo puede salir en las capturas.")
            except Exception:
                pass
            return True
        except Exception as e:
            print(f"[AURORA] No pude crear la ventana: {e}")
            return False

    def _soltar_bitmap(self) -> None:
        try:
            if self._hdc_mem and self._hbmp_viejo:
                _gdi32.SelectObject(self._hdc_mem, self._hbmp_viejo)
            self._hbmp_viejo = None
            if self._hbmp:
                _gdi32.DeleteObject(self._hbmp)
            self._hbmp = None
            self._bits = None
        except Exception:
            pass

    def _preparar_bitmap(self, w: int, h: int, colores: tuple) -> bool:
        """Dibuja el halo y lo deja cargado en el DC de memoria."""
        try:
            if self._hdc_pantalla is None:
                self._hdc_pantalla = _user32.GetDC(None)
            if self._hdc_mem is None:
                self._hdc_mem = _gdi32.CreateCompatibleDC(self._hdc_pantalla)

            self._soltar_bitmap()

            bmi = _BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = w
            # Negativo = filas de arriba hacia abajo, como las entrega numpy. Con
            # el valor positivo (el de por defecto) la aurora sale del revés.
            bmi.bmiHeader.biHeight = -h
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = 0      # BI_RGB
            bmi.bmiHeader.biSizeImage = w * h * 4

            bits = ctypes.c_void_p()
            self._hbmp = _gdi32.CreateDIBSection(
                self._hdc_pantalla, ctypes.byref(bmi), _DIB_RGB_COLORS,
                ctypes.byref(bits), None, 0,
            )
            if not self._hbmp or not bits:
                print("[AURORA] CreateDIBSection falló.")
                return False

            base, alto = colores
            datos = _pintar_aurora(w, h, base, alto)
            ctypes.memmove(bits, datos, len(datos))
            del datos

            self._bits = bits
            self._hbmp_viejo = _gdi32.SelectObject(self._hdc_mem, self._hbmp)
            return True
        except Exception as e:
            print(f"[AURORA] No pude preparar el mapa de bits: {e}")
            return False

    def _volcar(self, x: int, y: int, w: int, h: int, alpha: int) -> None:
        """Sube el mapa de bits a la ventana por capas (define forma y color)."""
        try:
            destino = wintypes.POINT(x, y)
            origen = wintypes.POINT(0, 0)
            tam = wintypes.SIZE(w, h)
            mezcla = _BLENDFUNCTION(_AC_SRC_OVER, 0, max(0, min(255, alpha)),
                                    _AC_SRC_ALPHA)
            if not _user32.UpdateLayeredWindow(
                self._hwnd, self._hdc_pantalla,
                ctypes.byref(destino), ctypes.byref(tam),
                self._hdc_mem, ctypes.byref(origen),
                0, ctypes.byref(mezcla), _ULW_ALPHA,
            ):
                print("[AURORA] UpdateLayeredWindow falló "
                      f"({ctypes.get_last_error()}).")
        except Exception as e:
            print(f"[AURORA] Fallo volcando el mapa de bits: {e}")

    def _solo_alpha(self, alpha: int) -> None:
        """Cambia SOLO la transparencia global, sin recomponer los píxeles.

        Es lo que hace baratísimo el latido: pasando hdcSrc = NULL, Windows
        conserva la forma ya subida y solo reaplica SourceConstantAlpha.
        """
        try:
            mezcla = _BLENDFUNCTION(_AC_SRC_OVER, 0, max(0, min(255, alpha)),
                                    _AC_SRC_ALPHA)
            _user32.UpdateLayeredWindow(
                self._hwnd, None, None, None, None, None,
                0, ctypes.byref(mezcla), _ULW_ALPHA,
            )
        except Exception:
            pass

    def _al_frente(self) -> None:
        """Reafirma el "siempre encima" sin robar el foco."""
        try:
            _user32.SetWindowPos(
                self._hwnd, _HWND_TOPMOST, 0, 0, 0, 0,
                _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE,
            )
        except Exception:
            pass

    def _limpiar(self) -> None:
        try:
            self._soltar_bitmap()
            if self._hdc_mem:
                _gdi32.DeleteDC(self._hdc_mem)
            self._hdc_mem = None
            if self._hdc_pantalla:
                _user32.ReleaseDC(None, self._hdc_pantalla)
            self._hdc_pantalla = None
            if self._hwnd:
                _user32.DestroyWindow(self._hwnd)
            self._hwnd = None
            self._geometria = None
            self._color_pintado = None
        except Exception:
            pass

    def _bucle(self) -> None:
        """Hilo propio: crea la ventana, la anima y atiende sus mensajes."""
        try:
            if not self._registrar_clase():
                self._disponible = False
                return

            msg = wintypes.MSG()
            espera = 1.0 / _FPS
            nivel = 0.0            # 0 = apagado, 1 = a pleno (para el fundido)
            mostrando = False
            t0 = time.monotonic()
            ultima_revision = 0.0

            while not self._parar.is_set():
                # Atender los mensajes de la ventana: sin esto Windows la
                # considera colgada y puede oscurecerla.
                # No se traduce nada porque la ventana no recibe teclado: es
                # atravesable y nunca toma el foco.
                while _user32.PeekMessageW(ctypes.byref(msg), None, 0, 0,
                                           _PM_REMOVE):
                    _user32.DispatchMessageW(ctypes.byref(msg))

                quiere = self._encendido.is_set()

                # Tope de seguridad: si el apagado se perdió, no dejamos el halo
                # encendido para siempre.
                if quiere and (time.monotonic() - self._pedido_ts) > _MAX_SEG:
                    print("[AURORA] Tope de tiempo alcanzado; apago el halo.")
                    self._encendido.clear()
                    quiere = False

                if quiere:
                    ahora = time.monotonic()
                    # ¿Cambió la pantalla (resolución, monitor nuevo) o el color?
                    if ahora - ultima_revision > 1.0 or self._geometria is None:
                        ultima_revision = ahora
                        geo = _metricas_pantalla_virtual()
                        with self._lock:
                            tema = self._tema
                        # Se resuelve aquí, no al pedir el encendido: si el
                        # usuario cambia el tema de la esfera en Configuración,
                        # la aurora lo toma en la siguiente revisión sin
                        # reiniciar nada.
                        colores = colores_tema(tema)
                        if geo != self._geometria or colores != self._color_pintado:
                            x, y, w, h = geo
                            if self._hwnd is None and not self._crear_ventana(x, y, w, h):
                                self._disponible = False
                                return
                            if not self._preparar_bitmap(w, h, colores):
                                self._disponible = False
                                self._limpiar()
                                return
                            self._geometria = geo
                            self._color_pintado = colores
                            # Reposicionar y redimensionar por si cambió la
                            # pantalla con la ventana ya creada.
                            self._volcar(x, y, w, h, int(round(nivel * 255)))
                            self._al_frente()

                    if not mostrando:
                        mostrando = True
                        t0 = ahora
                        try:
                            _user32.ShowWindow(self._hwnd, _SW_SHOWNOACTIVATE)
                        except Exception:
                            pass
                        self._al_frente()

                    # Fundido de entrada.
                    if nivel < 1.0:
                        nivel = min(1.0, nivel + espera / _FUNDIDO_SEG)
                    # Latido: respiración lenta entre _ALPHA_MIN y _ALPHA_MAX.
                    fase = ((ahora - t0) / _PERIODO_LATIDO) * 2.0 * math.pi
                    onda = (math.sin(fase) + 1.0) * 0.5
                    pulso = _ALPHA_MIN + (_ALPHA_MAX - _ALPHA_MIN) * onda
                    self._solo_alpha(int(round(nivel * pulso * 255)))

                elif mostrando:
                    # Fundido de salida y a dormir.
                    nivel -= espera / _FUNDIDO_SEG
                    if nivel <= 0.0:
                        nivel = 0.0
                        mostrando = False
                        try:
                            _user32.ShowWindow(self._hwnd, _SW_HIDE)
                        except Exception:
                            pass
                    else:
                        self._solo_alpha(int(round(nivel * _ALPHA_MAX * 255)))
                else:
                    # Apagado: no hay nada que animar, se espera sin quemar CPU.
                    self._encendido.wait(timeout=0.2)
                    continue

                time.sleep(espera)
        except Exception as e:
            print(f"[AURORA] El bucle falló: {e}")
            self._disponible = False
        finally:
            self._limpiar()


# ── Instancia única y atajos ───────────────────────────────────────────────
_aurora: AuroraPantalla | None = None
_aurora_lock = threading.Lock()


def _instancia() -> AuroraPantalla:
    global _aurora
    with _aurora_lock:
        if _aurora is None:
            _aurora = AuroraPantalla()
        return _aurora


def mostrar(tema: str = "") -> bool:
    """Enciende la aurora. Sin `tema`, usa el color de la esfera de VIERNES."""
    try:
        return _instancia().mostrar(tema)
    except Exception as e:
        print(f"[AURORA] No pude encenderla: {e}")
        return False


def ocultar() -> None:
    """La apaga con un fundido."""
    try:
        if _aurora is not None:
            _aurora.ocultar()
    except Exception:
        pass


def cerrar() -> None:
    """Suelta la ventana y los recursos (al cerrar la aplicación)."""
    try:
        if _aurora is not None:
            _aurora.cerrar()
    except Exception:
        pass


def visible() -> bool:
    return bool(_aurora is not None and _aurora.visible)
