"""computer_control.py — Direct computer control via pyautogui."""
import time

try:
    import pyautogui
    pyautogui.FAILSAFE = False
    pyautogui.PAUSE = 0.05
except ImportError:
    pyautogui = None

# Bloq Mayús / Bloq Num: pyautogui manda la tecla física, no el carácter, así
# que con Bloq Mayús activo el texto sale en mayúsculas. Se apaga al teclear y
# se devuelve como estaba.
try:
    from actions.keyboard_state import (
        caps_activo as _caps_activo,
        num_activo as _num_activo,
        set_caps as _set_caps,
        set_num as _set_num,
        teclado_limpio as _teclado_limpio,
    )
except Exception:                                    # pragma: no cover
    from contextlib import contextmanager as _cm

    @_cm
    def _teclado_limpio(log=None):
        yield

    def _caps_activo():
        return None

    def _num_activo():
        return None

    def _set_caps(v):
        return False

    def _set_num(v):
        return False

# Escritura de texto fiable. pyautogui.write() descarta en silencio todo lo que
# no es ASCII: "reunión" salía "reunin", "año" salía "ao". text_input manda el
# carácter real por SendInput.
try:
    from actions.text_input import escribir as _escribir
except Exception:                                    # pragma: no cover
    def _escribir(texto, interval=0.025, enter_como_salto=True,
                  permitir_pegado=True, log=None, player=None):
        with _teclado_limpio(log):
            pyautogui.write(texto, interval=max(interval, 0.02))
        return True


# Clases de ventana que son una CONSOLA. En una consola, Ctrl+A no es
# "seleccionar todo": el terminal lo interpreta como el carácter de control
# 0x01 y lo imprime literalmente como "^A" delante de lo que se escriba después.
# De ahí salían las palomitas raras al principio del texto.
_CLASES_CONSOLA = {
    "ConsoleWindowClass",       # conhost (cmd.exe, powershell.exe clásicos)
    "CASCADIA_HOSTING_WINDOW_CLASS",   # Windows Terminal
    "PseudoConsoleWindow",
    "mintty",                   # Git Bash
    "VirtualConsoleClass",      # ConEmu / Cmder
}


def _clase_ventana(hwnd) -> str:
    """Nombre de clase Win32 de una ventana ('' si no se puede leer)."""
    try:
        import ctypes

        buf = ctypes.create_unicode_buffer(256)
        ctypes.windll.user32.GetClassNameW(hwnd, buf, 256)
        return buf.value or ""
    except Exception:
        return ""


def _es_consola(hwnd=None) -> bool:
    """¿La ventana con el foco (o la indicada) es una consola?

    Se consulta para NO mandar Ctrl+A antes de escribir: en un terminal eso no
    borra nada y además ensucia la línea con un '^A'.
    """
    try:
        import ctypes

        h = hwnd or ctypes.windll.user32.GetForegroundWindow()
        if not h:
            return False
        clase = _clase_ventana(h)
        return any(c.lower() in clase.lower() for c in _CLASES_CONSOLA) if clase else False
    except Exception:
        return False


def _ventana_del_usuario(hint_hwnd=None):
    """Devuelve (hwnd, rect) de la ventana que el usuario estaba usando.

    Al hablarle a VIERNES, la ventana enfocada puede ser la suya, así que un
    scroll "a ciegas" no llegaba a la página del usuario. Se usa el hwnd que
    VIERNES guarda justo antes de procesar (hint_hwnd) y, si no hay, se busca la
    ventana visible más grande que no sea VIERNES.
    """
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32

        def rect_de(h):
            r = wintypes.RECT()
            user32.GetWindowRect(h, ctypes.byref(r))
            return r

        def titulo_de(h):
            n = user32.GetWindowTextLengthW(h)
            if not n:
                return ""
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(h, buf, n + 1)
            return buf.value

        def es_fantasma(h):
            """Ventana que el sistema marca visible pero no dibuja nada."""
            try:
                c = ctypes.c_int(0)
                ctypes.windll.dwmapi.DwmGetWindowAttribute(
                    h, 14, ctypes.byref(c), ctypes.sizeof(c)
                )
                return c.value != 0
            except Exception:
                return False

        mi_pid = ctypes.windll.kernel32.GetCurrentProcessId()

        def es_de_jarvis(h):
            """¿La ventana pertenece a ESTE proceso (VIERNES)?

            Se compara el PID en vez del título: filtrar por la palabra "jarvis"
            descartaba ventanas del usuario como una pestaña de YouTube titulada
            "Jarvis_HRZ - YouTube".
            """
            try:
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
                return pid.value == mi_pid
            except Exception:
                return False

        # 1) El hwnd que nos pasa VIERNES (la ventana previa del usuario).
        if hint_hwnd and user32.IsWindow(hint_hwnd) and not es_fantasma(hint_hwnd):
            if user32.IsIconic(hint_hwnd):
                user32.ShowWindow(hint_hwnd, 9)   # SW_RESTORE
            return hint_hwnd, rect_de(hint_hwnd)

        # 2) La ventana en primer plano, si es una ventana real del usuario.
        #    Si no lo es (VIERNES, el escritorio o una ventana fantasma), NO se
        #    devuelve nada aquí: se sigue al paso 3 en vez de fallar.
        hwnd = user32.GetForegroundWindow()
        if hwnd and not es_fantasma(hwnd) and not es_de_jarvis(hwnd):
            tl = titulo_de(hwnd).lower().strip()
            malas = ("entrada de windows", "input experience", "program manager")
            if tl and not any(x in tl for x in malas):
                return hwnd, rect_de(hwnd)

        # 3) Última opción: la ventana visible más grande que no sea VIERNES ni
        # una ventana fantasma del sistema (existen "visibles" pero sin nada que
        # mostrar, y el scroll caía ahí sin efecto).
        candidatos = []
        # "Program Manager" es el escritorio: existe siempre y a pantalla
        # completa, así que ganaba por tamaño y el scroll se perdía ahí.
        # OJO: no se puede descartar por la palabra "jarvis" a secas, porque una
        # pestaña del navegador puede llamarse "Jarvis_HRZ - YouTube" y era una
        # ventana legítima del usuario que quedaba excluida.
        IGNORAR = (
            "experiencia de entrada de windows", "windows input experience",
            "program manager", "nvidia geforce overlay", "shell handwriting canvas",
            "shell input", "microsoft text input", "windows shell experience",
        )

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb(h, _):
            if not user32.IsWindowVisible(h) or user32.IsIconic(h):
                return True
            n = user32.GetWindowTextLengthW(h)
            if not n:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(h, buf, n + 1)
            t = buf.value
            tl = t.lower()
            if not t.strip() or any(x in tl for x in IGNORAR) or es_de_jarvis(h):
                return True
            # Descartar ventanas "cloaked": el sistema las marca visibles pero no
            # se dibujan (es lo que hacía que el scroll no llegara a la página).
            try:
                cloaked = ctypes.c_int(0)
                ctypes.windll.dwmapi.DwmGetWindowAttribute(
                    h, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
                )  # 14 = DWMWA_CLOAKED
                if cloaked.value != 0:
                    return True
            except Exception:
                pass
            r = rect_de(h)
            area = (r.right - r.left) * (r.bottom - r.top)
            if area > 60000:
                candidatos.append((area, h, r))
            return True

        user32.EnumWindows(cb, 0)
        if candidatos:
            candidatos.sort(reverse=True)
            _, h, r = candidatos[0]
            return h, r
    except Exception:
        pass
    return None, None


def _hacer_scroll(direction: str, amount=None, hint_hwnd=None) -> str:
    """Hace scroll en la ventana del usuario, no en la de VIERNES.

    Antes se llamaba a pyautogui.scroll() directamente, y la rueda del ratón va
    a la ventana que está BAJO EL CURSOR. Si el cursor estaba sobre VIERNES (o
    fuera de la página), la página del usuario no se movía y parecía que el
    scroll no funcionaba. Ahora se enfoca la ventana correcta, se coloca el
    cursor en su centro y se usa la rueda; si eso no basta, se recurre a las
    teclas de página, que actúan sobre la ventana enfocada.
    """
    direction = (direction or "down").lower().strip()
    equivalencias = {
        "abajo": "down", "arriba": "up",
        "izquierda": "left", "derecha": "right",
        "bottom": "end", "top": "home",
        "final": "end", "inicio": "home", "principio": "home",
    }
    direction = equivalencias.get(direction, direction)

    try:
        cantidad = int(amount) if amount is not None else 5
    except (TypeError, ValueError):
        cantidad = 5
    cantidad = max(1, min(cantidad, 30))

    hwnd, rect = _ventana_del_usuario(hint_hwnd)

    # Enfocar la ventana del usuario y poner el cursor sobre ella: sin esto la
    # rueda del ratón se la queda la ventana que esté debajo del puntero.
    pos_previa = None
    if hwnd and rect:
        try:
            import ctypes
            user32 = ctypes.windll.user32
            user32.SetForegroundWindow(hwnd)
            time.sleep(0.12)
            cx = (rect.left + rect.right) // 2
            cy = (rect.top + rect.bottom) // 2
            pos_previa = pyautogui.position()
            pyautogui.moveTo(cx, cy)
            time.sleep(0.05)
        except Exception:
            pos_previa = None

    try:
        if direction in ("home", "end"):
            pyautogui.press(direction)
            hecho = "al principio" if direction == "home" else "al final"
        elif direction in ("left", "right"):
            # Scroll horizontal: la rueda horizontal no está en todas partes,
            # así que se usan las flechas, que funcionan en cualquier página.
            for _ in range(cantidad * 3):
                pyautogui.press("right" if direction == "right" else "left")
            hecho = f"hacia la {'derecha' if direction == 'right' else 'izquierda'}"
        elif direction == "page_down" or direction == "page_up":
            pyautogui.press("pgdn" if direction == "page_down" else "pgup")
            hecho = "una página " + ("abajo" if direction == "page_down" else "arriba")
        else:
            # Vertical: rueda del ratón (respeta el elemento bajo el cursor) y
            # además una pulsación de página como refuerzo si no hubo efecto.
            clicks = 120 * cantidad
            pyautogui.scroll(clicks if direction == "up" else -clicks)
            hecho = "arriba" if direction == "up" else "abajo"
    finally:
        # Devolver el cursor donde estaba para no molestar al usuario.
        if pos_previa is not None:
            try:
                pyautogui.moveTo(pos_previa[0], pos_previa[1])
            except Exception:
                pass

    return f"Scroll {hecho}."


def computer_control(parameters: dict, response=None, player=None, hint_hwnd=None) -> str:
    """Direct computer control: type, click, hotkeys, scroll, move, screenshot, etc."""
    if pyautogui is None:
        return "pyautogui not available."

    action = (parameters.get("action") or "").lower().strip()
    if hint_hwnd is not None and not parameters.get("hint_hwnd"):
        parameters = {**parameters, "hint_hwnd": hint_hwnd}

    # ---- type ----
    if action in ("type", "smart_type"):
        text = parameters.get("text", "")
        if not text:
            return "No text provided."
        clear_first = parameters.get("clear_first", True)
        # En una CONSOLA nunca se limpia con Ctrl+A. El terminal no tiene
        # "seleccionar todo": recibe el control 0x01 y lo escribe como '^A'
        # justo delante del texto, así que la entrada llegaba corrupta al
        # programa que estaba esperando datos (se veía "^Areconocer").
        # Para borrar una línea en consola lo correcto es Ctrl+U / Esc.
        en_consola = _es_consola(parameters.get("hint_hwnd"))
        if clear_first and not en_consola:
            from actions.text_input import campo_corto
            if campo_corto():   # nunca en el cuerpo de un documento: Ctrl+A + escribir lo borraba entero
                pyautogui.hotkey("ctrl", "a")
                time.sleep(0.05)
        elif clear_first and en_consola:
            # Vaciar la línea actual sin insertar caracteres de control.
            # Esc limpia la línea en conhost; Ctrl+U hace lo mismo en shells
            # tipo readline (Git Bash). Si la línea ya está vacía, no hacen nada.
            try:
                pyautogui.press("escape")
                time.sleep(0.03)
            except Exception:
                pass
        # Se escribe con SendInput/Unicode: manda el carácter, no la tecla, así
        # que las tildes y la ñ salen bien y no le afecta el Bloq Mayús.
        # En consola los saltos de línea sí son Enter de verdad (son comandos);
        # en un campo de texto se usa Shift+Enter para no enviar a medias.
        _escribir(
            text,
            interval=float(parameters.get("interval") or 0.025),
            enter_como_salto=not en_consola,
            log=player.write_log if player else None,
            player=player,
        )
        return f"Typed: {text[:60]}"

    # ---- caps_lock / num_lock ----
    # Control explícito de los bloqueos, para cuando VIERNES necesita mayúsculas
    # sostenidas o el usuario le pide apagar el Bloq Mayús.
    elif action in ("caps_lock", "capslock", "num_lock", "numlock"):
        es_caps = action in ("caps_lock", "capslock")
        nombre = "Bloq Mayús" if es_caps else "Bloq Num"
        leer = _caps_activo if es_caps else _num_activo
        poner = _set_caps if es_caps else _set_num

        estado = leer()
        if estado is None:
            return f"No pude consultar el estado de {nombre} en este sistema."

        pedido = (parameters.get("state") or parameters.get("text") or "").lower().strip()
        if pedido in ("on", "activar", "encender", "true", "1", "si", "sí"):
            objetivo = True
        elif pedido in ("off", "desactivar", "apagar", "false", "0", "no"):
            objetivo = False
        elif pedido in ("status", "estado", "check", "consultar"):
            return f"{nombre} está {'activado' if estado else 'desactivado'}."
        else:
            objetivo = not estado          # sin indicación: conmutar

        if estado == objetivo:
            return f"{nombre} ya estaba {'activado' if objetivo else 'desactivado'}."
        if poner(objetivo):
            return f"{nombre} {'activado' if objetivo else 'desactivado'}."
        return f"No pude cambiar {nombre}."

    # ---- press single key ----
    elif action == "press":
        key = parameters.get("key", "")
        if not key:
            return "No key provided."
        pyautogui.press(key)
        return f"Pressed '{key}'."

    # ---- hotkey / key combo ----
    elif action == "hotkey":
        keys = parameters.get("keys", "")
        if not keys:
            return "No keys provided."
        parts = [k.strip() for k in keys.replace("+", " ").split()]
        pyautogui.hotkey(*parts)
        return f"Hotkey '{keys}' sent."

    # ---- click ----
    elif action in ("click", "left_click"):
        x = parameters.get("x")
        y = parameters.get("y")
        if x is not None and y is not None:
            pyautogui.click(int(x), int(y))
            return f"Clicked at ({x}, {y})."
        pyautogui.click()
        return "Clicked at current position."

    elif action == "double_click":
        x = parameters.get("x")
        y = parameters.get("y")
        if x is not None and y is not None:
            pyautogui.doubleClick(int(x), int(y))
        else:
            pyautogui.doubleClick()
        return "Double-clicked."

    elif action == "right_click":
        x = parameters.get("x")
        y = parameters.get("y")
        if x is not None and y is not None:
            pyautogui.rightClick(int(x), int(y))
        else:
            pyautogui.rightClick()
        return "Right-clicked."

    # ---- scroll ----
    elif action == "scroll":
        direction = (parameters.get("direction") or "down").lower()
        amount = parameters.get("amount")
        return _hacer_scroll(direction, amount, parameters.get("hint_hwnd"))

    # ---- move mouse ----
    elif action == "move":
        x = parameters.get("x")
        y = parameters.get("y")
        if x is None or y is None:
            return "x and y required for move."
        pyautogui.moveTo(int(x), int(y), duration=0.2)
        return f"Mouse moved to ({x}, {y})."

    # ---- copy / paste ----
    elif action == "copy":
        pyautogui.hotkey("ctrl", "c")
        return "Copied."

    elif action == "paste":
        text = parameters.get("text")
        if text:
            import pyperclip
            pyperclip.copy(text)
        pyautogui.hotkey("ctrl", "v")
        return "Pasted."

    # ---- screenshot ----
    elif action == "screenshot":
        path = parameters.get("path") or "screenshot.png"
        img = pyautogui.screenshot()
        img.save(path)
        return f"Screenshot saved to {path}."

    # ---- wait ----
    elif action == "wait":
        seconds = float(parameters.get("seconds") or 1)
        time.sleep(seconds)
        return f"Waited {seconds}s."

    # ---- clear field ----
    elif action == "clear_field":
        pyautogui.hotkey("ctrl", "a")
        time.sleep(0.05)
        pyautogui.press("delete")
        return "Field cleared."

    # ---- focus window ----
    elif action == "focus_window":
        title = parameters.get("title", "")
        if not title:
            return "No window title provided."
        try:
            import pygetwindow as gw
            wins = gw.getWindowsWithTitle(title)
            if not wins:
                return f"Window '{title}' not found."
            w = wins[0]
            if w.isMinimized:
                w.restore()
            w.activate()
            return f"Focused '{w.title}'."
        except Exception as e:
            return f"Failed to focus window: {e}"

    # ---- screen_find / screen_click (basic fallback without vision) ----
    elif action in ("screen_find", "screen_click"):
        return "screen_find requires vision module. Use visual_click instead."

    # ---- random_data / user_data ----
    elif action == "random_data":
        import random, string
        dtype = (parameters.get("type") or "text").lower()
        if dtype == "email":
            name = "".join(random.choices(string.ascii_lowercase, k=7))
            return f"{name}@example.com"
        elif dtype == "phone":
            return f"+1{''.join(random.choices(string.digits, k=10))}"
        elif dtype == "number":
            return str(random.randint(1000, 9999))
        else:
            return "".join(random.choices(string.ascii_letters, k=10))

    elif action == "user_data":
        field = (parameters.get("field") or "").lower()
        try:
            import json
            from pathlib import Path
            profile = json.loads((Path(__file__).parent.parent / "config" / "user_profile.json").read_text(encoding="utf-8"))
            return str(profile.get(field, f"Field '{field}' not found."))
        except Exception as e:
            return f"Could not read user profile: {e}"

    return f"Unknown action '{action}'."


# Keep backward compat — computer_settings still callable from old code
def computer_settings(parameters: dict, response=None, player=None) -> str:
    """Legacy wrapper — routes volume/window actions."""
    action = (parameters.get("action") or "").lower()

    if action == "volume":
        value = parameters.get("value", "")
        try:
            if str(value).isdigit():
                target = int(value)
                try:
                    from ctypes import cast, POINTER
                    from comtypes import CoInitialize, CoUninitialize
                    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
                    CoInitialize()
                    devices = AudioUtilities.GetSpeakers()
                    interface = devices.Activate(IAudioEndpointVolume._iid_, 1, None)
                    volume_ctrl = cast(interface, POINTER(IAudioEndpointVolume))
                    volume_ctrl.SetMasterVolumeLevelScalar(max(0.0, min(1.0, target / 100.0)), None)
                    CoUninitialize()
                    return f"Volume set to {target}%."
                except Exception as e:
                    return f"Could not set volume: {e}"
            else:
                import pyautogui as _pg
                v = value.lower()
                if "up" in v or "subir" in v:
                    _pg.press("volumeup", presses=5); return "Volume increased."
                elif "down" in v or "bajar" in v:
                    _pg.press("volumedown", presses=5); return "Volume decreased."
                elif "mute" in v or "silenciar" in v:
                    _pg.press("volumemute"); return "Muted."
                return f"Unknown volume value: {value}"
        except Exception as e:
            return f"Volume error: {e}"

    return f"Settings action '{action}' not supported."
