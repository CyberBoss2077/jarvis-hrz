"""visual_click.py - Click on screen elements using UI Automation + Vision fallback.

Strategy (in order of reliability):
1. Windows UI Automation (pywinauto/uiautomation) — pixel-perfect, instant.
2. Vision model with normalized coordinates (0-1000 scale) + grid refinement.
3. Multi-pass zoom: full screen → quadrant → precise crop.

The key insight: asking an AI for exact pixel coords on a 1920x1080 image is
inherently imprecise. Instead we:
- Ask for coords on a 0-1000 normalized scale (easier for the model)
- Do a coarse pass then a fine pass (zoom into predicted area)
- Use UI Automation first when possible (100% accurate)
"""
from __future__ import annotations

import json
import urllib.request
import base64
import io
import re
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _api_file() -> Path:
    """Ruta canónica de api_keys.json (válida también empaquetado)."""
    try:
        from config.paths import api_keys_path
        return api_keys_path()
    except Exception:
        return BASE_DIR / "config" / "api_keys.json"


_OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
_MODEL = "google/gemini-2.5-flash"


def _get_api_key() -> str:
    try:
        from config.api_pool import get_active_key
        clave = get_active_key("openrouter")
        if clave:
            return clave
    except Exception:
        pass
    try:
        return json.loads(_api_file().read_text(encoding="utf-8")).get("openrouter_api_key", "")
    except Exception:
        return ""


# ─────────────────── Strategy 1: UI Automation ───────────────────────

def _try_ui_automation(description: str) -> tuple[int, int] | None:
    """Try to find and click element using Windows UI Automation tree.
    
    This is pixel-perfect because it reads the actual UI element bounds
    from the accessibility tree. Works for buttons, links, text fields,
    tabs, menu items, etc.
    """
    try:
        import uiautomation as auto  # type: ignore
    except ImportError:
        return None

    desc_lower = description.lower().strip()
    
    # Get the foreground window — search there first (most relevant)
    try:
        fw = auto.GetForegroundControl()
    except Exception:
        fw = None

    # Try exact name match in foreground window
    if fw:
        try:
            el = fw.Control(searchDepth=8, Name=description)
            if el.Exists(maxSearchSeconds=1.0):
                rect = el.BoundingRectangle
                if rect.width() > 0 and rect.height() > 0:
                    cx = rect.left + rect.width() // 2
                    cy = rect.top + rect.height() // 2
                    return (cx, cy)
        except Exception:
            pass

    # Try partial/fuzzy match by walking visible controls in foreground
    if fw:
        found = _search_tree_smart(fw, desc_lower, depth=0, max_depth=6)
        if found:
            return found

    # Desktop-level search (taskbar, system tray) only when asked for or nothing is in front:
    # otherwise a page button can land on the tray (e.g. the "ESP" language indicator).
    if fw and not re.search(r"barra de tareas|bandeja|taskbar|tray|escritorio|desktop|inicio|start", desc_lower):
        return None
    try:
        root = auto.GetRootControl()
        found = _search_tree_smart(root, desc_lower, depth=0, max_depth=4)
        if found:
            return found
    except Exception:
        pass

    return None


def _search_tree_smart(control, needle: str, depth: int, max_depth: int) -> tuple[int, int] | None:
    """DFS search of UI tree. Prefers smaller/more specific elements (buttons, links)."""
    if depth > max_depth:
        return None
    try:
        import uiautomation as auto  # type: ignore
    except ImportError:
        return None

    best = None
    best_area = float("inf")

    def _check(ctrl):
        nonlocal best, best_area
        try:
            name = (ctrl.Name or "").lower()
            if not name:
                return
            # Match: needle in name or name in needle
            if needle not in name and (len(name) < 4 or name not in needle):  # short names ("es", "x") match almost anything
                return
            rect = ctrl.BoundingRectangle
            w = rect.width()
            h = rect.height()
            if w < 3 or h < 3 or w > 1900 or h > 1060:
                return  # Skip invisible or full-screen elements
            area = w * h
            # Prefer smaller elements (more specific match)
            if area < best_area:
                best = (rect.left + w // 2, rect.top + h // 2)
                best_area = area
        except Exception:
            pass

    def _walk(ctrl, d):
        if d > max_depth:
            return
        _check(ctrl)
        try:
            children = ctrl.GetChildren()
            for child in children[:60]:
                _walk(child, d + 1)
        except Exception:
            pass

    _walk(control, depth)
    return best


# ─────────────────── Strategy 2: Vision with normalized coords ───────

def _capture_screen():
    """Capture primary monitor. Returns (PIL Image, width, height)."""
    from PIL import Image
    try:
        from mss import MSS
    except ImportError:
        from mss import mss as MSS
    with MSS() as sct:
        mon = sct.monitors[1]
        raw = sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        return img, raw.size[0], raw.size[1]


def _img_to_b64(img, fmt="JPEG", quality=90) -> str:
    buf = io.BytesIO()
    if fmt == "JPEG":
        img.save(buf, format="JPEG", quality=quality, optimize=True)
    else:
        img.save(buf, format="PNG", optimize=True)
    return base64.b64encode(buf.getvalue()).decode("utf-8")


def _ask_coords_normalized(api_key: str, img_b64: str, description: str, fmt: str = "jpeg") -> tuple[float, float] | None:
    """Ask vision model for element position using Gemini's NATIVE bounding box format.
    
    Gemini was trained to output bounding boxes as [ymin, xmin, ymax, xmax] with
    coordinates normalized to 0-1000. Using this native format is MUCH more accurate
    than asking for arbitrary [X, Y] coordinates.
    """
    prompt = (
        "You are a precise UI element locator for a Windows 11 desktop.\n"
        "Return a bounding box for the UI element described below.\n\n"
        f"Element to find: '{description}'\n\n"
        "IMPORTANT RULES:\n"
        "- Output the bounding box as [ymin, xmin, ymax, xmax] with integers 0-1000.\n"
        "- Origin (0,0) is top-left. x goes right, y goes down. (1000,1000) is bottom-right.\n"
        "- The bounding box should TIGHTLY wrap the element (button, icon, link, tab, etc).\n"
        "- Look carefully at the ENTIRE screen including taskbar, system tray, browser tabs, sidebar icons.\n"
        "- If the element is not visible, output [].\n"
        "- Output ONLY the JSON array. Example: [120, 450, 155, 520]"
    )

    payload = {
        "model": _MODEL,
        "max_tokens": 30,
        "temperature": 0,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/{fmt};base64,{img_b64}"}}
            ]
        }]
    }

    headers = {
        "Authorization": f"Bearer {api_key}",
        "HTTP-Referer": "https://github.com/jarvis-beta",
        "X-Title": "VIERNES Visual Click",
        "Content-Type": "application/json",
    }

    # GEMINI PRIMERO. El formato de caja [ymin,xmin,ymax,xmax] normalizado a
    # 0-1000 que pide el prompt es justo el nativo de Gemini, así que pedírselo
    # directo es más preciso y además gratis. Antes esto iba por OpenRouter
    # pidiendo "google/gemini-2.5-flash": el mismo modelo, con intermediario y
    # cobrando, y sin saldo la herramienta quedaba inutilizable.
    raw = ""
    try:
        from core.gemini_client import generar
        raw = generar(
            prompt,
            imagen=base64.b64decode(img_b64),
            mime=f"image/{'jpeg' if fmt.lower() in ('jpeg', 'jpg') else 'png'}",
            para_vision=True,
        ).strip()
    except Exception as e:
        print(f"[VISUAL_CLICK] Gemini falló: {e}")
    if not raw:     # Gemini es el más preciso con este formato de caja; los demás, solo de respaldo
        try:
            from core.proveedores import vision
            raw = vision(prompt, base64.b64decode(img_b64), f"image/{'jpeg' if fmt.lower() in ('jpeg', 'jpg') else 'png'}",
                         max_tokens=30).strip()
        except Exception as e:
            print(f"[VISUAL_CLICK] proveedores fallaron: {e}")

    if not raw and api_key:
        req = urllib.request.Request(
            _OPENROUTER_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                raw = data["choices"][0]["message"]["content"].strip()
        except Exception:
            return None
    if not raw:
        return None

    # Parse [ymin, xmin, ymax, xmax] format
    m = re.search(r"\[\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\]", raw)
    if m:
        ymin = int(m.group(1))
        xmin = int(m.group(2))
        ymax = int(m.group(3))
        xmax = int(m.group(4))
        if ymin == 0 and xmin == 0 and ymax == 0 and xmax == 0:
            return None
        # Center of bounding box, normalized to 0.0-1.0
        cx = ((xmin + xmax) / 2.0) / 1000.0
        cy = ((ymin + ymax) / 2.0) / 1000.0
        return (cx, cy)
    
    # Fallback: try [x, y] format (2 numbers)
    m2 = re.search(r"\[\s*(\d+)\s*,\s*(\d+)\s*\]", raw)
    if m2:
        v1, v2 = int(m2.group(1)), int(m2.group(2))
        if v1 == 0 and v2 == 0:
            return None
        # Assume [y, x] since that's Gemini's native order
        return (v2 / 1000.0, v1 / 1000.0)
    
    if "[]" in raw:
        return None
    return None


def _refine_with_crop(api_key: str, img, cx_frac: float, cy_frac: float, description: str) -> tuple[float, float]:
    """Zoom into predicted area and ask again for more precise coords.
    
    Takes a crop of ~25% of the screen centered on the predicted point,
    sends it as PNG (lossless), and asks for refined bounding box.
    Returns refined (cx_frac, cy_frac) in full-image coordinates.
    """
    w, h = img.size
    # Crop radius: 12.5% of each dimension (total 25% visible)
    rx = int(w * 0.125)
    ry = int(h * 0.125)
    
    # Center of crop in pixels
    cx_px = int(cx_frac * w)
    cy_px = int(cy_frac * h)
    
    # Crop bounds (clamped)
    x1 = max(0, cx_px - rx)
    y1 = max(0, cy_px - ry)
    x2 = min(w, cx_px + rx)
    y2 = min(h, cy_px + ry)
    
    crop = img.crop((x1, y1, x2, y2))
    crop_w, crop_h = crop.size
    
    if crop_w < 80 or crop_h < 80:
        return (cx_frac, cy_frac)
    
    # Upscale crop to make elements more visible to the model
    from PIL import Image
    if crop_w < 400 or crop_h < 400:
        scale = max(400 / crop_w, 400 / crop_h)
        new_size = (int(crop_w * scale), int(crop_h * scale))
        crop = crop.resize(new_size, Image.Resampling.LANCZOS)
    
    crop_b64 = _img_to_b64(crop, fmt="PNG")
    result = _ask_coords_normalized(api_key, crop_b64, description, fmt="png")
    
    if result:
        # Convert crop-relative coords back to full-image coords
        ref_x_frac, ref_y_frac = result
        # Position within crop in pixels (using original crop size, not upscaled)
        ref_x_px = ref_x_frac * (x2 - x1)
        ref_y_px = ref_y_frac * (y2 - y1)
        # Convert to full image pixels
        full_x_px = x1 + ref_x_px
        full_y_px = y1 + ref_y_px
        # Back to fraction
        return (full_x_px / w, full_y_px / h)
    
    return (cx_frac, cy_frac)


# ─────────────────── Main entry point ────────────────────────────────

def visual_click(parameters: dict, player=None) -> str:
    """Click on a screen element described in natural language."""
    element_desc = (parameters or {}).get("element_description", "").strip()
    if not element_desc:
        return "Error: No se especificó el elemento a cliquear."

    try:
        import pyautogui
    except ImportError:
        return "Error: pyautogui no está instalado."

    def _log(msg: str):
        if player and hasattr(player, "write_log"):
            try:
                player.write_log(msg)
            except Exception:
                pass

    _log(f"👁 Buscando: '{element_desc}'...")

    # ── Strategy 1: UI Automation (pixel-perfect) ──
    coords = _try_ui_automation(element_desc)
    if coords:
        x, y = coords
        # Clamp to screen
        sw, sh = pyautogui.size()
        x = max(0, min(x, sw - 1))
        y = max(0, min(y, sh - 1))
        pyautogui.moveTo(x, y, duration=0.25)
        time.sleep(0.05)
        pyautogui.click()
        _log(f"🖱 [UIAutomation] Clic en '{element_desc}' → ({x}, {y})")
        return f"Clic visual ejecutado en '{element_desc}' (coordenadas reales: X={x}, Y={y})."

    # ── Strategy 2: Vision model (coarse + refined) ──
    # Ya no se exige clave de OpenRouter: la vía principal es Gemini y OpenRouter
    # es solo respaldo. Antes, sin esa clave, el clic visual devolvía un error y
    # se cortaba aquí aunque hubiera una clave de Gemini válida configurada.
    api_key = _get_api_key()

    try:
        from PIL import Image
    except ImportError:
        return "Error: Pillow no está instalado."

    try:
        img, phys_w, phys_h = _capture_screen()
    except Exception as e:
        return f"Error al capturar pantalla: {e}"

    # Get logical screen size for pyautogui
    log_w, log_h = pyautogui.size()

    # Send image (full res if 1080p, downscale if larger)
    send_img = img
    if phys_w > 1920:
        send_img = img.copy()
        send_img.thumbnail((1920, 1080), Image.Resampling.LANCZOS)

    img_b64 = _img_to_b64(send_img, fmt="JPEG", quality=90)

    # Coarse pass
    result = _ask_coords_normalized(api_key, img_b64, element_desc, fmt="jpeg")
    if result is None:
        return f"No encontré '{element_desc}' en la pantalla."

    cx_frac, cy_frac = result

    # Refinement pass (zoom into area)
    cx_frac, cy_frac = _refine_with_crop(api_key, send_img, cx_frac, cy_frac, element_desc)

    # Convert normalized coords to logical screen pixels
    click_x = int(cx_frac * log_w)
    click_y = int(cy_frac * log_h)

    # Clamp
    click_x = max(0, min(click_x, log_w - 1))
    click_y = max(0, min(click_y, log_h - 1))

    # Move and click
    pyautogui.moveTo(click_x, click_y, duration=0.3, tween=pyautogui.easeInOutQuad)
    time.sleep(0.05)
    pyautogui.click()

    _log(f"🖱 [Vision] Clic en '{element_desc}' → ({click_x}, {click_y})")
    return f"Clic visual ejecutado en '{element_desc}' (coordenadas reales: X={click_x}, Y={click_y})."


# ─────────────────── Tarea de ratón: mirar → decidir → actuar → volver a mirar ───────

# Teclas que nunca se mandan: Shift+Supr borra sin pasar por la papelera.
_TECLAS_PROHIBIDAS = ("shift+delete", "shift+supr", "delete+shift")
# El motor lo fija para guardar las tareas fallidas en el chat General: fn(objetivo, resumen, pasos).
AL_FALLAR = None


def _decidir_paso(objetivo: str, hechos: list[str], img_b64: str) -> dict:
    """Le pasa la captura al modelo de visión y devuelve el siguiente paso como dict."""
    prompt = (
        "Controlas el ratón y el teclado de una PC con Windows 11 para cumplir una tarea, paso a paso.\n"
        f"TAREA: {objetivo}\n"
        "Pasos ya hechos:\n" + ("\n".join(f"{i + 1}. {h}" for i, h in enumerate(hechos)) or "(ninguno)") + "\n\n"
        "Mira la captura y responde SOLO un objeto JSON con el SIGUIENTE paso:\n"
        '{"accion": "clic|doble_clic|clic_derecho|escribir|tecla|esperar|listo|imposible",\n'
        ' "caja": [ymin, xmin, ymax, xmax],   (enteros 0-1000 que envuelven el elemento; solo para los clics)\n'
        ' "texto": "...",                      (solo para escribir)\n'
        ' "tecla": "enter",                    (solo para tecla; combinaciones con +, p. ej. ctrl+l)\n'
        ' "nota": "qué haces, en pocas palabras"}\n'
        "Reglas: un solo paso. Para escribir en un campo, primero dale clic. Usa 'listo' cuando la captura muestre "
        "que la tarea YA está cumplida, e 'imposible' si no hay forma de seguir. Nunca borres sin pasar por la papelera."
    )
    imagen = base64.b64decode(img_b64)
    from core.gemini_client import generar      # solo la llave de Gemini: nada de Claude ni OpenAI para el ratón
    raw = generar(prompt, imagen=imagen, mime="image/jpeg", para_vision=True)
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        raise ValueError(f"respuesta sin JSON: {raw[:120]!r}")
    return json.loads(m.group(0))


def tarea_raton(objetivo: str, pasos_max: int = 12, log=None, cancelado=None,
                limite_s: float = 80.0) -> tuple[bool, str, list[str]]:
    """Cumple `objetivo` con el ratón y el teclado mientras el usuario mira. Devuelve (ok, resumen, pasos hechos).

    `limite_s` corta antes del tope de la herramienta que la llama (si no, el modelo oye «tardó demasiado»
    mientras el ratón sigue moviéndose).
    """
    try:
        from ui.cursor_viernes import a_la_vista
    except Exception:
        from contextlib import nullcontext as a_la_vista
    with a_la_vista():
        ok, resumen, hechos = _tarea_raton(objetivo, pasos_max, log, cancelado, time.monotonic() + limite_s)
    if not ok and AL_FALLAR:
        try:
            AL_FALLAR(objetivo, resumen, hechos)
        except Exception:
            pass
    return ok, resumen, hechos


def _tarea_raton(objetivo, pasos_max, log, cancelado, fin):
    """Cada vuelta: captura, el modelo de visión elige UN paso, se ejecuta y se vuelve a mirar."""
    import pyautogui
    from PIL import Image

    def _log(t):
        if log:
            try:
                log(t)
            except Exception:
                pass

    hechos: list[str] = []
    fallos = 0
    for _ in range(pasos_max):
        if cancelado is not None and cancelado.is_set():
            return False, "El usuario la detuvo.", hechos
        if time.monotonic() > fin:
            return False, "Se me acabó el tiempo antes de terminar.", hechos
        img, _, _ = _capture_screen()
        img.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
        try:
            paso = _decidir_paso(objetivo, hechos, _img_to_b64(img, quality=80))
        except Exception as e:
            fallos += 1
            _log(f"[RATON] el modelo de visión falló: {e}")
            if fallos >= 2:
                return False, f"No pude ver la pantalla ({type(e).__name__}: {e}).", hechos
            continue
        acc = str(paso.get("accion") or "").lower().strip()
        nota = str(paso.get("nota") or acc)
        _log(f"[RATON] {acc}: {nota}")
        if acc == "listo":
            return True, nota, hechos
        if acc == "imposible":
            return False, nota, hechos
        if acc in ("clic", "doble_clic", "clic_derecho"):
            caja = paso.get("caja") or []
            if len(caja) != 4:
                hechos.append(f"(intento de {acc} sin caja; no se hizo nada)")
                continue
            ymin, xmin, ymax, xmax = (float(v) for v in caja)
            sw, sh = pyautogui.size()
            x = max(1, min(int((xmin + xmax) / 2000 * sw), sw - 2))   # nunca en la esquina: dispara el FailSafe
            y = max(1, min(int((ymin + ymax) / 2000 * sh), sh - 2))
            pyautogui.moveTo(x, y, duration=0.35, tween=pyautogui.easeInOutQuad)   # despacio: el usuario lo ve
            {"clic": pyautogui.click, "doble_clic": pyautogui.doubleClick, "clic_derecho": pyautogui.rightClick}[acc]()
            hechos.append(f"{acc} en {nota} ({x},{y})")
        elif acc == "escribir":
            texto = str(paso.get("texto") or "")
            try:
                from actions.text_input import escribir
                escribir(texto)
            except Exception:
                pyautogui.write(texto, interval=0.03)
            hechos.append(f"escribí «{texto}»")
        elif acc == "tecla":
            tecla = str(paso.get("tecla") or "").lower().replace(" ", "")
            if not tecla or any(p in tecla for p in _TECLAS_PROHIBIDAS):
                hechos.append(f"(tecla «{tecla}» bloqueada: borra sin papelera)")
                continue
            pyautogui.hotkey(*tecla.split("+"))
            hechos.append(f"tecla {tecla}")
        elif acc == "esperar":
            hechos.append("esperé")
        else:
            hechos.append(f"(acción desconocida «{acc}», ignorada)")
        time.sleep(1.2)          # que la app reaccione antes de volver a mirar
    return False, f"Llegué al tope de {pasos_max} pasos sin terminar.", hechos
