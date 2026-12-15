import time
import pyautogui
import pygetwindow as gw

# Con Bloq Mayús activo, pyautogui.write() escribe en mayúsculas (manda la tecla
# física, no el carácter). Importa para las URLs: un dominio en mayúsculas
# funciona, pero la ruta y los parámetros de búsqueda no.
try:
    from actions.keyboard_state import teclado_limpio as _teclado_limpio
except Exception:                                    # pragma: no cover
    from contextlib import contextmanager as _cm

    @_cm
    def _teclado_limpio(log=None):
        yield

# Las búsquedas llevan acentos y ñ ("qué año", "diseño gráfico"). pyautogui los
# descarta, así que se buscaba "qu ao". text_input manda el carácter real.
try:
    from actions.text_input import escribir as _escribir
except Exception:                                    # pragma: no cover
    def _escribir(texto, interval=0.025, enter_como_salto=True,
                  permitir_pegado=True, log=None, player=None):
        with _teclado_limpio(log):
            pyautogui.write(texto, interval=max(interval, 0.02))
        return True

# YouTube keyboard shortcuts
_YT_PLAY_PAUSE  = 'k'
_YT_FULLSCREEN  = 'f'
_YT_MUTE        = 'm'
_YT_NEXT_FRAME  = '.'
_YT_SEEK_FWD    = 'l'
_YT_SEEK_BACK   = 'j'

_BROWSER_KEYWORDS = ["Chrome", "Edge", "Firefox", "Brave", "Opera"]


def _find_browser_window(prefer_youtube=False, nombre=""):
    """Ventana de navegador más al frente (getAllWindows va en orden Z). Con nombre, solo de ese navegador."""
    claves = [nombre] if nombre else _BROWSER_KEYWORDS
    all_wins = [w for w in gw.getAllWindows() if w.title.strip()
                and any(kw.lower() in w.title.lower() for kw in claves)]
    if prefer_youtube:
        yt = [w for w in all_wins if "youtube" in w.title.lower()]
        if yt:
            return yt[0]
    return all_wins[0] if all_wins else None


def _get_media_info():
    """
    Detect what's currently playing by reading browser window titles.
    Returns a dict with 'title', 'source', 'window_title'.
    """
    all_wins = [w for w in gw.getAllWindows() if w.title.strip()]
    for w in all_wins:
        title_l = w.title.lower()
        is_browser = any(kw.lower() in title_l for kw in _BROWSER_KEYWORDS)
        if not is_browser:
            continue
        # YouTube: title format is "Video Title - YouTube"
        if "youtube" in title_l and " - youtube" in title_l:
            video_title = w.title.split(" - YouTube")[0].strip()
            # Strip browser name suffix if present (e.g. "- Brave")
            for kw in _BROWSER_KEYWORDS:
                if video_title.lower().endswith(f"- {kw.lower()}"):
                    video_title = video_title[:-(len(kw) + 2)].strip()
            return {"title": video_title, "source": "YouTube", "window": w}
        # Generic media page
        if any(s in title_l for s in ["twitch", "netflix", "disney", "hbo", "prime video", "spotify"]):
            return {"title": w.title, "source": "browser", "window": w}
    return None


def _focus_window(win):
    """Focus a window reliably."""
    try:
        if win.isMinimized:
            win.restore()
        win.activate()
        time.sleep(0.2)
    except Exception:
        pass


def browser_control(parameters: dict, player=None) -> str:
    """
    Controla el navegador activo del usuario (Chrome, Edge, Firefox, etc.) mediante simulación de teclado.
    """
    action = parameters.get("action", "").lower().strip()

    # ── Media controls ──────────────────────────────────────────────────────
    if action == "media_info":
        info = _get_media_info()
        if info:
            return f"Reproduciendo: '{info['title']}' en {info['source']}."
        return "No detecté ningún video reproduciéndose en el navegador."

    if action == "media_play_pause":
        info = _get_media_info()
        win = info["window"] if info else _find_browser_window(prefer_youtube=True)
        if not win:
            return "No encontré ningún navegador con video activo."
        _focus_window(win)
        # YouTube: 'k' is play/pause. Fallback: spacebar
        if info and info["source"] == "YouTube":
            pyautogui.press(_YT_PLAY_PAUSE)
        else:
            pyautogui.press('space')
        title = info["title"] if info else win.title
        return f"Play/Pause enviado — '{title}'."

    if action == "media_next":
        info = _get_media_info()
        win = info["window"] if info else _find_browser_window(prefer_youtube=True)
        if not win:
            return "No encontré ningún navegador con video activo."
        _focus_window(win)
        # YouTube: Shift+N = next video
        pyautogui.hotkey('shift', 'n')
        return "Siguiente video."

    if action == "media_prev":
        info = _get_media_info()
        win = info["window"] if info else _find_browser_window(prefer_youtube=True)
        if not win:
            return "No encontré ningún navegador con video activo."
        _focus_window(win)
        # YouTube: Shift+P = previous video
        pyautogui.hotkey('shift', 'p')
        return "Video anterior."

    if action == "media_fullscreen":
        info = _get_media_info()
        win = info["window"] if info else _find_browser_window(prefer_youtube=True)
        if not win:
            return "No encontré ningún navegador con video activo."
        _focus_window(win)
        pyautogui.press(_YT_FULLSCREEN)
        return "Pantalla completa activada."

    if action == "media_mute":
        info = _get_media_info()
        win = info["window"] if info else _find_browser_window(prefer_youtube=True)
        if not win:
            return "No encontré ningún navegador con video activo."
        _focus_window(win)
        pyautogui.press(_YT_MUTE)
        return "Audio del video silenciado."

    # ── Navigation controls ──────────────────────────────────────────────────
    nombre = (parameters.get("browser") or "").strip().lower().replace("google ", "").replace("microsoft ", "")
    target_window = _find_browser_window(nombre=nombre)
    if not target_window and nombre:
        # El navegador pedido no está abierto: se abre ese (no otro) y se espera su ventana.
        try:
            from actions.open_app import open_app
            open_app({"app_name": nombre})
        except Exception:
            pass
        for _ in range(30):
            time.sleep(0.2)
            target_window = _find_browser_window(nombre=nombre)
            if target_window:
                time.sleep(0.4)
                break
    if not target_window:
        return "No se encontró ningún navegador (Chrome, Edge, Firefox, etc.) abierto en la pantalla."

    try:
        _focus_window(target_window)

        if action == "go_to":
            url = parameters.get("url", "")
            if not url:
                return "Error: Falta la URL."
            pyautogui.hotkey('ctrl', 't')     # pestaña nueva: nunca pisar la que el usuario tiene abierta (ChatGPT, Notion…)
            time.sleep(0.35)
            _escribir(url, enter_como_salto=False)
            pyautogui.press('enter')
            return f"Abrí {url} en una pestaña nueva."

        elif action == "search":
            query = parameters.get("query", "")
            if not query:
                return "Error: Falta la búsqueda (query)."
            pyautogui.hotkey('ctrl', 't')     # pestaña nueva: nunca pisar la que el usuario tiene abierta (ChatGPT, Notion…)
            time.sleep(0.35)
            _escribir(query, enter_como_salto=False)
            pyautogui.press('enter')
            return f"Busqué '{query}' en una pestaña nueva de '{target_window.title}'."

        elif action == "new_tab":
            url = parameters.get("url", "")
            pyautogui.hotkey('ctrl', 't')
            time.sleep(0.3)
            if url:
                _escribir(url, enter_como_salto=False)
                pyautogui.press('enter')
                return f"Nueva pestaña abierta y navegando a {url}."
            return "Nueva pestaña abierta."

        elif action == "close_tab":
            pyautogui.hotkey('ctrl', 'w')
            return "Pestaña actual cerrada."

        elif action == "scroll":
            # Antes solo se pulsaba pgdn/pgup una vez y se ignoraba la cantidad,
            # así que "baja un poco" y "baja hasta el final" hacían lo mismo.
            direction = (parameters.get("direction") or "down").lower().strip()
            equivalencias = {
                "abajo": "down", "arriba": "up",
                "final": "end", "fondo": "end", "bottom": "end",
                "inicio": "home", "principio": "home", "top": "home",
            }
            direction = equivalencias.get(direction, direction)
            try:
                cantidad = int(parameters.get("amount") or 5)
            except (TypeError, ValueError):
                cantidad = 5
            cantidad = max(1, min(cantidad, 30))

            if direction == "end":
                pyautogui.press("end")
                return "Scroll hasta el final de la página."
            if direction == "home":
                pyautogui.press("home")
                return "Scroll hasta el principio de la página."

            # Rueda del ratón sobre el centro de la ventana del navegador: así
            # el scroll cae dentro de la página y no en la barra lateral.
            try:
                cx = target_window.left + target_window.width // 2
                cy = target_window.top + target_window.height // 2
                previa = pyautogui.position()
                pyautogui.moveTo(cx, cy)
                time.sleep(0.05)
                clicks = 120 * cantidad
                pyautogui.scroll(clicks if direction == "up" else -clicks)
                pyautogui.moveTo(previa[0], previa[1])
            except Exception:
                pyautogui.press('pgdn' if direction == "down" else 'pgup')
            return f"Scroll hacia {'arriba' if direction == 'up' else 'abajo'}."

        else:
            return f"Acción '{action}' no reconocida."

    except Exception as e:
        return f"Error al controlar el navegador: {str(e)}"
