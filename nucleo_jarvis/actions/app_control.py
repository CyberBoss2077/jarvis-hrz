"""app_control.py - Close, kill, focus, minimize, maximize, restore and list applications."""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

try:
    from actions.open_app import _normalize, _ALIASES  # type: ignore
except Exception:
    _ALIASES = {}
    def _normalize(s: str) -> str:
        return (s or "").lower().strip()

_TITLE_HINTS: dict = {
    "code":      ["visual studio code", "vs code"],
    "winword":   ["word", "microsoft word", "documento", "document"],
    "excel":     ["excel", "microsoft excel"],
    "powerpnt":  ["powerpoint", "microsoft powerpoint"],
    "msedge":    ["edge", "microsoft edge"],
    "chrome":    ["chrome", "google chrome"],
    "brave":     ["brave"],
    "firefox":   ["firefox", "mozilla"],
    "spotify":   ["spotify"],
    "discord":   ["discord"],
    "telegram":  ["telegram"],
    "whatsapp":  ["whatsapp"],
    "explorer":  ["file explorer", "explorador"],
    "notepad":   ["notepad", "bloc de notas"],
    "calc":      ["calculator", "calculadora"],
    "mspaint":   ["paint"],
}


def _resolve_target(raw: str) -> tuple[str, str]:
    name = _normalize(raw)
    target = _ALIASES.get(name, name)
    stem = Path(target).stem if target else name
    if ":" in stem:
        stem = stem.split(":", 1)[0]
    return name, stem.lower()


def _enum_windows() -> list[tuple]:
    """Return [(hwnd, title)] for all visible top-level windows with a title."""
    import ctypes, ctypes.wintypes
    user32 = ctypes.windll.user32
    results = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)

    def _cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length == 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if title:
            results.append((hwnd, title))
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return results


def _find_hwnds_for(app_name: str) -> list[tuple[int, str]]:
    """Return [(hwnd, title)] matching the user-spoken app name."""
    name, exe_stem = _resolve_target(app_name)
    hints = _TITLE_HINTS.get(exe_stem, [])
    matches = []
    for hwnd, title in _enum_windows():
        tl = title.lower()
        if (name and name in tl) or (exe_stem and exe_stem in tl):
            matches.append((hwnd, title))
            continue
        for hint in hints:
            if hint in tl:
                matches.append((hwnd, title))
                break
    return matches


def _get_window_title(hwnd: int) -> str:
    import ctypes
    user32 = ctypes.windll.user32
    length = user32.GetWindowTextLengthW(hwnd)
    if length == 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _sw_minimize(hwnd: int) -> None:
    """Minimize a window by hwnd — no focus change needed."""
    import ctypes
    ctypes.windll.user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE


def _sw_maximize(hwnd: int) -> None:
    """Maximize a window by hwnd."""
    import ctypes
    user32 = ctypes.windll.user32
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE first
        time.sleep(0.05)
    user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE


def _sw_restore(hwnd: int) -> None:
    import ctypes
    ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE


def _area_restaurada(hwnd: int) -> int:
    """Tamaño que tendrá la ventana al restaurarse.

    Estando minimizada, GetWindowRect da coordenadas fuera de pantalla, así que
    se consulta GetWindowPlacement, que conserva la posición normal.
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


def _buscar_minimizada() -> int | None:
    """La ventana minimizada del usuario más adecuada para restaurar.

    Se usa para "restaura la ventana" sin nombre: una ventana minimizada nunca
    está en primer plano, así que no se puede deducir de la ventana activa.

    El orden Z de EnumWindows NO sirve aquí: al minimizarse, una ventana deja de
    estar al frente, así que la recién minimizada puede aparecer detrás de otras
    que llevan minimizadas mucho más tiempo. Se recorren todas y se elige por
    tamaño restaurado, que es una señal mejor que la posición en la lista.
    """
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        mi_pid = ctypes.windll.kernel32.GetCurrentProcessId()
        encontrada = []

        # Ventanas del sistema que están "minimizadas" de forma permanente y no
        # son ventanas reales del usuario. Sin este filtro, restore acababa
        # eligiendo "DWM Notification Window" y no restauraba nada visible.
        BASURA = (
            "dwm notification window", "program manager", "default ime",
            "msctfime ui", "windows input experience", "shell input",
            "experiencia de entrada de windows", "gdi+ window",
            "windows shell experience host", "microsoft text input application",
        )

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb(h, _):
            if not user32.IsIconic(h) or not user32.IsWindowVisible(h):
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
            if pid.value == mi_pid:
                return True
            # Ventanas "cloaked": visibles para el sistema pero sin dibujar.
            try:
                ck = ctypes.c_int(0)
                ctypes.windll.dwmapi.DwmGetWindowAttribute(
                    h, 14, ctypes.byref(ck), ctypes.sizeof(ck))
                if ck.value != 0:
                    return True
            except Exception:
                pass
            t = _get_window_title(h).strip()
            if not t or t.lower() in BASURA:
                return True
            # Debe tener un tamaño restaurado razonable: descarta ventanas
            # técnicas de 0x0 que también aparecen como minimizadas.
            area = _area_restaurada(h)
            if area < 30000:
                return True
            encontrada.append((area, h))
            return True

        user32.EnumWindows(cb, 0)
        if not encontrada:
            return None
        encontrada.sort(reverse=True)
        return encontrada[0][1]
    except Exception:
        return None


def _bring_to_front(hwnd: int) -> None:
    """Bring a window to the foreground reliably."""
    import ctypes
    user32 = ctypes.windll.user32

    # Restore if minimized
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)
        time.sleep(0.1)

    # Attach thread input to allow SetForegroundWindow
    fg = user32.GetForegroundWindow()
    fg_tid = user32.GetWindowThreadProcessId(fg, None)
    tgt_tid = user32.GetWindowThreadProcessId(hwnd, None)
    attached = False
    if fg_tid != tgt_tid:
        user32.AttachThreadInput(fg_tid, tgt_tid, True)
        attached = True

    # Alt key trick to bypass Windows focus lock
    user32.keybd_event(0x12, 0, 0, 0)   # VK_MENU down
    user32.keybd_event(0x12, 0, 2, 0)   # VK_MENU up
    time.sleep(0.05)

    user32.SetForegroundWindow(hwnd)
    user32.BringWindowToTop(hwnd)
    try:
        user32.SwitchToThisWindow(hwnd, True)
    except Exception:
        pass

    if attached:
        user32.AttachThreadInput(fg_tid, tgt_tid, False)


def _is_running_by_name(exe_name: str) -> bool:
    try:
        import psutil
        target = exe_name.lower()
        if not target.endswith(".exe"):
            target += ".exe"
        for p in psutil.process_iter(["name"]):
            if (p.info.get("name") or "").lower() == target:
                return True
    except Exception:
        pass
    return False


def _espera_cierre(exe_stem: str, tope: float = 3.0) -> bool:
    """True si el proceso desaparece antes de `tope` segundos."""
    fin = time.monotonic() + tope
    while time.monotonic() < fin:
        if not _is_running_by_name(exe_stem):
            return True
        time.sleep(0.25)
    return not _is_running_by_name(exe_stem)


# Procesos que no se cierran nunca por nombre: tumbarlos cuelga Windows o a VIERNES.
_PROTEGIDOS = {
    "system", "registry", "smss", "csrss", "wininit", "winlogon", "services", "lsass",
    "svchost", "dwm", "explorer", "fontdrvhost", "sihost", "ctfmon", "audiodg",
    "msmpeng", "python", "pythonw", "jarvis-hrz", "viernes", "msedgewebview2",
}


def _close_app_by_name(exe_stem: str, force: bool = False) -> bool:
    # [AUDITORÍA] Antes: taskkill con shell=True y el nombre dictado por el
    # modelo (una comilla permitía encadenar comandos), y un respaldo que
    # mataba todo proceso que CONTUVIERA el texto ("host" -> svchost...).
    exe_stem = (exe_stem or "").strip()
    stem = exe_stem[:-4] if exe_stem.lower().endswith(".exe") else exe_stem
    if not stem or stem.lower() in _PROTEGIDOS or any(c in stem for c in '"&|<>^%'):
        return False
    name = stem + ".exe"
    args = ["taskkill", "/IM", name, "/T"] + (["/F"] if force else [])
    try:
        r = subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if r.returncode == 0:
            return True
    except Exception:
        pass
    try:
        import psutil
        import os as _os
        target = stem.lower()
        propio = _os.getpid()
        killed = 0
        for p in psutil.process_iter(["name", "pid"]):
            pn = (p.info.get("name") or "").lower()
            pn_stem = pn[:-4] if pn.endswith(".exe") else pn
            if p.info.get("pid") == propio or pn_stem in _PROTEGIDOS:
                continue
            # Coincidencia exacta; por prefijo solo con nombres de 4+ letras
            # ("chrome" -> "chrome", "code" -> "code").
            if pn_stem == target or (len(target) >= 4 and pn_stem.startswith(target)):
                try:
                    p.kill() if force else p.terminate()
                    killed += 1
                except Exception:
                    pass
        return killed > 0
    except Exception:
        return False


# ─────────────────────────────────────────────────────────────────────────────

def app_control(parameters: dict, response=None, player=None, hint_hwnd=None) -> str:
    """Control a running application: close, kill, focus, minimize, maximize, restore, list."""
    action   = (parameters or {}).get("action", "").lower().strip()
    app_name = (parameters or {}).get("app_name", "") or ""

    def _log(msg):
        if player and hasattr(player, "write_log"):
            try: player.write_log(msg)
            except Exception: pass

    # ── list ──────────────────────────────────────────────────────────────────
    if action in ("list", "running"):
        wins = _enum_windows()
        if not wins:
            return "No visible windows found, sir."
        propias = ("viernes", "jarvis")   # "jarvis": instalaciones anteriores al rename
        titles = [t for _, t in wins if not any(n in t.lower() for n in propias)][:20]
        return "Running: " + ", ".join(titles)

    if not action:
        return "Action is required, sir."

    # ── switch_window (no app name) ───────────────────────────────────────────
    if action in ("switch_window", "alt_tab", "cambiar_ventana"):
        if hint_hwnd:
            try:
                import ctypes
                user32 = ctypes.windll.user32
                if user32.IsWindow(hint_hwnd):
                    _bring_to_front(hint_hwnd)
                    return "Switched window, sir."
            except Exception:
                pass
        import pyautogui
        pyautogui.hotkey('alt', 'tab')
        time.sleep(0.3)
        return "Switched window, sir."

    # ── minimize / maximize / restore / fullscreen without app name ──────────
    if not app_name.strip() and action in (
        "minimize", "minimizar", "maximize", "maximizar",
        "restore", "restaurar", "minimize_all", "minimizar_todo",
        "show_desktop", "mostrar_escritorio",
        "fullscreen", "pantalla_completa", "full_screen",
        "exit_fullscreen", "salir_pantalla_completa", "unfullscreen"
    ):
        import ctypes
        user32 = ctypes.windll.user32
        hwnd = hint_hwnd if (hint_hwnd and user32.IsWindow(hint_hwnd)) else None
        print(f"[app_control] {action} hint_hwnd={hint_hwnd} valid={bool(hwnd)}")

        if action in ("minimize_all", "minimizar_todo", "show_desktop",
                      "mostrar_escritorio"):
            import pyautogui; pyautogui.hotkey('win', 'd')
            return "Listo, escritorio a la vista."

        if action in ("minimize", "minimizar"):
            if hwnd:
                _sw_minimize(hwnd)
            else:
                import pyautogui; pyautogui.hotkey('win', 'down')
            return "Minimized active window, sir."

        elif action in ("restore", "restaurar"):
            # Una ventana minimizada NO está en primer plano, así que hint_hwnd
            # (que es la ventana activa) no sirve aquí: hay que buscar entre las
            # minimizadas. Sin esto, "restaura la ventana" pedía un nombre.
            objetivo = hwnd if (hwnd and user32.IsIconic(hwnd)) else _buscar_minimizada()
            if not objetivo:
                return "No hay ninguna ventana minimizada, sir."
            _sw_restore(objetivo)
            time.sleep(0.15)
            try:
                user32.SetForegroundWindow(objetivo)
            except Exception:
                pass
            titulo = _get_window_title(objetivo) or "la ventana"
            return f"Restored {titulo[:45]}, sir."

        elif action in ("maximize", "maximizar"):
            if hwnd:
                _sw_maximize(hwnd)
            else:
                import pyautogui; pyautogui.hotkey('win', 'up')
            return "Maximized active window, sir."

        elif action in ("fullscreen", "pantalla_completa", "full_screen",
                        "exit_fullscreen", "salir_pantalla_completa", "unfullscreen"):
            if hwnd:
                _bring_to_front(hwnd)
                time.sleep(0.15)
            import pyautogui; pyautogui.press('f11')
            return "Toggled fullscreen, sir."

    # ── actions that need an app name ─────────────────────────────────────────
    if not app_name.strip():
        return "App name is required, sir."

    _name, exe_stem = _resolve_target(app_name)
    matches = _find_hwnds_for(app_name)

    # ── close / kill ──────────────────────────────────────────────────────────
    if action in ("close", "quit", "exit"):
        if not matches and not _is_running_by_name(exe_stem):
            return f"'{app_name}' is not running, sir."
        if (exe_stem or "").lower().removesuffix(".exe") in _PROTEGIDOS:
            return f"'{app_name}' es un proceso del sistema o de VIERNES; no lo cierro, sir."
        ok = _close_app_by_name(exe_stem, force=False)
        if not ok:
            ok = _close_app_by_name(exe_stem, force=True)
        # Se comprueba de verdad en vez de anunciar éxito a ciegas.
        if not ok or not _espera_cierre(exe_stem):
            return f"I couldn't close {app_name} completely, sir."
        _log(f"Closed {app_name}")
        return f"Closed {app_name}, sir."

    if action in ("kill", "force_close", "terminate"):
        if not matches and not _is_running_by_name(exe_stem):
            return f"'{app_name}' is not running, sir."
        if (exe_stem or "").lower().removesuffix(".exe") in _PROTEGIDOS:
            return f"'{app_name}' es un proceso del sistema o de VIERNES; no lo cierro, sir."
        ok = _close_app_by_name(exe_stem, force=True)
        if not ok or not _espera_cierre(exe_stem):
            return f"I couldn't force-close {app_name}, sir."
        _log(f"Force-closed {app_name}")
        return f"Force-closed {app_name}, sir."

    if not matches:
        return f"I don't see '{app_name}' running, sir."

    hwnd, title = matches[0]

    # ── minimize (specific app) ───────────────────────────────────────────────
    if action in ("minimize", "minimizar"):
        for h, _ in matches:
            _sw_minimize(h)
        return f"Minimized {app_name}, sir."

    # ── maximize (specific app) ───────────────────────────────────────────────
    if action in ("maximize", "maximizar"):
        for h, _ in matches:
            _sw_maximize(h)
        return f"Maximized {app_name}, sir."

    # ── restore ───────────────────────────────────────────────────────────────
    if action in ("restore", "restaurar"):
        for h, _ in matches:
            _sw_restore(h)
        # Traerla al frente: restaurar sin enfocar deja la ventana detrás de las
        # demás y parece que no ha pasado nada.
        _bring_to_front(matches[0][0])
        return f"Restored {app_name}, sir."

    # ── focus / switch to ─────────────────────────────────────────────────────
    if action in ("focus", "activate", "switch_to", "foco", "switch", "cambiar"):
        _bring_to_front(hwnd)
        return f"Switched to {app_name}, sir."

    # ── fullscreen ────────────────────────────────────────────────────────────
    if action in ("fullscreen", "pantalla_completa", "full_screen",
                  "exit_fullscreen", "salir_pantalla_completa", "unfullscreen"):
        _bring_to_front(hwnd)
        time.sleep(0.2)
        import pyautogui
        pyautogui.press('f11')
        return f"Toggled fullscreen for {app_name}, sir."

    return f"Unknown action '{action}', sir."
