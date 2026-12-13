"""hotkeys.py — Atajos de teclado GLOBALES de VIERNES (configurables).

Antes los atajos estaban clavados a fuego en main.py: Ctrl+Space para el
micrófono y Shift+Space para interrumpir, registrados una sola vez al arrancar
y sin forma de cambiarlos ni apagarlos. Este módulo:

  - Guarda la preferencia del usuario en el mismo api_keys.json que el resto
    de la config (config/paths.py), así que respeta la carpeta escribible.
  - Permite ACTIVAR/DESACTIVAR los atajos y elegir otra combinación de una
    lista curada (combos que Windows sí deja registrar).
  - Re-registra EN CALIENTE, sin reiniciar la app. Windows exige que
    UnregisterHotKey se llame desde el MISMO hilo que registró, así que el
    hilo dueño del bucle de mensajes recibe un WM_APP y recarga él mismo.
"""
from __future__ import annotations

import threading

# ── Config por defecto (lo de siempre, para no romper a nadie) ──────────────
DEFAULTS: dict = {
    "hotkeys_enabled": True,
    "hotkey_toggle_mic": "Ctrl+Space",
    "hotkey_interrupt": "Shift+Space",
}

# Acciones soportadas: (clave en config, id de hotkey Win32, nombre legible)
ACTIONS: tuple[tuple[str, int, str], ...] = (
    ("hotkey_toggle_mic", 1, "Activar/desactivar micrófono"),
    ("hotkey_interrupt", 2, "Interrumpir a VIERNES"),
)

# Combinaciones ofrecidas en la interfaz. Se evitan las que Windows reserva
# (Ctrl+Alt+Del, Win+L, Alt+Tab...) porque RegisterHotKey las rechaza.
AVAILABLE_COMBOS: tuple[str, ...] = (
    "Ctrl+Space",
    "Alt+Space",
    "Shift+Space",
    "Ctrl+Shift+Space",
    "Ctrl+Alt+Space",
    "Alt+Shift+Space",
    "Ctrl+Shift+J",
    "Ctrl+Alt+J",
    "Alt+J",
    "Ctrl+Shift+K",
    "Ctrl+Alt+K",
    "Ctrl+Shift+M",
    "Ctrl+Alt+M",
    "Alt+M",
    "Ctrl+Shift+X",
    "Ctrl+Alt+X",
    "Alt+X",
    "Ctrl+Shift+Q",
    "Ctrl+Alt+Q",
    "F7",
    "F8",
    "F9",
    "Ctrl+F8",
    "Ctrl+F9",
    "Alt+F9",
    "Ctrl+Shift+F9",
)

# ── Traducción "Ctrl+Shift+Space" -> (modificadores, virtual-key) ───────────
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000  # evita que se dispare en bucle si dejás la tecla apretada

_MODS = {
    "CTRL": MOD_CONTROL,
    "CONTROL": MOD_CONTROL,
    "ALT": MOD_ALT,
    "SHIFT": MOD_SHIFT,
    "WIN": MOD_WIN,
}

_KEYS = {
    "SPACE": 0x20,
    "ENTER": 0x0D,
    "TAB": 0x09,
    "ESC": 0x1B,
    "INSERT": 0x2D,
    "DELETE": 0x2E,
    "HOME": 0x24,
    "END": 0x23,
    "PAGEUP": 0x21,
    "PAGEDOWN": 0x22,
    "UP": 0x26,
    "DOWN": 0x28,
    "LEFT": 0x25,
    "RIGHT": 0x27,
}
for _i in range(1, 13):
    _KEYS[f"F{_i}"] = 0x70 + _i - 1
for _c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789":
    _KEYS[_c] = ord(_c)


def parse_combo(combo: str) -> tuple[int, int] | None:
    """'Ctrl+Shift+Space' -> (MOD_CONTROL|MOD_SHIFT|MOD_NOREPEAT, 0x20).

    Devuelve None si la combinación no se entiende o no trae tecla final.
    """
    if not combo or not isinstance(combo, str):
        return None
    partes = [p.strip().upper() for p in combo.split("+") if p.strip()]
    if not partes:
        return None
    mods = 0
    tecla = None
    for parte in partes:
        if parte in _MODS:
            mods |= _MODS[parte]
        elif parte in _KEYS:
            tecla = _KEYS[parte]
        else:
            return None
    if tecla is None:
        return None
    return mods | MOD_NOREPEAT, tecla


def normalize_combo(combo: str) -> str:
    """Deja el combo con el mismo formato que la lista de AVAILABLE_COMBOS."""
    if not isinstance(combo, str):
        return ""
    limpio = "+".join(p.strip() for p in combo.split("+") if p.strip())
    for valido in AVAILABLE_COMBOS:
        if valido.lower() == limpio.lower():
            return valido
    return limpio


# ── Lectura / escritura de la preferencia ──────────────────────────────────
def _read_cfg() -> dict:
    try:
        from config.paths import read_config
        return read_config() or {}
    except Exception:
        return {}


def load_config() -> dict:
    """Config de atajos efectiva (con defaults aplicados)."""
    cfg = _read_cfg()
    enabled = cfg.get("hotkeys_enabled", DEFAULTS["hotkeys_enabled"])
    out = {"enabled": bool(enabled)}
    for clave, _hid, _label in ACTIONS:
        combo = normalize_combo(cfg.get(clave) or "") or DEFAULTS[clave]
        if parse_combo(combo) is None:
            combo = DEFAULTS[clave]
        out[clave] = combo
    return out


def validate(toggle_mic: str, interrupt: str) -> str | None:
    """Devuelve un mensaje de error, o None si las combinaciones son válidas."""
    a = normalize_combo(toggle_mic)
    b = normalize_combo(interrupt)
    if parse_combo(a) is None:
        return f"La combinación «{toggle_mic}» no es válida."
    if parse_combo(b) is None:
        return f"La combinación «{interrupt}» no es válida."
    if a.lower() == b.lower():
        return "Las dos acciones no pueden usar el mismo atajo."
    return None


def save_config(enabled: bool, toggle_mic: str, interrupt: str) -> dict:
    """Guarda la preferencia en api_keys.json. No re-registra (eso lo hace el
    manager); devuelve la config normalizada que quedó escrita."""
    from config.paths import read_config, write_config

    cfg = read_config() or {}
    cfg["hotkeys_enabled"] = bool(enabled)
    cfg["hotkey_toggle_mic"] = normalize_combo(toggle_mic) or DEFAULTS["hotkey_toggle_mic"]
    cfg["hotkey_interrupt"] = normalize_combo(interrupt) or DEFAULTS["hotkey_interrupt"]
    write_config(cfg)
    return load_config()


# ── Gestor: bucle de mensajes Win32 + recarga en caliente ──────────────────
_WM_HOTKEY = 0x0312
_WM_RELOAD = 0x8000 + 1  # WM_APP+1: señal propia para "recargá los atajos"


class HotkeyManager:
    """Registra los atajos globales y permite recargarlos sin reiniciar.

    Un único hilo es dueño del bucle GetMessage y, por lo tanto, de los
    hotkeys: Windows solo deja desregistrar desde el hilo que registró. Para
    recargar se le postea un mensaje propio a ese hilo.
    """

    def __init__(self, handlers: dict, log=None):
        # handlers: {"hotkey_toggle_mic": callable, "hotkey_interrupt": callable}
        self._handlers = handlers
        self._log = log or (lambda msg: print(f"[HOTKEY] {msg}"))
        self._lock = threading.RLock()
        self._thread_id: int | None = None
        self._registered: dict[int, str] = {}   # hotkey_id -> combo
        self._current: dict = load_config()
        self._last_errors: list[str] = []
        self._started = threading.Event()

    # -- API pública ------------------------------------------------------
    def start(self) -> None:
        """Arranca el hilo dueño del bucle de mensajes."""
        threading.Thread(target=self._run, name="jarvis-hotkeys", daemon=True).start()
        self._started.wait(timeout=3.0)

    def reload(self) -> dict:
        """Relee la config y re-registra. Seguro llamar desde cualquier hilo."""
        import ctypes

        with self._lock:
            self._current = load_config()
            tid = self._thread_id

        if tid is None:
            # El hilo todavía no arrancó: al arrancar ya leerá la config nueva.
            return {"ok": True, "config": self.state()}

        ctypes.windll.user32.PostThreadMessageW(tid, _WM_RELOAD, 0, 0)
        return {"ok": True, "config": self.state()}

    def state(self) -> dict:
        """Estado actual para mostrar en la interfaz."""
        with self._lock:
            cfg = dict(self._current)
            cfg["errors"] = list(self._last_errors)
            cfg["active"] = dict(self._registered)
        return cfg

    # -- Interno ----------------------------------------------------------
    def _unregister_all(self, user32) -> None:
        for hid in list(self._registered):
            try:
                user32.UnregisterHotKey(None, hid)
            except Exception:
                pass
        self._registered.clear()

    def _register_all(self, user32) -> None:
        """(Re)registra según la config actual. Debe correr en el hilo dueño."""
        self._unregister_all(user32)
        errores: list[str] = []

        with self._lock:
            cfg = dict(self._current)

        if not cfg.get("enabled", True):
            self._last_errors = []
            self._log("Atajos globales DESACTIVADOS por configuración.")
            return

        for clave, hid, label in ACTIONS:
            combo = cfg.get(clave) or DEFAULTS[clave]
            parsed = parse_combo(combo)
            if parsed is None:
                errores.append(f"{label}: «{combo}» no es una combinación válida.")
                continue
            mods, vk = parsed
            if user32.RegisterHotKey(None, hid, mods, vk):
                self._registered[hid] = combo
            else:
                errores.append(
                    f"{label}: no se pudo registrar «{combo}» "
                    "(seguramente otra app ya lo usa)."
                )

        with self._lock:
            self._last_errors = errores

        for e in errores:
            self._log(e)
        if self._registered:
            activos = " | ".join(
                f"{combo} ({label})"
                for clave, hid, label in ACTIONS
                for combo in [self._registered.get(hid)]
                if combo
            )
            self._log(f"Activos: {activos}")

    def _dispatch(self, hotkey_id: int) -> None:
        for clave, hid, _label in ACTIONS:
            if hid == hotkey_id:
                fn = self._handlers.get(clave)
                if fn:
                    threading.Thread(target=fn, daemon=True).start()
                return

    def _run(self) -> None:
        import ctypes
        import ctypes.wintypes

        user32 = ctypes.windll.user32
        with self._lock:
            self._thread_id = ctypes.windll.kernel32.GetCurrentThreadId()

        try:
            self._register_all(user32)
        except Exception as e:
            self._log(f"Fallo al registrar: {e}")
        finally:
            self._started.set()

        msg = ctypes.wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            if msg.message == _WM_HOTKEY:
                self._dispatch(int(msg.wParam))
            elif msg.message == _WM_RELOAD:
                try:
                    self._register_all(user32)
                except Exception as e:
                    self._log(f"Fallo al recargar: {e}")


_manager: HotkeyManager | None = None


def init(handlers: dict, log=None) -> HotkeyManager:
    """Crea (una sola vez) y arranca el gestor global de atajos."""
    global _manager
    if _manager is None:
        _manager = HotkeyManager(handlers, log=log)
        _manager.start()
    return _manager


def get_manager() -> HotkeyManager | None:
    return _manager


def reload() -> dict:
    """Re-registra los atajos con la config guardada (llamar tras guardar)."""
    if _manager is None:
        return {"ok": False, "error": "Los atajos aún no están inicializados."}
    return _manager.reload()
