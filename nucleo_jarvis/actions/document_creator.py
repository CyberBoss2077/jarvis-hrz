import os
import re
import subprocess
import time
from pathlib import Path
from datetime import datetime

# Fórmulas científicas. El modelo las escribe en LaTeX ($H_2O$, \to) porque es la
# notación estándar, pero sin traducir salían literales en el documento: en una
# diapositiva se veía "$6CO_2 + 6H_2O \to ...$" en vez de la ecuación.
try:
    from actions.formulas import convertir as _formulas
except Exception:                                    # pragma: no cover
    def _formulas(texto, formato="unicode"):
        return texto

# Fuentes con cobertura Unicode. Las fuentes base de PDF (Helvetica) usan
# WinAnsi, de 256 caracteres, y NINGUNO es un subíndice: "H₂O" se dibujaba como
# "H■O". Registrando una TrueType del sistema los glifos existen de verdad.
try:
    from actions.pdf_fonts import familia as _familia_pdf, asegurar_legible as _legible
except Exception:                                    # pragma: no cover
    def _familia_pdf():
        return {"regular": "Helvetica", "bold": "Helvetica-Bold",
                "italic": "Helvetica-Oblique", "bolditalic": "Helvetica-BoldOblique"}

    def _legible(texto):
        return texto


# ===========================================================================
#  PALETA DE COLOR CORPORATIVA (azul profesional)
# ===========================================================================
# Se usa de forma coherente en PDF, Word y Excel para dar identidad visual.
BRAND = {
    "primary":   "#1A3C6E",   # azul profundo (títulos principales)
    "secondary": "#2C5AA0",   # azul medio (subtítulos)
    "accent":    "#3B82C4",   # azul claro (detalles, líneas)
    "dark":      "#1F2933",   # gris casi negro (texto fuerte)
    "muted":     "#6B7280",   # gris (fechas, notas)
    "light":     "#EAF1FA",   # azul muy claro (fondos de tabla / cajas)
    "line":      "#D6E0EE",   # gris azulado (bordes suaves)
    "white":     "#FFFFFF",
    "code_bg":   "#1E2733",   # fondo oscuro para bloques de código (consola)
    "code_fg":   "#E6EDF3",   # texto claro sobre fondo de código
    "code_inbg": "#EEF1F5",   # fondo gris claro para código inline
    "code_intx": "#B5342E",   # texto de código inline (rojo tenue)
}


# ---------------------------------------------------------------------------
# Utilidades de rutas
# ---------------------------------------------------------------------------
def _desktop_path() -> Path:
    """Devuelve la ruta al Escritorio del usuario (con fallback)."""
    try:    # el Escritorio real (OneDrive lo mueve a OneDrive\Desktop)
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf) == 0 and Path(buf.value).is_dir():
            return Path(buf.value)
    except Exception:
        pass
    up = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    desktop = Path(up) / "Desktop"
    if not desktop.exists():
        # Windows en español a veces usa "Escritorio"
        alt = Path(up) / "Escritorio"
        if alt.exists():
            return alt
        desktop.mkdir(parents=True, exist_ok=True)
    return desktop


def _resolve_path(raw: str) -> Path:
    """
    Convierte un save_path del modelo en una ruta absoluta real.
    Expande '~', variables de entorno y alias tipo 'desktop'/'documents'.
    """
    raw = raw.strip().strip('"').strip("'")
    up = os.environ.get("USERPROFILE") or os.path.expanduser("~")

    low = raw.lower().replace("\\", "/")
    folder_alias = {
        "desktop": _desktop_path(),
        "escritorio": _desktop_path(),
        "~/desktop": _desktop_path(),
        "~/escritorio": _desktop_path(),
        "documents": Path(up) / "Documents",
        "documentos": Path(up) / "Documents",
        "~/documents": Path(up) / "Documents",
        "downloads": Path(up) / "Downloads",
        "descargas": Path(up) / "Downloads",
        "~/downloads": Path(up) / "Downloads",
    }
    if low in folder_alias:
        return folder_alias[low] / "documento"

    expanded = os.path.expandvars(os.path.expanduser(raw))
    p = Path(expanded)

    if str(p).startswith("~"):
        p = Path(up) / str(p).lstrip("~/\\")

    if not p.is_absolute():
        p = Path(up) / p
    return p


def _safe_name(title: str) -> str:
    safe = "".join(c for c in title if c.isalnum() or c in (" ", "-", "_")).strip()
    safe = safe.replace(" ", "_")
    return safe or "Documento"


def _programa_para(ext: str) -> str:
    """Ejecutable que Windows usa para abrir `ext` ('' si no hay ninguno asociado).

    Sin Office instalado, .docx/.pptx/.xlsx no tienen programa: `os.startfile` no da
    error, pero no abre nada (o deja el cuadro «¿Cómo quieres abrir…?» detrás de todo)."""
    try:
        import ctypes
        from ctypes import wintypes
        buf = ctypes.create_unicode_buffer(1024)
        n = wintypes.DWORD(len(buf))
        # ASSOCF_INIT_IGNOREUNKNOWN (0x400): sin asociación devuelve error en vez de OpenWith.exe.
        hr = ctypes.windll.shlwapi.AssocQueryStringW(0x400, 2, ext, "open", buf, ctypes.byref(n))  # 2 = EXECUTABLE
        return buf.value if hr == 0 else ""
    except Exception:
        return ""


def _traer_al_frente(path: Path, espera_s: float = 8.0) -> None:
    """Espera la ventana que abre el documento y la pone delante.

    VIERNES lo crea desde un hilo de fondo, normalmente con otra app activa, y Windows
    no deja que la ventana nueva le robe el foco: el documento se abría DETRÁS o solo
    parpadeaba en la barra de tareas. Se busca por el nombre del archivo en el título."""
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        # El visor puede titular con el nombre del archivo («Informe_X.pdf») o con el título interno («Informe X»).
        claves = {path.stem.lower(), path.stem.lower().replace("_", " ")}
        fin = time.monotonic() + espera_s
        while time.monotonic() < fin:
            encontrada = []

            @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            def _cb(hwnd, _):
                if u.IsWindowVisible(hwnd):
                    largo = u.GetWindowTextLengthW(hwnd)
                    if largo:
                        b = ctypes.create_unicode_buffer(largo + 1)
                        u.GetWindowTextW(hwnd, b, largo + 1)
                        if any(c in b.value.lower() for c in claves):
                            encontrada.append(hwnd)
                            return False
                return True

            u.EnumWindows(_cb, 0)
            if encontrada:
                hwnd = encontrada[0]
                if u.IsIconic(hwnd):
                    u.ShowWindow(hwnd, 9)                    # SW_RESTORE
                for _ in range(3):
                    if u.GetForegroundWindow() == hwnd:
                        return
                    # Truco estándar: un Alt «vacío» permite a este proceso cambiar el primer plano.
                    u.keybd_event(0x12, 0, 0, 0)
                    u.keybd_event(0x12, 0, 2, 0)
                    u.SetForegroundWindow(hwnd)
                    time.sleep(0.15)
                return
            time.sleep(0.25)
    except Exception:
        pass


def _open_file(path: Path) -> str:
    """Abre el archivo con la aplicación por defecto (Windows) y lo pone delante.

    Devuelve qué pasó, para que VIERNES lo diga con verdad:
      'abierto'  → se lanzó con su programa.
      'carpeta'  → no hay programa para ese tipo: se abre la carpeta con el archivo seleccionado.
      'fallo'    → no se pudo abrir de ninguna forma."""
    import threading
    try:
        if not _programa_para(path.suffix):
            subprocess.Popen(["explorer", "/select,", str(path)])
            return "carpeta"
        try:
            import ctypes
            ctypes.windll.user32.AllowSetForegroundWindow(-1)   # ASFW_ANY: que el programa pueda ponerse delante
        except Exception:
            pass
        os.startfile(str(path))  # type: ignore[attr-defined]
        threading.Thread(target=_traer_al_frente, args=(path,), name="doc-al-frente", daemon=True).start()
        return "abierto"
    except Exception:
        try:
            subprocess.Popen(["explorer", "/select,", str(path)])
            return "carpeta"
        except Exception:
            return "fallo"


# ---------------------------------------------------------------------------
# Parser de contenido tipo Markdown -> bloques estructurados
# ---------------------------------------------------------------------------
def _parse_blocks(content: str):
    """
    Convierte texto tipo markdown en una lista de bloques estructurados.
    Cada bloque es una tupla (tipo, dato):
      ("h1"|"h2"|"h3", texto)
      ("bullet"|"number"|"para", texto)
      ("quote", texto)
      ("hr", "")
      ("table", {"headers": [...], "rows": [[...], ...]})
    """
    blocks = []
    lines = content.split("\n")
    i = 0
    n = len(lines)

    def is_table_sep(s: str) -> bool:
        # Ej: |---|:--:|---| o ---|---
        s = s.strip()
        return bool(re.match(r"^\|?[\s:|-]+\|?$", s)) and "-" in s

    while i < n:
        raw = lines[i]
        stripped = raw.strip()

        if not stripped:
            i += 1
            continue

        # --- Bloque de código cercado (```lang ... ```) ---------------------
        # Robustez: el modelo suele indentar el fence y hasta anteponerle un
        # marcador de lista ("  - ```bash"). Quitamos indentación y un posible
        # "- "/"* "/"• " antes de detectar el cerco, para no romper el parseo.
        fence_src = re.sub(r"^\s*[-*•]\s+", "", raw).strip()
        fence = re.match(r"^(`{3,}|~{3,})\s*([\w+\-]*)\s*$", fence_src)
        if fence:
            marker = fence.group(1)[0] * 3  # ``` o ~~~
            lang = fence.group(2) or ""
            code_lines = []
            i += 1
            closed = False
            while i < n:
                cur = lines[i]
                # El cierre también puede venir indentado o tras un "- ".
                cur_clean = re.sub(r"^\s*[-*•]\s+", "", cur).strip()
                if cur_clean.startswith(marker):
                    i += 1
                    closed = True
                    break
                code_lines.append(cur)
                i += 1
            # Quitar líneas en blanco sobrantes al inicio/fin
            while code_lines and not code_lines[0].strip():
                code_lines.pop(0)
            while code_lines and not code_lines[-1].strip():
                code_lines.pop()
            # Des-indentar: quitar el espacio en blanco común a todas las líneas
            # (el código venía anidado dentro de una viñeta y quedaba corrido).
            non_empty = [ln for ln in code_lines if ln.strip()]
            if non_empty:
                common = min(len(ln) - len(ln.lstrip()) for ln in non_empty)
                if common:
                    code_lines = [ln[common:] if len(ln) >= common else ln
                                  for ln in code_lines]
            # Salvaguarda: si un fence quedó sin cerrar y "se tragó" todo el
            # documento, el bloque sería enorme y colgaría el renderizador.
            # Limitamos a un tamaño razonable para evitar el freeze.
            if not closed and len(code_lines) > 60:
                code_lines = code_lines[:60]
            blocks.append(("code", {"lang": lang, "code": "\n".join(code_lines)}))
            continue

        # --- Tabla markdown -------------------------------------------------
        if stripped.startswith("|") and i + 1 < n and is_table_sep(lines[i + 1]):
            def split_row(r):
                r = r.strip()
                if r.startswith("|"):
                    r = r[1:]
                if r.endswith("|"):
                    r = r[:-1]
                return [c.strip() for c in r.split("|")]

            headers = split_row(stripped)
            i += 2  # saltar cabecera + separador
            rows = []
            while i < n and lines[i].strip().startswith("|"):
                rows.append(split_row(lines[i]))
                i += 1
            blocks.append(("table", {"headers": headers, "rows": rows}))
            continue

        # --- Separador horizontal ------------------------------------------
        if stripped in ("---", "***", "___"):
            blocks.append(("hr", ""))
            i += 1
            continue

        # --- Encabezados ----------------------------------------------------
        if stripped.startswith("### "):
            blocks.append(("h3", stripped[4:].strip()))
        elif stripped.startswith("## "):
            blocks.append(("h2", stripped[3:].strip()))
        elif stripped.startswith("# "):
            blocks.append(("h1", stripped[2:].strip()))
        # --- Cita / c- callout ---------------------------------------------
        elif stripped.startswith(">"):
            blocks.append(("quote", stripped.lstrip(">").strip()))
        # --- Viñetas --------------------------------------------------------
        elif stripped.startswith(("- ", "* ", "• ")):
            blocks.append(("bullet", stripped[2:].strip()))
        # --- Listas numeradas ----------------------------------------------
        elif re.match(r"^\d+[\.\)]\s+", stripped):
            blocks.append(("number", re.sub(r"^\d+[\.\)]\s+", "", stripped)))
        else:
            blocks.append(("para", stripped))
        i += 1

    return blocks


def _proteger_formulas(texto: str, formulas: list) -> str:
    """Convierte las fórmulas a marcado de ReportLab y las aparta del escapado.

    El problema que resuelve: los generadores escapan el texto para que un '<'
    del usuario no rompa el XML de ReportLab. Pero las etiquetas <sub> que hacen
    falta para el subíndice se escaparían también, y en el PDF se leería
    "H&lt;sub&gt;2&lt;/sub&gt;O".

    Se guardan aparte con un marcador propio (\\x01) y NO en la lista del código
    inline: esa se repone envuelta en fuente Courier naranja, y una ecuación no
    es un comando de consola.

    Devuelve el texto con los marcadores; hay que llamar a
    `_restaurar_formulas` después de escapar.
    """
    if not texto or ("_" not in texto and "^" not in texto
                     and "\\" not in texto and "$" not in texto):
        return texto

    def guardar(fragmento: str) -> str:
        formulas.append(_formulas(fragmento, "markup"))
        return f"\x01{len(formulas) - 1}\x01"

    # Bloques delimitados: el delimitador se descarta, no se lee.
    texto = re.sub(r"\$\$(.+?)\$\$", lambda m: guardar(m.group(1)), texto,
                   flags=re.DOTALL)
    texto = re.sub(r"\\\[(.+?)\\\]", lambda m: guardar(m.group(1)), texto,
                   flags=re.DOTALL)
    texto = re.sub(r"\\\((.+?)\\\)", lambda m: guardar(m.group(1)), texto)
    texto = re.sub(r"\$(?!\s)([^$\n]{1,300}?)(?<!\s)\$",
                   lambda m: guardar(m.group(1)), texto)
    # Notación suelta en prosa: "CO_2", "km^2", "\to", "\frac{a}{b}".
    # Los comandos con argumentos van PRIMERO y con sus llaves incluidas: si se
    # capturara solo "\frac", se guardaría separado de "{d}{t}" y la fracción
    # llegaría al conversor descuartizada, dejando "\frac" en el documento.
    texto = re.sub(r"(\\(?:frac|dfrac|tfrac)\{[^{}]*\}\{[^{}]*\})",
                   lambda m: guardar(m.group(1)), texto)
    texto = re.sub(r"(\\sqrt(?:\[[^\]]*\])?\{[^{}]*\})",
                   lambda m: guardar(m.group(1)), texto)
    texto = re.sub(r"(\\(?:text|mathrm|mathbf|mathit|operatorname)\{[^{}]*\})",
                   lambda m: guardar(m.group(1)), texto)
    texto = re.sub(r"(\w*[_^](?:\{[^{}]*\}|\w)|\\[A-Za-z]+)",
                   lambda m: guardar(m.group(1)), texto)
    return texto


def _restaurar_formulas(texto: str, formulas: list) -> str:
    """Repone las fórmulas guardadas, ya escapado el resto del texto.

    Se pasa por `_legible` para cambiar los símbolos que la fuente disponible no
    pueda dibujar: sin eso, en un equipo sin Cambria saldrían cuadrados negros.
    """
    if not formulas:
        return texto
    return re.sub(r"\x01(\d+)\x01",
                  lambda m: _legible(formulas[int(m.group(1))]), texto)


def _clean_inline(text: str) -> str:
    """Quita marcas markdown inline (**negrita**, *cursiva*, `código`)."""
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"__(.+?)__", r"\1", text)
    text = re.sub(r"(?<!\*)\*(?!\*)(.+?)\*", r"\1", text)
    text = re.sub(r"`(.+?)`", r"\1", text)
    return text


def _normalize(text: str) -> str:
    """Normaliza texto para comparar (minúsculas, sin acentos ni puntuación)."""
    import unicodedata
    t = _clean_inline(text or "").lower().strip()
    t = "".join(
        c for c in unicodedata.normalize("NFD", t)
        if unicodedata.category(c) != "Mn"
    )
    t = re.sub(r"[^\w\s]", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _strip_duplicate_title(blocks, title: str):
    """
    Evita que el título aparezca duplicado: si el primer bloque es un
    encabezado (h1/h2) cuyo texto coincide o contiene el título de la portada,
    se elimina para no repetirlo dentro del cuerpo del documento.
    """
    if not blocks:
        return blocks
    kind, payload = blocks[0]
    if kind not in ("h1", "h2"):
        return blocks
    nt = _normalize(title)
    nh = _normalize(payload if isinstance(payload, str) else "")
    if not nt or not nh:
        return blocks
    # Coincidencia exacta, o uno contenido en el otro (título extendido).
    if nt == nh or nt in nh or nh in nt:
        return blocks[1:]
    # Alto solapamiento de palabras (>= 70%) también se considera duplicado.
    tw, hw = set(nt.split()), set(nh.split())
    if tw and hw:
        overlap = len(tw & hw) / len(tw)
        if overlap >= 0.7:
            return blocks[1:]
    return blocks


# ---------------------------------------------------------------------------
# Resaltado de sintaxis (syntax highlighting) para bloques de código
# ---------------------------------------------------------------------------
# Paleta estilo "One Dark" sobre fondo oscuro.
CODE_THEME = {
    "kw":  "#C678DD",   # palabras clave (if, for, def, return...)  violeta
    "str": "#98C379",   # cadenas de texto                          verde
    "com": "#7F848E",   # comentarios                               gris
    "num": "#D19A66",   # números                                   naranja
    "fn":  "#61AFEF",   # nombres de función / llamadas             azul
    "bi":  "#56B6C2",   # builtins / tipos (print, len, str...)     cian
    "op":  "#ABB2BF",   # operadores / puntuación                   gris claro
    "def": "#E6EDF3",   # texto por defecto                         casi blanco
}

# Naranja para COMANDOS y SCRIPTS (código en línea y realce en presentaciones).
CMD_ORANGE = "#F59E42"

# Tema de código para PRESENTACIONES: comandos/scripts en tonos naranja para
# que resalten sobre el fondo oscuro de la caja (según pedido del usuario).
CODE_THEME_ORANGE = {
    "kw":  "#FFB454",   # palabras clave        naranja claro
    "str": "#E6B673",   # cadenas               ámbar
    "com": "#8A8577",   # comentarios           gris cálido
    "num": "#FFD580",   # números               amarillo cálido
    "fn":  "#FF8F40",   # funciones             naranja fuerte
    "bi":  "#F29E74",   # builtins              salmón
    "op":  "#E8D3A0",   # operadores            arena
    "def": "#F5D9B0",   # texto por defecto     crema anaranjada
}

_LANG_KEYWORDS = {
    "python": {
        "False", "None", "True", "and", "as", "assert", "async", "await", "break",
        "class", "continue", "def", "del", "elif", "else", "except", "finally",
        "for", "from", "global", "if", "import", "in", "is", "lambda", "nonlocal",
        "not", "or", "pass", "raise", "return", "try", "while", "with", "yield",
    },
    "js": {
        "await", "break", "case", "catch", "class", "const", "continue", "debugger",
        "default", "delete", "do", "else", "export", "extends", "finally", "for",
        "function", "if", "import", "in", "instanceof", "let", "new", "return",
        "super", "switch", "this", "throw", "try", "typeof", "var", "void", "while",
        "yield", "async", "of", "null", "true", "false", "undefined",
    },
    "bash": {
        "if", "then", "else", "elif", "fi", "for", "in", "do", "done", "while",
        "case", "esac", "function", "return", "export", "source", "local", "echo",
        "cd", "sudo", "apt", "yum", "brew", "pip", "python", "npm", "git", "curl",
    },
    "sql": {
        "SELECT", "FROM", "WHERE", "INSERT", "INTO", "VALUES", "UPDATE", "SET",
        "DELETE", "CREATE", "TABLE", "DROP", "ALTER", "JOIN", "LEFT", "RIGHT",
        "INNER", "OUTER", "ON", "AND", "OR", "NOT", "NULL", "ORDER", "BY",
        "GROUP", "HAVING", "LIMIT", "AS", "DISTINCT", "COUNT", "PRIMARY", "KEY",
    },
}

_BUILTINS = {
    "print", "len", "range", "str", "int", "float", "list", "dict", "set",
    "tuple", "bool", "open", "input", "type", "super", "isinstance", "enumerate",
    "zip", "map", "filter", "sorted", "sum", "min", "max", "abs", "round",
    "console", "require", "module", "exports", "document", "window",
}


def _lang_alias(lang: str) -> str:
    lang = (lang or "").lower().strip()
    return {
        "py": "python", "python3": "python",
        "javascript": "js", "node": "js", "ts": "js", "typescript": "js",
        "sh": "bash", "shell": "bash", "console": "bash", "cmd": "bash",
        "powershell": "bash", "ps1": "bash", "zsh": "bash",
        "mysql": "sql", "postgres": "sql", "postgresql": "sql", "sqlite": "sql",
    }.get(lang, lang)


def _tokenize_code(code: str, lang: str):
    """
    Tokeniza el código línea por línea para resaltado de sintaxis.
    Devuelve una lista de líneas; cada línea es una lista de tuplas (texto, tipo),
    donde 'tipo' es una clave de CODE_THEME (kw/str/com/num/fn/bi/op/def).
    """
    lang = _lang_alias(lang)
    keywords = _LANG_KEYWORDS.get(lang, set())
    case_insensitive = (lang == "sql")
    comment_prefix = "//" if lang == "js" else "#"

    # Regex de piezas: comentarios, cadenas, números, identificadores, símbolos
    if lang == "js":
        comment_re = r"//[^\n]*"
    else:
        comment_re = r"#[^\n]*"
    str_re = r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'|`(?:[^`\\]|\\.)*`'
    num_re = r"\b\d+\.?\d*\b"
    ident_re = r"[A-Za-z_]\w*"
    op_re = r"[{}()\[\].,:;=+\-*/%<>!&|^~@]+"

    master = re.compile(
        rf"(?P<com>{comment_re})|(?P<str>{str_re})|(?P<num>{num_re})|"
        rf"(?P<ident>{ident_re})|(?P<op>{op_re})|(?P<ws>\s+)"
    )

    result = []
    for line in code.split("\n"):
        tokens = []
        pos = 0
        for m in master.finditer(line):
            if m.start() > pos:
                tokens.append((line[pos:m.start()], "def"))
            kind = m.lastgroup
            text = m.group()
            if kind == "com":
                tokens.append((text, "com"))
            elif kind == "str":
                tokens.append((text, "str"))
            elif kind == "num":
                tokens.append((text, "num"))
            elif kind == "op":
                tokens.append((text, "op"))
            elif kind == "ws":
                tokens.append((text, "def"))
            elif kind == "ident":
                cmp = text.upper() if case_insensitive else text
                if cmp in keywords:
                    tokens.append((text, "kw"))
                elif text in _BUILTINS:
                    tokens.append((text, "bi"))
                else:
                    # ¿llamada a función? (identificador seguido de '(')
                    after = line[m.end():m.end() + 1]
                    tokens.append((text, "fn" if after == "(" else "def"))
            else:
                tokens.append((text, "def"))
            pos = m.end()
        if pos < len(line):
            tokens.append((line[pos:], "def"))
        if not tokens:
            tokens.append((" ", "def"))
        result.append(tokens)
    return result


def _tidy_blocks(blocks):
    """
    Limpia bloques para evitar dobles líneas y espacios raros:
      - Un separador '---' pegado a un encabezado 'h1' es redundante
        (el h1 ya dibuja su propia línea) → se elimina.
      - Separadores duplicados consecutivos → uno solo.
      - Separadores al principio o al final → se descartan.
    """
    out = []
    for kind, payload in blocks:
        if kind == "hr":
            # Quitar hr al inicio o tras otro hr
            if not out:
                continue
            prev_kind = out[-1][0]
            if prev_kind in ("hr", "h1", "h2", "h3"):
                continue
            out.append((kind, payload))
            continue
        # Si viene un encabezado h1 justo después de un hr, quitar ese hr
        if kind == "h1" and out and out[-1][0] == "hr":
            out.pop()
        out.append((kind, payload))
    # Quitar hr colgando al final
    while out and out[-1][0] == "hr":
        out.pop()
    return out


def _prepare_blocks(content: str, title: str):
    """Parsea el contenido y aplica todas las limpiezas de formato."""
    return _tidy_blocks(_strip_duplicate_title(_parse_blocks(content), title))


# ===========================================================================
#  GENERADOR PDF  (reportlab) — diseño profesional
# ===========================================================================
def _create_pdf(title: str, content: str, file_path: Path, subtitle: str = "") -> str:
    try:
        return _create_pdf_reportlab(title, content, file_path, subtitle)
    except ImportError:
        return _create_pdf_from_docx(title, content, file_path)


def _create_pdf_reportlab(title: str, content: str, file_path: Path, subtitle: str = "") -> str:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.lib.enums import TA_JUSTIFY, TA_CENTER, TA_LEFT
    from reportlab.lib import colors
    from reportlab.platypus import (
        BaseDocTemplate, PageTemplate, Frame, Paragraph, Spacer,
        ListFlowable, ListItem, HRFlowable, Table, TableStyle, KeepTogether,
        Preformatted,
    )

    primary = colors.HexColor(BRAND["primary"])
    secondary = colors.HexColor(BRAND["secondary"])
    accent = colors.HexColor(BRAND["accent"])
    muted = colors.HexColor(BRAND["muted"])
    light = colors.HexColor(BRAND["light"])
    line_c = colors.HexColor(BRAND["line"])
    dark = colors.HexColor(BRAND["dark"])
    code_bg = colors.HexColor(BRAND["code_bg"])
    code_fg = colors.HexColor(BRAND["code_fg"])

    # Fuente con Unicode completo. Las fuentes base de PDF no tienen ni un
    # subíndice, así que "H₂O" se dibujaba como "H■O".
    _f = _familia_pdf()
    F_REG, F_BOLD = _f["regular"], _f["bold"]
    F_ITAL = _f["italic"]

    styles = getSampleStyleSheet()

    style_title = ParagraphStyle(
        "DocTitle", parent=styles["Title"], fontName=F_BOLD,
        fontSize=26, leading=31, textColor=primary, alignment=TA_LEFT, spaceAfter=4,
    )
    style_subtitle = ParagraphStyle(
        "DocSubtitle", parent=styles["Normal"], fontName=F_REG,
        fontSize=12.5, leading=17, textColor=secondary, alignment=TA_LEFT, spaceAfter=2,
    )
    style_date = ParagraphStyle(
        "DocDate", parent=styles["Normal"], fontSize=9.5,
        textColor=muted, alignment=TA_LEFT, spaceAfter=2,
    )
    style_h1 = ParagraphStyle(
        "H1", parent=styles["Heading1"], fontName=F_BOLD, fontSize=15.5,
        leading=20, textColor=primary, spaceBefore=16, spaceAfter=3,
    )
    style_h2 = ParagraphStyle(
        "H2", parent=styles["Heading2"], fontName=F_BOLD, fontSize=12.5,
        leading=17, textColor=secondary, spaceBefore=11, spaceAfter=3,
    )
    style_h3 = ParagraphStyle(
        "H3", parent=styles["Heading3"], fontName=F_BOLD, fontSize=11,
        leading=15, textColor=dark, spaceBefore=8, spaceAfter=2,
    )
    style_body = ParagraphStyle(
        "Body", parent=styles["Normal"], fontName=F_REG, fontSize=10.5,
        leading=16, alignment=TA_JUSTIFY, spaceAfter=7, textColor=dark,
    )
    style_bullet = ParagraphStyle(
        "Bul", parent=style_body, spaceAfter=3, leading=15,
    )
    style_quote = ParagraphStyle(
        "Quote", parent=style_body, fontName=F_ITAL, fontSize=10.5,
        leading=16, textColor=secondary, leftIndent=10, spaceAfter=8,
    )
    style_cell = ParagraphStyle(
        "Cell", parent=styles["Normal"], fontName=F_REG, fontSize=9.5,
        leading=13, textColor=dark,
    )
    style_cell_head = ParagraphStyle(
        "CellHead", parent=style_cell, fontName=F_BOLD,
        textColor=colors.white,
    )
    style_code = ParagraphStyle(
        "Code", parent=styles["Normal"], fontName="Courier", fontSize=8.3,
        leading=12.5, textColor=code_fg, spaceAfter=0, spaceBefore=0,
    )

    def _esc(t: str) -> str:
        return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def md_to_rl(t: str) -> str:
        # Proteger código inline antes de escapar el resto
        codes = []

        def _stash(m):
            codes.append(_esc(m.group(1)))
            return f"\x00{len(codes) - 1}\x00"

        t = re.sub(r"`(.+?)`", _stash, t)
        # Fórmulas: se convierten ANTES de escapar y se guardan aparte, porque
        # _esc() convertiría los <sub> generados en &lt;sub&gt; y se verían las
        # etiquetas en el PDF en vez del subíndice.
        formulas: list[str] = []
        t = _proteger_formulas(t, formulas)
        t = _esc(t)
        t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
        t = re.sub(r"(?<!\*)\*(?!\*)(.+?)\*", r"<i>\1</i>", t)

        def _restore(m):
            code = codes[int(m.group(1))]
            return (f'<font face="Courier" color="{BRAND["code_intx"]}" '
                    f'backColor="{BRAND["code_inbg"]}"> {code} </font>')

        t = re.sub(r"\x00(\d+)\x00", _restore, t)
        return _restaurar_formulas(t, formulas)

    # --- Encabezado y pie de página en cada hoja ---------------------------
    doc_title_short = _clean_inline(title)[:70]

    def _decorations(canvas, doc_):
        canvas.saveState()
        w, h = A4
        # Encabezado: título pequeño + línea azul
        canvas.setFont(F_REG, 8)
        canvas.setFillColor(muted)
        canvas.drawString(2.2 * cm, h - 1.15 * cm, doc_title_short)
        canvas.setStrokeColor(line_c)
        canvas.setLineWidth(0.6)
        canvas.line(2.2 * cm, h - 1.3 * cm, w - 2.2 * cm, h - 1.3 * cm)
        # Pie: fecha a la izquierda, número de página a la derecha
        canvas.setStrokeColor(line_c)
        canvas.line(2.2 * cm, 1.35 * cm, w - 2.2 * cm, 1.35 * cm)
        canvas.setFont(F_REG, 8)
        canvas.setFillColor(muted)
        canvas.drawString(2.2 * cm, 1.0 * cm, datetime.now().strftime("%d/%m/%Y"))
        canvas.setFillColor(secondary)
        canvas.drawRightString(w - 2.2 * cm, 1.0 * cm, f"Página {doc_.page}")
        canvas.restoreState()

    doc = BaseDocTemplate(
        str(file_path), pagesize=A4,
        leftMargin=2.2 * cm, rightMargin=2.2 * cm,
        topMargin=2.1 * cm, bottomMargin=2.0 * cm,
        title=doc_title_short, author="Viernes",
    )
    frame = Frame(
        doc.leftMargin, doc.bottomMargin,
        doc.width, doc.height, id="main",
    )
    doc.addPageTemplates([PageTemplate(id="base", frames=[frame], onPage=_decorations)])

    avail_w = doc.width

    # --- Portada / cabecera del documento ----------------------------------
    flow = []
    # Barra de color superior
    bar = Table([[""]], colWidths=[avail_w], rowHeights=[6])
    bar.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), primary),
        ("LINEBELOW", (0, 0), (-1, -1), 0, primary),
    ]))
    flow.append(bar)
    flow.append(Spacer(1, 12))
    flow.append(Paragraph(md_to_rl(title), style_title))
    if subtitle:
        flow.append(Paragraph(md_to_rl(subtitle), style_subtitle))
    flow.append(Paragraph(datetime.now().strftime("Documento generado el %d/%m/%Y"), style_date))
    flow.append(Spacer(1, 6))
    flow.append(HRFlowable(width="100%", thickness=1.4, color=accent, spaceAfter=14))

    _blocks = _prepare_blocks(content, title)

    pending_bullets = []
    pending_numbers = []

    def flush_bullets():
        if pending_bullets:
            items = [ListItem(Paragraph(md_to_rl(b), style_bullet),
                              leftIndent=18, value=None) for b in pending_bullets]
            flow.append(ListFlowable(
                items, bulletType="bullet", start="•",
                bulletColor=accent, bulletFontSize=8,
                leftIndent=16, bulletDedent=10, spaceBefore=2,
            ))
            flow.append(Spacer(1, 6))
            pending_bullets.clear()

    def flush_numbers():
        if pending_numbers:
            items = [ListItem(Paragraph(md_to_rl(b), style_bullet), leftIndent=20)
                     for b in pending_numbers]
            flow.append(ListFlowable(
                items, bulletType="1", bulletColor=secondary,
                bulletFontName=F_BOLD, bulletFontSize=10,
                leftIndent=18, bulletDedent=12, spaceBefore=2,
            ))
            flow.append(Spacer(1, 6))
            pending_numbers.clear()

    def flush_all():
        flush_bullets()
        flush_numbers()

    def make_code_block(data: dict):
        """Renderiza un bloque de código como caja oscura estilo consola."""
        code = data.get("code", "")
        lang = (data.get("lang") or "").strip()
        inner = []
        if lang:
            inner.append(Paragraph(
                lang.upper(),
                ParagraphStyle("CodeLang", fontName=F_BOLD,
                               fontSize=7, textColor=colors.HexColor("#8B98A5"),
                               spaceAfter=3),
            ))
        # Resaltado de sintaxis: cada línea se arma con <font> de colores.
        # maxLineLength calculado según el ancho real de la caja para que
        # las líneas largas se envuelvan DENTRO del recuadro.
        char_w = style_code.fontSize * 0.60  # ancho aprox. de un char Courier
        usable = avail_w - 24  # padding izq+der de la caja
        max_chars = max(40, int(usable / char_w))

        def esc_code(s: str) -> str:
            return (s.replace("&", "&amp;").replace("<", "&lt;")
                     .replace(">", "&gt;").replace(" ", "&nbsp;"))

        for line_tokens in _tokenize_code(code, lang):
            # Envolver líneas demasiado largas respetando el ancho de la caja
            buf, count, pieces = [], 0, []

            def emit():
                if pieces:
                    inner.append(Paragraph("".join(pieces), style_code))

            for text, kind in line_tokens:
                # Trocear tokens larguísimos (URLs) para permitir el wrap
                while count + len(text) > max_chars and len(text) > 0:
                    take = max_chars - count
                    if take <= 0:
                        emit(); pieces = []; count = 0
                        continue
                    chunk, text = text[:take], text[take:]
                    color = CODE_THEME.get(kind, CODE_THEME["def"])
                    pieces.append(f'<font color="{color}">{esc_code(chunk)}</font>')
                    emit(); pieces = []; count = 0
                if text:
                    color = CODE_THEME.get(kind, CODE_THEME["def"])
                    pieces.append(f'<font color="{color}">{esc_code(text)}</font>')
                    count += len(text)
            if pieces:
                inner.append(Paragraph("".join(pieces), style_code))
            elif not line_tokens:
                inner.append(Paragraph("&nbsp;", style_code))
        box = Table([[inner]], colWidths=[avail_w])
        box.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), code_bg),
            ("LEFTPADDING", (0, 0), (-1, -1), 12),
            ("RIGHTPADDING", (0, 0), (-1, -1), 12),
            ("TOPPADDING", (0, 0), (-1, -1), 9),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
            ("ROUNDEDCORNERS", [4, 4, 4, 4]),
        ]))
        return box

    def make_table(data: dict):
        headers = [Paragraph(md_to_rl(h), style_cell_head) for h in data.get("headers", [])]
        raw_rows = data.get("rows", [])
        ncols = max([len(headers)] + [len(r) for r in raw_rows]) if (headers or raw_rows) else 0
        if ncols == 0:
            return None

        def norm(row):
            row = list(row) + [""] * (ncols - len(row))
            return row[:ncols]

        table_data = []
        if headers:
            table_data.append(norm(headers))
        for r in raw_rows:
            table_data.append(norm([Paragraph(md_to_rl(str(c)), style_cell) for c in r]))

        col_w = avail_w / ncols
        t = Table(table_data, colWidths=[col_w] * ncols, repeatRows=1 if headers else 0)
        ts = [
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ("LINEBELOW", (0, 0), (-1, -1), 0.4, line_c),
            ("BOX", (0, 0), (-1, -1), 0.6, line_c),
        ]
        if headers:
            ts += [
                ("BACKGROUND", (0, 0), (-1, 0), primary),
                ("ALIGN", (0, 0), (-1, 0), "CENTER"),
                # Filas alternas (banded)
            ]
            for ridx in range(1, len(table_data)):
                if ridx % 2 == 0:
                    ts.append(("BACKGROUND", (0, ridx), (-1, ridx), light))
        t.setStyle(TableStyle(ts))
        return t

    for kind, payload in _blocks:
        if kind == "bullet":
            flush_numbers()
            pending_bullets.append(payload)
            continue
        if kind == "number":
            flush_bullets()
            pending_numbers.append(payload)
            continue

        flush_all()

        if kind == "h1":
            block = [
                Paragraph(md_to_rl(payload), style_h1),
                HRFlowable(width="100%", thickness=0.8, color=line_c, spaceAfter=6),
            ]
            flow.append(KeepTogether(block))
        elif kind == "h2":
            flow.append(Paragraph(md_to_rl(payload), style_h2))
        elif kind == "h3":
            flow.append(Paragraph(md_to_rl(payload), style_h3))
        elif kind == "hr":
            flow.append(HRFlowable(width="100%", thickness=0.8, color=line_c,
                                   spaceBefore=6, spaceAfter=8))
        elif kind == "quote":
            # Caja destacada con barra azul a la izquierda
            qt = Table([[Paragraph(md_to_rl(payload), style_quote)]], colWidths=[avail_w])
            qt.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), light),
                ("LINEBEFORE", (0, 0), (0, -1), 3, accent),
                ("LEFTPADDING", (0, 0), (-1, -1), 12),
                ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                ("TOPPADDING", (0, 0), (-1, -1), 8),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
            ]))
            flow.append(qt)
            flow.append(Spacer(1, 8))
        elif kind == "table":
            t = make_table(payload)
            if t is not None:
                flow.append(Spacer(1, 2))
                flow.append(t)
                flow.append(Spacer(1, 10))
        elif kind == "code":
            flow.append(Spacer(1, 3))
            flow.append(make_code_block(payload))
            flow.append(Spacer(1, 9))
        else:  # para
            flow.append(Paragraph(md_to_rl(payload), style_body))

    flush_all()

    doc.build(flow)
    return str(file_path)


def _create_pdf_from_docx(title: str, content: str, file_path: Path) -> str:
    """Fallback: crea Word y lo convierte a PDF con docx2pdf (requiere Word)."""
    tmp_docx = file_path.with_suffix(".docx")
    _create_word(title, content, tmp_docx)
    try:
        from docx2pdf import convert
        convert(str(tmp_docx), str(file_path))
        try:
            tmp_docx.unlink()
        except Exception:
            pass
        return str(file_path)
    except Exception as e:
        raise RuntimeError(
            f"No se pudo generar PDF (¿Word instalado?). Se creó el Word en su lugar. Detalle: {e}"
        )


# ===========================================================================
#  GENERADOR WORD (.docx) — diseño profesional
# ===========================================================================
def _create_word(title: str, content: str, file_path: Path, subtitle: str = "") -> str:
    from docx import Document
    from docx.shared import Pt, RGBColor, Cm
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    def hx(key):
        h = BRAND[key].lstrip("#")
        return RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))

    primary = hx("primary")
    secondary = hx("secondary")
    dark = hx("dark")
    muted = hx("muted")

    doc = Document()

    # Márgenes
    for section in doc.sections:
        section.top_margin = Cm(2.2)
        section.bottom_margin = Cm(2.0)
        section.left_margin = Cm(2.3)
        section.right_margin = Cm(2.3)

    # Estilo base
    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(11)
    normal.font.color.rgb = dark

    # Estilos de encabezado con color azul
    def style_heading(name, size, color, bold=True):
        try:
            st = doc.styles[name]
            st.font.size = Pt(size)
            st.font.bold = bold
            st.font.color.rgb = color
            st.font.name = "Calibri"
        except KeyError:
            pass

    style_heading("Heading 1", 16, primary)
    style_heading("Heading 2", 13, secondary)
    style_heading("Heading 3", 11.5, dark)

    def set_cell_bg(cell, hex_color):
        tc = cell._tc.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:fill"), hex_color.lstrip("#"))
        tc.append(shd)

    def add_page_number_footer():
        footer = doc.sections[0].footer
        p = footer.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        run = p.add_run("Página ")
        run.font.size = Pt(8)
        run.font.color.rgb = muted
        # Campo PAGE
        fld_begin = OxmlElement("w:fldSimple")
        fld_begin.set(qn("w:instr"), "PAGE")
        run2 = p.add_run()
        run2._r.addprevious(fld_begin)

    def add_bottom_border(paragraph, color_hex):
        p_pr = paragraph._p.get_or_add_pPr()
        pbdr = OxmlElement("w:pBdr")
        bottom = OxmlElement("w:bottom")
        bottom.set(qn("w:val"), "single")
        bottom.set(qn("w:sz"), "6")
        bottom.set(qn("w:space"), "2")
        bottom.set(qn("w:color"), color_hex.lstrip("#"))
        pbdr.append(bottom)
        p_pr.append(pbdr)

    # --- Portada / cabecera -------------------------------------------------
    t = doc.add_paragraph()
    trun = t.add_run(_clean_inline(title))
    trun.bold = True
    trun.font.size = Pt(24)
    trun.font.color.rgb = primary
    t.alignment = WD_ALIGN_PARAGRAPH.LEFT

    if subtitle:
        st = doc.add_paragraph()
        srun = st.add_run(_clean_inline(subtitle))
        srun.font.size = Pt(13)
        srun.font.color.rgb = secondary

    dt = doc.add_paragraph()
    drun = dt.add_run(datetime.now().strftime("Documento generado el %d/%m/%Y"))
    drun.font.size = Pt(9.5)
    drun.font.color.rgb = muted
    add_bottom_border(dt, BRAND["accent"])
    doc.add_paragraph()

    add_page_number_footer()

    # --- Contenido ----------------------------------------------------------
    code_intx = hx("code_intx") if "code_intx" in BRAND else dark

    def _shade_run(run, fill_hex):
        rpr = run._r.get_or_add_rPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:fill"), fill_hex.lstrip("#"))
        rpr.append(shd)

    def add_runs_with_bold(paragraph, text):
        """Interpreta **negrita**, *cursiva* y `código` dentro de un párrafo."""
        tokens = re.split(r"(\*\*.+?\*\*|\*.+?\*|`.+?`)", text)
        for tok in tokens:
            if not tok:
                continue
            if tok.startswith("**") and tok.endswith("**"):
                r = paragraph.add_run(tok[2:-2]); r.bold = True
            elif tok.startswith("*") and tok.endswith("*"):
                r = paragraph.add_run(tok[1:-1]); r.italic = True
            elif tok.startswith("`") and tok.endswith("`"):
                r = paragraph.add_run(tok[1:-1])
                r.font.name = "Consolas"
                r.font.size = Pt(10)
                r.font.color.rgb = code_intx
                _shade_run(r, BRAND.get("code_inbg", "#EEF1F5"))
            else:
                paragraph.add_run(tok)

    def add_code_block(code: str, lang: str = ""):
        """Bloque de código como caja gris oscura con texto monoespaciado."""
        code_fill = BRAND["code_bg"].lstrip("#")
        code_color = hx("code_fg")
        if lang:
            lp = doc.add_paragraph()
            lp.paragraph_format.space_after = Pt(0)
            lr = lp.add_run(lang.upper())
            lr.bold = True
            lr.font.size = Pt(7)
            lr.font.name = "Consolas"
            lr.font.color.rgb = RGBColor(0x8B, 0x98, 0xA5)
        def theme_rgb(key):
            hexc = CODE_THEME.get(key, CODE_THEME["def"]).lstrip("#")
            return RGBColor(int(hexc[0:2], 16), int(hexc[2:4], 16), int(hexc[4:6], 16))

        for line_tokens in _tokenize_code(code.replace("\t", "    "), lang):
            p = doc.add_paragraph()
            pf = p.paragraph_format
            pf.space_before = Pt(0)
            pf.space_after = Pt(0)
            pf.left_indent = Cm(0.3)
            pf.right_indent = Cm(0.3)
            pf.line_spacing = 1.0
            # Sombreado de párrafo (fondo oscuro que abarca toda la línea)
            p_pr = p._p.get_or_add_pPr()
            shd = OxmlElement("w:shd")
            shd.set(qn("w:val"), "clear")
            shd.set(qn("w:fill"), code_fill)
            p_pr.append(shd)
            has_content = False
            for text, kind in line_tokens:
                if text == "":
                    continue
                has_content = True
                r = p.add_run(text)
                r.font.name = "Consolas"
                r.font.size = Pt(9)
                r.font.color.rgb = theme_rgb(kind)
            if not has_content:
                r = p.add_run(" ")
                r.font.name = "Consolas"
                r.font.size = Pt(9)
                r.font.color.rgb = code_color
        doc.add_paragraph().paragraph_format.space_after = Pt(4)

    for kind, payload in _prepare_blocks(content, title):
        if kind == "h1":
            h = doc.add_heading(level=1)
            add_runs_with_bold(h, payload)
            add_bottom_border(h, BRAND["line"])
        elif kind == "h2":
            h = doc.add_heading(level=2)
            add_runs_with_bold(h, payload)
        elif kind == "h3":
            h = doc.add_heading(level=3)
            add_runs_with_bold(h, payload)
        elif kind == "bullet":
            p = doc.add_paragraph(style="List Bullet")
            p.paragraph_format.left_indent = Cm(0.9)
            p.paragraph_format.space_after = Pt(3)
            add_runs_with_bold(p, payload)
        elif kind == "number":
            p = doc.add_paragraph(style="List Number")
            p.paragraph_format.left_indent = Cm(0.9)
            p.paragraph_format.space_after = Pt(3)
            add_runs_with_bold(p, payload)
        elif kind == "code":
            add_code_block(payload.get("code", ""), payload.get("lang", ""))
        elif kind == "hr":
            hp = doc.add_paragraph()
            add_bottom_border(hp, BRAND["line"])
        elif kind == "quote":
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.6)
            run = p.add_run(_clean_inline(payload))
            run.italic = True
            run.font.color.rgb = secondary
            add_bottom_border(p, BRAND["accent"])
        elif kind == "table":
            headers = payload.get("headers", [])
            rows = payload.get("rows", [])
            ncols = max([len(headers)] + [len(r) for r in rows]) if (headers or rows) else 0
            if ncols == 0:
                continue
            tbl = doc.add_table(rows=0, cols=ncols)
            try:
                tbl.style = "Light Grid Accent 1"
            except KeyError:
                tbl.style = "Table Grid"
            tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            if headers:
                hdr = tbl.add_row().cells
                for idx in range(ncols):
                    txt = headers[idx] if idx < len(headers) else ""
                    set_cell_bg(hdr[idx], BRAND["primary"])
                    para = hdr[idx].paragraphs[0]
                    run = para.add_run(_clean_inline(str(txt)))
                    run.bold = True
                    run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
                    run.font.size = Pt(10)
            for ri, r in enumerate(rows):
                cells = tbl.add_row().cells
                for idx in range(ncols):
                    val = r[idx] if idx < len(r) else ""
                    para = cells[idx].paragraphs[0]
                    add_runs_with_bold(para, str(val))
                    if ri % 2 == 1:
                        set_cell_bg(cells[idx], BRAND["light"])
            doc.add_paragraph()
        else:  # para
            p = doc.add_paragraph()
            add_runs_with_bold(p, payload)
            p.paragraph_format.space_after = Pt(8)
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY

    doc.save(str(file_path))
    return str(file_path)


# ===========================================================================
#  GENERADOR EXCEL (.xlsx) — diseño profesional
# ===========================================================================
def _sheets_from_content(content: str, title: str) -> list:
    """
    Construye datos de hoja (headers/rows) a partir del markdown de 'content'.
    Prioriza tablas markdown; si no hay, usa listas (viñetas/numeradas) como
    una columna. Así, aunque el modelo no arme bien 'sheets', igual sale una
    planilla útil en vez de fallar.
    """
    blocks = _prepare_blocks(content, title)
    sheets = []

    # 1) Tablas markdown -> una hoja por tabla.
    for kind, payload in blocks:
        if kind == "table":
            headers = [_clean_inline(h) for h in payload.get("headers", [])]
            rows = [[_clean_inline(str(c)) for c in r] for r in payload.get("rows", [])]
            if headers or rows:
                sheets.append({
                    "name": f"Hoja {len(sheets) + 1}",
                    "title": title,
                    "headers": headers,
                    "rows": rows,
                })

    if sheets:
        return sheets

    # 2) Sin tablas: juntar viñetas / listas numeradas en una sola columna.
    items = [
        _clean_inline(payload)
        for kind, payload in blocks
        if kind in ("bullet", "number")
    ]
    if items:
        return [{
            "name": "Lista",
            "title": title,
            "headers": [title or "Elementos"],
            "rows": [[it] for it in items],
        }]

    # 3) Último recurso: párrafos como filas de una columna.
    paras = [
        _clean_inline(payload)
        for kind, payload in blocks
        if kind == "para"
    ]
    if paras:
        return [{
            "name": "Contenido",
            "title": title,
            "headers": [title or "Contenido"],
            "rows": [[p] for p in paras],
        }]

    return []


def _create_excel(title: str, sheets: list, file_path: Path) -> str:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    wb.remove(wb.active)

    primary = BRAND["primary"].lstrip("#")
    accent = BRAND["accent"].lstrip("#")
    light = BRAND["light"].lstrip("#")

    header_fill = PatternFill("solid", fgColor=primary)
    band_fill = PatternFill("solid", fgColor=light)
    title_font = Font(color="FFFFFF", bold=True, size=15, name="Calibri")
    title_fill = PatternFill("solid", fgColor=primary)
    header_font = Font(color="FFFFFF", bold=True, size=11, name="Calibri")
    body_font = Font(color="1F2933", size=10.5, name="Calibri")

    thin = Side(style="thin", color="D6E0EE")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    left = Alignment(horizontal="left", vertical="center", wrap_text=True)

    def is_number(v):
        try:
            float(str(v).replace(",", ".").replace("%", "").replace("$", "").strip())
            return True
        except (ValueError, TypeError):
            return False

    for sheet_data in sheets:
        name = str(sheet_data.get("name", "Hoja"))[:31] or "Hoja"
        headers = sheet_data.get("headers", [])
        rows = sheet_data.get("rows", [])
        sheet_title = sheet_data.get("title") or title

        ws = wb.create_sheet(title=name)
        ncols = max([len(headers)] + [len(r) for r in rows]) if (headers or rows) else 1

        # --- Fila de título -------------------------------------------------
        start_row = 1
        if sheet_title:
            ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=max(ncols, 1))
            c = ws.cell(row=1, column=1, value=str(sheet_title))
            c.font = title_font
            c.fill = title_fill
            c.alignment = Alignment(horizontal="left", vertical="center", indent=1)
            ws.row_dimensions[1].height = 30
            start_row = 3  # deja una fila en blanco

        header_row = start_row
        # --- Cabeceras ------------------------------------------------------
        if headers:
            for col_idx in range(1, ncols + 1):
                val = headers[col_idx - 1] if col_idx - 1 < len(headers) else ""
                cell = ws.cell(row=header_row, column=col_idx, value=val)
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = center
                cell.border = border
            ws.row_dimensions[header_row].height = 22
            data_start = header_row + 1
        else:
            data_start = header_row

        # --- Filas de datos -------------------------------------------------
        for i, row in enumerate(rows):
            r_idx = data_start + i
            for col_idx in range(1, ncols + 1):
                val = row[col_idx - 1] if col_idx - 1 < len(row) else ""
                # Convertir a número si corresponde
                if is_number(val) and str(val).strip() != "":
                    try:
                        num = float(str(val).replace(",", ".").replace("$", "").strip())
                        val = int(num) if num.is_integer() else num
                    except ValueError:
                        pass
                cell = ws.cell(row=r_idx, column=col_idx, value=val)
                cell.font = body_font
                cell.border = border
                cell.alignment = center if is_number(val) else left
                if i % 2 == 1:
                    cell.fill = band_fill

        # --- Ancho de columnas ---------------------------------------------
        for col_idx in range(1, ncols + 1):
            letter = get_column_letter(col_idx)
            max_len = 10
            for r in range(header_row, data_start + len(rows)):
                v = ws.cell(row=r, column=col_idx).value
                if v is not None:
                    max_len = max(max_len, len(str(v)))
            ws.column_dimensions[letter].width = min(max(max_len + 4, 12), 55)

        # --- Autofiltro + panel congelado ----------------------------------
        if headers:
            last_col = get_column_letter(ncols)
            ws.auto_filter.ref = f"A{header_row}:{last_col}{data_start + len(rows) - 1}"
            ws.freeze_panes = ws.cell(row=data_start, column=1)

        ws.sheet_view.showGridLines = False

    wb.save(str(file_path))
    return str(file_path)


# ===========================================================================
#  GENERADOR PRESENTACIÓN (.pdf) — diapositivas 16:9, profesional
#  Paleta blanco / negro / azul. Usa ICONOS vectoriales (no emojis).
# ===========================================================================

# Rango de emojis / símbolos pictográficos: se ELIMINAN del texto para no
# dejar cuadros vacíos en el PDF (usamos iconos vectoriales dibujados).
_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000026FF\U00002700-\U000027BF"
    "\U0001F1E6-\U0001F1FF\U00002B00-\U00002BFF\U0000FE00-\U0000FE0F\U0000200D]",
    flags=re.UNICODE,
)


def _strip_emoji(text: str) -> str:
    if not text:
        return text
    t = _EMOJI_RE.sub("", text)
    return re.sub(r"[ \t]{2,}", " ", t).strip()


# --- Palabras clave -> icono vectorial -------------------------------------
_ICON_KEYWORDS = {
    "check":  ["logr", "complet", "éxito", "exito", "listo", "hecho", "ok",
               "cumpl", "aprob", "correct", "ventaj", "benefici", "pro "],
    "target": ["objetiv", "meta", "propósit", "proposit", "foco", "target",
               "apunt", "kpi"],
    "chart":  ["dato", "métric", "metric", "ventas", "resultado", "cifra",
               "estadístic", "estadistic", "crecim", "análisis", "analisis",
               "reporte", "informe", "número", "numero"],
    "bulb":   ["idea", "innov", "propuest", "soluci", "creativ", "concept",
               "estrategi", "insight"],
    "gear":   ["proces", "config", "sistem", "técnic", "tecnic", "operac",
               "implement", "herramient", "mantenim", "ajuste"],
    "flag":   ["hito", "fase", "etapa", "plan", "roadmap", "cronogr", "paso",
               "próxim", "proxim", "inici"],
    "warn":   ["riesg", "problem", "alerta", "atención", "atencion", "cuidado",
               "desafí", "desafi", "contra", "amenaz", "error", "falla"],
    "user":   ["equip", "client", "usuari", "persona", "talento", "recurso hum",
               "cliente", "público", "publico", "audiencia"],
    "film":   ["cine", "cinemato", "pelicul", "película", "film", "director",
               "actor", "actriz", "guion", "guión", "escena", "rodaje",
               "hollywood", "corto", "documental", "serie", "tv", "television"],
    "star":   ["premio", "oscar", "éxito", "exito", "estrella", "destac",
               "reconocim", "calidad", "top", "mejor", "favorit", "ranking"],
    "book":   ["libro", "histori", "capítul", "capitul", "literatura", "novela",
               "lectura", "biograf", "relato", "cuento", "autor", "escritor",
               "época", "epoca", "siglo", "antigua", "antiguo", "cultura"],
    "heart":  ["salud", "corazón", "corazon", "bienestar", "cuidado", "amor",
               "emocion", "vida", "paciente", "medic"],
    "leaf":   ["ecolog", "ambient", "natural", "planta", "verde", "sosten",
               "vegan", "vegetal", "orgánic", "organic", "clima", "reciclaj"],
    "cart":   ["compra", "comida", "aliment", "supermerc", "producto", "mercado",
               "lista de", "carrito", "shopping", "grocer"],
    "rocket": ["lanz", "crecer", "impuls", "acelerar", "expand", "escal",
               "despeg", "futuro", "innovac"],
}


def _pick_icon(text: str) -> str:
    t = _normalize(text)
    for icon, kws in _ICON_KEYWORDS.items():
        for kw in kws:
            if kw in t:
                return icon
    return "chevron"


def _split_slides(content: str, title: str):
    """
    Divide el contenido en diapositivas. Cada encabezado '#' (o '##' si no hay
    '#') inicia una diapositiva nueva. Devuelve una lista de dicts:
      {"title": str, "blocks": [(kind, payload), ...]}
    """
    blocks = _prepare_blocks(content, title)
    has_h1 = any(k == "h1" for k, _ in blocks)
    break_kind = "h1" if has_h1 else "h2"

    slides = []
    current = None
    for kind, payload in blocks:
        if kind == break_kind:
            current = {"title": _clean_inline(payload), "blocks": []}
            slides.append(current)
            continue
        if current is None:
            current = {"title": "", "blocks": []}
            slides.append(current)
        current["blocks"].append((kind, payload))
    return slides


def _draw_icon(canvas, kind: str, cx: float, cy: float, size: float, color):
    """
    Dibuja un icono vectorial simple (línea) centrado en (cx, cy) del tamaño
    'size'. Nada de emojis: son formas dibujadas con reportlab, siempre nítidas.
    """
    from reportlab.lib import colors as _c
    r = size / 2.0
    canvas.saveState()
    canvas.setStrokeColor(color)
    canvas.setFillColor(color)
    canvas.setLineWidth(max(1.2, size * 0.11))
    canvas.setLineCap(1)
    canvas.setLineJoin(1)

    if kind == "check":
        canvas.line(cx - r * 0.7, cy - r * 0.05, cx - r * 0.15, cy - r * 0.6)
        canvas.line(cx - r * 0.15, cy - r * 0.6, cx + r * 0.75, cy + r * 0.6)
    elif kind == "target":
        canvas.circle(cx, cy, r, stroke=1, fill=0)
        canvas.circle(cx, cy, r * 0.55, stroke=1, fill=0)
        canvas.circle(cx, cy, r * 0.12, stroke=0, fill=1)
    elif kind == "chart":
        base = cy - r * 0.7
        bw = r * 0.42
        heights = [r * 0.6, r * 1.0, r * 1.5]
        xs = [cx - r * 0.75, cx - r * 0.1, cx + r * 0.55]
        for x, h in zip(xs, heights):
            canvas.rect(x, base, bw, h, stroke=0, fill=1)
    elif kind == "bulb":
        canvas.circle(cx, cy + r * 0.15, r * 0.65, stroke=1, fill=0)
        canvas.line(cx - r * 0.3, cy - r * 0.55, cx + r * 0.3, cy - r * 0.55)
        canvas.line(cx - r * 0.22, cy - r * 0.8, cx + r * 0.22, cy - r * 0.8)
    elif kind == "gear":
        import math
        canvas.circle(cx, cy, r * 0.45, stroke=1, fill=0)
        for k in range(8):
            a = math.radians(k * 45)
            x1 = cx + math.cos(a) * r * 0.6
            y1 = cy + math.sin(a) * r * 0.6
            x2 = cx + math.cos(a) * r
            y2 = cy + math.sin(a) * r
            canvas.line(x1, y1, x2, y2)
    elif kind == "flag":
        canvas.line(cx - r * 0.55, cy - r, cx - r * 0.55, cy + r)
        p = canvas.beginPath()
        p.moveTo(cx - r * 0.55, cy + r)
        p.lineTo(cx + r * 0.75, cy + r * 0.6)
        p.lineTo(cx - r * 0.55, cy + r * 0.2)
        p.close()
        canvas.drawPath(p, stroke=0, fill=1)
    elif kind == "warn":
        p = canvas.beginPath()
        p.moveTo(cx, cy + r)
        p.lineTo(cx + r, cy - r * 0.8)
        p.lineTo(cx - r, cy - r * 0.8)
        p.close()
        canvas.drawPath(p, stroke=1, fill=0)
        canvas.setLineWidth(max(1.4, size * 0.13))
        canvas.line(cx, cy + r * 0.35, cx, cy - r * 0.15)
        canvas.circle(cx, cy - r * 0.45, size * 0.06, stroke=0, fill=1)
    elif kind == "user":
        canvas.circle(cx, cy + r * 0.45, r * 0.45, stroke=1, fill=0)
        p = canvas.beginPath()
        p.moveTo(cx - r * 0.8, cy - r)
        p.curveTo(cx - r * 0.8, cy - r * 0.1, cx + r * 0.8, cy - r * 0.1, cx + r * 0.8, cy - r)
        canvas.drawPath(p, stroke=1, fill=0)
    elif kind == "rocket":
        p = canvas.beginPath()
        p.moveTo(cx, cy + r)
        p.curveTo(cx + r * 0.7, cy + r * 0.2, cx + r * 0.5, cy - r * 0.6, cx, cy - r * 0.6)
        p.curveTo(cx - r * 0.5, cy - r * 0.6, cx - r * 0.7, cy + r * 0.2, cx, cy + r)
        canvas.drawPath(p, stroke=1, fill=0)
        canvas.circle(cx, cy + r * 0.2, r * 0.18, stroke=1, fill=0)
        canvas.line(cx - r * 0.3, cy - r * 0.6, cx - r * 0.55, cy - r)
        canvas.line(cx + r * 0.3, cy - r * 0.6, cx + r * 0.55, cy - r)
    elif kind == "film":
        # Claqueta de cine: cuerpo + barra superior a rayas.
        canvas.rect(cx - r * 0.85, cy - r * 0.75, r * 1.7, r * 1.15,
                    stroke=1, fill=0)
        canvas.rect(cx - r * 0.85, cy + r * 0.4, r * 1.7, r * 0.4,
                    stroke=1, fill=0)
        for k in range(-2, 3):
            xx = cx + k * r * 0.34
            canvas.line(xx, cy + r * 0.4, xx + r * 0.18, cy + r * 0.8)
    elif kind == "star":
        import math
        pts = []
        for k in range(10):
            ang = math.radians(-90 + k * 36)
            rad = r if k % 2 == 0 else r * 0.42
            pts.append((cx + math.cos(ang) * rad, cy + math.sin(ang) * rad))
        p = canvas.beginPath()
        p.moveTo(*pts[0])
        for pt in pts[1:]:
            p.lineTo(*pt)
        p.close()
        canvas.drawPath(p, stroke=0, fill=1)
    elif kind == "book":
        canvas.line(cx, cy - r * 0.8, cx, cy + r * 0.75)
        p = canvas.beginPath()
        p.moveTo(cx, cy + r * 0.75)
        p.curveTo(cx - r * 0.5, cy + r * 0.5, cx - r, cy + r * 0.55, cx - r, cy - r * 0.6)
        p.curveTo(cx - r * 0.6, cy - r * 0.55, cx - r * 0.3, cy - r * 0.6, cx, cy - r * 0.35)
        canvas.drawPath(p, stroke=1, fill=0)
        p2 = canvas.beginPath()
        p2.moveTo(cx, cy + r * 0.75)
        p2.curveTo(cx + r * 0.5, cy + r * 0.5, cx + r, cy + r * 0.55, cx + r, cy - r * 0.6)
        p2.curveTo(cx + r * 0.6, cy - r * 0.55, cx + r * 0.3, cy - r * 0.6, cx, cy - r * 0.35)
        canvas.drawPath(p2, stroke=1, fill=0)
    elif kind == "heart":
        p = canvas.beginPath()
        p.moveTo(cx, cy - r * 0.7)
        p.curveTo(cx - r * 1.1, cy + r * 0.2, cx - r * 0.35, cy + r * 0.95, cx, cy + r * 0.4)
        p.curveTo(cx + r * 0.35, cy + r * 0.95, cx + r * 1.1, cy + r * 0.2, cx, cy - r * 0.7)
        canvas.drawPath(p, stroke=0, fill=1)
    elif kind == "leaf":
        p = canvas.beginPath()
        p.moveTo(cx - r * 0.7, cy - r * 0.7)
        p.curveTo(cx - r * 0.9, cy + r * 0.6, cx + r * 0.6, cy + r * 0.9, cx + r * 0.7, cy + r * 0.7)
        p.curveTo(cx + r * 0.9, cy - r * 0.6, cx - r * 0.6, cy - r * 0.9, cx - r * 0.7, cy - r * 0.7)
        canvas.drawPath(p, stroke=0, fill=1)
        canvas.setStrokeColor(_c.white)
        canvas.line(cx - r * 0.5, cy - r * 0.5, cx + r * 0.5, cy + r * 0.5)
    elif kind == "cart":
        canvas.line(cx - r * 0.9, cy + r * 0.7, cx - r * 0.5, cy + r * 0.7)
        canvas.line(cx - r * 0.5, cy + r * 0.7, cx - r * 0.15, cy - r * 0.4)
        canvas.line(cx - r * 0.15, cy - r * 0.4, cx + r * 0.85, cy - r * 0.4)
        canvas.line(cx - r * 0.35, cy + r * 0.15, cx + r * 0.75, cy + r * 0.15)
        canvas.circle(cx - r * 0.05, cy - r * 0.75, r * 0.15, stroke=1, fill=0)
        canvas.circle(cx + r * 0.65, cy - r * 0.75, r * 0.15, stroke=1, fill=0)
    elif kind == "code":
        # Símbolo de código  </>
        canvas.line(cx - r * 0.3, cy + r * 0.7, cx - r * 0.85, cy)
        canvas.line(cx - r * 0.85, cy, cx - r * 0.3, cy - r * 0.7)
        canvas.line(cx + r * 0.3, cy + r * 0.7, cx + r * 0.85, cy)
        canvas.line(cx + r * 0.85, cy, cx + r * 0.3, cy - r * 0.7)
        canvas.line(cx + r * 0.12, cy + r * 0.8, cx - r * 0.12, cy - r * 0.8)
    elif kind == "branch":
        # Git: dos nodos y una rama
        canvas.circle(cx - r * 0.55, cy - r * 0.65, r * 0.22, stroke=1, fill=1)
        canvas.circle(cx - r * 0.55, cy + r * 0.65, r * 0.22, stroke=1, fill=1)
        canvas.circle(cx + r * 0.6, cy + r * 0.1, r * 0.22, stroke=1, fill=1)
        canvas.line(cx - r * 0.55, cy - r * 0.43, cx - r * 0.55, cy + r * 0.43)
        p = canvas.beginPath()
        p.moveTo(cx - r * 0.55, cy - r * 0.1)
        p.curveTo(cx - r * 0.55, cy + r * 0.1, cx + r * 0.6, cy - r * 0.2, cx + r * 0.6, cy - r * 0.12)
        canvas.drawPath(p, stroke=1, fill=0)
    elif kind == "atom":
        # React-like: núcleo con órbitas
        import math
        canvas.circle(cx, cy, r * 0.16, stroke=0, fill=1)
        for ang in (0, 60, 120):
            canvas.saveState()
            canvas.translate(cx, cy)
            canvas.rotate(ang)
            canvas.ellipse(-r, -r * 0.38, r, r * 0.38, stroke=1, fill=0)
            canvas.restoreState()
    elif kind == "hexagon":
        # Hexágono (logo de Node.js)
        import math
        pts = []
        for k in range(6):
            ang = math.radians(30 + k * 60)
            pts.append((cx + math.cos(ang) * r, cy + math.sin(ang) * r))
        p = canvas.beginPath()
        p.moveTo(*pts[0])
        for pt in pts[1:]:
            p.lineTo(*pt)
        p.close()
        canvas.drawPath(p, stroke=1, fill=0)
    else:  # chevron (por defecto)
        canvas.line(cx - r * 0.3, cy + r * 0.7, cx + r * 0.5, cy)
        canvas.line(cx + r * 0.5, cy, cx - r * 0.3, cy - r * 0.7)

    canvas.restoreState()


# --- Temas de PORTADA según el asunto de la presentación -------------------
# Cada tema define colores de portada, icono y un "layout" (disposición) para
# que la primera diapositiva luzca distinta según de qué trate el contenido.
_PRES_THEMES = {
    # ---- Tecnologías concretas (colores de marca reales) -------------------
    # Se evalúan primero y con más peso para que, p. ej., una presentación de
    # Python use azul/amarillo Python y no el tech genérico.
    "python": {
        "kw": ["python", "django", "flask", "fastapi", "pandas", "numpy",
               "pytorch", "pip ", " py "],
        "bg": "#10233A", "panel": "#1E415E", "band": "#FFD43B",
        "title": "#FFFFFF", "sub": "#FFE873", "icon": "code", "layout": "sidebar",
        "primary": "#2B5B84", "secondary": "#366A9C", "accent": "#FFD43B",
        "light": "#FBF6DC", "line": "#F0E4A8",
    },
    "javascript": {
        "kw": ["javascript", "js ", " js", "typescript", " ts ", "ecmascript",
               "vanilla js", "npm ", "webpack", "vite"],
        "bg": "#1A1A00", "panel": "#3D3D0A", "band": "#F7DF1E",
        "title": "#FFFFFF", "sub": "#F5EFA0", "icon": "code", "layout": "banner",
        "primary": "#8A7B0A", "secondary": "#B39B0E", "accent": "#F7DF1E",
        "light": "#FBF8DD", "line": "#EFE9A6",
    },
    "react": {
        "kw": ["react", "jsx", "next.js", "nextjs", "react native", "hook"],
        "bg": "#0B1416", "panel": "#12353B", "band": "#61DAFB",
        "title": "#FFFFFF", "sub": "#B8ECFB", "icon": "atom", "layout": "centered",
        "primary": "#0E4C5A", "secondary": "#1E7D8C", "accent": "#61DAFB",
        "light": "#E1F6FC", "line": "#BEE9F3",
    },
    "node": {
        "kw": ["node", "nodejs", "node.js", "express", "nestjs", "npm run",
               "backend js", "runtime"],
        "bg": "#0C1A0C", "panel": "#1E3A1E", "band": "#83CD29",
        "title": "#FFFFFF", "sub": "#CDEBA0", "icon": "hexagon", "layout": "sidebar",
        "primary": "#2C5E1A", "secondary": "#3E7E24", "accent": "#83CD29",
        "light": "#ECF7DC", "line": "#D2E9B0",
    },
    "css": {
        "kw": ["css", "css3", "estilos", "stylesheet", "flexbox", "grid css",
               "sass", "scss", "tailwind", "bootstrap"],
        "bg": "#0A1A2A", "panel": "#123A5E", "band": "#2965F1",
        "title": "#FFFFFF", "sub": "#AEC9F5", "icon": "code", "layout": "banner",
        "primary": "#153B6E", "secondary": "#1E5AA8", "accent": "#2965F1",
        "light": "#E4EDFB", "line": "#BED3F3",
    },
    "html": {
        "kw": ["html", "html5", "maquetado", "marcado", "semantic", "etiqueta"],
        "bg": "#2A1206", "panel": "#5E2811", "band": "#E44D26",
        "title": "#FFFFFF", "sub": "#F3B79E", "icon": "code", "layout": "sidebar",
        "primary": "#7A3018", "secondary": "#B5502A", "accent": "#E44D26",
        "light": "#FBE7DE", "line": "#F0C8B8",
    },
    "github": {
        "kw": ["github", "git ", "repositor", "commit", "pull request", "branch",
               "merge", "version control", "control de versiones", "gitlab"],
        "bg": "#0D1117", "panel": "#21262D", "band": "#8B949E",
        "title": "#FFFFFF", "sub": "#C9D1D9", "icon": "branch", "layout": "centered",
        "primary": "#24292F", "secondary": "#57606A", "accent": "#6E40C9",
        "light": "#EDEEF1", "line": "#D0D7DE",
    },
    "database": {
        "kw": ["sql", "mysql", "postgres", "postgresql", "base de datos",
               "database", "mongodb", "sqlite", "consulta", "query", "tabla sql"],
        "bg": "#0A1622", "panel": "#123047", "band": "#00A3E0",
        "title": "#FFFFFF", "sub": "#AEDBF2", "icon": "chart", "layout": "sidebar",
        "primary": "#123047", "secondary": "#1E5C82", "accent": "#00A3E0",
        "light": "#E1F1FA", "line": "#BEDFF0",
    },
    # ---- Tech genérico (cuando no matchea una tecnología concreta) ---------
    "tech": {
        "kw": ["comando", "script", "linux", "código", "codigo", "software",
               "program", "desarrollo", "docker", "api",
               "servidor", "backend", "frontend", "terminal", "bash", "sistema",
               "red", "network", "datos", "algoritmo",
               "tecnolog", "informát", "informat", "ciber", "devops"],
        "bg": "#0D1117", "panel": "#12294D", "band": "#F59E42",
        "title": "#FFFFFF", "sub": "#F6C79A", "icon": "gear", "layout": "sidebar",
        # Paleta de las diapositivas de contenido (heredada del tema).
        "primary": "#12294D", "secondary": "#1D4E89", "accent": "#F59E42",
        "light": "#FDF1E4", "line": "#F3D9BE",
    },
    "business": {
        "kw": ["negocio", "empresa", "venta", "ventas", "marketing", "finanz",
               "presupuesto", "estrateg", "mercado", "cliente", "ingreso",
               "rentab", "inversión", "inversion", "kpi", "comercial", "plan de",
               "económic", "economic", "roi", "crecimiento"],
        "bg": "#0B1D2A", "panel": "#0E4C5A", "band": "#22C1A6",
        "title": "#FFFFFF", "sub": "#AEE9DD", "icon": "chart", "layout": "banner",
        "primary": "#0E4C5A", "secondary": "#12796E", "accent": "#22C1A6",
        "light": "#E3F7F2", "line": "#BEE9E0",
    },
    "nature": {
        "kw": ["salud", "medicin", "nutri", "vegan", "comida", "aliment",
               "ambiente", "ecolog", "natural", "planta", "sosten", "verde",
               "clima", "energía", "energia", "agua", "bienestar", "fitness"],
        "bg": "#0C1F16", "panel": "#14532D", "band": "#84CC16",
        "title": "#FFFFFF", "sub": "#CFEEA8", "icon": "leaf", "layout": "centered",
        "primary": "#14532D", "secondary": "#2E7D32", "accent": "#63A80E",
        "light": "#EDF7DC", "line": "#D4E9B0",
    },
    "education": {
        "kw": ["educa", "curso", "clase", "tutorial", "aprend", "enseñ", "ensen",
               "escuela", "universidad", "estudi", "guía", "guia", "manual",
               "capacitación", "capacitacion", "formación", "formacion", "taller"],
        "bg": "#0A1626", "panel": "#1E3A8A", "band": "#38BDF8",
        "title": "#FFFFFF", "sub": "#BAE0FB", "icon": "flag", "layout": "banner",
        "primary": "#1E3A8A", "secondary": "#2563EB", "accent": "#0EA5E9",
        "light": "#E4F1FC", "line": "#BEDDF6",
    },
    "media": {
        "kw": ["cine", "cinemato", "pelicul", "película", "film", "director",
               "actor", "actriz", "guion", "guión", "rodaje", "hollywood",
               "documental", "serie", "television", "televisión", "teatro",
               "espectácul", "espectacul", "entretenim", "streaming"],
        "bg": "#140B18", "panel": "#3B0F2E", "band": "#F5A524",
        "title": "#FFFFFF", "sub": "#F3D2B0", "icon": "film", "layout": "centered",
        "primary": "#5B1A3E", "secondary": "#9D2C63", "accent": "#F5A524",
        "light": "#FBEAE0", "line": "#F0CDBE",
    },
    "history": {
        "kw": ["histori", "época", "epoca", "siglo", "antigua", "antiguo",
               "cultura", "cultural", "civilizac", "guerra", "imperio", "edad",
               "generac", "tradici", "patrimon", "legado", "memoria", "oeste",
               "revoluc", "colonial", "medieval"],
        "bg": "#1A130A", "panel": "#4A3418", "band": "#C99A3E",
        "title": "#FFFFFF", "sub": "#E6D2A8", "icon": "book", "layout": "banner",
        "primary": "#5B4423", "secondary": "#836234", "accent": "#C99A3E",
        "light": "#F6EEDD", "line": "#E7D6B4",
    },
    "creative": {
        "kw": ["diseño", "diseno", "arte", "creativ", "marca", "branding",
               "publicidad", "contenido", "social", "foto", "música",
               "musica", "moda", "evento", "campaña", "campana"],
        "bg": "#160D24", "panel": "#4C1D95", "band": "#EC4899",
        "title": "#FFFFFF", "sub": "#E9C7F5", "icon": "rocket", "layout": "centered",
        "primary": "#4C1D95", "secondary": "#7C3AED", "accent": "#DB2777",
        "light": "#F7E6F3", "line": "#EBC7E4",
    },
    "corporate": {  # por defecto
        "kw": [],
        "bg": "#0E1116", "panel": "#1A3C6E", "band": "#3B82C4",
        "title": "#FFFFFF", "sub": "#CFE0F5", "icon": "target", "layout": "sidebar",
        "primary": "#1A3C6E", "secondary": "#2C5AA0", "accent": "#3B82C4",
        "light": "#EAF1FA", "line": "#D6E0EE",
    },
}


def _pick_pres_theme(title: str, content: str) -> dict:
    """Elige el tema de portada según las palabras del título y el contenido.
    Las coincidencias en el TÍTULO pesan más (x3) que las del cuerpo, para que
    el color y el icono tengan sentido con el asunto principal."""
    t_title = _normalize(title or "")
    t_body = _normalize(content or "")
    best, score = "corporate", 0
    for name, cfg in _PRES_THEMES.items():
        if name == "corporate":
            continue
        s = sum(3 for kw in cfg["kw"] if kw in t_title)
        s += sum(1 for kw in cfg["kw"] if kw in t_body)
        if s > score:
            best, score = name, s
    return _PRES_THEMES[best]


def _create_presentation(title: str, content: str, file_path: Path, subtitle: str = "") -> str:
    """
    Genera una presentación en PDF (diapositivas 16:9, apaisadas), con diseño
    profesional: portada temática (varía según el asunto), títulos en azul,
    viñetas con ICONOS vectoriales (no emojis), tablas con bandas, comandos y
    scripts resaltados en NARANJA, y pie con numeración.
    """
    from reportlab.lib.units import cm
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import landscape
    from reportlab.pdfgen import canvas as pdfcanvas
    from reportlab.platypus import Paragraph, Table, TableStyle
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.enums import TA_LEFT

    # Lienzo 16:9 (33.87 x 19.05 cm ~ diapositiva estándar)
    PAGE_W = 33.87 * cm
    PAGE_H = 19.05 * cm
    page = (PAGE_W, PAGE_H)

    dark = colors.HexColor(BRAND["dark"])
    muted = colors.HexColor(BRAND["muted"])

    MARGIN = 2.2 * cm
    content_w = PAGE_W - 2 * MARGIN

    # Limpiar emojis del contenido antes de parsear (se reemplazan por iconos).
    content = _strip_emoji(content)
    title = _strip_emoji(title)
    subtitle = _strip_emoji(subtitle or "")

    # Los títulos se dibujan con drawString, que NO interpreta marcado: ahí la
    # fórmula tiene que ir en Unicode. El cuerpo lo convierte md() con <sub>,
    # que da mejor tipografía porque sí pasa por Paragraph.
    # _legible cubre el caso de que la fuente no tenga algún glifo.
    title = _legible(_formulas(title, "unicode"))
    subtitle = _legible(_formulas(subtitle, "unicode"))

    slides = _split_slides(content, title)

    # Tema de portada según el asunto (tech, negocio, salud, educación...).
    theme = _pick_pres_theme(title, content)

    # Las diapositivas de contenido (títulos, iconos, líneas, cajas de resumen)
    # usan la MISMA paleta que la portada, para que toda la presentación sea
    # coherente con el color del tema elegido.
    primary = colors.HexColor(theme.get("primary", BRAND["primary"]))
    secondary = colors.HexColor(theme.get("secondary", BRAND["secondary"]))
    accent = colors.HexColor(theme.get("accent", BRAND["accent"]))
    light = colors.HexColor(theme.get("light", BRAND["light"]))
    line_c = colors.HexColor(theme.get("line", BRAND["line"]))

    def _esc(t: str) -> str:
        return (t or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def md(t: str) -> str:
        t = _strip_emoji(t)
        codes = []

        def stash(m):
            codes.append(_esc(m.group(1)))
            return f"\x00{len(codes) - 1}\x00"

        t = re.sub(r"`(.+?)`", stash, t)
        # Fórmulas a <sub>/<super>: en el cuerpo de la diapositiva sí hay
        # Paragraph, así que se puede usar subíndice tipográfico de verdad en vez
        # del carácter Unicode aproximado. Va antes de _esc por lo mismo que en
        # el PDF: si no, las etiquetas se escaparían y se verían.
        formulas: list[str] = []
        t = _proteger_formulas(t, formulas)
        t = _esc(t)
        t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
        t = re.sub(r"(?<!\*)\*(?!\*)(.+?)\*", r"<i>\1</i>", t)
        # Código en línea (comandos / scripts) -> NARANJA en monoespaciada.
        t = re.sub(r"\x00(\d+)\x00",
                   lambda m: f'<font name="Courier" color="{CMD_ORANGE}">'
                             f'{codes[int(m.group(1))]}</font>', t)
        return _restaurar_formulas(t, formulas)

    # Fuente con Unicode completo: sin esto los subíndices de las fórmulas se
    # dibujan como cuadrados negros (H■O en vez de H₂O).
    _f = _familia_pdf()
    F_REG, F_BOLD = _f["regular"], _f["bold"]
    F_ITAL = _f["italic"]

    st_body = ParagraphStyle("PBody", fontName=F_REG, fontSize=15,
                             leading=21, textColor=dark, alignment=TA_LEFT)
    st_bullet = ParagraphStyle("PBul", parent=st_body, fontSize=15, leading=22)
    st_h2 = ParagraphStyle("PH2", fontName=F_BOLD, fontSize=17,
                           leading=22, textColor=secondary, spaceBefore=6, spaceAfter=2)
    st_h3 = ParagraphStyle("PH3", fontName=F_BOLD, fontSize=14.5,
                           leading=19, textColor=dark, spaceBefore=4)
    st_quote = ParagraphStyle("PQuote", fontName=F_ITAL, fontSize=15,
                              leading=21, textColor=secondary)
    st_cell = ParagraphStyle("PCell", fontName=F_REG, fontSize=12,
                             leading=15, textColor=dark)
    st_cell_h = ParagraphStyle("PCellH", parent=st_cell, fontName=F_BOLD,
                               textColor=colors.white)

    c = pdfcanvas.Canvas(str(file_path), pagesize=page)
    c.setTitle(title or "Presentación")
    c.setAuthor("Viernes")

    total_slides = len(slides) + 1  # +1 portada

    # ---------------- Portada (temática, título centrado y auto-ajustado) ---
    th_bg = colors.HexColor(theme["bg"])
    th_panel = colors.HexColor(theme["panel"])
    th_band = colors.HexColor(theme["band"])
    th_title = colors.HexColor(theme["title"])
    th_sub = colors.HexColor(theme["sub"])
    th_icon = theme["icon"]
    layout = theme["layout"]

    disp_title = (title or "Presentación").strip()
    disp_date = datetime.now().strftime("%d/%m/%Y")

    def _fit_lines(text, font, max_size, min_size, box_w, max_lines):
        """Devuelve (font_size, [líneas]) para que el título quepa SIEMPRE
        dentro de box_w, reduciendo la fuente y envolviendo en varias líneas."""
        words = text.split()
        size = max_size
        while size >= min_size:
            lines, cur = [], ""
            ok = True
            for w in words:
                test = (cur + " " + w).strip()
                if c.stringWidth(test, font, size) <= box_w:
                    cur = test
                else:
                    if cur:
                        lines.append(cur)
                    cur = w
                    # una sola palabra más ancha que la caja: no cabe a este tamaño
                    if c.stringWidth(cur, font, size) > box_w:
                        ok = False
                        break
            if cur:
                lines.append(cur)
            if ok and len(lines) <= max_lines:
                return size, lines
            size -= 2
        # último recurso: al tamaño mínimo, envolver como se pueda
        lines, cur = [], ""
        for w in words:
            test = (cur + " " + w).strip()
            if c.stringWidth(test, font, min_size) <= box_w or not cur:
                cur = test
            else:
                lines.append(cur)
                cur = w
        if cur:
            lines.append(cur)
        return min_size, lines

    def _draw_centered_block(cx, cy_center, font, size, lines, color, leading):
        """Dibuja líneas centradas horizontalmente en cx, centradas
        verticalmente alrededor de cy_center."""
        c.setFont(font, size)
        c.setFillColor(color)
        total_h = leading * len(lines)
        y0 = cy_center + total_h / 2 - leading + leading * 0.25
        for ln in lines:
            c.drawCentredString(cx, y0, ln)
            y0 -= leading
        return y0  # y de la última línea

    # Fondo base
    c.setFillColor(th_bg)
    c.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)

    if layout == "sidebar":
        # Panel lateral con icono grande; título centrado en la zona derecha.
        panel_w = PAGE_W * 0.40
        c.setFillColor(th_panel)
        c.rect(0, 0, panel_w, PAGE_H, stroke=0, fill=1)
        c.setFillColor(th_band)
        c.rect(0, PAGE_H - 0.5 * cm, PAGE_W, 0.5 * cm, stroke=0, fill=1)
        c.rect(0, 0, PAGE_W, 0.28 * cm, stroke=0, fill=1)
        _draw_icon(c, th_icon, panel_w / 2, PAGE_H * 0.5, 3.4 * cm, colors.white)
        cx = panel_w + (PAGE_W - panel_w) / 2
        box_w = (PAGE_W - panel_w) - 2.2 * cm
        size, lines = _fit_lines(disp_title, F_BOLD, 40, 20, box_w, 4)
        last_y = _draw_centered_block(cx, PAGE_H * 0.56, F_BOLD,
                                      size, lines, th_title, size * 1.18)
        if subtitle:
            c.setFont(F_REG, 17)
            c.setFillColor(th_sub)
            c.drawCentredString(cx, last_y - 30, subtitle[:90])
        c.setFont(F_REG, 12)
        c.setFillColor(th_sub)
        c.drawCentredString(cx, PAGE_H * 0.12, disp_date)

    elif layout == "banner":
        # Banda central horizontal con el título centrado sobre ella.
        band_h = PAGE_H * 0.46
        by = (PAGE_H - band_h) / 2
        c.setFillColor(th_panel)
        c.rect(0, by, PAGE_W, band_h, stroke=0, fill=1)
        c.setFillColor(th_band)
        c.rect(0, by + band_h, PAGE_W, 0.28 * cm, stroke=0, fill=1)
        c.rect(0, by - 0.28 * cm, PAGE_W, 0.28 * cm, stroke=0, fill=1)
        _draw_icon(c, th_icon, PAGE_W / 2, by + band_h + 2.2 * cm,
                   1.9 * cm, th_band)
        cx = PAGE_W / 2
        box_w = PAGE_W - 4 * cm
        size, lines = _fit_lines(disp_title, F_BOLD, 42, 20, box_w, 3)
        last_y = _draw_centered_block(cx, PAGE_H * 0.52, F_BOLD,
                                      size, lines, th_title, size * 1.18)
        if subtitle:
            c.setFont(F_REG, 17)
            c.setFillColor(th_sub)
            c.drawCentredString(cx, last_y - 30, subtitle[:90])
        c.setFont(F_REG, 12)
        c.setFillColor(th_sub)
        c.drawCentredString(cx, by - 1.2 * cm, disp_date)

    else:  # "centered": icono arriba, título grande centrado en toda la hoja.
        c.setFillColor(th_band)
        c.rect(0, PAGE_H - 0.5 * cm, PAGE_W, 0.5 * cm, stroke=0, fill=1)
        c.rect(0, 0, PAGE_W, 0.5 * cm, stroke=0, fill=1)
        # Marco sutil
        c.setStrokeColor(th_panel)
        c.setLineWidth(6)
        c.rect(1.2 * cm, 1.2 * cm, PAGE_W - 2.4 * cm, PAGE_H - 2.4 * cm,
               stroke=1, fill=0)
        _draw_icon(c, th_icon, PAGE_W / 2, PAGE_H * 0.72, 3.0 * cm, th_band)
        cx = PAGE_W / 2
        box_w = PAGE_W - 5 * cm
        size, lines = _fit_lines(disp_title, F_BOLD, 44, 20, box_w, 3)
        last_y = _draw_centered_block(cx, PAGE_H * 0.47, F_BOLD,
                                      size, lines, th_title, size * 1.18)
        if subtitle:
            c.setFont(F_REG, 18)
            c.setFillColor(th_sub)
            c.drawCentredString(cx, last_y - 32, subtitle[:90])
        c.setFont(F_REG, 12)
        c.setFillColor(th_sub)
        c.drawCentredString(cx, PAGE_H * 0.13, disp_date)

    c.showPage()

    # ---------------- Diapositivas de contenido -----------------------------
    min_y = 1.6 * cm

    def draw_footer(idx, total):
        c.setStrokeColor(line_c)
        c.setLineWidth(0.6)
        c.line(MARGIN, 1.2 * cm, PAGE_W - MARGIN, 1.2 * cm)
        c.setFont(F_REG, 9)
        c.setFillColor(muted)
        c.drawString(MARGIN, 0.75 * cm, title[:60])
        c.drawRightString(PAGE_W - MARGIN, 0.75 * cm, f"{idx} / {total}")

    # Estilo para cada línea de código (coloreada con <font>).
    code_fs = 10.5
    code_lh = 14.5
    st_code_line = ParagraphStyle(
        "PCodeLine", fontName="Courier", fontSize=code_fs, leading=code_lh,
        textColor=colors.HexColor(BRAND["code_fg"]),
    )

    def _build_code_lines(code: str, lang: str, usable_w: float):
        """Convierte código en líneas visuales coloreadas (con syntax
        highlighting y envoltura) listas para dibujar como Paragraph.
        Usa la paleta NARANJA para que comandos y scripts resalten."""
        theme = CODE_THEME_ORANGE
        char_w = code_fs * 0.60
        max_chars = max(24, int(usable_w / char_w))

        def esc_code(s: str) -> str:
            return (s.replace("&", "&amp;").replace("<", "&lt;")
                     .replace(">", "&gt;").replace(" ", "&nbsp;"))

        visual = []
        for line_tokens in _tokenize_code(code, lang):
            pieces, count = [], 0
            for text, tkind in line_tokens:
                while count + len(text) > max_chars and len(text) > 0:
                    take = max_chars - count
                    if take <= 0:
                        visual.append("".join(pieces)); pieces = []; count = 0
                        continue
                    chunk, text = text[:take], text[take:]
                    color = theme.get(tkind, theme["def"])
                    pieces.append(f'<font color="{color}">{esc_code(chunk)}</font>')
                    visual.append("".join(pieces)); pieces = []; count = 0
                if text:
                    color = theme.get(tkind, theme["def"])
                    pieces.append(f'<font color="{color}">{esc_code(text)}</font>')
                    count += len(text)
            visual.append("".join(pieces) if pieces else "&nbsp;")
        return visual

    # Altura útil para el cuerpo (igual en todas las páginas de una diapositiva:
    # todas dibujan el título, incluso las de continuación).
    body_top = PAGE_H - 2.6 * cm - 1.4 * cm  # y inicial tras el título
    capacity = body_top - min_y

    def block_height(kind, payload):
        """Mide el espacio vertical (incluida su separación) que consume un
        bloque, replicando exactamente lo que resta el renderizador."""
        if kind in ("bullet", "number"):
            _, h_ = Paragraph(md(payload), st_bullet).wrap(content_w - 1.0 * cm, PAGE_H)
            return h_ + 8
        if kind == "h2":
            _, h_ = Paragraph(md(payload), st_h2).wrap(content_w, PAGE_H)
            return h_ + 6
        if kind == "h3":
            _, h_ = Paragraph(md(payload), st_h3).wrap(content_w, PAGE_H)
            return h_ + 6
        if kind == "quote":
            _, h_ = Paragraph(md(payload), st_quote).wrap(content_w - 0.8 * cm, PAGE_H)
            return h_ + 0.7 * cm
        if kind == "table":
            headers = payload.get("headers", [])
            rows = payload.get("rows", [])
            ncols = max([len(headers)] + [len(r) for r in rows]) if (headers or rows) else 0
            if not ncols:
                return 0
            data = []
            if headers:
                data.append([Paragraph(md(str(h)), st_cell_h)
                             for h in (headers + [""] * (ncols - len(headers)))])
            for r in rows:
                rr = list(r) + [""] * (ncols - len(r))
                data.append([Paragraph(md(str(x)), st_cell) for x in rr])
            col_w = content_w / ncols
            t = Table(data, colWidths=[col_w] * ncols)
            _, h_ = t.wrap(content_w, PAGE_H)
            return h_ + 10
        if kind == "code":
            pad = 0.4 * cm
            lang = (payload.get("lang") or "").strip()
            label_h = 0.55 * cm if lang else 0.0
            visual = _build_code_lines(payload.get("code", ""), lang, content_w - 2 * pad)
            return 2 * pad + label_h + len(visual) * code_lh + 10
        _, h_ = Paragraph(md(payload), st_body).wrap(content_w, PAGE_H)
        return h_ + 6

    def _count_pages(heights, limit):
        """Nº de páginas al empaquetar avaramente con tope 'limit'."""
        pages_n, run = 1, 0.0
        for h in heights:
            if run > 0 and run + h > limit:
                pages_n += 1
                run = 0.0
            run += h
        return pages_n

    def _plan_breaks(heights, limit):
        """Índices de inicio de cada página al empaquetar con tope 'limit'."""
        starts, run = [0], 0.0
        for idx, h in enumerate(heights):
            if run > 0 and run + h > limit:
                starts.append(idx)
                run = 0.0
            run += h
        return starts

    def _balanced_starts(heights):
        """Reparte los bloques en el MÍNIMO de páginas necesarias, pero de
        forma equilibrada (evita dejar una página casi vacía)."""
        if not heights:
            return [0]
        k = _count_pages(heights, capacity)
        if k <= 1:
            return [0]
        # Menor tope 'T' que sigue usando k páginas -> reparto parejo.
        lo, hi = max(heights), sum(heights)
        while lo < hi:
            mid = (lo + hi) / 2
            if _count_pages(heights, mid) <= k:
                hi = mid
            else:
                lo = mid + 0.5
        return _plan_breaks(heights, lo)

    def render_page(sl, start_i, end_i, cont):
        """Dibuja los bloques [start_i, end_i) de la diapositiva en UNA página."""
        head = sl["title"]

        c.setFillColor(colors.white)
        c.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)
        c.setFillColor(primary)
        c.rect(0, PAGE_H - 0.35 * cm, PAGE_W, 0.35 * cm, stroke=0, fill=1)

        y = PAGE_H - 2.6 * cm
        if head:
            icon = _pick_icon(head)
            isz = 1.0 * cm
            _draw_icon(c, icon, MARGIN + isz / 2, y + 0.15 * cm, isz, accent)
            c.setFillColor(primary)
            # Unicode y no <sub>: el título va con drawString, que dibuja la
            # cadena tal cual sin interpretar marcado. También hay que
            # convertirlo ANTES de medir el ancho, o el auto-ajuste calcularía
            # sobre "$H_2O$" y elegiría un tamaño para un texto que no es el que
            # se pinta.
            label = _legible(_formulas(head, "unicode"))
            label = _clean_inline(label)
            if cont:
                label += "  (cont.)"
            # Auto-ajuste: reducir el tamaño hasta que el título quepa dentro
            # del ancho disponible; nunca se corta ni se sale de la hoja.
            text_x = MARGIN + isz + 0.4 * cm
            avail_title_w = (PAGE_W - MARGIN) - text_x
            t_size = 26
            while t_size > 13 and c.stringWidth(label, F_BOLD, t_size) > avail_title_w:
                t_size -= 1
            # Si aún no cabe al tamaño mínimo, recortar con puntos suspensivos.
            if c.stringWidth(label, F_BOLD, t_size) > avail_title_w:
                while label and c.stringWidth(label + "…", F_BOLD, t_size) > avail_title_w:
                    label = label[:-1]
                label = label.rstrip() + "…"
            c.setFont(F_BOLD, t_size)
            # Centrar verticalmente el texto respecto al icono cuando es chico.
            c.drawString(text_x, y + (26 - t_size) * 0.18, label)
            c.setStrokeColor(accent)
            c.setLineWidth(2.2)
            c.line(MARGIN, y - 0.35 * cm, PAGE_W - MARGIN, y - 0.35 * cm)
            y -= 1.4 * cm

        blocks = sl["blocks"]
        i = start_i

        def draw_para(text, style, indent=0.0):
            nonlocal y
            p = Paragraph(text, style)
            _, h_ = p.wrap(content_w - indent, PAGE_H)
            p.drawOn(c, MARGIN + indent, y - h_)
            y -= h_ + 6

        num = 1
        while i < end_i:
            kind, payload = blocks[i]

            if kind == "bullet":
                p = Paragraph(md(payload), st_bullet)
                _, h_ = p.wrap(content_w - 1.0 * cm, PAGE_H)
                _draw_icon(c, _pick_icon(payload), MARGIN + 0.28 * cm,
                           y - 0.32 * cm, 0.5 * cm, accent)
                p.drawOn(c, MARGIN + 0.9 * cm, y - h_)
                y -= h_ + 8
            elif kind == "number":
                p = Paragraph(md(payload), st_bullet)
                _, h_ = p.wrap(content_w - 1.0 * cm, PAGE_H)
                c.setFillColor(secondary)
                c.setFont(F_BOLD, 14)
                c.drawString(MARGIN, y - 0.42 * cm, f"{num}.")
                p.drawOn(c, MARGIN + 0.9 * cm, y - h_)
                y -= h_ + 8
                num += 1
            else:
                num = 1  # reiniciar numeración fuera de una lista

            if kind == "h2":
                draw_para(md(payload), st_h2)
            elif kind == "h3":
                draw_para(md(payload), st_h3)
            elif kind == "quote":
                p = Paragraph(md(payload), st_quote)
                _, h_ = p.wrap(content_w - 0.8 * cm, PAGE_H)
                c.setFillColor(light)
                c.rect(MARGIN, y - h_ - 0.3 * cm, content_w, h_ + 0.5 * cm,
                       stroke=0, fill=1)
                c.setFillColor(accent)
                c.rect(MARGIN, y - h_ - 0.3 * cm, 0.12 * cm, h_ + 0.5 * cm,
                       stroke=0, fill=1)
                p.drawOn(c, MARGIN + 0.4 * cm, y - h_ - 0.05 * cm)
                y -= h_ + 0.7 * cm
            elif kind == "table":
                headers = payload.get("headers", [])
                rows = payload.get("rows", [])
                ncols = max([len(headers)] + [len(r) for r in rows]) if (headers or rows) else 0
                if ncols:
                    data = []
                    if headers:
                        data.append([Paragraph(md(str(h)), st_cell_h)
                                     for h in (headers + [""] * (ncols - len(headers)))])
                    for r in rows:
                        rr = list(r) + [""] * (ncols - len(r))
                        data.append([Paragraph(md(str(x)), st_cell) for x in rr])
                    col_w = content_w / ncols
                    t = Table(data, colWidths=[col_w] * ncols)
                    ts = [
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                        ("TOPPADDING", (0, 0), (-1, -1), 6),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                        ("LEFTPADDING", (0, 0), (-1, -1), 8),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                        ("BOX", (0, 0), (-1, -1), 0.6, line_c),
                        ("LINEBELOW", (0, 0), (-1, -1), 0.4, line_c),
                    ]
                    if headers:
                        ts.append(("BACKGROUND", (0, 0), (-1, 0), primary))
                        for ridx in range(1, len(data)):
                            if ridx % 2 == 0:
                                ts.append(("BACKGROUND", (0, ridx), (-1, ridx), light))
                    t.setStyle(TableStyle(ts))
                    _, h_ = t.wrap(content_w, PAGE_H)
                    t.drawOn(c, MARGIN, y - h_)
                    y -= h_ + 10
            elif kind == "code":
                code = payload.get("code", "")
                lang = (payload.get("lang") or "").strip()
                pad = 0.4 * cm
                label_h = 0.55 * cm if lang else 0.0
                usable_w = content_w - 2 * pad
                visual = _build_code_lines(code, lang, usable_w)
                box_h = 2 * pad + label_h + len(visual) * code_lh
                # Recorte solo si un bloque de código no cabe ni en página vacía.
                if box_h > capacity:
                    avail = capacity - 2 * pad - label_h
                    maxlines = max(1, int(avail / code_lh))
                    if len(visual) > maxlines:
                        visual = visual[:maxlines - 1]
                        visual.append('<font color="%s">    ...</font>'
                                      % CODE_THEME["com"])
                    box_h = 2 * pad + label_h + len(visual) * code_lh
                c.setFillColor(colors.HexColor(BRAND["code_bg"]))
                c.roundRect(MARGIN, y - box_h, content_w, box_h, 7,
                            stroke=0, fill=1)
                yy = y - pad
                if lang:
                    c.setFillColor(colors.HexColor("#8B98A5"))
                    c.setFont(F_BOLD, 8)
                    c.drawString(MARGIN + pad, yy - 8, lang.upper())
                    yy -= label_h
                for vl in visual:
                    para = Paragraph(vl, st_code_line)
                    para.wrap(usable_w, PAGE_H)
                    para.drawOn(c, MARGIN + pad, yy - code_lh)
                    yy -= code_lh
                y -= box_h + 10
            elif kind not in ("bullet", "number"):
                draw_para(md(payload), st_body)
            i += 1

    # --- Planificar páginas: reparto equilibrado por diapositiva ------------
    pages = []  # lista de (slide, start_i, end_i, cont)
    for sl in slides:
        blocks = sl["blocks"]
        heights = [block_height(k, p) for k, p in blocks]
        starts = _balanced_starts(heights)
        for pi, s in enumerate(starts):
            e = starts[pi + 1] if pi + 1 < len(starts) else len(blocks)
            pages.append((sl, s, e, pi > 0))

    total = len(pages)

    # --- Dibujar cada página con numeración correcta ------------------------
    for pidx, (sl, s, e, cont) in enumerate(pages, start=1):
        render_page(sl, s, e, cont)
        draw_footer(pidx, total)
        c.showPage()

    c.save()
    return str(file_path)


# ===========================================================================
#  GENERADOR PPTX — PowerPoint editable (python-pptx)
# ===========================================================================
def _create_pptx(title: str, content: str, file_path: Path, subtitle: str = "") -> str:
    """
    Genera un .pptx editable en PowerPoint (16:9). Mismo markdown que la
    presentación en PDF: cada '# ' abre una diapositiva; viñetas, listas,
    citas, tablas y código van dentro. Los colores salen del tema elegido por
    el asunto (_pick_pres_theme), igual que en la versión PDF.
    """
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
    from pptx.util import Inches, Pt

    def rgb(hexstr: str) -> RGBColor:
        return RGBColor.from_string(hexstr.lstrip("#").upper())

    content = _strip_emoji(content)
    title = _formulas(_strip_emoji(title or "Presentación"), "unicode")
    subtitle = _formulas(_strip_emoji(subtitle or ""), "unicode")
    theme = _pick_pres_theme(title, content)
    primary = theme.get("primary", BRAND["primary"])
    secondary = theme.get("secondary", BRAND["secondary"])
    accent = theme.get("accent", BRAND["accent"])
    light = theme.get("light", BRAND["light"])

    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    W, H = prs.slide_width, prs.slide_height
    blank = prs.slide_layouts[6]

    def rect(slide, x, y, w, h, color):
        s = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, x, y, w, h)
        s.fill.solid()
        s.fill.fore_color.rgb = rgb(color)
        s.line.fill.background()
        return s

    def runs(par, text: str, size: float, color: str, bold=False, font=None):
        """Escribe `text` en el párrafo respetando **negrita**, *cursiva* y `código`."""
        text = _formulas(text, "unicode")
        for trozo in re.split(r"(\*\*.+?\*\*|`.+?`|(?<!\*)\*(?!\*).+?\*)", text):
            if not trozo:
                continue
            r = par.add_run()
            f = r.font
            f.size, f.bold = Pt(size), bold
            f.color.rgb = rgb(color)
            if font:
                f.name = font
            if trozo.startswith("**") and trozo.endswith("**") and len(trozo) > 4:
                trozo, f.bold = trozo[2:-2], True
            elif trozo.startswith("`") and trozo.endswith("`") and len(trozo) > 2:
                trozo, f.name = trozo[1:-1], "Consolas"
                f.color.rgb = rgb(CMD_ORANGE)
            elif trozo.startswith("*") and trozo.endswith("*") and len(trozo) > 2:
                trozo, f.italic = trozo[1:-1], True
            r.text = trozo

    # ---------------- Portada
    s = prs.slides.add_slide(blank)
    rect(s, 0, 0, W, H, theme.get("bg", primary))
    rect(s, 0, H - Inches(0.35), W, Inches(0.35), theme.get("band", accent))
    tb = s.shapes.add_textbox(Inches(0.9), Inches(2.3), W - Inches(1.8), Inches(2.2))
    tf = tb.text_frame
    tf.word_wrap, tf.vertical_anchor = True, MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    runs(p, title, 44, theme.get("title", BRAND["white"]), bold=True)
    if subtitle:
        p = tf.add_paragraph()
        p.alignment = PP_ALIGN.CENTER
        runs(p, subtitle, 22, theme.get("sub", BRAND["light"]))
    p = tf.add_paragraph()
    p.alignment = PP_ALIGN.CENTER
    runs(p, datetime.now().strftime("%d/%m/%Y"), 14, theme.get("sub", BRAND["light"]))

    # ---------------- Diapositivas de contenido
    slides = _split_slides(content, title)
    total = len(slides) + 1
    for n, sl in enumerate(slides, start=2):
        s = prs.slides.add_slide(blank)
        rect(s, 0, 0, Inches(0.25), H, primary)
        tb = s.shapes.add_textbox(Inches(0.7), Inches(0.4), W - Inches(1.4), Inches(1.0))
        tb.text_frame.word_wrap = True
        runs(tb.text_frame.paragraphs[0], sl["title"] or title, 32, primary, bold=True)
        rect(s, Inches(0.7), Inches(1.35), Inches(2.2), Inches(0.06), accent)

        y = Inches(1.65)
        cuerpo_h = H - y - Inches(0.7)
        tablas = [p for k, p in sl["blocks"] if k == "table"]
        texto = [(k, p) for k, p in sl["blocks"] if k != "table"]
        caja_h = cuerpo_h if not tablas else (cuerpo_h * 0.45 if texto else 0)

        if texto:
            tb = s.shapes.add_textbox(Inches(0.7), y, W - Inches(1.4), caja_h)
            tf = tb.text_frame
            tf.word_wrap = True
            primero, num = True, 0
            for kind, payload in texto:
                p = tf.paragraphs[0] if primero else tf.add_paragraph()
                primero = False
                p.space_after = Pt(6)
                if kind in ("h2", "h3"):
                    num = 0
                    runs(p, payload, 22 if kind == "h2" else 19, secondary, bold=True)
                elif kind == "bullet":
                    runs(p, "•  ", 18, accent, bold=True)
                    runs(p, payload, 18, BRAND["dark"])
                elif kind == "number":
                    num += 1
                    runs(p, f"{num}.  ", 18, accent, bold=True)
                    runs(p, payload, 18, BRAND["dark"])
                elif kind == "quote":
                    runs(p, f"«{payload}»", 18, secondary)
                    for r in p.runs:
                        r.font.italic = True
                elif kind == "code":
                    for i, linea in enumerate((payload.get("code") or "").split("\n")[:14]):
                        q = p if i == 0 else tf.add_paragraph()
                        r = q.add_run()
                        r.text = linea or " "
                        r.font.name, r.font.size = "Consolas", Pt(13)
                        r.font.color.rgb = rgb(CMD_ORANGE)
                elif kind == "hr":
                    runs(p, " ", 8, BRAND["dark"])
                else:
                    runs(p, payload, 17, BRAND["dark"])
            # Si el texto no cabe, PowerPoint lo encoge al abrir en vez de desbordar.
            tf.auto_size = None
            try:
                from pptx.enum.text import MSO_AUTO_SIZE
                tf.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
            except Exception:
                pass

        ty = y + caja_h + (Inches(0.15) if texto else 0)
        for t in tablas[:1]:                      # una tabla por diapositiva: más no cabe legible
            headers, rows = t.get("headers") or [], (t.get("rows") or [])[:10]
            ncols = max([len(headers)] + [len(r) for r in rows]) or 1
            alto = min(H - ty - Inches(0.6), Inches(0.42) * (len(rows) + 1))
            tabla = s.shapes.add_table(len(rows) + 1, ncols, Inches(0.7), ty, W - Inches(1.4), alto).table
            for fi, fila in enumerate([headers] + rows):
                for ci in range(ncols):
                    celda = tabla.cell(fi, ci)
                    celda.text = ""
                    valor = _clean_inline(str(fila[ci])) if ci < len(fila) else ""
                    runs(celda.text_frame.paragraphs[0], valor, 14 if fi == 0 else 13,
                         BRAND["white"] if fi == 0 else BRAND["dark"], bold=fi == 0)
                    celda.fill.solid()
                    celda.fill.fore_color.rgb = rgb(primary if fi == 0 else (light if fi % 2 else BRAND["white"]))

        pie = s.shapes.add_textbox(W - Inches(1.6), H - Inches(0.55), Inches(1.2), Inches(0.4))
        q = pie.text_frame.paragraphs[0]
        q.alignment = PP_ALIGN.RIGHT
        runs(q, f"{n} / {total}", 11, BRAND["muted"])

    prs.core_properties.title = title
    prs.core_properties.author = "Viernes"
    prs.save(str(file_path))
    return str(file_path)


# ===========================================================================
#  GENERADOR TXT — limpio y legible
# ===========================================================================
def _create_text(title: str, content: str, file_path: Path, subtitle: str = "") -> str:
    lines = []
    bar = "=" * min(max(len(title), 20), 70)
    lines.append(bar)
    lines.append(title.upper())
    if subtitle:
        lines.append(subtitle)
    lines.append(datetime.now().strftime("Generado el %d/%m/%Y"))
    lines.append(bar)
    lines.append("")

    for kind, payload in _prepare_blocks(content, title):
        if kind == "h1":
            lines.append("")
            lines.append(_clean_inline(payload).upper())
            lines.append("-" * min(len(payload), 70))
        elif kind == "h2":
            lines.append("")
            lines.append("  " + _clean_inline(payload))
            lines.append("  " + "·" * min(len(payload), 60))
        elif kind == "h3":
            lines.append("")
            lines.append("  " + _clean_inline(payload))
        elif kind == "bullet":
            lines.append("   • " + _clean_inline(payload))
        elif kind == "number":
            lines.append("   - " + _clean_inline(payload))
        elif kind == "quote":
            lines.append("   | " + _clean_inline(payload))
        elif kind == "code":
            lang = payload.get("lang", "")
            lines.append("")
            lines.append("   +" + "-" * 66 + "+")
            if lang:
                lines.append("   | " + f"[{lang}]".ljust(64) + " |")
            for cl in payload.get("code", "").split("\n"):
                lines.append("   |   " + cl)
            lines.append("   +" + "-" * 66 + "+")
            lines.append("")
        elif kind == "hr":
            lines.append("-" * 70)
        elif kind == "table":
            headers = payload.get("headers", [])
            rows = payload.get("rows", [])
            ncols = max([len(headers)] + [len(r) for r in rows]) if (headers or rows) else 0
            all_rows = ([headers] if headers else []) + rows
            widths = [0] * ncols
            for r in all_rows:
                for i in range(ncols):
                    widths[i] = max(widths[i], len(str(r[i])) if i < len(r) else 0)
            def fmt(r):
                return " | ".join(
                    str(r[i] if i < len(r) else "").ljust(widths[i]) for i in range(ncols)
                )
            if headers:
                lines.append("   " + fmt(headers))
                lines.append("   " + "-+-".join("-" * w for w in widths))
            for r in rows:
                lines.append("   " + fmt(r))
            lines.append("")
        else:
            lines.append(_clean_inline(payload))
            lines.append("")

    file_path.write_text("\n".join(lines), encoding="utf-8")
    return str(file_path)


# ===========================================================================
#  PUNTO DE ENTRADA
# ===========================================================================
def document_creator(parameters: dict, player=None) -> str:
    """
    Crea documentos profesionales: PDF, Word (.docx), Excel (.xlsx) o texto (.txt).
    Guarda en el Escritorio por defecto (o en save_path) y abre el archivo.

    Formato de 'content' (markdown):
      # Título de sección  (azul principal)
      ## Subtítulo         (azul medio)
      ### Sub-subtítulo
      - viñeta
      1. lista numerada
      > cita / caja destacada
      | Col A | Col B |     (tablas markdown)
      |-------|-------|
      | dato  | dato  |
      **negrita**, *cursiva*, `código`
    """
    action = str(parameters.get("action", "")).lower().strip()
    title = parameters.get("title") or "Documento"
    subtitle = parameters.get("subtitle") or ""
    content = parameters.get("content", "") or ""
    sheets = parameters.get("sheets", []) or []
    save_path = parameters.get("save_path")

    # Fórmulas científicas a Unicode. Word, Excel y TXT no interpretan marcado,
    # así que aquí van a caracteres (H₂O, →, Δ). El PDF y las presentaciones
    # hacen su propia conversión con <sub>/<super>, que da mejor tipografía; la
    # función es idempotente, así que pasar por aquí no les estorba.
    title = _formulas(title, "unicode")
    subtitle = _formulas(subtitle, "unicode")
    if action not in ("presentation", "presentacion", "pdf"):
        # Word, Excel y TXT usan las fuentes del sistema, que sí tienen los
        # glifos: no hace falta la red de seguridad de _legible.
        content = _formulas(content, "unicode")

    # Robustez: algunos modelos serializan 'sheets' como string JSON.
    if isinstance(sheets, str):
        import json as _json
        raw = sheets.strip()
        # Quitar cercos markdown tipo ```json ... ``` que a veces agrega el modelo.
        if raw.startswith("```"):
            raw = re.sub(r"^```[\w]*\s*", "", raw)
            raw = re.sub(r"\s*```$", "", raw).strip()
        # Descartar valores basura ("sheets", "[]", vacío) sin intentar parsear.
        if raw.lower() in ("", "sheets", "[]", "null", "none", "{}"):
            sheets = []
        else:
            try:
                sheets = _json.loads(raw)
            except Exception:
                # Recorte al primer '[' / '{' y último ']' / '}' por si viene texto extra.
                try:
                    start = min([p for p in (raw.find("["), raw.find("{")) if p != -1])
                    end = max(raw.rfind("]"), raw.rfind("}"))
                    if start != -1 and end != -1 and end > start:
                        sheets = _json.loads(raw[start:end + 1])
                    else:
                        sheets = []
                except Exception:
                    sheets = []
    if isinstance(sheets, dict):
        sheets = [sheets]
    # Normalizar cada hoja: headers/rows como string JSON -> lista.
    if isinstance(sheets, list):
        import json as _json
        norm_sheets = []
        for sh in sheets:
            # Descartar basura tipo 'sheets' / '' / None que a veces alucina el modelo.
            if not isinstance(sh, dict):
                if isinstance(sh, str):
                    s = sh.strip()
                    # ¿Es un JSON serializado de una hoja?
                    if s.startswith("{") or s.startswith("["):
                        try:
                            parsed = _json.loads(s)
                            if isinstance(parsed, dict):
                                sh = parsed
                            else:
                                continue
                        except Exception:
                            continue
                    else:
                        continue
                else:
                    continue
            for key in ("headers", "rows"):
                v = sh.get(key)
                if isinstance(v, str):
                    try:
                        sh[key] = _json.loads(v)
                    except Exception:
                        sh[key] = []
            # Solo conservar hojas con datos reales (headers o rows con contenido).
            if sh.get("headers") or sh.get("rows"):
                norm_sheets.append(sh)
        sheets = norm_sheets

    # Fallback: si piden Excel pero 'sheets' quedó vacío/inválido, intentar
    # construir la planilla a partir de tablas/listas markdown del 'content'.
    if action == "excel" and not sheets and content.strip():
        sheets = _sheets_from_content(content, title)

    alias = {
        "pdf": "pdf",
        "word": "word", "docx": "word", "documento": "word", "google_doc": "word",
        "excel": "excel", "xlsx": "excel", "planilla": "excel",
        "hoja": "excel", "google_sheet": "excel", "spreadsheet": "excel",
        "text": "text", "texto": "text", "txt": "text",
        "presentation": "presentation", "presentacion": "presentation",
        "presentación": "presentation", "slides": "presentation",
        "diapositivas": "presentation",
        "deck": "presentation", "exposicion": "presentation",
        "exposición": "presentation",
        # PowerPoint de verdad (.pptx editable), no el deck en PDF.
        "powerpoint": "powerpoint", "pptx": "powerpoint", "ppt": "powerpoint",
        "power_point": "powerpoint",
    }
    action = alias.get(action, action)

    ext_map = {
        "pdf": ".pdf", "word": ".docx", "excel": ".xlsx",
        "text": ".txt", "presentation": ".pdf", "powerpoint": ".pptx",
    }
    if action not in ext_map:
        return (f"[ERROR] No sé crear el tipo '{action}'. Puedo crear: pdf, word, excel, "
                f"presentation (PDF), powerpoint (.pptx) o text.")

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    ext = ext_map[action]
    es_html = action == "text" and (content.lstrip()[:15].lower().startswith(("<!doctype html", "<html"))
                                    or str(title).lower().endswith(".html"))
    if es_html:
        ext = ".html"
        title = re.sub(r"\.html?$", "", str(title), flags=re.I)
    if save_path:
        resolved = _resolve_path(str(save_path))
        looks_like_dir = (
            resolved.is_dir()
            or resolved.name == "documento"
            or resolved.suffix == ""
        )
        if looks_like_dir:
            folder = resolved if resolved.name != "documento" else resolved.parent
            file_path = folder / f"{_safe_name(title)}{ext}"
        else:
            file_path = resolved
            if file_path.suffix.lower() != ext:
                file_path = file_path.with_suffix(ext)
        file_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        file_name = f"{_safe_name(title)}_{timestamp}{ext}"
        file_path = _desktop_path() / file_name

    # Los errores empiezan por [ERROR]: así la tarjeta del chat los marca como fallo y el modelo sabe que
    # NO se creó nada (antes decía «No hay contenido…» y la tarjeta lo daba por hecho).
    if action in ("pdf", "word", "text", "presentation", "powerpoint") and not content.strip():
        return ("[ERROR] No se creó nada: falta 'content'. Vuelve a llamar a document_creator con el texto "
                "COMPLETO del documento redactado por ti en 'content' (markdown). No le pidas el texto al usuario.")
    if action == "excel" and not sheets:
        return ("[ERROR] No se creó nada: faltan los datos en 'sheets'. Vuelve a llamar con 'sheets' lleno "
                "(inventa filas realistas si el usuario no dio datos).")

    try:
        if action == "word":
            path = _create_word(title, content, file_path, subtitle)
        elif action == "pdf":
            path = _create_pdf(title, content, file_path, subtitle)
        elif action == "excel":
            path = _create_excel(title, sheets, file_path)
        elif action == "presentation":
            path = _create_presentation(title, content, file_path, subtitle)
        elif action == "powerpoint":
            path = _create_pptx(title, content, file_path, subtitle)
        elif es_html:      # la página tal cual, sin el encabezado de texto
            file_path.write_text(content, encoding="utf-8")
            path = str(file_path)
        else:  # text
            path = _create_text(title, content, file_path, subtitle)

        final = Path(path)
        apertura = _open_file(final)

        # Tarjeta interactiva en el chat (Abrir documento / Abrir ubicación)
        try:
            if player is not None and hasattr(player, "add_file_card"):
                player.add_file_card(str(final), final.name, "")
        except Exception:
            pass

        tipo = {
            "pdf": "PDF", "word": "Word", "excel": "Excel",
            "text": "de texto", "presentation": "Presentación (PDF)",
            "powerpoint": "PowerPoint",
        }[action]
        if es_html:
            tipo = "página web (HTML)"
        if apertura == "abierto":
            return f"Documento {tipo} creado y abierto: {final}"
        if apertura == "carpeta":
            return (f"Documento {tipo} creado: {final}. En este equipo no hay ningún "
                    f"programa para abrir archivos {final.suffix}, así que abrí la carpeta con el archivo "
                    f"seleccionado. Díselo al usuario (para abrirlo necesita Office u otro programa compatible; "
                    f"en PDF sí se abre).")
        return (f"Documento {tipo} creado: {final}, pero no pude abrirlo. "
                f"Díselo al usuario.")

    except ImportError as e:
        libs = {
            "word": "python-docx", "pdf": "reportlab", "excel": "openpyxl",
            "presentation": "reportlab", "powerpoint": "python-pptx",
        }.get(action, "la librería requerida")
        return f"[ERROR] Falta {libs} para crear este documento. Instala con: pip install {libs}. ({e})"
    except RuntimeError as e:
        msg = str(e)
        return msg if msg.startswith("[ERROR]") else f"[ERROR] {msg}"
    except Exception as e:
        import traceback
        return f"[ERROR] Error al crear el documento: {e}\n{traceback.format_exc()[-1500:]}"
