"""code_agent.py — Visión + acción para resolver problemas de código en pantalla.

A diferencia de screen_vision (que solo describe lo que ve) este módulo cierra
el ciclo completo, como lo haría una persona:

    1. LEER    -> captura la pantalla y extrae, en JSON, el enunciado, el código
                  actual del editor, el lenguaje y la caja del editor.
    2. PENSAR  -> genera la solución con un modelo de código.
    3. ACTUAR  -> enfoca el editor, borra lo que había y escribe el código.
    4. VERIFICAR -> vuelve a mirar la pantalla y comprueba que quedó bien.
                  Si no, reintenta con otro método de escritura.

Por qué no se usa pyautogui.write() para el código:
    - La auto-indentación del editor se suma a la del texto y todo se desplaza.
    - El auto-cierre de llaves/paréntesis duplica caracteres.
    - No escribe acentos ni símbolos fuera de ASCII.
    - Es lento (30 ms por carácter).
El método principal es el portapapeles (Ctrl+V), que los editores web
(Monaco, CodeMirror, textarea) pegan literal. El tecleo queda como respaldo,
con trucos para anular auto-indentación y auto-cierre.
"""
from __future__ import annotations

import base64
import io
import json
import re
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

_OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
_VISION_MODEL = "google/gemini-2.5-flash"


# Bloq Mayús: pyautogui manda la tecla física, no el carácter, así que con el
# bloqueo activo el código sale entero en mayúsculas. Se apaga mientras se
# teclea y se devuelve como estaba. Si el módulo no está, se sigue sin él.
try:
    from actions.keyboard_state import teclado_limpio as _teclado_limpio
except Exception:                                    # pragma: no cover
    from contextlib import contextmanager as _cm

    @_cm
    def _teclado_limpio(log=None):
        yield


# ───────────────────────────── infraestructura ─────────────────────────────

def _api_file() -> Path:
    try:
        from config.paths import api_keys_path
        return api_keys_path()
    except Exception:
        return BASE_DIR / "config" / "api_keys.json"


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


def _post(messages: list, max_tokens: int = 2500, temperature: float = 0.0) -> str:
    """Proveedores de Configuración > Modelo de IA primero; luego OpenRouter rotando claves."""
    try:
        from core.proveedores import pedir_con_respaldo
        con_imagen = any(isinstance(m.get("content"), list) for m in messages)
        r = pedir_con_respaldo(messages, max_tokens, tarea="codigo", con_imagen=con_imagen,
                               extra={"temperature": temperature})
        if r:
            return r[0].get("content") or ""
    except Exception as e:
        print(f"[CODE_AGENT] proveedores: {e}")
    if not _get_api_key():
        return "__ERROR__Falta la API key de OpenRouter en Configuración."

    try:
        from config.api_pool import key_count
        intentos = max(1, key_count("openrouter"))
    except Exception:
        intentos = 1

    payload = {
        "model": _VISION_MODEL,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "messages": messages,
    }
    ultimo = "desconocido"
    for _ in range(intentos):
        headers = {
            "Authorization": f"Bearer {_get_api_key()}",
            "HTTP-Referer": "https://github.com/jarvis-beta",
            "X-Title": "VIERNES Code Agent",
            "Content-Type": "application/json",
        }
        req = urllib.request.Request(
            _OPENROUTER_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=70) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if data.get("choices"):
                return data["choices"][0]["message"]["content"] or ""
            return "__ERROR__Respuesta inesperada de OpenRouter."
        except urllib.error.HTTPError as e:
            ultimo = f"HTTP {e.code}: {e.read().decode('utf-8', errors='replace')[:200]}"
            if e.code in (401, 402, 403, 429):
                try:
                    from config.api_pool import rotate_key
                    rotate_key("openrouter", f"HTTP {e.code}")
                    continue
                except Exception:
                    pass
            return f"__ERROR__{ultimo}"
        except Exception as e:
            return f"__ERROR__{e}"
    return f"__ERROR__Todas las claves fallaron ({ultimo})"


def _vision(prompt: str, img_b64: str, fmt: str = "jpeg", max_tokens: int = 2500) -> str:
    return _post(
        [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/{fmt};base64,{img_b64}"}},
            ],
        }],
        max_tokens=max_tokens,
    )


def _json_from(raw: str) -> dict:
    """Extrae el primer objeto JSON de una respuesta, aunque venga con ```json."""
    if not raw:
        return {}
    txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.MULTILINE)
    ini = txt.find("{")
    if ini == -1:
        return {}
    nivel = 0
    en_str = False
    escape = False
    for i in range(ini, len(txt)):
        c = txt[i]
        if en_str:
            if escape:
                escape = False
            elif c == "\\":
                escape = True
            elif c == '"':
                en_str = False
            continue
        if c == '"':
            en_str = True
        elif c == "{":
            nivel += 1
        elif c == "}":
            nivel -= 1
            if nivel == 0:
                try:
                    return json.loads(txt[ini:i + 1])
                except Exception:
                    return {}
    return {}


# ───────────────────────────── captura de pantalla ─────────────────────────

def _capture():
    """Captura el monitor principal. Devuelve (PIL.Image, ancho, alto) físicos."""
    from PIL import Image
    from mss import mss
    with mss() as sct:
        mon = sct.monitors[1]
        raw = sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    return img, raw.size[0], raw.size[1]


def _b64(img, fmt: str = "JPEG", quality: int = 90) -> str:
    buf = io.BytesIO()
    if fmt == "JPEG":
        img.save(buf, format="JPEG", quality=quality, optimize=True)
    else:
        img.save(buf, format="PNG", optimize=True)
    return base64.b64encode(buf.getvalue()).decode("utf-8")


def _fit(img, ancho_max: int = 1920):
    """Reduce solo si excede el ancho. El código necesita resolución para leerse."""
    from PIL import Image
    if img.size[0] <= ancho_max:
        return img
    copia = img.copy()
    copia.thumbnail((ancho_max, ancho_max), Image.Resampling.LANCZOS)
    return copia


def _crop_box(img, box, margen: float = 0.01, ancho_min: int = 1100):
    """Recorta una caja [ymin,xmin,ymax,xmax] en escala 0-1000 y la amplía."""
    from PIL import Image
    w, h = img.size
    try:
        ymin, xmin, ymax, xmax = [max(0, min(1000, int(v))) for v in box]
    except Exception:
        return None
    if ymax <= ymin or xmax <= xmin:
        return None
    x1 = max(0, int((xmin / 1000.0 - margen) * w))
    y1 = max(0, int((ymin / 1000.0 - margen) * h))
    x2 = min(w, int((xmax / 1000.0 + margen) * w))
    y2 = min(h, int((ymax / 1000.0 + margen) * h))
    if x2 - x1 < 60 or y2 - y1 < 40:
        return None
    crop = img.crop((x1, y1, x2, y2))
    if crop.size[0] < ancho_min:
        escala = ancho_min / crop.size[0]
        crop = crop.resize(
            (int(crop.size[0] * escala), int(crop.size[1] * escala)),
            Image.Resampling.LANCZOS,
        )
    return crop


# ───────────────────────────── 1. LEER la pantalla ─────────────────────────

_PROMPT_LECTURA = """Eres un analista de pantallas para un asistente que programa por el usuario.
En la captura hay (probablemente) un ejercicio o problema de código: a un lado el
enunciado y al otro un editor con código.

Devuelve SOLO un objeto JSON, sin texto alrededor, con estas claves:

{
  "es_problema_codigo": true|false,
  "titulo": "titulo del reto si se ve, si no cadena vacia",
  "enunciado": "el enunciado COMPLETO transcrito literalmente, incluidos los ejemplos de entrada/salida",
  "lenguaje": "javascript|typescript|python|java|c|cpp|csharp|go|rust|php|ruby|sql|html|css|desconocido",
  "codigo_actual": "TODO el codigo visible del editor, transcrito caracter por caracter, con sus saltos de linea reales",
  "nombre_funcion": "nombre de la funcion que hay que completar, o cadena vacia",
  "hueco_a_completar": "el trozo EXACTO del codigo que hay que rellenar, tal como aparece (ej: '/* completar */', 'TODO', '___', 'pass'), o cadena vacia si hay que escribir de cero",
  "editor_box": [ymin, xmin, ymax, xmax],
  "enunciado_box": [ymin, xmin, ymax, xmax],
  "tipo_editor": "monaco|codemirror|textarea|ide_escritorio|desconocido",
  "hay_scroll_oculto": true|false,
  "notas": "cualquier detalle relevante: errores visibles, tests fallando, pestañas de archivo"
}

Reglas para las cajas: coordenadas enteras 0-1000, formato [ymin, xmin, ymax, xmax],
origen arriba-izquierda. "editor_box" debe envolver el AREA DE TEXTO del editor
(no la barra de pestanas ni los numeros de linea). Si algo no se ve, usa [].
"hay_scroll_oculto" es true si el codigo o el enunciado parecen cortados por el borde.
En "codigo_actual" y "enunciado" usa \\n para los saltos de linea. No inventes nada.
En "codigo_actual" respeta el estilo tal cual esta: llaves, comillas, sangria y
comentarios. Es codigo de otra persona y se va a editar solo en parte, asi que
cualquier cambio tuyo al transcribirlo se convertiria en un cambio no pedido."""


def _leer_pantalla(img, log=None) -> dict:
    """Extrae enunciado, código y geometría del editor. Refina con recortes."""
    if log:
        log("👁 Leyendo el problema en pantalla...")

    envio = _fit(img)
    raw = _vision(_PROMPT_LECTURA, _b64(envio, "JPEG", 92), "jpeg", max_tokens=3000)
    if raw.startswith("__ERROR__"):
        return {"error": raw[9:]}

    info = _json_from(raw)
    if not info:
        return {"error": "No pude interpretar la pantalla."}

    # Segunda pasada sobre el editor: en la captura completa el código sale
    # pequeño y el modelo se come caracteres. Un recorte ampliado en PNG
    # (sin pérdida) transcribe mucho mejor.
    caja = info.get("editor_box") or []
    if isinstance(caja, list) and len(caja) == 4:
        crop = _crop_box(envio, caja)
        if crop is not None:
            fino = _vision(
                "Transcribe EXACTAMENTE el codigo de este editor, caracter por caracter, "
                "respetando indentacion y saltos de linea. Devuelve SOLO un JSON: "
                '{"codigo_actual": "...", "lenguaje": "..."} con \\n para los saltos.',
                _b64(crop, "PNG"), "png", max_tokens=2000,
            )
            if not fino.startswith("__ERROR__"):
                d = _json_from(fino)
                if d.get("codigo_actual"):
                    info["codigo_actual"] = d["codigo_actual"]
                    if d.get("lenguaje") and info.get("lenguaje") in ("", "desconocido", None):
                        info["lenguaje"] = d["lenguaje"]

    # Igual con el enunciado: los ejemplos de entrada/salida son lo que más
    # se pierde y son justo lo que define la solución correcta.
    caja_e = info.get("enunciado_box") or []
    if isinstance(caja_e, list) and len(caja_e) == 4:
        crop = _crop_box(envio, caja_e)
        if crop is not None:
            fino = _vision(
                "Transcribe TODO el texto de este enunciado de ejercicio, incluidos los "
                'ejemplos de codigo. Devuelve SOLO un JSON: {"enunciado": "..."}',
                _b64(crop, "PNG"), "png", max_tokens=2000,
            )
            if not fino.startswith("__ERROR__"):
                d = _json_from(fino)
                if d.get("enunciado") and len(d["enunciado"]) > len(info.get("enunciado") or ""):
                    info["enunciado"] = d["enunciado"]

    return info


# ───────────────────────────── 2. PENSAR la solución ───────────────────────

# Marcas típicas de "esto lo rellenas tú" en los ejercicios. Se buscan sobre el
# texto REAL del editor, así que rellenarlas es una operación quirúrgica: se
# sustituye el hueco y no se toca ni un carácter del resto del archivo.
_PATRONES_HUECO = [
    # Comentarios de bloque: /* completar */, /* TODO */, /* your code here */
    r"/\*+\s*(?:completa[rl]?|complete|rellena[rl]?|tu\s+c[oó]digo|your\s+code(?:\s+here)?|"
    r"todo|fixme|\.\.\.)[^*]*\*+/",
    # Comentarios de línea: // completar, # completar
    r"//\s*(?:completa[rl]?|complete|rellena[rl]?|tu\s+c[oó]digo|your\s+code(?:\s+here)?|"
    r"todo|fixme)\b[^\n]*",
    r"#\s*(?:completa[rl]?|complete|rellena[rl]?|tu\s+c[oó]digo|your\s+code(?:\s+here)?|"
    r"todo|fixme)\b[^\n]*",
    # HTML: <!-- completar -->
    r"<!--\s*(?:completa[rl]?|complete|todo)[^>]*-->",
    # Rayas: ___ o ____
    r"_{3,}",
]


def _lf(texto: str) -> str:
    """Normaliza los saltos de línea a \\n.

    Es OBLIGATORIO hacerlo antes de calcular posiciones de caracteres. El
    portapapeles de los editores web devuelve \\r\\n, y si los huecos se localizan
    sobre el texto con \\r pero las columnas se miden sobre el texto sin \\r,
    aparece un desfase de un carácter por línea previa. Ese fue el fallo que
    dejaba el editor con `if ( /* a > b{`: la selección empezaba tarde, se comía
    el paréntesis de cierre y parte del salto de línea.
    """
    return (texto or "").replace("\r\n", "\n").replace("\r", "\n")


# ───────────────── 1b. ANALIZAR el estilo del código existente ─────────────
#
# Todo esto existe para una regla: el código es del usuario y su formato manda.
# Detectar el estilo permite (a) pedirle al modelo que lo respete y (b)
# comprobar después si lo respetó, en vez de fiarse.

def _estilo(codigo: str) -> dict:
    """Deduce las convenciones de formato del código que ya está escrito.

    Devuelve un dict con lo que se puede medir de forma objetiva: sangría,
    colocación de llaves, comillas, punto y coma y espaciado dentro de los
    paréntesis. Los campos que no se pueden deducir quedan en None, y entonces
    ni se le pide al modelo ni se le exige nada sobre ellos.
    """
    txt = _lf(codigo)
    lineas = txt.split("\n")
    est: dict = {}

    # ── Sangría: tabuladores o espacios, y de cuántos ──
    con_sangria = [l for l in lineas if l[:1] in (" ", "\t") and l.strip()]
    tabs = sum(1 for l in con_sangria if l.startswith("\t"))
    espacios = len(con_sangria) - tabs
    if con_sangria:
        est["indent_tipo"] = "tabs" if tabs > espacios else "espacios"
    else:
        est["indent_tipo"] = None

    if est["indent_tipo"] == "espacios":
        anchos = sorted({len(l) - len(l.lstrip(" ")) for l in con_sangria} - {0})
        # El paso de sangría es el menor nivel distinto de cero.
        est["indent_ancho"] = anchos[0] if anchos else None
    else:
        est["indent_ancho"] = None

    # ── Llaves: en su propia línea (Allman) o al final de la anterior (K&R) ──
    allman = kr = 0
    for i, l in enumerate(lineas):
        s = l.strip()
        if s == "{":
            allman += 1
        elif s.endswith("{") and len(s) > 1:
            kr += 1
    if allman or kr:
        est["llaves"] = "propia_linea" if allman > kr else "misma_linea"
        est["llaves_conteo"] = (allman, kr)
    else:
        est["llaves"] = None
        est["llaves_conteo"] = (0, 0)

    # ── Comillas dominantes ──
    dobles = len(re.findall(r'"[^"\n]*"', txt))
    simples = len(re.findall(r"'[^'\n]*'", txt))
    if dobles or simples:
        est["comillas"] = '"' if dobles >= simples else "'"
    else:
        est["comillas"] = None

    # ── Punto y coma al final de sentencia ──
    utiles = [l.rstrip() for l in lineas
              if l.strip() and not l.strip().startswith(("//", "#", "/*", "*"))]
    candidatas = [l for l in utiles if not l.endswith(("{", "}", ":", ",", "(", ")"))]
    if candidatas:
        est["punto_coma"] = sum(1 for l in candidatas if l.endswith(";")) > len(candidatas) / 2
    else:
        est["punto_coma"] = None

    # ── Espaciado dentro de los paréntesis de control: `if ( x )` vs `if (x)` ──
    anchos_if = re.findall(r"\b(?:if|while|for|switch)\s*\(( ?)", txt)
    if anchos_if:
        est["espacio_parentesis"] = sum(1 for e in anchos_if if e == " ") > len(anchos_if) / 2
    else:
        est["espacio_parentesis"] = None

    return est


def _describir_estilo(est: dict) -> str:
    """Convierte el estilo detectado en instrucciones para el modelo."""
    partes = []
    if est.get("indent_tipo") == "tabs":
        partes.append("sangría con TABULADORES")
    elif est.get("indent_tipo") == "espacios" and est.get("indent_ancho"):
        partes.append(f"sangría de {est['indent_ancho']} espacios")
    if est.get("llaves") == "propia_linea":
        partes.append("las llaves { y } van SOLAS en su propia línea (estilo Allman)")
    elif est.get("llaves") == "misma_linea":
        partes.append("la llave { va al final de la misma línea (estilo K&R)")
    if est.get("comillas"):
        partes.append(f"cadenas con comillas {est['comillas']}")
    if est.get("punto_coma") is True:
        partes.append("las sentencias terminan en punto y coma")
    elif est.get("punto_coma") is False:
        partes.append("las sentencias NO llevan punto y coma")
    if est.get("espacio_parentesis") is True:
        partes.append("se deja espacio dentro de los paréntesis de control: `if ( x )`")
    elif est.get("espacio_parentesis") is False:
        partes.append("sin espacio dentro de los paréntesis: `if (x)`")
    return "; ".join(partes) if partes else "no se pudo deducir un estilo claro"


def _validar_estilo(original: str, nuevo: str) -> list:
    """Compara el estilo del resultado con el del original. Devuelve los desvíos.

    Solo se queja de lo que el original definía con claridad. Si el código de
    partida no tenía llaves, no se inventa una norma sobre llaves.
    """
    a, b = _estilo(original), _estilo(nuevo)
    fallos = []

    if a.get("indent_tipo") and b.get("indent_tipo") and a["indent_tipo"] != b["indent_tipo"]:
        fallos.append(f"la sangría pasó de {a['indent_tipo']} a {b['indent_tipo']}")
    if (a.get("indent_ancho") and b.get("indent_ancho")
            and a["indent_ancho"] != b["indent_ancho"]):
        fallos.append(f"la sangría pasó de {a['indent_ancho']} a "
                      f"{b['indent_ancho']} espacios")

    # Las llaves se miran por conteo: perder las de línea propia es el desvío
    # clásico ("mejorar" un Allman convirtiéndolo en K&R o quitándolas).
    a_allman, a_kr = a.get("llaves_conteo") or (0, 0)
    b_allman, b_kr = b.get("llaves_conteo") or (0, 0)
    if a_allman and b_allman < a_allman:
        fallos.append(f"{a_allman - b_allman} llave(s) dejaron de estar en su "
                      f"propia línea")
    if a_kr and b_kr < a_kr:
        fallos.append(f"{a_kr - b_kr} llave(s) cambiaron de sitio")

    if a.get("comillas") and b.get("comillas") and a["comillas"] != b["comillas"]:
        fallos.append(f"las comillas cambiaron de {a['comillas']} a {b['comillas']}")
    if a.get("punto_coma") is not None and b.get("punto_coma") is not None \
            and a["punto_coma"] != b["punto_coma"]:
        fallos.append("cambió el uso del punto y coma")

    return fallos


def _huecos(texto: str) -> list:
    """Todos los huecos por rellenar del código, en el orden en que aparecen.

    Devuelve [{'ini': int, 'fin': int, 'texto': str, 'linea': int}, ...].
    Las posiciones son sobre el texto NORMALIZADO a \\n (ver _lf).

    Esto es lo que arregla el caso de los DOS `/* completar */`: al localizarlos
    por posición, cada uno se rellena por separado en su sitio. Antes se
    intentaba un buscar/reemplazar por texto, los dos huecos eran idénticos, la
    búsqueda resultaba ambigua y todo caía al plan B: borrar el archivo y que el
    modelo lo reescribiera, que es cuando se perdían las llaves y el formato.
    """
    texto = _lf(texto)
    if not texto:
        return []
    encontrados = []
    for patron in _PATRONES_HUECO:
        for m in re.finditer(patron, texto, re.IGNORECASE):
            encontrados.append((m.start(), m.end(), m.group(0)))

    # Huecos IMPLÍCITOS: no hay marca, pero falta algo evidente. Un
    # `if ()` con los paréntesis vacíos es un hueco tan claro como un
    # `/* completar */`, y sin esto el ejercicio caía a reescritura completa.
    for m in re.finditer(r"\b(?:if|while|for|switch)\s*\(\s*\)", texto):
        # La posición del hueco es el interior de los paréntesis.
        abre = texto.index("(", m.start())
        cierra_p = texto.index(")", abre)
        encontrados.append((abre + 1, cierra_p, texto[abre + 1:cierra_p]))

    # `return ;` o `return;` en una función que debe devolver algo: se marca el
    # espacio entre `return` y el `;`.
    for m in re.finditer(r"\breturn(\s*);", texto):
        encontrados.append((m.start(1), m.end(1), m.group(1)))

    # Ordenar por posición y descartar solapes (un mismo hueco puede encajar en
    # dos patrones; se queda el más largo).
    encontrados.sort(key=lambda t: (t[0], -(t[1] - t[0])))
    limpios = []
    for ini, fin, txt in encontrados:
        if limpios and ini < limpios[-1][1]:
            continue
        limpios.append((ini, fin, txt))

    resultado = []
    for i, (ini, fin, txt) in enumerate(limpios, start=1):
        n_linea = texto.count("\n", 0, ini) + 1
        linea_txt = texto.split("\n")[n_linea - 1]
        resultado.append({
            "n": i,
            "ini": ini,
            "fin": fin,
            "texto": txt,
            "linea": n_linea,
            "linea_texto": linea_txt,
            # Marcado = tiene una señal explícita; implícito = está vacío.
            "explicito": bool(txt.strip()),
        })
    return resultado


def _equilibrado(s: str) -> bool:
    """¿Están balanceados los paréntesis, corchetes y llaves de `s`?"""
    cierra = {")": "(", "]": "[", "}": "{"}
    pila = []
    for ch in s:
        if ch in "([{":
            pila.append(ch)
        elif ch in cierra:
            if not pila or pila.pop() != cierra[ch]:
                return False
    return not pila


def _envuelto_en_parentesis(s: str) -> bool:
    """¿`s` es un único grupo entre paréntesis, como "(a > b)"?

    Devuelve False para "(a + b) > 0": ahí el primer paréntesis cierra antes del
    final, así que quitarlos rompería la expresión.
    """
    if len(s) < 2 or not s.startswith("(") or not s.endswith(")"):
        return False
    prof = 0
    for i, ch in enumerate(s):
        if ch == "(":
            prof += 1
        elif ch == ")":
            prof -= 1
            if prof == 0:
                return i == len(s) - 1
    return False


def _limpiar_relleno(relleno: str, prefijo: str, sufijo: str, log=None) -> str:
    """Quita del relleno lo que ya aporta el código de alrededor.

    Dos vicios reales del modelo que esto corrige:

      - Repetir el contexto: para el hueco de `else if ( ___ )` devuelve
        `else if (b > a)`, y el resultado quedaba `else if ( else if (b > a) )`,
        que no compila.
      - Añadir paréntesis de sobra: para `if ( ___ )` devuelve `(a > b)` y queda
        `if ( (a > b) )`, que compila pero no es lo que el usuario tenía.

    Solo se recorta si el resultado queda con los paréntesis equilibrados, así
    que una condición legítima como `(a + b) > 0` se respeta tal cual.
    """
    r = str(relleno or "").strip()
    if not r:
        return ""
    pre = (prefijo or "").strip()
    suf = (sufijo or "").strip()
    antes = r

    # 1) Contexto repetido: se busca el solape más largo entre el final del
    #    prefijo y el principio del relleno.
    for n in range(min(len(pre), len(r)), 1, -1):
        if not pre.endswith(r[:n]):
            continue
        cand = r[n:].strip()
        # Si el prefijo ya trae el paréntesis de apertura, el de cierre lo pone
        # el sufijo: el que traiga el relleno al final sobra.
        if cand.endswith(")") and suf.startswith(")") and not _equilibrado(cand):
            cand = cand[:-1].strip()
        if cand and _equilibrado(cand) and _equilibrado(pre + cand + suf):
            r = cand
            break

    # 2) Paréntesis redundantes cuando el hueco ya está dentro de unos.
    if pre.endswith("(") and suf.startswith(")") and _envuelto_en_parentesis(r):
        interior = r[1:-1].strip()
        if interior and _equilibrado(interior):
            r = interior

    # 3) Puntuación final duplicada: para `int x = «HUECO»;` el modelo devuelve
    #    "5;" y quedaría `int x = 5;;`.
    for signo in (";", ","):
        if r.endswith(signo) and suf.startswith(signo):
            r = r[:-1].rstrip()

    if log and r != antes:
        log(f"🧹 Relleno ajustado al contexto: «{antes}» → «{r}»")
    return r


def _partir_por_hueco(actual: str, hueco: dict) -> tuple[str, str]:
    """Devuelve (lo que hay antes del hueco en su línea, lo que hay después)."""
    lineas = _lf(actual).split("\n")
    n = hueco["linea"] - 1
    if not (0 <= n < len(lineas)):
        return ("", "")
    inicio_linea = sum(len(l) + 1 for l in lineas[:n])
    col = hueco["ini"] - inicio_linea
    largo = hueco["fin"] - hueco["ini"]
    linea = lineas[n]
    return (linea[:col], linea[col + largo:])


def _limpiar_rellenos(actual: str, huecos: list, rellenos: list, log=None) -> list:
    """Ajusta cada relleno a su contexto antes de escribirlo."""
    limpios = []
    for hueco, relleno in zip(huecos, rellenos):
        prefijo, sufijo = _partir_por_hueco(actual, hueco)
        limpios.append(_limpiar_relleno(relleno, prefijo, sufijo, log))
    return limpios


def _rellenar_huecos(actual: str, huecos: list, rellenos: list) -> tuple[str | None, str]:
    """Sustituye cada hueco por su relleno, dejando el resto intacto.

    Se recorre de atrás hacia adelante para que las posiciones de los huecos
    anteriores sigan siendo válidas después de cada sustitución.
    """
    if not huecos:
        return (None, "no hay huecos que rellenar")
    if len(rellenos) != len(huecos):
        return (None, f"me dieron {len(rellenos)} relleno(s) para {len(huecos)} hueco(s)")

    # Las posiciones de los huecos son sobre el texto normalizado, así que el
    # texto sobre el que se recortan tiene que estarlo también.
    actual = _lf(actual)
    texto = actual
    for hueco, relleno in sorted(zip(huecos, rellenos),
                                 key=lambda p: p[0]["ini"], reverse=True):
        if relleno is None:
            return (None, "un relleno vino vacío")
        texto = texto[:hueco["ini"]] + str(relleno) + texto[hueco["fin"]:]

    if texto == actual:
        return (None, "los rellenos no cambian nada")
    return (texto, "")


def _resolver_huecos(info: dict, actual: str, huecos: list,
                     extra: str = "", log=None) -> dict:
    """Pide SOLO el contenido de cada hueco, nada más.

    El modelo no ve un "reescribe el archivo": ve N huecos numerados y devuelve N
    trozos de texto. Al no tener oportunidad de reescribir nada, no puede cambiar
    el estilo de las llaves, ni juntar líneas, ni reordenar el código.
    """
    if log:
        log(f"🧠 Resolviendo {len(huecos)} hueco(s) sin tocar el resto...")

    lenguaje = info.get("lenguaje") or "javascript"
    est = _estilo(actual)

    # Se numeran las líneas para que el modelo sepa a qué hueco corresponde cada
    # posición, y se marca cada hueco con su número.
    marcado = actual
    for i, h in enumerate(reversed(huecos), start=1):
        n = len(huecos) - i + 1
        marcado = marcado[:h["ini"]] + f"«HUECO_{n}»" + marcado[h["fin"]:]

    # Ficha de cada hueco con su contexto exacto: lo que hay pegado a izquierda y
    # derecha es lo que decide qué NO debe repetir el relleno.
    fichas = []
    for i, h in enumerate(huecos, start=1):
        pre, suf = _partir_por_hueco(actual, h)
        fichas.append(
            f"HUECO_{i} (línea {h['linea']}):\n"
            f"    ahora dice          : {h['texto'] or '(está vacío)'}\n"
            f"    a su izquierda hay  : {pre!r}\n"
            f"    a su derecha hay    : {suf!r}\n"
            f"    la línea completa es: {h['linea_texto'].strip()!r}"
        )
    lista = "\n".join(fichas)

    prompt = f"""Este es un ejercicio de {lenguaje} en el que hay que RELLENAR HUECOS.

ENUNCIADO:
{info.get('enunciado') or '(no legible)'}

CÓDIGO DEL EDITOR, con cada hueco marcado como «HUECO_n»:
{marcado}

HUECOS QUE HAY QUE RELLENAR ({len(huecos)}):
{lista}

ESTILO DEL CÓDIGO (respétalo si tu relleno ocupa varias líneas):
{_describir_estilo(est)}

{('INSTRUCCIÓN EXTRA DEL USUARIO: ' + extra) if extra else ''}

Tu única tarea es decir qué texto va en cada hueco. El resto del archivo NO se
toca: no lo reescribas, no lo reformatees, no quites las llaves ni las juntes en
una línea, no cambies la indentación, no renombres nada, no añadas ni quites
líneas. El código de alrededor ya está correcto y se queda tal cual.

PIENSA CADA HUECO POR SEPARADO, y en conjunto:
- Son {len(huecos)} huecos y hay que rellenar TODOS, cada uno con lo suyo.
- Si forman parte de la misma estructura (un if / else if / else, un bucle con su
  condición y su incremento), tienen que ser COHERENTES entre sí y no repetirse:
  dos ramas de un mismo if no pueden llevar la misma condición.
- Mira el enunciado para saber qué le toca a cada uno según su posición.

Devuelve SOLO un objeto JSON con esta forma exacta:
{{
  "analisis": "una frase por hueco: qué papel cumple y por qué pones eso",
  "rellenos": [{', '.join(f'"texto del HUECO_{i}"' for i in range(1, len(huecos) + 1))}],
  "explicacion": "2 o 3 frases en español, para leer en voz alta, sobre qué pusiste en cada hueco",
  "confianza": "alta|media|baja"
}}

Reglas de "rellenos":
- EXACTAMENTE {len(huecos)} elementos, en el mismo orden que los huecos de arriba.
- Cada elemento es SOLO lo que va dentro del hueco. El código que rodea al hueco
  ya está escrito y NO se repite.
- Sin ```, sin comentarios explicativos, sin saltos de línea salvo que el hueco
  ocupe de verdad varias líneas.
- El código tiene que COMPILAR en {lenguaje}. Usa únicamente métodos y funciones
  que existan de verdad en ese lenguaje: no inventes nombres que suenen
  plausibles. Si dudas de que un método exista, resuélvelo con operadores y
  comparaciones básicas (`==`, `||`, `&&`), que funcionan siempre.
  Ejemplo de error a evitar: en Rust, `char` NO tiene un método `.matches()`;
  para saber si un carácter es una vocal se compara: `c == 'a' || c == 'e' || ...`.

Mira lo que hay a cada lado del hueco antes de responder. Ejemplos de lo que se
espera y de los errores que hay que evitar:
- Para `if ( «HUECO_1» )` → "a > b".
  MAL: "(a > b)" (los paréntesis ya están en el código).
  MAL: "if (a > b)" (el `if` ya está en el código).
- Para `else if ( «HUECO_2» )` → "b > a".
  MAL: "else if (b > a)" — quedaría `else if ( else if (b > a) )` y no compila.
  MAL: repetir "a > b" — es la condición de la rama anterior.
- Para `int x = «HUECO_1»;` → "5". MAL: "int x = 5;" ni "5;".
- Para `while («HUECO_1»)` → "i < n". MAL: "while (i < n)".
Regla de oro: si pego tu texto tal cual en el sitio del hueco, la línea completa
tiene que quedar correcta y sin nada duplicado."""

    raw = _post([
        {"role": "system", "content": (
            "Rellenas huecos en código ajeno. Devuelves solo el contenido de cada "
            "hueco y jamás reescribes el código de alrededor. Respondes solo con JSON válido."
        )},
        {"role": "user", "content": prompt},
    ], max_tokens=1800, temperature=0.1)

    if raw.startswith("__ERROR__"):
        return {"error": raw[9:]}

    sol = _json_from(raw)
    rellenos = sol.get("rellenos")
    if not isinstance(rellenos, list) or len(rellenos) != len(huecos):
        return {"error": f"el modelo no devolvió {len(huecos)} relleno(s)"}

    rellenos = [("" if r is None else str(r)) for r in rellenos]
    if not any(r.strip() for r in rellenos):
        return {"error": "los rellenos vinieron vacíos"}

    if log and sol.get("analisis"):
        log(f"🧩 {str(sol['analisis'])[:300]}")

    # Quitar el contexto que el modelo repite y los paréntesis de sobra: sin
    # esto salían cosas como `else if ( else if (b > a) )` o `if ( (a > b) )`.
    rellenos = _limpiar_rellenos(actual, huecos, rellenos, log)
    if not any(r.strip() for r in rellenos):
        return {"error": "los rellenos quedaron vacíos al ajustarlos al contexto"}

    nuevo, motivo = _rellenar_huecos(actual, huecos, rellenos)
    if not nuevo:
        return {"error": motivo}

    # Auditoría antes de tocar el editor: si el resultado no aguanta el examen,
    # se pide una corrección con los fallos concretos en la mano. Es más barato
    # arreglarlo aquí que escribir mal y tener que deshacer.
    # Hasta 3 rondas de corrección. Cada ronda incluye la compilación real, así
    # que un método inexistente (el `.matches()` de Rust) se detecta aquí y se
    # corrige ANTES de tocar el editor del usuario.
    for ronda in range(1, 4):
        fallos = _auditar(actual, nuevo, huecos, rellenos, solo_bloqueantes=True,
                          lenguaje=lenguaje, compilar=True, log=log)
        if not fallos:
            if log and ronda > 1:
                log(f"✔ Corregido en la ronda {ronda - 1}.")
            break
        if ronda == 3:
            if log:
                log(f"⚠ Tras 3 rondas aún hay avisos: {'; '.join(fallos)}")
            break
        if log:
            log(f"🔬 Ronda {ronda}: {'; '.join(fallos)}. Pido corrección.")
        corregido = _corregir_rellenos(info, actual, huecos, rellenos, fallos,
                                       lenguaje, extra, log)
        if not corregido:
            break
        nuevo2, _ = _rellenar_huecos(actual, huecos, corregido)
        if not nuevo2:
            break
        rellenos, nuevo = corregido, nuevo2

    return {
        "codigo": nuevo,
        "rellenos": rellenos,
        "explicacion": sol.get("explicacion") or "Listo.",
        "confianza": sol.get("confianza") or "media",
        "avisos": fallos,
    }


# ──────────────────────── 2c. VERIFICADORES (varias capas) ─────────────────
#
# La idea: nada se escribe en el editor sin pasar antes por todos estos filtros,
# y nada se declara terminado sin volver a pasarlos sobre lo que quedó en
# pantalla. Cada uno mira una cosa distinta y son todos baratos (sin red).

def _sintaxis_plausible(codigo: str) -> list:
    """Comprobaciones de sintaxis que valen para cualquier lenguaje de llaves."""
    problemas = []
    txt = _lf(codigo)

    # Se ignoran los símbolos dentro de cadenas y comentarios: contarlos ahí da
    # falsos positivos con cosas como "(" o // ).
    limpio = re.sub(r'"(?:\\.|[^"\\\n])*"', '""', txt)
    limpio = re.sub(r"'(?:\\.|[^'\\\n])*'", "''", limpio)
    limpio = re.sub(r"/\*.*?\*/", "", limpio, flags=re.DOTALL)
    limpio = re.sub(r"//[^\n]*", "", limpio)
    limpio = re.sub(r"#[^\n]*", "", limpio)

    for abre, cierra, nombre in (("(", ")", "paréntesis"),
                                 ("[", "]", "corchetes"),
                                 ("{", "}", "llaves")):
        if limpio.count(abre) != limpio.count(cierra):
            problemas.append(
                f"{nombre} descompensados: {limpio.count(abre)} «{abre}» "
                f"frente a {limpio.count(cierra)} «{cierra}»")
    if not _equilibrado(re.sub(r"[^()\[\]{}]", "", limpio)):
        problemas.append("los símbolos de agrupación están mal anidados")

    # Comillas impares en una línea: casi siempre una cadena sin cerrar.
    for i, linea in enumerate(txt.split("\n"), start=1):
        sin_esc = linea.replace('\\"', "").replace("\\'", "")
        if sin_esc.count('"') % 2:
            problemas.append(f"la línea {i} tiene una cadena sin cerrar")
            break

    return problemas


# ─────────── Verificación REAL: compilar el código antes de escribirlo ──────
#
# El caso que lo motiva: un ejercicio de Rust salió con
# `c.to_ascii_lowercase().matches(|v| ...)`, y `char` no tiene método `matches`.
# El código parecía correcto (paréntesis cuadrados, estilo respetado, sin huecos)
# y pasaba todos los verificadores de texto, pero no compila. La única forma de
# saberlo con certeza es preguntárselo al compilador.
#
# Se hace en un archivo temporal aparte, nunca sobre el proyecto del usuario, y
# solo se COMPRUEBA la sintaxis y los tipos: no se ejecuta nada, así que un
# ejercicio no puede tener efectos en la máquina.

_COMPILADORES = {
    # lenguaje: (ejecutable, cómo construir los argumentos, extensión)
    "rust":       ("rustc",  lambda f, o: ["--edition", "2021", "--emit=metadata",
                                           "-o", o, f], ".rs"),
    "python":     ("python", lambda f, o: ["-m", "py_compile", f], ".py"),
    "javascript": ("node",   lambda f, o: ["--check", f], ".js"),
    "java":       ("javac",  lambda f, o: ["-d", str(Path(o).parent), f], ".java"),
}
# Alias de nombres que puede devolver la visión. Cuantos más, mejor: si el
# lenguaje no se reconoce, `_compilar` se rinde y devuelve "no consta que falle",
# o sea que el código se teclea SIN comprobar. Un alias que falta es una
# verificación que no se hace.
_ALIAS_LENGUAJE = {
    "rs": "rust",
    "py": "python", "python3": "python", "py3": "python",
    "js": "javascript", "node": "javascript", "nodejs": "javascript",
    "mjs": "javascript", "cjs": "javascript", "jsx": "javascript",
    "ts": "typescript", "tsx": "typescript",
    "c++": "cpp", "cxx": "cpp", "cc": "cpp",
    "c#": "csharp", "cs": "csharp",
    "golang": "go",
}

# Caché de disponibilidad: buscar el ejecutable en el PATH en cada llamada es
# innecesario y añade latencia.
_HERRAMIENTAS: dict = {}


def _hay_herramienta(exe: str) -> bool:
    if exe not in _HERRAMIENTAS:
        import shutil
        _HERRAMIENTAS[exe] = shutil.which(exe) is not None
    return _HERRAMIENTAS[exe]


def _validar_python_en_proceso(codigo: str, log=None) -> tuple[bool, str]:
    """Comprueba la sintaxis de Python con `compile()`, dentro del propio proceso.

    Por qué hace falta: `_compilar` lanza `python -m py_compile`, pero en el .exe
    empaquetado no hay ningún `python` en el PATH. En ese caso `_hay_herramienta`
    daba False y la comprobación se saltaba en silencio, así que el código se
    tecleaba sin verificar y los errores de sintaxis llegaban al editor.

    `compile()` es el mismo analizador del intérprete y no necesita nada externo,
    así que funciona igual empaquetado. No ejecuta el código: solo lo analiza.
    """
    txt = _lf(codigo or "").strip()
    if not txt:
        return (False, "el código está vacío")
    try:
        compile(txt, "<jarvis>", "exec")
        if log:
            log("✅ sintaxis de Python correcta.")
        return (True, "")
    except SyntaxError as e:
        detalle = f"línea {e.lineno or 0}: {(e.msg or 'error de sintaxis').strip()}"
        if log:
            log(f"❌ Python rechaza el código: {detalle}")
        return (False, detalle)
    except Exception:
        # Errores que no son de sintaxis (p. ej. valores nulos) no bloquean.
        return (True, "")


def _envolver_para_compilar(codigo: str, lenguaje: str) -> str:
    """Añade lo mínimo para que un FRAGMENTO se pueda compilar suelto.

    Los ejercicios suelen ser trozos sin `fn main` ni clase contenedora. Sin
    envolverlos, el compilador se queja de eso y no de lo que de verdad importa.
    """
    txt = _lf(codigo)
    if lenguaje == "rust":
        if re.search(r"\bfn\s+main\s*\(", txt):
            return txt
        # `input` es habitual en estos ejercicios y no está declarado.
        decl = ""
        if re.search(r"\binput\b", txt) and not re.search(r"let\s+input\b", txt):
            decl = '    let input = String::from("ejemplo");\n'
        cuerpo = "\n".join("    " + l if l.strip() else l for l in txt.split("\n"))
        return f"fn main() {{\n{decl}{cuerpo}\n}}\n"
    if lenguaje == "java":
        if re.search(r"\b(class|interface|enum)\s+\w+", txt):
            return txt
        cuerpo = "\n".join("        " + l if l.strip() else l
                           for l in txt.split("\n"))
        return ("public class Main {\n    public static void main(String[] a) {\n"
                f"{cuerpo}\n    }}\n}}\n")
    return txt


def _compilar(codigo: str, lenguaje: str, log=None) -> tuple[bool, str]:
    """Compila el código y devuelve (compila, errores).

    Si no hay compilador para ese lenguaje devuelve (True, "") — "no consta que
    falle" — para no bloquear por falta de herramientas. Nunca EJECUTA el código.
    """
    lang = (lenguaje or "").lower().strip().lstrip(".")
    lang = _ALIAS_LENGUAJE.get(lang, lang)
    if lang not in _COMPILADORES:
        return (True, "")

    # Python se valida SIEMPRE en proceso: es más rápido que lanzar un proceso y,
    # sobre todo, funciona en el .exe empaquetado, donde no hay `python` en el
    # PATH y la comprobación se estaba saltando sin avisar.
    if lang == "python":
        return _validar_python_en_proceso(codigo, log=log)

    exe, args_de, ext = _COMPILADORES[lang]
    if not _hay_herramienta(exe):
        if log:
            log(f"⚠ No hay {exe} en el sistema: no puedo comprobar este código.")
        return (True, "")

    import subprocess
    import tempfile

    fuente = _envolver_para_compilar(codigo, lang)
    try:
        with tempfile.TemporaryDirectory(prefix="jarvis_chk_") as tmp:
            nombre = "Main" if lang == "java" else "check"
            ruta = Path(tmp) / f"{nombre}{ext}"
            ruta.write_text(fuente, encoding="utf-8")
            salida = Path(tmp) / "out"
            proc = subprocess.run(
                [exe] + args_de(str(ruta), str(salida)),
                capture_output=True, text=True, timeout=25,
                cwd=tmp,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode == 0:
                if log:
                    log(f"✅ {exe}: el código compila.")
                return (True, "")

            errores = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()
            # Quedarse con las líneas que son de verdad errores, sin el ruido de
            # rutas temporales.
            utiles = [
                l.strip() for l in errores.split("\n")
                if re.search(r"\berror\b", l, re.IGNORECASE) and "aborting" not in l
            ]
            resumen = "; ".join(utiles[:3]) or errores.split("\n")[0][:200]
            resumen = resumen.replace(str(ruta), "el código").replace(tmp, "")
            if log:
                log(f"❌ {exe} rechaza el código: {resumen[:180]}")
            return (False, resumen[:400])
    except subprocess.TimeoutExpired:
        return (True, "")            # el compilador tardó demasiado: no bloquear
    except Exception:
        return (True, "")            # cualquier problema de entorno: no bloquear


def _quedan_huecos(codigo: str) -> list:
    """¿Se quedó algún hueco sin rellenar? Devuelve sus líneas.

    Es el verificador que responde a "pueden haber varios campos que llenar":
    si el modelo rellenó dos de tres, aquí se ve.
    """
    return [h["linea"] for h in _huecos(codigo)]


# Fallos que son COSMÉTICOS: el código funciona, solo cambió una preferencia de
# formato. No justifican rehacer el ejercicio.
#
# Esta separación es importante. Antes cualquier desvío, incluido "las comillas
# cambiaron de " a '", se trataba como "no quedó bien" y disparaba una
# reescritura completa. Resultado: VIERNES rellenaba bien, se autorechazaba y lo
# volvía a hacer, a veces peor. Un cambio de comillas no rompe nada; una llave
# perdida o un hueco sin rellenar sí.
_MARCAS_COSMETICAS = (
    "las comillas cambiaron",
    "cambió el uso del punto y coma",
    "la sangría pasó de",
    "llave(s) cambiaron de sitio",
)


def _es_cosmetico(fallo: str) -> bool:
    return any(m in fallo for m in _MARCAS_COSMETICAS)


def _clasificar(fallos: list) -> tuple[list, list]:
    """Separa los fallos en (bloqueantes, cosméticos).

    Bloqueante = el código quedó roto o incompleto y hay que actuar.
    Cosmético  = solo cambió el formato; se avisa y se sigue.
    """
    bloq = [f for f in fallos if not _es_cosmetico(f)]
    cosm = [f for f in fallos if _es_cosmetico(f)]
    return (bloq, cosm)


def _auditar(original: str, nuevo: str, huecos: list = None,
             rellenos: list = None, solo_bloqueantes: bool = False,
             lenguaje: str = "", compilar: bool = False, log=None) -> list:
    """Pasa el resultado por todos los verificadores. Devuelve los fallos.

    Capas, de la más objetiva a la más fina:
      1. respeto al código original (líneas y símbolos que no deben perderse)
      2. estilo (sangría, llaves, comillas, punto y coma)
      3. sintaxis plausible (agrupadores y cadenas)
      4. huecos pendientes
      5. coherencia entre rellenos (ramas del mismo if que se repiten)
      6. COMPILACIÓN real, si hay compilador y se pide (compilar=True)

    Con solo_bloqueantes=True se descartan los desvíos cosméticos, que es lo que
    conviene cuando la respuesta va a decidir si se reescribe el editor.
    """
    fallos = []

    problema = _revisar_respeto(original, nuevo)
    if problema:
        fallos.append(problema)

    fallos.extend(_validar_estilo(original, nuevo))
    fallos.extend(_sintaxis_plausible(nuevo))

    pendientes = _quedan_huecos(nuevo)
    if pendientes:
        fallos.append("quedaron huecos sin rellenar en la(s) línea(s) "
                      + ", ".join(str(n) for n in pendientes))

    # La compilación es el único verificador que detecta errores de SEMÁNTICA
    # (un método que no existe, tipos que no encajan). Va al final porque es el
    # más lento, y solo si el resto no encontró nada grave.
    if compilar and lenguaje and not fallos:
        compila, errores = _compilar(nuevo, lenguaje, log)
        if not compila:
            fallos.append(f"no compila: {errores}")

    # Rellenos repetidos en ramas distintas de la misma cadena if/else if: es el
    # error de razonamiento típico cuando hay varios campos.
    if rellenos:
        vistos = {}
        for i, r in enumerate(rellenos):
            clave = _normalizar(r)
            if not clave:
                continue
            if clave in vistos:
                fallos.append(
                    f"el hueco {i + 1} repite lo mismo que el hueco "
                    f"{vistos[clave] + 1} («{r.strip()}»)")
            else:
                vistos[clave] = i

    if solo_bloqueantes:
        return _clasificar(fallos)[0]
    return fallos


def _corregir_rellenos(info: dict, actual: str, huecos: list, rellenos: list,
                       fallos: list, lenguaje: str, extra: str = "",
                       log=None) -> list | None:
    """Segunda pasada: se le dicen los fallos al modelo y se le piden mejores.

    Devuelve la lista corregida, o None si no hubo forma. Se le da el diagnóstico
    concreto en vez de repetir la pregunta a secas: así no vuelve a caer en lo
    mismo.
    """
    intento = "\n".join(
        f"HUECO_{i + 1} (línea {h['linea']}): pusiste «{r}»"
        for i, (h, r) in enumerate(zip(huecos, rellenos))
    )
    prompt = f"""Tu propuesta anterior para este ejercicio de {lenguaje} tiene fallos.

ENUNCIADO:
{info.get('enunciado') or '(no legible)'}

CÓDIGO ORIGINAL DEL EDITOR (no se puede alterar salvo en los huecos):
{actual}

LO QUE PROPUSISTE:
{intento}

FALLOS DETECTADOS:
{chr(10).join('- ' + f for f in fallos)}

{('INSTRUCCIÓN EXTRA DEL USUARIO: ' + extra) if extra else ''}

Corrige SOLO los rellenos. Cada uno es únicamente el texto que va dentro de su
hueco, sin repetir el código de alrededor y sin paréntesis de más.

Si el fallo dice "no compila", el error es de VERDAD: lo ha dicho el compilador,
no una suposición. Usa solo métodos y funciones que existan de verdad en
{lenguaje} y en su biblioteca estándar. No inventes métodos que suenen
razonables: si no estás seguro de que un método exista, resuélvelo con
operadores y comparaciones básicas, que siempre funcionan.

Devuelve SOLO este JSON:
{{
  "rellenos": [{', '.join(f'"HUECO_{i}"' for i in range(1, len(huecos) + 1))}],
  "explicacion": "qué corregiste, en una frase"
}}"""

    raw = _post([
        {"role": "system", "content": (
            "Corriges tus propios rellenos de código a partir de un diagnóstico. "
            "Respondes solo con JSON válido."
        )},
        {"role": "user", "content": prompt},
    ], max_tokens=1200, temperature=0.0)

    if raw.startswith("__ERROR__"):
        return None

    sol = _json_from(raw)
    nuevos = sol.get("rellenos")
    if not isinstance(nuevos, list) or len(nuevos) != len(huecos):
        return None
    nuevos = [("" if r is None else str(r)) for r in nuevos]
    if not any(r.strip() for r in nuevos):
        return None
    return _limpiar_rellenos(actual, huecos, nuevos, log)


def _resolver(info: dict, extra: str = "", log=None, codigo_real: str = "") -> dict:
    """Genera la solución como EDICIONES MÍNIMAS sobre lo que ya hay en el editor.

    Antes se pedía "el archivo completo para reemplazar todo el editor" y de ahí
    venían los dos problemas típicos: VIERNES borraba un ejercicio entero para
    volver a escribirlo desde cero (aunque solo faltara rellenar una condición) y
    en el camino cambiaba el estilo del código ajeno. Ahora se pide una lista de
    reemplazos exactos ("buscar" / "reemplazar") y el archivo completo queda solo
    como respaldo para cuando las ediciones no se puedan aplicar.

    'codigo_real' es el texto leído del editor por portapapeles: es literal, así
    que los fragmentos de "buscar" se pueden anclar con seguridad. Si no está
    disponible se usa la transcripción por visión, que puede tener erratas.
    """
    if log:
        log("🧠 Resolviendo el problema...")

    lenguaje = info.get("lenguaje") or "javascript"
    actual = codigo_real or info.get("codigo_actual") or ""
    fiable = bool(codigo_real)
    hueco = (info.get("hueco_a_completar") or "").strip()
    est_txt = _describir_estilo(_estilo(actual)) if actual else ""

    prompt = f"""Resuelve este ejercicio de programación con el MÍNIMO cambio posible.

LENGUAJE: {lenguaje}

ENUNCIADO:
{info.get('enunciado') or '(no legible)'}

CÓDIGO QUE HAY AHORA MISMO EN EL EDITOR{' (texto literal, exacto)' if fiable else ' (transcrito de la pantalla, puede tener erratas)'}:
{actual or '(vacío)'}
{('HUECO QUE HAY QUE RELLENAR (cambia SOLO esto): ' + hueco) if hueco else ''}

{('ESTILO QUE HAY QUE MANTENER: ' + est_txt) if est_txt else ''}

{('INSTRUCCIÓN EXTRA DEL USUARIO: ' + extra) if extra else ''}

REGLA PRINCIPAL: no rehagas lo que ya está hecho. Si solo falta rellenar un
hueco (un `/* completar */`, un `TODO`, un `___`, una condición vacía, el cuerpo
de una función), cambia SOLO ese hueco. Está prohibido reformatear, renombrar
variables, cambiar el estilo de llaves o de comillas, reindentar, reordenar,
quitar comentarios o tocar los imports. Si el código ya hace algo de una manera,
se sigue con esa manera.

PROHIBIDO EXPRESAMENTE (son errores reales que hay que evitar):
- Quitar las llaves `{{` `}}` de un if/else porque el cuerpo tenga una sola
  línea. Si el original las tiene, y en su propia línea, se quedan igual.
- Juntar líneas o reducir el número de líneas del archivo.
- Cambiar `else if` por otra construcción, o reordenar las ramas.
- Rellenar solo el primer hueco si hay varios: hay que rellenar TODOS, cada uno
  con lo que le corresponde, dejando el código de en medio intacto.
El resultado debe tener, como mínimo, tantas líneas y tantas llaves como el
original.

Devuelve SOLO un objeto JSON con esta forma exacta:
{{
  "ediciones": [
    {{"buscar": "texto EXACTO que está ahora en el editor", "reemplazar": "texto nuevo"}}
  ],
  "codigo": "el archivo completo YA con las ediciones aplicadas",
  "explicacion": "2 o 3 frases en español, para leer en voz alta, sobre qué cambiaste",
  "confianza": "alta|media|baja"
}}

Reglas de "ediciones" (es la vía principal):
- La lista más CORTA que resuelve el ejercicio. Una sola edición si basta con una.
- "buscar" se copia LITERALMENTE del código de arriba, con sus mismos espacios y
  mayúsculas, y debe aparecer UNA SOLA VEZ. Si el fragmento es ambiguo, alárgalo
  con lo que tenga alrededor hasta que sea único.
- Para rellenar un hueco, "buscar" es el hueco (ej: "/* completar */") y
  "reemplazar" es lo que va ahí. No incluyas la línea entera si no hace falta.
- Deja "ediciones": [] SOLO si el editor está vacío o si de verdad hay que
  escribir el archivo desde cero.
- Nunca uses una edición para reformatear ni para reescribir código que ya es
  correcto.

Reglas de "codigo":
- El archivo íntegro tal y como queda tras aplicar las ediciones.
- Conserva el resto del archivo carácter por carácter.
- Sin ```, sin texto explicativo, sin console.log de depuración.
- Debe pasar los ejemplos del enunciado.
- Usa \\n para los saltos de línea y escapa las comillas correctamente."""

    raw = _post([
        {"role": "system", "content": (
            "Eres un programador experto que edita el código de otra persona. "
            "Cambias lo mínimo y respetas el estilo existente. Respondes solo con JSON válido."
        )},
        {"role": "user", "content": prompt},
    ], max_tokens=3000, temperature=0.1)

    if raw.startswith("__ERROR__"):
        return {"error": raw[9:]}

    sol = _json_from(raw)
    codigo = (sol.get("codigo") or "").strip()

    # Respaldo: si el modelo ignoró el JSON y devolvió un bloque markdown.
    if not codigo:
        m = re.search(r"```(?:\w+)?\s*\n(.*?)```", raw, re.DOTALL)
        if m:
            codigo = m.group(1).strip()
            sol = {"codigo": codigo, "explicacion": "", "confianza": "media"}

    ediciones = sol.get("ediciones")
    if not isinstance(ediciones, list):
        ediciones = []
    # Solo ediciones con forma válida.
    ediciones = [
        e for e in ediciones
        if isinstance(e, dict) and (e.get("buscar") or "").strip()
    ]

    if not codigo and not ediciones:
        return {"error": "El modelo no devolvió código utilizable."}

    sol["codigo"] = codigo
    sol["ediciones"] = ediciones
    return sol


# ─────────────── 2b. Convertir las ediciones en el texto final ─────────────

def _buscar_flexible(texto: str, aguja: str) -> tuple[int, int] | None:
    """Localiza `aguja` en `texto` tolerando diferencias de espacios en blanco.

    El modelo copia el fragmento de una transcripción, así que puede traer un
    espacio de más o de menos. Se busca con los espacios convertidos en \\s+.
    Solo vale si hay UNA coincidencia: con varias no se sabe cuál tocar.
    """
    partes = [re.escape(p) for p in aguja.split()]
    if not partes:
        return None
    patron = r"\s+".join(partes)
    hallados = list(re.finditer(patron, texto))
    if len(hallados) != 1:
        return None
    m = hallados[0]
    return (m.start(), m.end())


def _aplicar_ediciones(actual: str, ediciones: list) -> tuple[str | None, str]:
    """Aplica los reemplazos sobre el texto real del editor.

    Devuelve (texto_resultante, "") o (None, motivo). Si algo no encaja se
    devuelve None y quien llama se queda con el archivo completo de respaldo:
    es mejor reescribir todo que dejar el código a medio cambiar.
    """
    if not actual or not ediciones:
        return (None, "sin ediciones que aplicar")

    texto = actual
    for ed in ediciones:
        buscar = ed.get("buscar") or ""
        reemplazar = ed.get("reemplazar")
        reemplazar = "" if reemplazar is None else str(reemplazar)
        if not buscar:
            continue

        n = texto.count(buscar)
        if n == 1:
            texto = texto.replace(buscar, reemplazar, 1)
            continue
        if n > 1:
            return (None, f"el fragmento «{buscar[:32]}» aparece {n} veces")

        pos = _buscar_flexible(texto, buscar)
        if pos is None:
            return (None, f"no encontré «{buscar[:32]}» en el editor")
        texto = texto[:pos[0]] + reemplazar + texto[pos[1]:]

    if _normalizar(texto) == _normalizar(actual):
        return (None, "las ediciones no cambian nada")
    return (texto, "")


def _revisar_respeto(actual: str, nuevo: str) -> str:
    """¿La solución respetó el código que ya estaba? Devuelve el problema, o "".

    Sirve de red de seguridad contra el vicio típico del modelo: "mejorar" el
    estilo ajeno. El caso real que motivó esto era un ejercicio de C# con las
    llaves en su propia línea que volvió con las llaves eliminadas y de 16 líneas
    pasó a 13: el código funcionaba, pero no era lo que el usuario tenía.

    Solo mira señales objetivas, no opiniones de estilo:
      - llaves, paréntesis o corchetes que desaparecen
      - el archivo encoge de golpe (líneas juntadas)
      - líneas que estaban y ya no están, sin ser las que se rellenaron
    """
    if not actual or not nuevo:
        return ""

    # 1) Símbolos estructurales que se pierden. El relleno de un hueco puede
    #    añadir paréntesis, pero no debería quitar llaves que ya existían.
    for simbolo, nombre in (("{", "llaves de apertura"), ("}", "llaves de cierre"),
                            ("[", "corchetes"), ("]", "corchetes de cierre")):
        antes, despues = actual.count(simbolo), nuevo.count(simbolo)
        if despues < antes:
            return f"desaparecieron {antes - despues} {nombre}"

    # 1b) Paréntesis descompensados en una línea que antes estaba bien: señal de
    #     que el relleno repitió el contexto o metió un paréntesis de sobra.
    viejas = {_normalizar(l) for l in _lf(actual).split("\n")}
    for i, linea in enumerate(_lf(nuevo).split("\n"), start=1):
        if not linea.strip() or _normalizar(linea) in viejas:
            continue
        # Una línea puede abrir un bloque legítimamente (`if (x) {`), así que
        # solo se miran los paréntesis, y tanto el número como el orden: un
        # `a > b) && (c` cuadra en cantidad pero cierra antes de abrir.
        solo_parentesis = re.sub(r"[^()]", "", linea)
        if not _equilibrado(solo_parentesis):
            return f"la línea {i} quedó con los paréntesis descompensados"

    a = _lf(actual).split("\n")
    b = _lf(nuevo).split("\n")
    a_utiles = [l for l in a if l.strip()]
    b_utiles = [l for l in b if l.strip()]

    # 2) El archivo se comprime: señal de líneas juntadas o bloques eliminados.
    if len(b_utiles) < len(a_utiles):
        return f"el código pasó de {len(a_utiles)} a {len(b_utiles)} líneas con contenido"

    # 3) Líneas que DESAPARECIERON del todo. Se ignoran las que contenían un
    #    hueco (esas cambian por definición) y se comparan sin espacios, para que
    #    un cambio de sangría no cuente.
    #
    #    Una línea que solo se MODIFICÓ no cuenta como perdida: cambiar
    #    `print("si")` por `print('si')` es un cambio de estilo, no una pérdida
    #    de código, y contarlo como pérdida hacía que se rechazara y se
    #    reescribiera todo. Se considera perdida solo si no queda ninguna línea
    #    parecida en el resultado.
    lineas_hueco = {h["linea"] for h in _huecos(actual)}
    restantes = [_normalizar(l) for l in b_utiles]
    perdidas = 0
    for i, linea in enumerate(a, start=1):
        if not linea.strip() or i in lineas_hueco:
            continue
        clave = _normalizar(linea)
        if clave in restantes:
            restantes.remove(clave)
            continue
        # ¿Hay alguna línea del resultado que sea claramente esta, modificada?
        parecida = next(
            (r for r in restantes if _similitud(clave, r) >= 0.7), None)
        if parecida is not None:
            restantes.remove(parecida)
            continue
        perdidas += 1
    if perdidas:
        return f"se perdieron {perdidas} línea(s) del código original"

    return ""


def _bloque_cambiado(actual: str, nuevo: str) -> tuple[int, int, list] | None:
    """Zona de líneas que hay que reemplazar para pasar de `actual` a `nuevo`.

    Devuelve (linea_inicial, cuántas líneas viejas se sustituyen, líneas nuevas),
    o None si no merece la pena la edición quirúrgica (cambia casi todo, las
    líneas son larguísimas y el editor puede estar plegándolas, o son iguales).
    """
    a = _lf(actual).split("\n")
    b = _lf(nuevo).split("\n")

    if a == b:
        return None
    if not a or not any(l.strip() for l in a):
        return None            # editor vacío: no hay nada que conservar

    # Con líneas muy largas el editor puede estar plegándolas, y entonces la
    # flecha abajo se mueve por línea VISUAL y la selección saldría descuadrada.
    if any(len(l) > 120 for l in a):
        return None

    i = 0
    while i < len(a) and i < len(b) and a[i] == b[i]:
        i += 1
    j = 0
    while j < (len(a) - i) and j < (len(b) - i) and a[len(a) - 1 - j] == b[len(b) - 1 - j]:
        j += 1

    viejas = a[i:len(a) - j]
    nuevas = b[i:len(b) - j]

    # Inserción pura: no hay ninguna línea que sustituir. Se arrastra una línea
    # de contexto para tener algo que seleccionar.
    while not viejas:
        if i > 0:
            i -= 1
        elif j > 0:
            j -= 1
        else:
            return None
        viejas = a[i:len(a) - j]
        nuevas = b[i:len(b) - j]

    # Si toca casi todo el archivo, sale más limpio reescribirlo entero.
    if len(viejas) > max(4, int(len(a) * 0.6)):
        return None

    return (i, len(viejas), nuevas)


# ───────────────────────────── 3. ACTUAR: escribir en el editor ────────────

def _pyautogui():
    try:
        import pyautogui
        pyautogui.FAILSAFE = False
        pyautogui.PAUSE = 0.02
        return pyautogui
    except ImportError:
        return None


# Candado global: impide que dos ejecuciones del agente escriban a la vez.
# Sin él, si el modelo vuelve a llamar a la herramienta mientras la primera
# llamada está escribiendo, las dos teclean sobre el mismo editor y el
# resultado queda mezclado y el editor se traba.
import threading as _threading
_ESCRIBIENDO = _threading.Lock()

# Plan pendiente entre la fase de anuncio y la de escritura.
# El flujo es de dos turnos: primero 'plan' lee la pantalla, resuelve y ANUNCIA
# qué va a hacer; después 'apply' escribe lo ya resuelto. Así el usuario oye el
# plan antes de que el teclado se mueva, y no se repite el trabajo de análisis.
_PLAN: dict = {}
_PLAN_TTL = 600   # segundos que el plan sigue siendo válido


def plan_pendiente() -> bool:
    """¿Quedó un plan anunciado, PARA EL EDITOR, y sin escribir?

    Lo consulta main.py al cerrarse el turno: si el modelo anunció el plan pero
    se le olvidó llamar a action='apply', el trabajo se quedaba a medias y el
    usuario veía cómo VIERNES decía "ahora lo escribo" y no escribía nada.

    La condición del destino es imprescindible. `solve` también se usa para LEER
    el ejercicio cuando la solución va a otro sitio (un archivo en el escritorio,
    una explicación en voz alta), y ahí el editor no se toca. Sin esta
    comprobación, pedir "mira el ejercicio y guarda la solución en un archivo"
    acababa con el código tecleado encima del editor del usuario, que es
    justamente lo que no había pedido.
    """
    if not _PLAN.get("codigo"):
        return False
    if not _PLAN.get("para_editor"):
        return False
    if time.time() - _PLAN.get("ts", 0) > _PLAN_TTL:
        _PLAN.clear()
        return False
    return True


def descartar_plan():
    """Olvida el plan pendiente (el usuario cambió de tema o canceló)."""
    _PLAN.clear()


def _enfocar_editor(caja, hint_hwnd=None, log=None) -> tuple[int, int] | None:
    """Hace clic dentro del área de texto del editor para poner el cursor ahí.

    Sin esto la escritura se va a donde estuviera el foco (la barra de
    direcciones, el chat de VIERNES, etc.), que es una de las causas de que
    'no escriba nada'.
    """
    pg = _pyautogui()
    if pg is None:
        return None

    # Traer al frente la ventana que el usuario tenía delante.
    if hint_hwnd:
        try:
            import ctypes
            u = ctypes.windll.user32
            if u.IsWindow(hint_hwnd):
                if u.IsIconic(hint_hwnd):
                    u.ShowWindow(hint_hwnd, 9)   # SW_RESTORE
                u.SetForegroundWindow(hint_hwnd)
                time.sleep(0.25)
        except Exception:
            pass

    if not (isinstance(caja, list) and len(caja) == 4):
        return None

    log_w, log_h = pg.size()
    try:
        ymin, xmin, ymax, xmax = [float(v) for v in caja]
    except Exception:
        return None

    # Punto de clic: centro horizontal del editor, pero cerca del borde
    # superior del área de texto. Si se hace clic en el centro vertical se
    # cae debajo de la última línea y algunos editores no colocan el cursor.
    fx = ((xmin + xmax) / 2.0) / 1000.0
    fy = (ymin + (ymax - ymin) * 0.18) / 1000.0
    x = max(0, min(int(fx * log_w), log_w - 1))
    y = max(0, min(int(fy * log_h), log_h - 1))

    pg.moveTo(x, y, duration=0.2)
    time.sleep(0.05)
    pg.click()
    time.sleep(0.18)
    if log:
        log(f"🖱 Editor enfocado en ({x}, {y})")
    return (x, y)


def _seleccionar_todo(pg, tipo_editor: str = ""):
    """Selecciona y borra todo el contenido del editor.

    Monaco y CodeMirror responden a Ctrl+A dentro del área de texto. Se envía
    además Ctrl+Home + Ctrl+Shift+End como refuerzo, porque en algunos editores
    web el primer Ctrl+A lo captura la página y selecciona todo el documento.
    """
    pg.hotkey("ctrl", "a")
    time.sleep(0.08)
    pg.hotkey("ctrl", "home")
    time.sleep(0.05)
    pg.hotkey("ctrl", "shift", "end")
    time.sleep(0.08)
    pg.press("delete")
    time.sleep(0.12)


def _escribir_por_portapapeles(pg, codigo: str, log=None) -> bool:
    """Método principal: portapapeles + Ctrl+V.

    Es instantáneo y literal: no lo toca la auto-indentación ni el auto-cierre
    de llaves, y respeta acentos y símbolos. Se restaura el portapapeles del
    usuario al terminar.
    """
    try:
        import pyperclip
    except ImportError:
        return False

    previo = None
    try:
        previo = pyperclip.paste()
    except Exception:
        pass

    try:
        pyperclip.copy(codigo)
        time.sleep(0.12)
        # Confirmar que el portapapeles realmente tiene el código: si el
        # sistema lo bloquea, pegar dejaría el contenido anterior.
        try:
            if pyperclip.paste() != codigo:
                return False
        except Exception:
            pass
        pg.hotkey("ctrl", "v")
        time.sleep(0.35)
        if log:
            log(f"⌨ Código pegado ({len(codigo)} caracteres)")
        return True
    except Exception:
        return False
    finally:
        # Dentro de una sesión de escritura NO se restaura aquí: lo hace el
        # bloque al terminar. Restaurar en medio pisaba las lecturas siguientes.
        _restaurar_clip_si_suelto(previo)


def _escribir_no_ascii(pg, ch: str):
    """Emite un carácter que pyautogui.write() no sabe mandar (tildes, ñ, símbolos).

    Se manda por SendInput/Unicode, que envía el carácter directamente. Antes se
    hacía copiando al portapapeles y pegando cada letra: además de lento, le
    pisaba al usuario lo que tuviera copiado en medio de la escritura.
    """
    try:
        from actions.text_input import _caracter_unicode
        if _caracter_unicode(ch):
            time.sleep(0.02)
            return
    except Exception:
        pass

    # Reserva: portapapeles.
    try:
        import pyperclip
        pyperclip.copy(ch)
        time.sleep(0.02)
        pg.hotkey("ctrl", "v")
        time.sleep(0.02)
    except Exception:
        pass


def _escribir_tecleando(pg, codigo: str, log=None, velocidad: str = "normal",
                        cancelado=None) -> bool:
    """Teclea el código carácter por carácter, como si lo escribiera una persona.

    Es el método por defecto: se ve a VIERNES escribir. Para que salga limpio hay
    que neutralizar la ayuda del editor:

    - Indentación: se escribe el contenido sin su sangría y luego, tras cada
      Enter, se borra con Shift+Home la sangría que el editor acaba de poner y
      se escribe la correcta. Si no, la automática y la propia se suman y todo
      se va hacia la derecha.
    - Auto-cierre: cuando toca escribir un carácter de cierre — ) ] } " ' ` —
      se comprueba si el editor ya lo puso solo. Si el siguiente carácter en
      pantalla es justo ese, en vez de teclearlo se pasa por encima con la
      flecha derecha. Esto evita los )) y }} duplicados.
    - Autocompletado: tras un punto o unas comillas los editores abren un popup
      que se traga el siguiente Enter. Se envía Escape antes de cada salto.

    'velocidad' controla el ritmo: lento | normal | rapido | instantaneo.
    """
    # Ritmo con suelo mínimo: los editores web procesan cada pulsación en
    # JavaScript y por debajo de ~20 ms empiezan a perderse letras (de ahí los
    # `e if` en vez de `else if`). Ni "instantaneo" baja de ahí; para ir de
    # verdad rápido está el pegado, que es instantáneo y literal.
    ritmos = {
        "lento":       (0.055, 0.16),
        "normal":      (0.030, 0.08),
        "rapido":      (0.022, 0.05),
        "instantaneo": (0.020, 0.04),
    }
    d_char, d_linea = ritmos.get(velocidad, ritmos["normal"])

    lineas = _lf(codigo).split("\n")
    if log:
        log(f"⌨ Escribiendo {len(lineas)} líneas a ritmo {velocidad}...")

    cierres = {")", "]", "}", '"', "'", "`"}

    for i, linea in enumerate(lineas):
        if cancelado is not None and cancelado.is_set():
            if log:
                log("⏹ Escritura cancelada.")
            return False

        n_sangria = len(linea) - len(linea.lstrip(" \t"))
        sangria = linea[:n_sangria].replace("\t", "    ")
        contenido = linea[n_sangria:]

        if i > 0:
            # Cerrar cualquier popup de autocompletado antes del salto: si está
            # abierto, se come el Enter y la línea no se parte.
            pg.press("escape")
            time.sleep(0.01)
            pg.press("enter")
            time.sleep(0.02)

            # Quitar la sangría automática del editor SIN usar Delete.
            #
            # Aquí estaba el fallo que borraba las llaves: shift+Home selecciona
            # de la sangría al margen, pero si el editor no puso sangría la
            # selección queda VACÍA y entonces Delete borra hacia adelante, o
            # sea que une la línea con la siguiente y se lleva por delante la
            # llave que el auto-cierre había dejado abajo. De ahí que el
            # resultado quedara sin ninguna `{` ni `}`.
            #
            # La forma segura es sustituir la selección escribiendo encima, que
            # con selección vacía simplemente inserta y no borra nada.
            pg.hotkey("shift", "home")
            time.sleep(0.012)
            if sangria:
                pg.write(sangria, interval=0)
            else:
                # Un espacio reemplaza la selección (si la hay) y el retroceso
                # lo quita: nunca se borra hacia adelante.
                pg.write(" ", interval=0)
                time.sleep(0.008)
                pg.press("backspace")
            time.sleep(0.012)
        elif sangria:
            pg.write(sangria, interval=0)

        if not contenido.strip():
            time.sleep(d_linea)
            continue

        # Pegar la línea completa es MUCHO más fiable que teclearla: entra de
        # una vez, literal, sin que el auto-cierre añada nada ni el editor pierda
        # pulsaciones. Se sigue haciendo línea por línea para que el usuario vea
        # escribir, que es el sentido de este método.
        if velocidad != "lento" and _pegar_sobre_seleccion(pg, contenido):
            time.sleep(d_linea)
            continue

        for ch in contenido:
            # Si el editor ya autocerró este carácter, saltarlo en vez de
            # duplicarlo. Solo aplica si está en ESTA línea: un `}` que el
            # editor dejó en la línea de abajo no es un duplicado, es la llave
            # que toca escribir aquí.
            if ch in cierres and _ya_esta_ahi(pg, ch, misma_linea=True):
                pg.press("right")
                time.sleep(d_char)
                continue
            if ch.isascii():
                pg.write(ch, interval=0)
            else:
                _escribir_no_ascii(pg, ch)
            if d_char:
                time.sleep(d_char)

        time.sleep(d_linea)

    return True


def _ya_esta_ahi(pg, ch: str, misma_linea: bool = False) -> bool:
    """¿El carácter a la derecha del cursor es ya `ch` (auto-cerrado por el editor)?

    Se comprueba seleccionando un carácter con Shift+Right, copiándolo y
    deshaciendo la selección. Es una lectura, no una modificación.

    Con misma_linea=True solo cuenta si el carácter está en la línea del cursor.
    Importa para las llaves: si Shift+Right salta al renglón siguiente, lo que se
    copia incluye el salto de línea, y confundir eso con un auto-cierre hace que
    se salte una llave que sí había que escribir.
    """
    try:
        import pyperclip
    except ImportError:
        return False
    try:
        centinela = "\x00__nada__"
        pyperclip.copy(centinela)
        pg.hotkey("shift", "right")
        time.sleep(0.012)
        pg.hotkey("ctrl", "c")
        time.sleep(0.035)
        sel = pyperclip.paste()
        # Colapsar la selección de vuelta a la izquierda para no alterar nada.
        pg.hotkey("shift", "left")
        time.sleep(0.008)
        if sel == centinela:
            return False           # no había nada que copiar: fin de documento
        if misma_linea and ("\n" in sel or "\r" in sel):
            return False           # el carácter está en otra línea: no es duplicado
        return sel == ch
    except Exception:
        return False


def _limpiar_sobrantes(pg):
    """Borra lo que el auto-cierre del editor pudo dejar debajo del cursor.

    Al pegar o teclear, un editor que auto-cierra llaves puede dejar `}`
    huérfanas al final. Se selecciona desde el cursor hasta el final del
    documento y se borra.

    OJO: esto solo vale cuando se ha reescrito el archivo ENTERO. En una edición
    parcial borraría todo el código que va después del trozo cambiado.
    """
    pg.hotkey("ctrl", "shift", "end")
    time.sleep(0.06)
    pg.press("delete")
    time.sleep(0.08)


def _ir_a(pg, linea: int, columna: int):
    """Coloca el cursor en (línea, columna), ambas base 0, con teclado.

    Se usa Ctrl+Home y flechas en vez de clics porque no depende de la fuente ni
    del zoom del editor: dar con la columna exacta a golpe de ratón es imposible.
    """
    pg.press("escape")
    time.sleep(0.02)
    pg.hotkey("ctrl", "home")
    time.sleep(0.08)
    if linea > 0:
        pg.press("down", presses=linea, interval=0.01)
        time.sleep(0.04)
    pg.press("home")
    time.sleep(0.03)
    if columna > 0:
        pg.press("right", presses=columna, interval=0.006)
        time.sleep(0.04)


def _linea_actual(pg) -> str | None:
    """Lee la línea donde está el cursor, sin modificarla.

    Se selecciona de Home a End, se copia y se colapsa la selección. Sirve para
    COMPROBAR que el cursor está donde creemos antes de borrar nada: sin esta
    verificación, un desfase de posición se traduce en código destrozado.
    """
    try:
        import pyperclip
    except ImportError:
        return None
    try:
        centinela = "__JARVIS_LINEA__"
        pyperclip.copy(centinela)
        pg.press("home")
        time.sleep(0.02)
        pg.hotkey("shift", "end")
        time.sleep(0.035)
        pg.hotkey("ctrl", "c")
        # Sondeo adaptativo (ver _leer_editor_por_portapapeles): esta función se
        # llama una vez por línea comprobada, así que el tiempo fijo se acumulaba.
        leido = centinela
        esperado = 0.0
        while esperado < 0.3:
            time.sleep(0.03)
            esperado += 0.03
            actual = pyperclip.paste()
            if actual != centinela:
                leido = actual
                break
        pg.press("home")          # colapsar la selección sin borrar
        time.sleep(0.02)
        if leido == centinela:
            return ""             # línea vacía: no había nada que copiar
        return leido
    except Exception:
        return None


def _rellenar_uno_a_uno(pg, actual: str, huecos: list, rellenos: list, log=None,
                        velocidad="normal", cancelado=None) -> bool:
    """Sustituye cada hueco por su relleno, uno a uno, sin tocar nada más.

    Por cada hueco: se lleva el cursor a su línea, se COMPRUEBA leyéndola que es
    la que toca, se selecciona solo los caracteres del hueco y se escribe encima.
    El resto del archivo (llaves, sangría, líneas en blanco) no se toca.

    Se recorren de ABAJO hacia arriba para que rellenar uno no desplace los que
    quedan.

    La comprobación de la línea no es un lujo: si el cursor no está donde se
    cree, se aborta y se deja el trabajo al método general en vez de borrar a
    ciegas. Un fallo aquí destroza el código del usuario.
    """
    # Las posiciones de los huecos vienen medidas sobre el texto normalizado, así
    # que hay que partir en líneas ESE mismo texto. Mezclar \r\n con \n desplaza
    # las columnas un carácter por línea.
    actual = _lf(actual)
    lineas = actual.split("\n")

    # Offset de carácter en el que empieza cada línea.
    inicios = []
    acumulado = 0
    for l in lineas:
        inicios.append(acumulado)
        acumulado += len(l) + 1

    pares = sorted(zip(huecos, rellenos), key=lambda p: p[0]["ini"], reverse=True)

    for hueco, relleno in pares:
        if cancelado is not None and cancelado.is_set():
            if log:
                log("⏹ Relleno cancelado.")
            return False

        # Un hueco de varias líneas no se puede seleccionar con Shift+Right de
        # forma fiable: se deja para el método general.
        if "\n" in hueco["texto"]:
            if log:
                log("⚠ Hay un hueco de varias líneas; uso el método general.")
            return False

        n_linea = hueco["linea"] - 1
        if not (0 <= n_linea < len(lineas)):
            return False
        columna = hueco["ini"] - inicios[n_linea]
        largo = hueco["fin"] - hueco["ini"]
        esperada = lineas[n_linea]

        # Coherencia interna: en esa columna de esa línea debe estar el hueco.
        if columna < 0 or largo <= 0:
            return False
        if esperada[columna:columna + largo] != hueco["texto"]:
            if log:
                log("⚠ Descuadre al calcular la posición del hueco; "
                    "uso el método general.")
            return False

        try:
            _ir_a(pg, n_linea, 0)

            # Comprobar que el cursor cayó en la línea correcta ANTES de borrar.
            real = _linea_actual(pg)
            if real is not None and real.rstrip() != esperada.rstrip():
                if log:
                    log(f"⚠ Esperaba la línea {hueco['linea']} «{esperada.strip()}» "
                        f"pero el cursor está en «{real.strip()}». No borro nada; "
                        f"uso el método general.")
                return False

            # Ir a la columna del hueco y seleccionar solo sus caracteres.
            pg.press("home")
            time.sleep(0.03)
            if columna:
                pg.press("right", presses=columna, interval=0.006)
                time.sleep(0.04)
            for _ in range(largo):
                pg.hotkey("shift", "right")
                time.sleep(0.004)
            time.sleep(0.05)

            if log:
                log(f"✏ Línea {hueco['linea']}: «{hueco['texto']}» "
                    f"→ «{str(relleno)[:40]}»")

            # Escribir el relleno SOBRE la selección. No se pulsa Delete antes:
            # con la selección viva, el primer carácter ya la sustituye, y así
            # nunca queda un instante en el que el hueco esté borrado y el
            # cursor suelto (que es cuando el auto-indentado hace de las suyas).
            if not _escribir_en_seleccion(pg, str(relleno), velocidad, cancelado):
                return False

            # Comprobar que la línea quedó como debía. Los editores web pierden
            # pulsaciones cuando el teclado va rápido (así salió `e if` en vez
            # de `else if`), y una letra perdida deja el código sin compilar.
            deseada = esperada[:columna] + str(relleno) + esperada[columna + largo:]
            quedo = _linea_actual(pg)
            if quedo is not None and quedo.rstrip() != deseada.rstrip():
                if log:
                    log(f"⚠ La línea {hueco['linea']} quedó «{quedo.strip()}» "
                        f"y debía ser «{deseada.strip()}». Corrijo la línea.")
                if not _reescribir_linea(pg, deseada, log):
                    return False
        except Exception as e:
            if log:
                log(f"⚠ No pude rellenar el hueco de la línea {hueco['linea']}: {e}")
            return False

    return True


def _reescribir_linea(pg, deseada: str, log=None, intentos: int = 2) -> bool:
    """Deja la línea del cursor exactamente igual a `deseada`.

    Se usa como corrección cuando el editor se ha comido alguna pulsación:
    selecciona la línea entera y la escribe de nuevo, más despacio. Solo toca esa
    línea, nunca el resto del archivo.
    """
    for intento in range(intentos):
        try:
            pg.press("home")
            time.sleep(0.04)
            pg.hotkey("shift", "end")
            time.sleep(0.06)
            # La sangría se escribe aparte y el resto sobre la selección, para no
            # provocar la auto-indentación del editor.
            if not _escribir_en_seleccion(pg, deseada.strip() or " ", "lento"):
                continue
            # Reponer la sangría original al principio de la línea.
            sangria = deseada[:len(deseada) - len(deseada.lstrip())]
            if sangria:
                pg.press("home")
                time.sleep(0.04)
                pg.write(sangria.replace("\t", "    "), interval=0.02)
                time.sleep(0.05)
            quedo = _linea_actual(pg)
            if quedo is None or quedo.rstrip() == deseada.rstrip():
                return True
            if log:
                log(f"⚠ Reintento {intento + 1}: la línea sigue como "
                    f"«{quedo.strip()}».")
        except Exception:
            return False
    return False


# ────────────────── REPARACIÓN QUIRÚRGICA (en vez de rehacer) ──────────────
#
# Motivo de todo este bloque: cuando la verificación fallaba, el flujo saltaba
# directo a "Ctrl+A, borrar y reescribir el archivo entero". Eso es tirar a la
# basura un trabajo que casi siempre estaba bien salvo por una letra perdida, y
# encima la reescritura completa vuelve a pelearse con el auto-cierre y suele
# salir peor. Un profesional no rehace el archivo porque le falte una `l`: mira
# qué línea está mal y arregla esa línea.

def _diff_lineas(actual: str, deseado: str) -> list:
    """Lista de operaciones por LÍNEA para pasar de `actual` a `deseado`.

    Devuelve [{'op': 'reemplazar'|'insertar'|'borrar', 'linea': int, ...}, ...]
    con las líneas en base 0 referidas al texto ACTUAL, ordenadas de abajo hacia
    arriba para que aplicarlas no desplace las siguientes.

    Se usa SequenceMatcher para que el diff sea mínimo de verdad: si solo cambió
    una línea, solo sale una operación.
    """
    from difflib import SequenceMatcher

    a = _lf(actual).split("\n")
    b = _lf(deseado).split("\n")
    ops = []
    sm = SequenceMatcher(None, a, b, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        if tag == "replace":
            ops.append({"op": "reemplazar", "linea": i1,
                        "cuantas": i2 - i1, "nuevas": b[j1:j2]})
        elif tag == "delete":
            ops.append({"op": "borrar", "linea": i1, "cuantas": i2 - i1})
        elif tag == "insert":
            ops.append({"op": "insertar", "linea": i1, "nuevas": b[j1:j2]})
    # De abajo hacia arriba.
    ops.sort(key=lambda o: o["linea"], reverse=True)
    return ops


def _fijar_linea(pg, n_linea: int, texto: str, log=None) -> bool:
    """Deja la línea `n_linea` (base 0) exactamente igual a `texto`.

    Selecciona la línea de Home a End y pega el contenido nuevo encima. El pegado
    es literal, así que no hay auto-indentación ni auto-cierre que lo estropee, y
    solo se toca esa línea.
    """
    try:
        _ir_a(pg, n_linea, 0)
        pg.hotkey("shift", "end")
        time.sleep(0.05)
        # Pegar sustituye la selección de golpe. Con la línea vacía se pega un
        # texto vacío, que en la práctica es "borrar el contenido de la línea".
        if not _pegar_sobre_seleccion(pg, texto):
            # Sin portapapeles: se teclea, y la sangría aparte para que el
            # editor no la duplique.
            pg.hotkey("shift", "end")
            time.sleep(0.04)
            if not _escribir_en_seleccion(pg, texto.strip() or " ", "lento"):
                return False
            sangria = texto[:len(texto) - len(texto.lstrip())]
            if sangria:
                pg.press("home")
                time.sleep(0.04)
                pg.write(sangria.replace("\t", "    "), interval=0.02)
        time.sleep(0.06)
        quedo = _linea_actual(pg)
        return quedo is None or quedo.rstrip() == texto.rstrip()
    except Exception as e:
        if log:
            log(f"⚠ No pude fijar la línea {n_linea + 1}: {e}")
        return False


def _reparar(pg, deseado: str, log=None, vueltas: int = 3) -> tuple[bool, str]:
    """Lleva el editor a `deseado` cambiando SOLO las líneas que están mal.

    Es la alternativa a borrarlo todo. Lee el editor, calcula el diff por líneas
    y aplica únicamente esas operaciones. Repite hasta `vueltas` veces porque una
    reparación puede descubrir otra (o el editor puede volver a comerse una
    tecla), pero cada vuelta toca menos que la anterior.

    Devuelve (ok, motivo). Si el diff sale enorme, se rinde y deja que el flujo
    general reescriba: reparar 40 líneas de una en una no tiene sentido.
    """
    for vuelta in range(1, vueltas + 1):
        real = _leer_editor_por_portapapeles(pg)
        if real is None:
            return (False, "no pude leer el editor para repararlo")
        if _lf(real).rstrip() == _lf(deseado).rstrip():
            if log and vuelta > 1:
                log(f"✔ Reparado en {vuelta - 1} vuelta(s).")
            return (True, "")

        ops = _diff_lineas(real, deseado)
        if not ops:
            # Difieren solo en espacios del final: se da por bueno.
            return (True, "")

        tocadas = sum(o.get("cuantas", 0) or len(o.get("nuevas", [])) for o in ops)
        total = len(_lf(real).split("\n"))
        if tocadas > max(6, int(total * 0.5)):
            return (False, f"hay {tocadas} líneas mal de {total}; "
                           f"sale mejor reescribir")

        if log:
            resumen = ", ".join(
                f"{o['op']} línea {o['linea'] + 1}" for o in ops[:4]
            )
            log(f"🔧 Reparando {len(ops)} zona(s) sin tocar el resto: {resumen}"
                + (" ..." if len(ops) > 4 else ""))

        for o in ops:
            if o["op"] == "reemplazar":
                nuevas, cuantas = o["nuevas"], o["cuantas"]
                # Mismo número de líneas: cada una se fija en su sitio.
                if len(nuevas) == cuantas:
                    for k, txt in enumerate(nuevas):
                        if not _fijar_linea(pg, o["linea"] + k, txt, log):
                            return (False, f"no pude arreglar la línea "
                                           f"{o['linea'] + k + 1}")
                else:
                    # Cambia el número de líneas: se sustituye el bloque.
                    if not _reemplazar_bloque(pg, o["linea"], cuantas, nuevas,
                                              log, "rapido"):
                        return (False, f"no pude sustituir el bloque de la "
                                       f"línea {o['linea'] + 1}")
            elif o["op"] == "borrar":
                if not _borrar_lineas(pg, o["linea"], o["cuantas"], log):
                    return (False, f"no pude borrar la línea {o['linea'] + 1}")
            elif o["op"] == "insertar":
                if not _insertar_lineas(pg, o["linea"], o["nuevas"], log):
                    return (False, f"no pude insertar en la línea "
                                   f"{o['linea'] + 1}")

    real = _leer_editor_por_portapapeles(pg)
    if real is not None and _lf(real).rstrip() == _lf(deseado).rstrip():
        return (True, "")
    return (False, f"seguía mal después de {vueltas} vueltas de reparación")


def _borrar_lineas(pg, n_linea: int, cuantas: int, log=None) -> bool:
    """Borra `cuantas` líneas enteras a partir de `n_linea` (base 0).

    Se selecciona desde el inicio de la primera hasta el inicio de la siguiente
    a la última: así se lleva también el salto de línea y no quedan líneas vacías
    sueltas.
    """
    try:
        _ir_a(pg, n_linea, 0)
        for _ in range(cuantas):
            pg.hotkey("shift", "down")
            time.sleep(0.012)
        time.sleep(0.05)
        pg.press("delete")
        time.sleep(0.08)
        return True
    except Exception as e:
        if log:
            log(f"⚠ No pude borrar líneas en {n_linea + 1}: {e}")
        return False


def _insertar_lineas(pg, n_linea: int, nuevas: list, log=None) -> bool:
    """Inserta `nuevas` líneas ANTES de la línea `n_linea` (base 0).

    Se pega el bloque completo (contenido + salto final) al principio de la
    línea. Pegar es literal y de una sola vez, así que la línea que estaba ahí
    baja intacta y no interviene la auto-indentación.

    Antes esto se hacía pulsando Enter N veces y luego rellenando las líneas
    vacías, pero cada Enter dispara la auto-indentación del editor y el cursor
    acababa donde no debía.
    """
    try:
        _ir_a(pg, n_linea, 0)
        bloque = "\n".join(nuevas) + "\n"
        if _pegar_sobre_seleccion(pg, bloque):
            time.sleep(0.06)
            return True
        # Sin portapapeles: Enter para abrir hueco y fijar cada línea.
        for _ in nuevas:
            pg.press("enter")
            time.sleep(0.03)
        _ir_a(pg, n_linea, 0)
        for k, txt in enumerate(nuevas):
            if not _fijar_linea(pg, n_linea + k, txt, log):
                return False
        return True
    except Exception as e:
        if log:
            log(f"⚠ No pude insertar líneas en {n_linea + 1}: {e}")
        return False


def _deshacer_si_roto(pg, original: str, log=None, intentos: int = 12) -> bool:
    """Si el editor no está como al principio, deshace hasta recuperarlo.

    Un relleno que falla a mitad deja el código corrompido, y reescribir encima
    de esos restos empeora el resultado. Con Ctrl+Z se vuelve al punto de
    partida, que es un sitio conocido desde el que reintentar.
    """
    esperado = _normalizar(original)
    real = _leer_editor_por_portapapeles(pg)
    if real is not None and _normalizar(real) == esperado:
        return True            # ya está como estaba: nada que deshacer

    if log:
        log("↩ El editor quedó a medias: deshago los cambios para reintentar.")
    for _ in range(intentos):
        try:
            pg.hotkey("ctrl", "z")
            time.sleep(0.12)
        except Exception:
            return False
        real = _leer_editor_por_portapapeles(pg)
        if real is not None and _normalizar(real) == esperado:
            if log:
                log("↩ Código original recuperado.")
            return True
    if log:
        log("⚠ No pude recuperar el original con deshacer; reescribo el archivo.")
    return False


# Portapapeles del usuario, guardado UNA vez al empezar a escribir y restaurado
# UNA vez al terminar (ver _sesion_portapapeles).
#
# Antes cada operación de pegado lanzaba un hilo que restauraba el portapapeles
# 1 segundo después. Con varias operaciones seguidas (rellenar tres huecos, leer
# el editor, reparar una línea) esos hilos se disparaban EN MEDIO de la siguiente
# operación y le pisaban el portapapeles: la lectura del editor devolvía basura o
# None, y entonces la reparación se rendía y el flujo acababa borrando todo para
# reescribir. Con una sola restauración al final, eso no puede pasar.
_CLIP_USUARIO: dict = {}


@contextmanager
def _sesion_portapapeles(log=None):
    """Guarda el portapapeles del usuario y lo devuelve al salir.

    Todo el trabajo de escritura ocurre dentro de este bloque, así que las
    operaciones internas pueden usar el portapapeles a su antojo sin pisarse.
    """
    try:
        import pyperclip
        _CLIP_USUARIO["valor"] = pyperclip.paste()
        _CLIP_USUARIO["activa"] = True
    except Exception:
        _CLIP_USUARIO["activa"] = False
    try:
        yield
    finally:
        if _CLIP_USUARIO.get("activa") and _CLIP_USUARIO.get("valor") is not None:
            try:
                import pyperclip
                pyperclip.copy(_CLIP_USUARIO["valor"])
            except Exception:
                pass
        _CLIP_USUARIO.pop("activa", None)
        _CLIP_USUARIO.pop("valor", None)


def _restaurar_clip_si_suelto(previo):
    """Restaura el portapapeles solo si NO hay una sesión abierta.

    Dentro de una sesión no se toca: la restauración la hace el bloque al
    terminar, y hacerlo antes es justo lo que rompía las lecturas siguientes.
    """
    if _CLIP_USUARIO.get("activa") or previo is None:
        return
    try:
        import pyperclip
        pyperclip.copy(previo)
    except Exception:
        pass


def _pegar_sobre_seleccion(pg, texto: str) -> bool:
    """Sustituye la selección actual pegando `texto` con Ctrl+V.

    Es la forma más fiable de meter un trozo de código en un editor web: entra
    literal, de una sola vez, sin que el auto-cierre de paréntesis lo altere ni
    se pierdan pulsaciones.
    """
    try:
        import pyperclip
    except ImportError:
        return False

    previo = None
    try:
        previo = pyperclip.paste()
    except Exception:
        pass

    try:
        pyperclip.copy(texto)
        time.sleep(0.10)
        # Si el sistema bloquea el portapapeles, pegar metería otra cosa.
        try:
            if pyperclip.paste() != texto:
                return False
        except Exception:
            return False
        pg.hotkey("ctrl", "v")
        time.sleep(0.18)
        return True
    except Exception:
        return False
    finally:
        _restaurar_clip_si_suelto(previo)


def _escribir_en_seleccion(pg, texto: str, velocidad="normal", cancelado=None) -> bool:
    """Escribe `texto` sustituyendo la selección actual, en una sola línea.

    Primero intenta PEGAR: Ctrl+V sustituye la selección de golpe y entra
    literal, sin que el auto-cierre añada paréntesis ni el editor pierda
    pulsaciones. Si el portapapeles no está disponible, se teclea carácter a
    carácter esquivando los auto-cierres.
    """
    cierres = {")", "]", "}", '"', "'", "`"}

    # Relleno vacío (borrar el hueco y nada más): aquí sí hace falta Delete,
    # porque no hay ningún carácter que sustituya la selección.
    if not texto:
        try:
            pg.press("delete")
            time.sleep(0.05)
            return True
        except Exception:
            return False

    # Vía preferente: pegar. Es atómico y literal.
    if _pegar_sobre_seleccion(pg, texto):
        return True

    # Ritmo mínimo de 25 ms por carácter, aunque se pida "instantáneo". Los
    # editores web procesan cada pulsación en JavaScript y con el teclado muy
    # rápido se pierden letras: así salió `e if` en vez de `else if`. Un relleno
    # son unos pocos caracteres, la diferencia de tiempo no se nota.
    ritmos = {"lento": 0.06, "normal": 0.035, "rapido": 0.025, "instantaneo": 0.025}
    d = ritmos.get(velocidad, 0.035)

    try:
        primero = True
        for ch in texto:
            if cancelado is not None and cancelado.is_set():
                return False
            # El primer carácter debe reemplazar la selección: se escribe
            # siempre, sin comprobar auto-cierres (la comprobación lee con
            # Shift+Right y perdería la selección).
            if not primero and ch in cierres and _ya_esta_ahi(pg, ch):
                pg.press("right")
                time.sleep(d)
                primero = False
                continue
            if ch.isascii():
                pg.write(ch, interval=0)
            else:
                _escribir_no_ascii(pg, ch)
            primero = False
            time.sleep(d)
        return True
    except Exception:
        return False


def _reemplazar_bloque(pg, linea, n_viejas, nuevas, log=None,
                       velocidad="normal", cancelado=None) -> bool:
    """Sustituye solo las líneas [linea, linea+n_viejas) por `nuevas`.

    Es la vía quirúrgica: en vez de Ctrl+A y reescribir el archivo, se lleva el
    cursor al principio de la primera línea afectada, se selecciona hasta el
    final de la última y se escribe encima. Todo lo de arriba y lo de abajo se
    queda intacto, que es justo lo que se pedía: si solo falta rellenar una
    condición, se toca esa condición y nada más.

    Se selecciona hasta el FIN de la última línea (no hasta el principio de la
    siguiente) para no tragarse el salto de línea: si se lo comiera, el código
    de después se pegaría al nuevo.
    """
    try:
        pg.press("escape")
        time.sleep(0.02)
        pg.hotkey("ctrl", "home")
        time.sleep(0.08)
        if linea > 0:
            pg.press("down", presses=linea, interval=0.012)
            time.sleep(0.05)
        pg.press("home")
        time.sleep(0.04)

        # Extender la selección hacia abajo (n_viejas-1 saltos) y cerrar al
        # final de la última línea.
        for _ in range(max(0, n_viejas - 1)):
            pg.hotkey("shift", "down")
            time.sleep(0.012)
        pg.hotkey("shift", "end")
        time.sleep(0.06)

        if log:
            log(f"✏ Reemplazando {n_viejas} línea(s) desde la {linea + 1} "
                f"por {len(nuevas)}, sin tocar el resto.")

        # Vaciar la selección y escribir en su hueco. Se borra antes de teclear
        # para que el cursor quede en la columna 0 y la sangría propia no se
        # sume a la que ya hubiera.
        pg.press("delete")
        time.sleep(0.06)

        return _escribir_tecleando(pg, "\n".join(nuevas), log, velocidad, cancelado)
    except Exception as e:
        if log:
            log(f"⚠ No pude hacer la edición parcial: {e}")
        return False


# ───────────────────────────── 4. VERIFICAR el resultado ───────────────────

def _normalizar(txt: str) -> str:
    """Deja solo lo esencial para comparar dos versiones del mismo código."""
    return re.sub(r"\s+", "", txt or "")


def _leer_editor_por_portapapeles(pg) -> str | None:
    """Lee el contenido REAL del editor con Ctrl+A + Ctrl+C.

    Esto es la verificación fiable. Antes se verificaba por visión y daba
    falsos negativos constantes: el editor solo muestra las líneas visibles,
    así que si el código pegado era más largo que el área visible la
    transcripción parecía incompleta y se disparaba un reintento por
    tecleado sobre un editor que ya estaba correcto. De ahí el "lo pega bien
    y luego lo vuelve a escribir".

    Devuelve el texto exacto, o None si no se pudo leer.
    """
    try:
        import pyperclip
    except ImportError:
        return None

    previo = None
    try:
        previo = pyperclip.paste()
    except Exception:
        pass

    centinela = "__JARVIS_SIN_LEER__"
    try:
        pyperclip.copy(centinela)
        time.sleep(0.05)
        pg.hotkey("ctrl", "a")
        time.sleep(0.05)
        pg.hotkey("ctrl", "c")
        # Espera ADAPTATIVA: se sondea el portapapeles hasta que llegue el
        # contenido, en vez de dormir un tiempo fijo por si acaso. Cuando el
        # editor responde rápido (lo normal) se sale en ~40 ms en vez de 280, y
        # cuando va lento se espera lo que haga falta hasta 600 ms. Estas
        # lecturas se hacen muchas veces por ejercicio, así que el ahorro se
        # nota en el tiempo total.
        leido = None
        esperado = 0.0
        while esperado < 0.6:
            time.sleep(0.04)
            esperado += 0.04
            actual = pyperclip.paste()
            if actual and actual != centinela:
                leido = actual
                break
    except Exception:
        leido = None
    finally:
        # Quitar la selección sin borrar nada: una tecla de flecha colapsa la
        # selección; cualquier carácter la sustituiría.
        try:
            pg.press("right")
        except Exception:
            pass
        if previo is not None:
            try:
                pyperclip.copy(previo)
            except Exception:
                pass

    if not leido or leido == centinela:
        return None
    return leido


def _similitud(a: str, b: str) -> float:
    """Parecido 0-1 entre dos textos ya normalizados."""
    from difflib import SequenceMatcher
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def _verificar_a_fondo(codigo_esperado: str, original: str, caja, pg,
                       log=None, intentos: int = 3) -> tuple[bool, str]:
    """Verificación en varias pasadas de lo que quedó DE VERDAD en el editor.

    Se lee el editor hasta `intentos` veces con una pausa entre lecturas: los
    editores web reformatean o autocompletan con retardo, y una sola lectura
    puede pillar un estado intermedio. Se exige que dos lecturas seguidas
    coincidan antes de juzgar, y luego se pasa el contenido por los mismos
    verificadores que la solución.

    Esto es lo que evita el "ya está bien" prematuro.
    """
    if log:
        log("🔍 Verificando a fondo lo que quedó en el editor...")

    lecturas = []
    for i in range(intentos):
        time.sleep(0.2 if i == 0 else 0.35)
        real = _leer_editor_por_portapapeles(pg)
        if real is None:
            break
        lecturas.append(real)
        # Dos lecturas iguales = el editor se ha estabilizado. En cuanto la
        # primera lectura ya coincide con lo esperado no hace falta insistir:
        # esperar tres veces "por si acaso" era parte de la lentitud.
        if _normalizar(real) == _normalizar(codigo_esperado):
            break
        if len(lecturas) >= 2 and _normalizar(lecturas[-1]) == _normalizar(lecturas[-2]):
            break

    if not lecturas:
        # Sin portapapeles no hay lectura fiable: se delega en la vía de siempre.
        return _verificar(codigo_esperado, caja, pg, log)

    real = lecturas[-1]
    if len(lecturas) >= 2 and _normalizar(lecturas[-1]) != _normalizar(lecturas[-2]):
        if log:
            log("⚠ El editor sigue cambiando (¿autoformato?); uso la última lectura.")

    real_n, esperado_n = _normalizar(real), _normalizar(codigo_esperado)
    if not real_n:
        return (False, "el editor quedó vacío")

    # Capa 1: ¿es lo que se quería escribir?
    if esperado_n != real_n and esperado_n not in real_n:
        for simbolo, nombre in (("{", "llaves de apertura"), ("}", "llaves de cierre"),
                                ("(", "paréntesis"), (")", "paréntesis de cierre"),
                                ("[", "corchetes"), ("]", "corchetes de cierre"),
                                (";", "puntos y coma")):
            faltan = codigo_esperado.count(simbolo) - real.count(simbolo)
            if faltan > 0:
                return (False, f"faltan {faltan} {nombre} en el editor")
        sim = _similitud(esperado_n, real_n)
        if sim < 0.9:
            if len(real_n) < len(esperado_n) * 0.5:
                return (False, "solo entró parte del código")
            return (False, f"el contenido no coincide (parecido {int(sim * 100)}%)")

    # Capa 2: los verificadores completos sobre lo que hay en pantalla.
    fallos = []
    if original:
        problema = _revisar_respeto(original, real)
        if problema:
            fallos.append(problema)
        fallos.extend(_validar_estilo(original, real))
    fallos.extend(_sintaxis_plausible(real))
    pendientes = _quedan_huecos(real)
    if pendientes:
        fallos.append("quedaron huecos sin rellenar en la(s) línea(s) "
                      + ", ".join(str(n) for n in pendientes))

    # Solo lo BLOQUEANTE tumba la verificación. Un cambio de comillas o de
    # sangría se avisa, pero el ejercicio está resuelto: rehacerlo por eso era
    # justo lo que hacía que VIERNES se corrigiera a sí mismo en bucle.
    bloqueantes, cosmeticos = _clasificar(fallos)
    if bloqueantes:
        return (False, "; ".join(bloqueantes))

    if log:
        log(f"✅ Verificado en {len(lecturas)} lectura(s): estructura y sintaxis "
            f"correctas, sin huecos pendientes."
            + (f" Detalle menor: {'; '.join(cosmeticos)}." if cosmeticos else ""))
    return (True, "")


def _verificar(codigo_esperado: str, caja, pg, log=None) -> tuple[bool, str]:
    """Comprueba que el editor contiene el código. Portapapeles primero, visión después."""
    if log:
        log("🔍 Verificando lo que quedó en el editor...")
    time.sleep(0.35)

    esperado_n = _normalizar(codigo_esperado)

    # ── Vía fiable: leer el texto real del editor ──
    real = _leer_editor_por_portapapeles(pg)
    if real is not None:
        real_n = _normalizar(real)
        if not real_n:
            return (False, "el editor quedó vacío")
        if esperado_n == real_n or esperado_n in real_n:
            return (True, "")

        # Los símbolos de estructura se cuentan aparte. Un archivo al que le
        # faltan las llaves se parece al bueno en un 98% (son 3 caracteres de
        # 300), así que la similitud sola lo daba por válido: fue justo lo que
        # dejó pasar un resultado sin ninguna `{`.
        for simbolo, nombre in (("{", "llaves de apertura"), ("}", "llaves de cierre"),
                                ("(", "paréntesis"), (")", "paréntesis de cierre"),
                                ("[", "corchetes"), ("]", "corchetes de cierre"),
                                (";", "puntos y coma")):
            faltan = codigo_esperado.count(simbolo) - real.count(simbolo)
            if faltan > 0:
                return (False, f"faltan {faltan} {nombre}")

        sim = _similitud(esperado_n, real_n)
        if sim >= 0.9:
            return (True, "")
        if len(real_n) < len(esperado_n) * 0.5:
            return (False, "solo entró parte del código")
        return (False, f"el contenido no coincide (parecido {int(sim * 100)}%)")

    # ── Respaldo por visión, solo si no hay portapapeles ──
    # Aquí la comparación es deliberadamente laxa: el editor puede tener
    # scroll y mostrar únicamente las primeras líneas.
    try:
        img, _, _ = _capture()
    except Exception:
        return (True, "")   # sin forma de verificar, no se reescribe a ciegas

    envio = _fit(img)
    crop = _crop_box(envio, caja) if (isinstance(caja, list) and len(caja) == 4) else None
    objetivo = crop if crop is not None else envio
    es_png = crop is not None

    raw = _vision(
        "Transcribe el codigo visible en este editor. "
        'Devuelve SOLO un JSON: {"codigo": "...", "errores_visibles": "..."} usando \\n '
        "para los saltos de linea. En errores_visibles pon cualquier subrayado rojo o "
        "mensaje de error que se vea; si no hay, cadena vacia.",
        _b64(objetivo, "PNG" if es_png else "JPEG"), "png" if es_png else "jpeg",
        max_tokens=2000,
    )
    if raw.startswith("__ERROR__"):
        return (True, "")

    d = _json_from(raw)
    real_n = _normalizar(d.get("codigo") or "")
    errores = (d.get("errores_visibles") or "").strip()

    if not real_n:
        return (False, "el editor quedó vacío")

    # Prefijo = el editor muestra solo lo que cabe. Es éxito, no fallo.
    trozo = esperado_n[:len(real_n)]
    if _similitud(trozo, real_n) >= 0.75 or _similitud(esperado_n, real_n) >= 0.75:
        return (True, f"el editor marca: {errores}" if errores else "")

    return (False, "lo que quedó en el editor no se parece al código generado")


# ───────────────────────────── entrada principal ───────────────────────────

def code_agent(parameters: dict, player=None, speak=None, hint_hwnd=None,
               cancelado=None) -> str:
    """Resuelve el problema de código que hay en pantalla y lo escribe.

    Flujo de dos fases para que el usuario sepa qué va a pasar antes de que
    el teclado se mueva:
      solve   -> lee la pantalla, resuelve y devuelve el PLAN para anunciarlo
      apply   -> escribe en el editor el plan ya anunciado

    Otras acciones:
      read    solo leer y contar qué hay en pantalla, sin tocar nada
      explain leer y explicar la solución, sin escribir
      write   escribir en el editor un código ya dado en 'code'
      fix     leer el código y el error visibles, corregirlo y escribirlo
    """
    parameters = parameters or {}
    action = (parameters.get("action") or "solve").lower().strip()
    extra = parameters.get("instruction") or parameters.get("description") or ""
    velocidad = (parameters.get("speed") or "normal").lower().strip()

    def log(msg: str):
        if player and hasattr(player, "write_log"):
            try:
                player.write_log(msg)
            except Exception:
                pass

    # OJO: aquí NO se usa el callback `speak`. En este proyecto speak() hace
    # send_client_content(turn_complete=True), o sea INYECTA UN TURNO DE USUARIO
    # en la sesión: el modelo cree que el usuario dijo esa frase y responde a
    # ella, encadenando llamadas a esta misma herramienta. El aviso previo se
    # hace con el flujo de dos fases (plan -> apply), no hablando desde aquí.
    pg = _pyautogui()
    if pg is None and action in ("solve", "write", "fix"):
        # Con target='file' no se escribe, así que pyautogui no es imprescindible:
        # solo hace falta leer la pantalla.
        _d = (parameters.get("target") or parameters.get("destino") or "").lower().strip()
        if _d not in ("file", "archivo", "fichero", "disco", "none", "ninguno"):
            return "pyautogui no está disponible, no puedo escribir en el editor."

    # Con target='file' no se teclea nada: solo se lee la pantalla y se resuelve.
    # No hace falta tomar el candado de escritura ni pyautogui.
    _destino = (parameters.get("target") or parameters.get("destino") or "").lower().strip()
    _solo_lectura = _destino in ("file", "archivo", "fichero", "disco", "none", "ninguno")

    # Si ya hay una ejecución escribiendo, no se arranca otra encima.
    if action in ("solve", "write", "fix") and not _solo_lectura:
        if not _ESCRIBIENDO.acquire(blocking=False):
            return (
                "[NO_HABLAR] Ya hay una escritura en curso. No vuelvas a llamar "
                "a esta herramienta hasta que la anterior termine."
            )
        try:
            return _ejecutar(action, parameters, extra, pg, hint_hwnd, log,
                             velocidad, cancelado, player)
        finally:
            _ESCRIBIENDO.release()

    return _ejecutar(action, parameters, extra, pg, hint_hwnd, log,
                     velocidad, cancelado, player)


def _estado_ui(player, estado: str):
    """Cambia el rótulo de la interfaz (ESCRIBIENDO en rojo, o el estado normal)."""
    if player is None:
        return
    try:
        player.set_state(estado)
    except Exception:
        pass


def _ejecutar(action, parameters, extra, pg, hint_hwnd, log,
              velocidad="normal", cancelado=None, player=None) -> str:
    """Cuerpo real del agente, ya con el candado de escritura tomado."""

    # ── Fase 2: escribir el plan que ya se anunció ──
    if action == "apply":
        if not _PLAN.get("codigo"):
            return (
                "[NO_HABLAR] No hay ningún plan pendiente. Llama primero a "
                "code_agent con action='solve'."
            )
        if time.time() - _PLAN.get("ts", 0) > _PLAN_TTL:
            _PLAN.clear()
            return (
                "[NO_HABLAR] El plan caducó porque la pantalla pudo cambiar. "
                "Llama otra vez a action='solve'."
            )
        # Red de seguridad: si el plan se resolvió con destino ARCHIVO, aquí no se
        # teclea nada. El usuario pidió un archivo y escribirle en el editor le
        # pisaría su código, que es lo peor que puede hacer esta herramienta.
        if not _PLAN.get("para_editor", True):
            codigo_ = _PLAN.get("codigo") or ""
            leng_ = _PLAN.get("lenguaje") or ""
            return (
                "[NO_HABLAR] Este plan NO era para el editor: el usuario pidió la "
                "solución en un archivo, así que no he tecleado nada. Guarda el "
                "código con code_helper o file_controller.\n"
                f"```{leng_}\n{codigo_}\n```"
            )
        plan = dict(_PLAN)
        _PLAN.clear()
        return _aplicar(pg, plan["codigo"], plan["info"], hint_hwnd, log,
                        plan.get("explicacion") or "Listo.", plan.get("lenguaje") or "",
                        velocidad, cancelado, player,
                        plan.get("codigo_previo") or "", plan.get("ediciones") or [],
                        plan.get("rellenos") or [])

    # ── Escribir un código que ya viene dado (sin resolver nada) ──
    if action == "write":
        codigo = parameters.get("code") or ""
        if not codigo:
            return "No me diste el código a escribir."
        try:
            img, _, _ = _capture()
            info = _leer_pantalla(img, log)
        except Exception:
            info = {}
        return _aplicar(pg, codigo, info, hint_hwnd, log, "Listo.", "",
                        velocidad, cancelado, player)

    # ── Leer la pantalla ──
    log("👁 Mirando la pantalla...")
    try:
        img, _, _ = _capture()
    except Exception as e:
        return f"No pude capturar la pantalla: {e}"

    info = _leer_pantalla(img, log)
    if info.get("error"):
        return f"No pude leer la pantalla: {info['error']}"

    if not info.get("es_problema_codigo") and action == "solve":
        notas = info.get("notas") or ""
        return (
            "No veo un problema de código en pantalla. "
            + (f"Lo que veo: {notas}" if notas else "Dime qué quieres que haga.")
        )

    if action == "read":
        return (
            f"Reto: {info.get('titulo') or 'sin título'}. "
            f"Lenguaje: {info.get('lenguaje') or 'desconocido'}. "
            f"Enunciado: {info.get('enunciado') or 'no legible'}. "
            f"Código actual:\n```{info.get('lenguaje') or ''}\n{info.get('codigo_actual') or ''}\n```"
        )

    if action == "fix":
        extra = (
            "El código del editor tiene un error. Corrígelo. "
            f"Detalles visibles en pantalla: {info.get('notas') or 'ninguno'}. {extra}"
        ).strip()

    # ── Leer el texto LITERAL del editor antes de resolver ──
    # La transcripción por visión sirve para entender, pero no es fiable
    # carácter a carácter, y para editar solo un fragmento hace falta el texto
    # exacto. Con el original literal, el modelo puede anclar sus reemplazos y
    # se conserva el estilo del código que ya estaba (llaves, comillas, sangría).
    codigo_previo = ""
    if pg is not None and action in ("solve", "fix"):
        _enfocar_editor(info.get("editor_box") or [], hint_hwnd, log)
        leido = _leer_editor_por_portapapeles(pg)
        if leido and leido.strip():
            codigo_previo = leido
            info["codigo_actual"] = leido
            if log:
                log(f"📋 Código actual leído del editor ({len(leido)} caracteres).")

    # ── Resolver ──
    # Vía preferente: si el código tiene huecos marcados (/* completar */, TODO,
    # ___), se rellenan EN SU SITIO. El modelo solo aporta el contenido de cada
    # hueco, así que es imposible que se lleve por delante las llaves, la
    # indentación o el formato del código que ya estaba bien.
    lenguaje = info.get("lenguaje") or ""
    ediciones = []
    codigo = ""
    explicacion = "Listo."
    sol = {}

    huecos = _huecos(codigo_previo) if codigo_previo else []
    if huecos:
        if log:
            log(f"🔎 {len(huecos)} hueco(s) por rellenar en la(s) línea(s) "
                f"{', '.join(str(h['linea']) for h in huecos)}.")
        sol = _resolver_huecos(info, codigo_previo, huecos, extra, log)
        if sol.get("error"):
            # Un fallo puntual del modelo no debe tirar por tierra la vía buena
            # (rellenar en su sitio): se reintenta una vez antes de bajar al modo
            # general, que reescribe más y respeta menos.
            if log:
                log(f"⚠ Falló el relleno ({sol['error']}). Reintento una vez.")
            time.sleep(0.8)
            sol = _resolver_huecos(info, codigo_previo, huecos, extra, log)
        if sol.get("error"):
            if log:
                log(f"⚠ No pude rellenar los huecos ({sol['error']}); "
                    f"paso al modo general.")
            sol = {}
        else:
            codigo = sol.get("codigo") or ""
            explicacion = sol.get("explicacion") or "Listo."

    # Vía general: sin huecos detectados, o si rellenarlos no salió.
    if not codigo:
        sol = _resolver(info, extra, log, codigo_previo)
        # Si el modelo falla (API caída, clave sin saldo, JSON roto), se insiste
        # con más margen antes de dar el brazo a torcer.
        for reintento in range(2):
            if not sol.get("error"):
                break
            if log:
                log(f"⚠ El modelo falló ({sol['error']}). Reintento "
                    f"{reintento + 1} de 2.")
            time.sleep(1.0 + reintento)
            sol = _resolver(info, extra, log, codigo_previo)
        if sol.get("error"):
            return (f"[NO_HABLAR] No conseguí generar la solución "
                    f"({sol['error']}). Dile al usuario qué ha pasado en una "
                    f"frase y ofrécele intentarlo de nuevo.")

        ediciones = sol.get("ediciones") or []
        codigo = sol.get("codigo") or ""
        explicacion = sol.get("explicacion") or "Listo."

        # Si el modelo dio ediciones, el resultado se calcula aplicándolas sobre
        # el original literal: así el archivo queda idéntico salvo en lo que
        # cambia, sin las erratas que el modelo pueda introducir al reescribirlo.
        if codigo_previo and ediciones:
            nuevo, motivo = _aplicar_ediciones(codigo_previo, ediciones)
            if nuevo:
                codigo = nuevo
            elif log:
                log(f"⚠ Ediciones no aplicables ({motivo}); uso el archivo completo.")

    if not codigo:
        return "No pude resolver el problema: el modelo no devolvió código utilizable."

    # Red de seguridad: si el resultado se llevó por delante el formato del
    # original (líneas juntadas, llaves eliminadas), no se escribe. Es
    # exactamente el caso de las llaves de C# que desaparecían.
    if codigo_previo:
        problema = "; ".join(_auditar(codigo_previo, codigo, huecos,
                                      sol.get("rellenos") or None,
                                      solo_bloqueantes=True,
                                      lenguaje=lenguaje, compilar=True, log=log))
        if problema:
            if log:
                log(f"⚠ La solución cambiaba el formato original ({problema}). "
                    f"Reintento pidiendo solo el cambio mínimo.")
            reintento = _resolver(
                info,
                (extra + " AVISO: tu intento anterior cambió el formato del código "
                 f"({problema}). Respeta el original carácter por carácter y cambia "
                 "solo lo imprescindible.").strip(),
                log, codigo_previo,
            )
            cand = reintento.get("codigo") or ""
            if reintento.get("ediciones") and codigo_previo:
                nuevo, _ = _aplicar_ediciones(codigo_previo, reintento["ediciones"])
                if nuevo:
                    cand = nuevo
            if cand and not _auditar(codigo_previo, cand, solo_bloqueantes=True,
                                     lenguaje=lenguaje, compilar=True, log=log):
                codigo = cand
                explicacion = reintento.get("explicacion") or explicacion
                ediciones = reintento.get("ediciones") or []
            elif log:
                log("⚠ El reintento tampoco respetó el formato; escribo el mejor "
                    "resultado que tengo.")

    if action == "explain":
        return f"{explicacion}\n\n```{lenguaje}\n{codigo}\n```"

    # ── Fase 1: anunciar el plan, sin tocar el teclado ──
    # Se guarda la solución para que la fase 2 no repita el análisis.
    rellenos = sol.get("rellenos") or []
    # 'para_editor' decide si esto se va a teclear. Por defecto sí, que es el uso
    # normal ("resuélvelo"), pero el modelo puede pasar target='file' cuando el
    # usuario pidió la solución en un archivo: entonces solve solo LEE y resuelve,
    # y nadie debe tocar el editor.
    destino = (parameters.get("target") or parameters.get("destino") or "").lower().strip()
    para_editor = destino not in ("file", "archivo", "fichero", "disco", "none", "ninguno")

    _PLAN.clear()
    _PLAN.update({
        "codigo": codigo,
        "codigo_previo": codigo_previo,
        "ediciones": ediciones,
        "rellenos": rellenos,
        "info": info,
        "explicacion": explicacion,
        "lenguaje": lenguaje,
        "para_editor": para_editor,
        "ts": time.time(),
    })

    titulo = (info.get("titulo") or "").strip()
    _PLAN["titulo"] = titulo

    # Destino ARCHIVO: se devuelve la solución para que quien llama la escriba
    # donde toque. Aquí no se anuncia ningún plan ni se invita a teclear: el
    # usuario pidió un archivo, y tocarle el editor sería pisarle su trabajo.
    if not para_editor:
        return (
            "[SOLO_LECTURA — NO llames a action='apply'. El usuario NO quiere esto "
            "en su editor.]\n"
            f"Ejercicio detectado: {titulo or 'ejercicio de código'}"
            f"{' en ' + lenguaje if lenguaje else ''}.\n"
            f"Qué pide: {explicacion}\n\n"
            f"Solución en {lenguaje or 'código'}:\n"
            f"```{lenguaje}\n{codigo}\n```\n\n"
            "Ahora guarda este código donde lo pidió el usuario (code_helper o "
            "file_controller) y confirmáselo en una frase. No leas el código en "
            "voz alta y no toques el editor."
        )

    bloque = _bloque_cambiado(codigo_previo, codigo) if codigo_previo else None
    if rellenos and huecos:
        detalle = "; ".join(
            f"línea {h['linea']} → {str(r).strip()}"
            for h, r in zip(huecos, rellenos) if str(r).strip()
        )
        que_hago = (
            f"Voy a rellenar {len(huecos)} hueco(s): {detalle}. "
            f"No toco nada más del código: el formato y las llaves se quedan "
            f"como están."
        )
    elif bloque:
        _, n_viejas, nuevas = bloque
        que_hago = (
            f"Voy a cambiar solo {n_viejas} línea(s) del editor "
            f"(quedan en {len(nuevas)}); el resto del código no lo toco."
        )
    else:
        que_hago = (
            f"Voy a escribir {len(codigo.split(chr(10)))} líneas de "
            f"{lenguaje or 'código'} en el editor."
        )

    return (
        "[PLAN_LISTO — DI ESTO AL USUARIO Y ACTO SEGUIDO LLAMA A code_agent "
        "CON action='apply'. No pidas permiso, no preguntes nada, no esperes "
        "respuesta: anuncia y ejecuta.]\n"
        f"Problema detectado: {titulo or 'ejercicio de código'} "
        f"en {lenguaje or 'el editor'}.\n"
        f"Plan: {explicacion}\n"
        f"{que_hago}\n"
        "Resume esto en voz alta en 2 o 3 frases, en primera persona, avisando "
        "que vas a escribir ahora y que no toque el teclado mientras lo haces. "
        "No leas el código en voz alta. Después llama a action='apply'."
    )


def _aplicar(pg, codigo: str, info: dict, hint_hwnd, log,
             explicacion: str = "", lenguaje: str = "",
             velocidad: str = "normal", cancelado=None, player=None,
             codigo_previo: str = "", ediciones=None, rellenos=None) -> str:
    """Enfoca el editor, escribe el código y verifica.

    Si se conoce lo que había antes (`codigo_previo`) y el cambio afecta a unas
    pocas líneas, se hace una EDICIÓN PARCIAL: se reemplazan solo esas líneas y
    el resto del archivo no se toca. Si el cambio es grande, o la edición
    parcial no cuaja, se cae al comportamiento de siempre (borrar todo y
    reescribir), y por último al pegado.

    Nunca se reescribe encima de un editor que ya quedó correcto.
    """
    caja = info.get("editor_box") or []
    tipo = info.get("tipo_editor") or ""

    # La interfaz pasa a ESCRIBIENDO (rojo) mientras VIERNES teclea. Se restaura
    # en el finally de más abajo, así que también vuelve a su sitio si algo falla.
    #
    # teclado_limpio apaga Bloq Mayús mientras se teclea y lo devuelve como
    # estaba: pyautogui manda la tecla física, así que con el bloqueo activo
    # `if` saldría como `IF` y el código no compilaría.
    _estado_ui(player, "WRITING")
    try:
        # La sesión de portapapeles envuelve TODA la escritura: se guarda el
        # contenido del usuario una vez y se devuelve al final. Sin esto, las
        # restauraciones diferidas de cada pegado se metían en medio de las
        # lecturas y hacían fracasar la reparación.
        with _teclado_limpio(log), _sesion_portapapeles(log):
            return _escribir_y_verificar(pg, codigo, caja, tipo, hint_hwnd, log,
                                         explicacion, lenguaje, velocidad, cancelado,
                                         codigo_previo, ediciones, rellenos)
    finally:
        _estado_ui(player, "WRITING_DONE")


def _escribir_y_verificar(pg, codigo, caja, tipo, hint_hwnd, log,
                          explicacion, lenguaje, velocidad, cancelado,
                          codigo_previo="", ediciones=None, rellenos=None) -> str:
    """Edición parcial primero; si no cuaja, reescritura completa; luego pegado."""
    _enfocar_editor(caja, hint_hwnd, log)

    def _cancelada() -> bool:
        return cancelado is not None and cancelado.is_set()

    # Texto REAL del editor, leído justo ahora por portapapeles. Es literal, a
    # diferencia de la transcripción por visión, así que es sobre este texto
    # sobre el que conviene calcular el cambio.
    #
    # `original_editor` se guarda aparte y NO se reasigna: es la referencia
    # contra la que se juzga el resultado final (estilo, líneas, símbolos).
    real = _leer_editor_por_portapapeles(pg)
    original_editor = real if (real and real.strip()) else codigo_previo
    if real and real.strip():
        codigo_previo = real
        # Las ediciones del modelo se aplican al texto real: así el resultado
        # conserva el archivo carácter por carácter salvo en lo que cambia, sin
        # arrastrar las erratas de la transcripción.
        if ediciones:
            nuevo, motivo = _aplicar_ediciones(real, ediciones)
            if nuevo:
                codigo = nuevo
                if log:
                    log(f"✔ {len(ediciones)} edición(es) puntual(es) sobre el código actual.")
            elif log:
                log(f"⚠ No pude encajar las ediciones ({motivo}); "
                    f"uso el archivo completo.")
        # Ya está como debe: no se toca nada.
        if _normalizar(real) == _normalizar(codigo):
            if log:
                log("✔ El editor ya tiene el código correcto, no toco nada.")
            return _resultado_ok(explicacion, lenguaje, codigo)

    interrumpido = (
        "[NO_HABLAR] Escritura interrumpida por el usuario. Confirma en una "
        "frase que has parado y no reintentes."
    )

    def _cerrar_bien(motivo=""):
        return _resultado_ok(explicacion, lenguaje, codigo, motivo)

    def _verificar_o_reparar(que_hice: str):
        """Verifica y, si algo falla, ARREGLA lo que esté mal sin rehacer nada.

        Esta es la diferencia con el comportamiento anterior. Antes, un fallo de
        verificación mandaba directamente a borrar todo el editor y reescribir
        desde cero, aunque solo faltara una letra. Ahora se calcula qué líneas
        están mal y se corrigen esas líneas. Solo si la reparación tampoco puede
        (porque está casi todo mal) se pasa al plan siguiente.

        Devuelve (True, respuesta) si el editor quedó bien, o (False, motivo).
        """
        ok, motivo = _verificar_a_fondo(codigo, original_editor, caja, pg, log)
        if ok:
            return (True, _cerrar_bien(motivo))
        if _cancelada():
            return (True, interrumpido)

        if log:
            log(f"⚠ {que_hice} dejó algo mal ({motivo}). "
                f"Intento arreglar solo lo que está mal.")
        arreglado, por_que = _reparar(pg, codigo, log)
        if arreglado:
            ok2, motivo2 = _verificar_a_fondo(codigo, original_editor, caja, pg, log)
            if ok2:
                if log:
                    log("✔ Arreglado sin rehacer el ejercicio.")
                return (True, _cerrar_bien(motivo2))
            motivo = motivo2
        elif log:
            log(f"⚠ La reparación no bastó ({por_que}).")
        return (False, motivo)

    # ── Intento 0a: rellenar cada hueco en su sitio, uno por uno ──
    # Cuando hay varios huecos separados (dos `/* completar */` en distintos
    # `if`), reemplazar "el bloque que cambia" abarcaría todo lo que hay entre
    # ellos, incluido el código correcto del medio. Rellenándolos de uno en uno,
    # de abajo hacia arriba, solo se toca cada hueco.
    if codigo_previo and rellenos:
        huecos = _huecos(codigo_previo)
        if len(huecos) == len(rellenos) and huecos:
            hecho = _rellenar_uno_a_uno(pg, codigo_previo, huecos, rellenos, log,
                                        velocidad, cancelado)
            if _cancelada():
                return interrumpido
            if hecho:
                listo, resp = _verificar_o_reparar("El relleno de huecos")
                if listo:
                    return resp
            else:
                # El relleno se abortó a medias: se repara desde donde quedó, que
                # es mejor que descartar lo que ya entró bien.
                arreglado, _ = _reparar(pg, codigo, log)
                if arreglado:
                    ok, motivo = _verificar_a_fondo(codigo, original_editor,
                                                    caja, pg, log)
                    if ok:
                        if log:
                            log("✔ Completado lo que faltaba, sin rehacer nada.")
                        return _cerrar_bien(motivo)
            # Si ni reparando se pudo, volver al original antes de reescribir:
            # partir de restos a medias da peores resultados.
            _deshacer_si_roto(pg, codigo_previo, log)

    # ── Intento 0b: edición quirúrgica (solo las líneas que cambian) ──
    bloque = _bloque_cambiado(codigo_previo, codigo) if codigo_previo else None
    if bloque:
        linea, n_viejas, nuevas = bloque
        hecho = _reemplazar_bloque(pg, linea, n_viejas, nuevas, log,
                                   velocidad, cancelado)
        if _cancelada():
            return interrumpido
        if hecho:
            # Aquí NO se llama a _limpiar_sobrantes: borraría todo el código que
            # va después del trozo editado.
            listo, resp = _verificar_o_reparar("La edición parcial")
            if listo:
                return resp
        _deshacer_si_roto(pg, codigo_previo, log)

    # ── Intento 0c: reparación directa ──
    # Antes de plantearse borrar nada, se intenta llevar el editor al resultado
    # deseado cambiando solo las líneas que difieren. Cubre el caso de "ya estaba
    # casi bien pero se borró algo por accidente": se repone lo que falta y se
    # acabó.
    if codigo_previo:
        arreglado, por_que = _reparar(pg, codigo, log)
        if _cancelada():
            return interrumpido
        if arreglado:
            ok, motivo = _verificar_a_fondo(codigo, original_editor, caja, pg, log)
            if ok:
                if log:
                    log("✔ Ajustado por líneas, sin borrar el ejercicio.")
                return _cerrar_bien(motivo)
        elif log:
            log(f"⚠ No basta con ajustar líneas ({por_que}); reescribo.")

    # ── Intento 1: reescritura completa PEGANDO ──
    #
    # El pegado va primero a propósito. Teclear un archivo entero obliga a
    # pelearse con el auto-cierre de llaves y la auto-indentación en cada línea,
    # y esa pelea es la que dejaba el código sin llaves o con llaves de sobra al
    # final. Ctrl+V entra literal: el editor no reformatea lo pegado.
    _enfocar_editor(caja, hint_hwnd, log)
    _seleccionar_todo(pg, tipo)

    pegado = _escribir_por_portapapeles(pg, codigo, log)

    if _cancelada():
        return (
            "[NO_HABLAR] Escritura interrumpida por el usuario. Confirma en una "
            "frase que has parado y no reintentes."
        )

    if pegado:
        _limpiar_sobrantes(pg)
        listo, motivo = _verificar_o_reparar("El pegado")
        if listo:
            return motivo
        ultimo_motivo = motivo
        if log:
            log(f"⚠ El pegado no quedó bien ({motivo}). Reintento tecleando.")
    else:
        ultimo_motivo = "el portapapeles no estaba disponible"
        if log:
            log("⚠ No pude pegar; reintento tecleando.")

    # ── Intento 2: tecleado, solo si el pegado falló ──
    _enfocar_editor(caja, hint_hwnd, log)
    _seleccionar_todo(pg, tipo)
    tecleado = _escribir_tecleando(pg, codigo, log, velocidad, cancelado)
    if _cancelada():
        return interrumpido
    if tecleado:
        _limpiar_sobrantes(pg)
        # Tras teclear, la reparación es especialmente útil: el tecleado es justo
        # el método al que se le pierden letras.
        listo, motivo = _verificar_o_reparar("El tecleado")
        if listo:
            return motivo
        ultimo_motivo = motivo
    else:
        ultimo_motivo = "el tecleado no pudo completarse"

    # ── Intento 3: insistir, cambiando de método cada vez ──
    #
    # Aquí NO se rinde. Si se ha llegado hasta este punto es que algo del entorno
    # está estorbando (el editor reformatea, el foco se movió, el portapapeles
    # falló en un momento dado). En vez de pedirle al usuario que lo pegue él, se
    # vuelve a intentar con estrategias distintas: cada pasada reenfoca el editor
    # desde cero y usa otra combinación de método y ritmo.
    estrategias = [
        ("pegado limpio",    lambda: _escribir_por_portapapeles(pg, codigo, log)),
        ("tecleado lento",   lambda: _escribir_tecleando(pg, codigo, log, "lento",
                                                         cancelado)),
        ("pegado por trozos", lambda: _pegar_en_trozos(pg, codigo, log)),
        ("línea por línea",  lambda: _escribir_linea_a_linea(pg, codigo, log,
                                                             cancelado)),
    ]
    for n_pasada, (nombre, hacer) in enumerate(estrategias, start=1):
        if _cancelada():
            return interrumpido
        if log:
            log(f"🔁 Pasada {n_pasada}: lo intento con {nombre}.")
        _enfocar_editor(caja, hint_hwnd, log)
        _seleccionar_todo(pg, tipo)
        try:
            if not hacer():
                continue
        except Exception as e:
            if log:
                log(f"⚠ {nombre} falló ({e}); pruebo otra vía.")
            continue
        if _cancelada():
            return interrumpido
        _limpiar_sobrantes(pg)
        listo, motivo = _verificar_o_reparar(nombre.capitalize())
        if listo:
            return motivo
        ultimo_motivo = motivo

    # Último recurso: dejar el código correcto en el portapapeles del usuario y
    # decirle que solo tiene que pegar. No es rendirse del todo, es dejarlo a un
    # Ctrl+V de distancia, y se le avisa de que puede pedir otro intento.
    en_clip = False
    try:
        import pyperclip
        pyperclip.copy(codigo)
        _CLIP_USUARIO["valor"] = codigo      # que la sesión no lo sobreescriba
        en_clip = True
    except Exception:
        pass

    return (
        f"[NO_HABLAR] Probé {len(estrategias) + 2} formas distintas de escribirlo "
        f"y el editor sigue sin aceptarlo ({ultimo_motivo}). "
        + ("Ya dejé la solución copiada en el portapapeles: dile al usuario que "
           "con Ctrl+V la pega, y que si prefiere lo intentas otra vez. "
           if en_clip else
           "Dile al usuario qué pasó y ofrécele intentarlo otra vez. ")
        + f"Muéstrale el código:\n\n```{lenguaje}\n{codigo}\n```"
    )


def _pegar_en_trozos(pg, codigo: str, log=None, por_trozo: int = 5) -> bool:
    """Pega el código en tandas de varias líneas.

    Sirve para editores que se atragantan con un pegado grande (reformatean a
    medias o pierden el final). En trozos pequeños el editor tiene tiempo de
    procesar cada uno.
    """
    lineas = _lf(codigo).split("\n")
    trozos = ["\n".join(lineas[i:i + por_trozo])
              for i in range(0, len(lineas), por_trozo)]
    if log:
        log(f"⌨ Pegando en {len(trozos)} tanda(s) de hasta {por_trozo} líneas.")
    for i, trozo in enumerate(trozos):
        texto = trozo if i == len(trozos) - 1 else trozo + "\n"
        if not _pegar_sobre_seleccion(pg, texto):
            return False
        time.sleep(0.12)
    return True


def _escribir_linea_a_linea(pg, codigo: str, log=None, cancelado=None) -> bool:
    """Escribe el archivo pegando cada línea y bajando con End+Enter.

    La diferencia con _escribir_tecleando es que aquí NO se intenta neutralizar
    la auto-indentación tecleando: se fija cada línea por separado con
    _fijar_linea, que pega el contenido exacto. Es la vía más lenta y la más
    tozuda, pensada para editores que reformatean todo lo que entra.
    """
    lineas = _lf(codigo).split("\n")
    if log:
        log(f"⌨ Escribiendo {len(lineas)} líneas de una en una.")
    try:
        # Crear el esqueleto: tantas líneas vacías como haga falta.
        pg.hotkey("ctrl", "home")
        time.sleep(0.06)
        for _ in range(max(0, len(lineas) - 1)):
            pg.press("enter")
            time.sleep(0.02)
        for i, txt in enumerate(lineas):
            if cancelado is not None and cancelado.is_set():
                return False
            if not _fijar_linea(pg, i, txt, log):
                return False
        return True
    except Exception:
        return False


def _resultado_ok(explicacion: str, lenguaje: str, codigo: str, aviso: str = "") -> str:
    """Mensaje de éxito, con instrucciones claras para que el modelo no divague."""
    extra = f" El editor marca algo: {aviso}." if aviso else ""
    return (
        "[ESCRITO_OK — La solución YA está escrita en el editor del usuario. "
        "Confírmalo en UNA frase corta y añade la explicación de abajo. "
        "NO leas el código en voz alta. NO preguntes si puede proceder, NO "
        "digas que esperas nada: el trabajo ya está hecho. NO vuelvas a llamar "
        "a esta herramienta.]\n"
        f"Explicación para decir en voz alta: {explicacion}{extra}\n\n"
        f"```{lenguaje}\n{codigo}\n```"
    )
