"""motor/ventanas.py — ventanas del usuario: minimizar, maximizar, restaurar, y a cuál actuar.

Problema que resuelve: varias herramientas de V3 (app_control, computer_control, computer_settings, code_agent) necesitan saber
«sobre qué ventana actuar» y comprobar que la acción surtió efecto. En V3 eso vivía dentro de `main.py`, mezclado con el audio.
Aquí está aislado. Las funciones de la sección «portado de V3» están COPIADAS TAL CUAL de `main.py` de V3 (llevan casos reales
resueltos: ventanas de editor descartadas por el título, ventanas técnicas del sistema, restaurar la correcta…); la clase
`Ventanas` es la envoltura que antes eran métodos de `JarvisLive`.
"""
from __future__ import annotations

import threading
import time

# ══════════════════════════════════ portado de V3 (sin cambios) ══════════════════════════════════
_VENTANAS_SISTEMA = {
    "program manager", "windows input experience", "msctfime ui",
    "default ime", "windows shell experience host",
    "microsoft text input application", "start", "search",
    "experiencia de entrada de windows", "shell input", "nvidia geforce overlay",
    # Ventanas técnicas que el sistema mantiene permanentemente minimizadas y
    # que se colaban al buscar "la ventana minimizada" para restaurar.
    "dwm notification window", "gdi+ window", "shell handwriting canvas",
}


def _ct_user32():
    import ctypes
    return ctypes.windll.user32


def _es_ventana_del_usuario(hwnd) -> bool:
    """¿Es una ventana real del usuario, y no de VIERNES ni del sistema?

    El descarte se hace por PID, no por título. Filtrar por la palabra "jarvis"
    descartaba ventanas legítimas del usuario: el editor abierto en la carpeta
    del proyecto ("main.py - JARVIS-HRZ-V3 - Kiro"), una pestaña del navegador
    llamada "Jarvis_HRZ - YouTube", etc. Con esas en primer plano,
    _last_user_hwnd se quedaba obsoleto y "minimiza la ventana" no hacía nada
    visible o minimizaba otra cosa.
    """
    if not hwnd:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32

        if not user32.IsWindowVisible(hwnd):
            return False

        # Ventanas de este propio proceso (VIERNES): fuera.
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == ctypes.windll.kernel32.GetCurrentProcessId():
            return False

        # Ventanas "cloaked": el sistema las marca visibles pero no se dibujan.
        try:
            cloaked = ctypes.c_int(0)
            ctypes.windll.dwmapi.DwmGetWindowAttribute(
                hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
            )  # 14 = DWMWA_CLOAKED
            if cloaked.value != 0:
                return False
        except Exception:
            pass

        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return False
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        titulo = (buf.value or "").strip()
        if not titulo:
            return False
        return titulo.lower() not in _VENTANAS_SISTEMA
    except Exception:
        return False


def _titulo_ventana(hwnd) -> str:
    """Título de una ventana, o cadena vacía."""
    try:
        import ctypes
        user32 = ctypes.windll.user32
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        return (buf.value or "").strip()
    except Exception:
        return ""


def _esta_minimizada(hwnd) -> bool:
    try:
        import ctypes
        return bool(ctypes.windll.user32.IsIconic(hwnd))
    except Exception:
        return False


def _area_restaurada(hwnd) -> int:
    """Tamaño que tendrá la ventana al restaurarse.

    Estando minimizada, GetWindowRect devuelve coordenadas fuera de pantalla, así
    que se usa GetWindowPlacement, que guarda la posición normal.
    """
    try:
        import ctypes
        from ctypes import wintypes

        class WINDOWPLACEMENT(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_uint),
                ("flags", ctypes.c_uint),
                ("showCmd", ctypes.c_uint),
                ("ptMinPosition", wintypes.POINT),
                ("ptMaxPosition", wintypes.POINT),
                ("rcNormalPosition", wintypes.RECT),
            ]

        pl = WINDOWPLACEMENT()
        pl.length = ctypes.sizeof(WINDOWPLACEMENT)
        if ctypes.windll.user32.GetWindowPlacement(hwnd, ctypes.byref(pl)):
            r = pl.rcNormalPosition
            return max(0, (r.right - r.left) * (r.bottom - r.top))
    except Exception:
        pass
    return 0


def _buscar_ventana_minimizada() -> int | None:
    """La ventana minimizada más grande del usuario.

    Respaldo para "restaura la ventana" cuando no hay memoria de qué minimizó
    VIERNES (por ejemplo si la minimizó el usuario a mano).
    """
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        candidatos = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb(h, _):
            if user32.IsIconic(h) and _es_ventana_del_usuario(h):
                area = _area_restaurada(h)
                # Descarta ventanas técnicas (DWM Notification Window y
                # similares) que el sistema mantiene minimizadas y sin tamaño.
                if area >= 30000:
                    candidatos.append((area, h))
            return True

        user32.EnumWindows(cb, 0)
        if candidatos:
            candidatos.sort(reverse=True)
            return candidatos[0][1]
    except Exception:
        pass
    return None


def _buscar_ventana_usuario() -> int | None:
    """Respaldo: la ventana visible más grande que no sea de VIERNES ni del sistema.

    Se usa cuando _last_user_hwnd está vacío o ya no es válido (la ventana se
    cerró), para que minimizar/maximizar no se queden sin hacer nada.
    """
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        candidatos = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb(h, _):
            if user32.IsIconic(h) or not _es_ventana_del_usuario(h):
                return True
            r = wintypes.RECT()
            user32.GetWindowRect(h, ctypes.byref(r))
            area = (r.right - r.left) * (r.bottom - r.top)
            if area > 60000:
                candidatos.append((area, h))
            return True

        user32.EnumWindows(cb, 0)
        if candidatos:
            candidatos.sort(reverse=True)
            return candidatos[0][1]
    except Exception:
        pass
    return None


# ══════════════════════════════════ envoltura V4 ══════════════════════════════════
def _pid_propio() -> int:
    import ctypes
    return ctypes.windll.kernel32.GetCurrentProcessId()


def _pid_de(hwnd) -> int:
    import ctypes
    from ctypes import wintypes
    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


class Ventanas:
    """Sigue cuál fue la última ventana del usuario y ejecuta acciones de ventana verificando el efecto."""

    def __init__(self, tratamiento: str = "señor", log=print):
        self.tratamiento, self._log = tratamiento, log
        self.ultima = None                          # hwnd de la última ventana del usuario
        self._minimizadas: list[tuple[int, str]] = []
        self._parar = threading.Event()
        self._hilo: threading.Thread | None = None

    # -- seguimiento (reemplaza `_track_user_window` de V3, que era una corrutina)
    def iniciar(self) -> None:
        if self._hilo is not None and self._hilo.is_alive():
            return
        self._parar.clear()
        self._hilo = threading.Thread(target=self._seguir, name="ventanas", daemon=True)
        self._hilo.start()

    def detener(self) -> None:
        self._parar.set()

    def _seguir(self) -> None:
        user32 = _ct_user32()
        while not self._parar.wait(0.3):
            try:
                hw = user32.GetForegroundWindow()
                if _es_ventana_del_usuario(hw):
                    self.ultima = hw
            except Exception:
                pass

    def jarvis_en_primer_plano(self) -> bool:
        """La ventana activa pertenece a ESTE proceso (la de VIERNES). Por PID: no depende del título."""
        try:
            hw = _ct_user32().GetForegroundWindow()
            return bool(hw) and _pid_de(hw) == _pid_propio()
        except Exception:
            return False

    # -- métodos portados de V3 (antes de `JarvisLive`)
    def objetivo(self):
        """Ventana sobre la que actuar (minimizar, escribir, scroll...). Si la guardada ya no sirve, busca otra."""
        hwnd = self.ultima
        if hwnd and _es_ventana_del_usuario(hwnd):
            return hwnd
        encontrada = _buscar_ventana_usuario()
        if encontrada:
            self.ultima = encontrada
        return encontrada

    def _recordar_minimizada(self, hwnd, titulo: str) -> None:
        self._minimizadas = [(h, t) for h, t in self._minimizadas if h != hwnd]
        self._minimizadas.append((hwnd, titulo))
        del self._minimizadas[:-10]

    def _olvidar_minimizada(self, hwnd) -> None:
        self._minimizadas = [(h, t) for h, t in self._minimizadas if h != hwnd]

    def recordar_por_nombre(self, app_name: str) -> None:
        """Anota las ventanas de una app que acaban de quedar minimizadas (para que «restáurala» funcione después)."""
        try:
            from actions.app_control import _find_hwnds_for
            for h, t in _find_hwnds_for(app_name):
                if _esta_minimizada(h):
                    self._recordar_minimizada(h, t)
        except Exception:
            pass

    def a_restaurar(self):
        """Última minimizada por VIERNES que sigue minimizada; si no, otra de la pila; si no, la minimizada más grande."""
        while self._minimizadas:
            hwnd, _titulo = self._minimizadas[-1]
            if _es_ventana_del_usuario(hwnd) and _esta_minimizada(hwnd):
                return hwnd
            self._minimizadas.pop()
        return _buscar_ventana_minimizada()

    def accion(self, que: str) -> str:
        """Minimiza / maximiza / restaura la ventana del usuario y COMPRUEBA el efecto (portado de `_accion_ventana`)."""
        import ctypes
        user32 = ctypes.windll.user32
        SW_MINIMIZE, SW_MAXIMIZE, SW_RESTORE, SW_SHOWNORMAL = 6, 3, 9, 1

        if que == "minimize_all":
            try:
                import pyautogui
                pyautogui.hotkey("win", "d")           # lo que hace Windows para «mostrar escritorio»
                return "Listo, escritorio a la vista."
            except Exception as e:
                return f"No pude minimizar todo: {e}"

        if que == "restore":
            hwnd = self.a_restaurar()
            if not hwnd:
                return f"No hay ninguna ventana minimizada ahora mismo, {self.tratamiento}. Todo está a la vista."
        else:
            hwnd = self.objetivo()
            if not hwnd:
                return "No encuentro ninguna ventana del usuario abierta ahora mismo. Dime cuál quieres y la busco por nombre."

        titulo = _titulo_ventana(hwnd)

        def _estado():
            try:
                return bool(user32.IsIconic(hwnd)), bool(user32.IsZoomed(hwnd))
            except Exception:
                return (False, False)

        antes = _estado()
        try:
            if que == "minimize":
                user32.ShowWindow(hwnd, SW_MINIMIZE)
            elif que == "maximize":
                if user32.IsIconic(hwnd):
                    user32.ShowWindow(hwnd, SW_RESTORE)
                    time.sleep(0.06)
                user32.ShowWindow(hwnd, SW_MAXIMIZE)
            elif que == "restore":
                user32.ShowWindow(hwnd, SW_RESTORE if user32.IsIconic(hwnd) else SW_SHOWNORMAL)
        except Exception as e:
            return f"No pude actuar sobre la ventana: {e}"

        time.sleep(0.18)
        despues = _estado()
        logrado = ((que == "minimize" and despues[0]) or (que == "maximize" and despues[1])
                   or (que == "restore" and not despues[0]))

        if not logrado:                                # respaldo: enfocar y usar el atajo del sistema
            try:
                import pyautogui
                user32.SetForegroundWindow(hwnd)
                time.sleep(0.12)
                pyautogui.hotkey("win", "down" if que == "minimize" else "up")
                time.sleep(0.2)
                despues = _estado()
                logrado = ((que == "minimize" and despues[0]) or (que == "maximize" and despues[1])
                           or (que == "restore" and not despues[0]))
            except Exception:
                pass

        corto = titulo[:45] if titulo else "la ventana"
        verbo = {"minimize": "minimizada", "maximize": "maximizada", "restore": "restaurada"}[que]
        self._log(f"[VENTANAS] {que}: hwnd={hwnd} '{titulo[:40]}' antes={antes} despues={despues} ok={logrado}")
        if logrado:
            if que == "minimize":
                self._recordar_minimizada(hwnd, titulo)
            else:
                self._olvidar_minimizada(hwnd)
                if que == "restore":
                    try:
                        user32.SetForegroundWindow(hwnd)
                    except Exception:
                        pass
            return f"{corto} {verbo}."
        if antes == despues and que == "minimize" and antes[0]:
            return f"{corto} ya estaba minimizada."
        return f"Intenté dejar {corto} {verbo} pero la ventana no responde a la orden. Puede que la app gestione su propia ventana."
