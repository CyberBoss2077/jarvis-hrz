"""code_helper.py — Genera, edita, explica y guarda código.

Cuando el usuario pide código:
  - action="explain"  -> devuelve explicación (solo texto en el chat)
  - action="write"/"build"/"auto" -> genera el código, lo devuelve para el chat
    y lo guarda en Descargas/Archivos Viernes/<lenguaje>/archivo.ext
"""
import os
import re
import json
import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _api_file() -> Path:
    """Ruta canónica de api_keys.json (válida también empaquetado)."""
    try:
        from config.paths import api_keys_path
        return api_keys_path()
    except Exception:
        return BASE_DIR / "config" / "api_keys.json"


# Extensiones por lenguaje
_EXT = {
    "python": "py", "javascript": "js", "typescript": "ts", "java": "java",
    "c": "c", "cpp": "cpp", "c++": "cpp", "csharp": "cs", "c#": "cs",
    "go": "go", "rust": "rs", "ruby": "rb", "php": "php", "swift": "swift",
    "kotlin": "kt", "html": "html", "css": "css", "sql": "sql", "bash": "sh",
    "shell": "sh", "json": "json", "r": "r", "lua": "lua", "dart": "dart",
}

# Nombres ALTERNATIVOS del mismo lenguaje -> clave canónica de _EXT.
#
# Por qué existe: el modelo (o el usuario) dice "py", "python3", "node" o pega
# un bloque ```py. Sin esta tabla, `_EXT.get("py")` no encontraba nada y caía al
# default "txt": un ejercicio de Python terminaba guardado como .txt, y además
# en una carpeta llamada "py" en vez de "python". Es la causa exacta de que los
# archivos salieran con el formato equivocado.
_ALIAS_LENGUAJE = {
    "py": "python", "python3": "python", "py3": "python", "pyton": "python",
    "phyton": "python", "pyhton": "python",
    "js": "javascript", "node": "javascript", "nodejs": "javascript",
    "mjs": "javascript", "cjs": "javascript", "jsx": "javascript",
    "ts": "typescript", "tsx": "typescript",
    "cs": "csharp", "c sharp": "csharp", "dotnet": "csharp",
    "cplusplus": "cpp", "cxx": "cpp", "cc": "cpp", "hpp": "cpp",
    "golang": "go",
    "rs": "rust",
    "rb": "ruby",
    "kt": "kotlin",
    "sh": "bash", "zsh": "bash", "shellscript": "bash", "batch": "bash",
    "postgres": "sql", "postgresql": "sql", "mysql": "sql", "sqlite": "sql",
    "htm": "html",
    "yml": "json",   # sin plantilla propia: se guarda como texto estructurado
}

# Extensión de archivo -> lenguaje. Si el usuario pide "solucion.py", la
# extensión que ESCRIBIÓ manda sobre lo que el modelo haya deducido.
_EXT_A_LENGUAJE = {v: k for k, v in _EXT.items() if k not in ("c++", "c#")}
_EXT_A_LENGUAJE.update({"py": "python", "js": "javascript", "sh": "bash"})


def _normalizar_lenguaje(nombre: str) -> str:
    """Devuelve la clave canónica de _EXT para cualquier forma de nombrarlo.

    Acepta 'py', 'Python 3', '.py', 'PYTHON', 'node'... Si no se reconoce, se
    devuelve tal cual en minúsculas y quien llama decide qué hacer.
    """
    n = (nombre or "").strip().lower().lstrip(".")
    if not n:
        return ""
    # "python 3" / "python3.11" -> python
    n = re.sub(r"\s*\d+(\.\d+)*$", "", n).strip()
    if n in _EXT:
        return n
    return _ALIAS_LENGUAJE.get(n, n)


def _extension_para(language: str, respaldo: str = "txt") -> str:
    """Extensión de archivo para un lenguaje, aceptando alias."""
    canon = _normalizar_lenguaje(language)
    if canon in _EXT:
        return _EXT[canon]
    # Puede que ya nos hayan dado la extensión ("py", "rs"): si es una
    # extensión conocida, se usa directamente en vez de caer a .txt.
    if canon in _EXT_A_LENGUAJE:
        return canon
    return respaldo


def _get_api_key() -> str:
    try:
        from config.api_pool import get_active_key
        clave = get_active_key("gemini")
        if clave:
            return clave
    except Exception:
        pass
    try:
        return json.loads(_api_file().read_text(encoding="utf-8")).get("gemini_api_key", "")
    except Exception:
        return ""


def _downloads_dir() -> Path:
    """Carpeta de Descargas del usuario (Windows / fallback ~/Downloads)."""
    home = Path(os.path.expanduser("~"))
    candidates = [home / "Downloads", home / "Descargas"]
    for c in candidates:
        if c.exists():
            return c
    return home / "Downloads"


def _jarvis_folder(language: str) -> Path:
    """Descargas/Archivos Viernes/<lenguaje>/  (la crea si no existe)."""
    # Se normaliza para no acabar con carpetas duplicadas ("py" y "python",
    # "node" y "javascript") según cómo el modelo nombrara el lenguaje.
    lang = _normalizar_lenguaje(language) or "otros"
    folder = _downloads_dir() / "Archivos Viernes" / lang
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _slug(text: str) -> str:
    text = (text or "codigo").lower()
    text = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
    return (text[:40] or "codigo")


def _home() -> Path:
    return Path(os.environ.get("USERPROFILE") or os.path.expanduser("~"))


def _desktop() -> Path:
    """Escritorio del usuario (Windows en inglés o en español)."""
    home = _home()
    d = home / "Desktop"
    if d.is_dir():
        return d
    alt = home / "Escritorio"
    return alt if alt.is_dir() else d


def _known_dirs() -> dict:
    """Alias de carpetas del usuario, igual que en file_controller."""
    home = _home()
    return {
        "desktop": _desktop(), "escritorio": _desktop(),
        "documents": home / "Documents", "documentos": home / "Documents",
        "downloads": _downloads_dir(), "descargas": _downloads_dir(),
        "pictures": home / "Pictures", "imagenes": home / "Pictures",
        "imágenes": home / "Pictures",
        "music": home / "Music", "musica": home / "Music",
        "música": home / "Music",
        "videos": home / "Videos",
        "home": home, "casa": home, "user": home,
    }


def _resolve_output_path(output_path: str) -> Path | None:
    """Convierte lo que pidió el usuario en una ruta REAL de destino.

    Acepta rutas absolutas, `~/Desktop/x.py`, `%USERPROFILE%\\...` y alias como
    `desktop/x.py` o `escritorio/x.py`. Devuelve None si no hay pista de
    carpeta (solo un nombre de archivo), para que se use la carpeta por defecto.
    """
    if not output_path:
        return None

    texto = str(output_path).strip().strip('"').strip("'")
    if not texto:
        return None

    norm = texto.replace("\\", "/")
    partes = norm.split("/", 1)
    primero = partes[0].lower()
    resto = partes[1] if len(partes) > 1 else ""

    # "~" o "~/algo"
    if primero == "~":
        return (_home() / resto) if resto else None

    # "desktop/algo", "escritorio/algo", ...
    alias = _known_dirs()
    if primero in alias:
        return (Path(alias[primero]) / resto) if resto else None

    # Rutas absolutas, variables de entorno y "~algo"
    expandido = Path(os.path.expandvars(os.path.expanduser(texto)))
    if expandido.is_absolute():
        return expandido

    # Ruta relativa con carpetas (ej. "scripts/x.py"): se cuelga del escritorio
    # en vez de perder la estructura que pidió el usuario.
    if "/" in norm.strip("./"):
        return _desktop() / norm.lstrip("./")

    # Solo un nombre de archivo: sin pista de carpeta.
    return None


def _extract_code(raw: str) -> tuple[str, str]:
    """Extrae el bloque de código de una respuesta markdown. Devuelve (code, lang)."""
    m = re.search(r"```(\w+)?\s*\n(.*?)```", raw, re.DOTALL)
    if m:
        return m.group(2).strip(), (m.group(1) or "").lower()
    return raw.strip(), ""


def _generate_openrouter(description: str, language: str) -> str:
    """Respaldo: genera código vía OpenRouter cuando Gemini falla."""
    try:
        from actions.openrouter_agent import openrouter_agent
        query = (
            f"Genera código en {language} que haga lo siguiente: {description}. "
            f"Devuelve SOLO el código dentro de un bloque markdown ```{language}```. "
            "Sin explicaciones extra."
        )
        return openrouter_agent(query=query)
    except Exception as e:
        return f"__ERROR__{e}"


def validar_sintaxis(code: str, language: str) -> tuple[bool, str]:
    """Comprueba que el código COMPILA antes de guardarlo.

    Sin esto, un archivo con un error de sintaxis se guardaba igual y el usuario
    solo se enteraba al ejecutarlo. Aquí se detecta y se puede reintentar.

    Solo valida lo que se puede comprobar sin instalar nada:
    - Python: `compile()`, que es el mismo analizador del intérprete.
    - JSON: `json.loads`.
    Para el resto devuelve (True, "") porque no se puede afirmar que esté mal.
    """
    canon = _normalizar_lenguaje(language)
    texto = (code or "").strip()
    if not texto:
        return False, "el código está vacío"

    if canon == "python":
        try:
            compile(texto, "<generado>", "exec")
            return True, ""
        except SyntaxError as e:
            linea = e.lineno or 0
            detalle = (e.msg or "error de sintaxis").strip()
            return False, f"línea {linea}: {detalle}"
        except Exception as e:
            return False, str(e)

    if canon == "json":
        try:
            json.loads(texto)
            return True, ""
        except Exception as e:
            return False, str(e)

    return True, ""


def _generate(description: str, language: str) -> str:
    """Llama a Gemini para generar código limpio.

    Va por core.gemini_client en vez de fijar un modelo: aquí estaba escrito
    "gemini-2.0-flash", que con la clave del usuario devuelve 404, así que
    generar código estaba roto y el error no lo decía.
    """
    from core.gemini_client import generar
    return generar(
        f"Genera código en {language} que haga lo siguiente: {description}.\n"
        "Devuelve SOLO el código dentro de un bloque markdown ```"
        f"{language}```. Sin explicaciones extra, código limpio y funcional.",
        para_vision=False,
    )


def code_helper(parameters: dict, player=None, speak=None) -> str:
    action = (parameters.get("action") or "auto").lower()
    description = parameters.get("description", "")
    language = (parameters.get("language") or "python").lower()
    output_path = parameters.get("output_path", "")
    file_path = parameters.get("file_path", "")
    code = parameters.get("code", "")

    # --- Explicar código existente o provisto ---
    if action == "explain":
        target = code
        if not target and file_path:
            try:
                target = Path(file_path).read_text(encoding="utf-8")
            except Exception as e:
                return f"No pude leer el archivo: {e}"
        if not target:
            return "No hay código para explicar."
        try:
            from core.gemini_client import generar
            return generar(
                "Explica de forma clara y breve, en español, qué hace este "
                f"código:\n\n{target}",
                para_vision=False,
            )
        except Exception as e:
            return f"Error al explicar el código: {e}"

    # --- Solo mostrar código en el chat, SIN guardar ---
    if action in ("show", "display", "muestra", "mostrar"):
        if not description and not code:
            return "Necesito una descripción de qué código mostrar."
        if code:
            raw_code = code
        else:
            try:
                raw = _generate(description, language)
            except Exception:
                raw = _generate_openrouter(description, language)
            if raw.startswith("__ERROR__"):
                return f"Error generando el código: {raw[9:]}"
            raw_code, detected_lang = _extract_code(raw)
            canon = _normalizar_lenguaje(detected_lang)
            if canon in _EXT:
                language = canon
        return f"Aquí tiene, jefe:\n\n```{language}\n{raw_code}\n```"

    # --- Generar / escribir / construir código ---
    if not description and not code:
        return "Necesito una descripción de qué código generar."

    if code:
        raw_code, detected_lang = code, ""
    else:
        # Intentar Gemini; si falla (ej. cuota 429), usar OpenRouter
        try:
            raw = _generate(description, language)
        except Exception:
            raw = _generate_openrouter(description, language)
        if raw.startswith("__ERROR__"):
            return f"Error generando el código: {raw[9:]}"
        raw_code, detected_lang = _extract_code(raw)

        # Si el código generado no compila, se pide una corrección ANTES de
        # guardarlo. Guardar un archivo roto y que el usuario lo descubra al
        # ejecutarlo es justo lo que hay que evitar.
        ok, motivo = validar_sintaxis(raw_code, detected_lang or language)
        if not ok:
            try:
                if player:
                    player.write_log(f"SYS: El código tenía un error ({motivo}); corrigiéndolo.")
            except Exception:
                pass
            arreglo = (
                f"Este código en {language} tiene un error de sintaxis ({motivo}). "
                "Devuélvelo CORREGIDO y completo, solo el código dentro de un bloque "
                f"```{language}```, sin explicaciones:\n\n{raw_code}"
            )
            try:
                reintento = _generate(arreglo, language)
            except Exception:
                reintento = _generate_openrouter(arreglo, language)
            if not reintento.startswith("__ERROR__"):
                cand, lang2 = _extract_code(reintento)
                ok2, _ = validar_sintaxis(cand, lang2 or language)
                if ok2 and cand.strip():
                    raw_code = cand
                    detected_lang = lang2 or detected_lang

    # El lenguaje del bloque ```lang``` que devolvió el modelo manda sobre el
    # parámetro, pero pasando por el normalizador: un bloque ```py``` antes no
    # coincidía con ninguna clave y se ignoraba.
    if detected_lang:
        canon = _normalizar_lenguaje(detected_lang)
        if canon in _EXT:
            language = canon
    language = _normalizar_lenguaje(language) or "python"

    # La EXTENSIÓN QUE ESCRIBIÓ EL USUARIO tiene la última palabra: si pidió
    # "solucion.py", el archivo es .py aunque el modelo dijera otra cosa.
    ext_pedida = ""
    if output_path:
        suf = Path(str(output_path).replace("\\", "/")).suffix.lstrip(".").lower()
        if suf:
            ext_pedida = suf
            if suf in _EXT_A_LENGUAJE:
                language = _EXT_A_LENGUAJE[suf]

    ext = ext_pedida or _extension_para(language)

    # Determinar ruta de guardado. Se respeta la carpeta que pidió el usuario
    # ("en el escritorio", "~/Desktop/x.py", "D:\\proyectos\\x.py"...).
    destino = _resolve_output_path(output_path)
    if destino is not None:
        # Si apunta a una carpeta existente, se le agrega un nombre de archivo.
        if destino.is_dir():
            ts = datetime.datetime.now().strftime("%H%M%S")
            destino = destino / f"{_slug(description)}_{ts}.{ext}"
        elif not destino.suffix:
            destino = destino.with_suffix("." + ext)
        save_path = destino
    else:
        ts = datetime.datetime.now().strftime("%H%M%S")
        if output_path:
            # Solo un nombre de archivo: va a la carpeta por defecto de VIERNES.
            base = Path(str(output_path).replace("\\", "/")).name
            fname = base if "." in base else f"{base}.{ext}"
        else:
            fname = f"{_slug(description)}_{ts}.{ext}"
        save_path = _jarvis_folder(language) / fname

    try:
        save_path.parent.mkdir(parents=True, exist_ok=True)
        save_path.write_text(raw_code, encoding="utf-8")
    except Exception as e:
        # Si falla el guardado, igual devolvemos el código al chat
        return (
            f"Generé el código pero no pude guardarlo ({e}).\n\n"
            f"```{language}\n{raw_code}\n```"
        )

    # Marcador especial: la UI lo convierte en una tarjeta con botón "Abrir carpeta".
    # Formato: __FILE_SAVED__|<ruta_completa>|<nombre>|<lenguaje>[|AVISO:<motivo>]
    #
    # El aviso va como un CAMPO MÁS, no pegado al lenguaje: main.py parte por "|"
    # y toma parts[3] como lenguaje, así que meterlo ahí rompería la tarjeta.
    ok_final, motivo_final = validar_sintaxis(raw_code, language)
    marca = f"__FILE_SAVED__|{save_path}|{save_path.name}|{language}"
    if not ok_final:
        # Se avisa en vez de decir "listo": el usuario necesita saberlo antes de
        # ejecutarlo, y confirmar un archivo roto es peor que el error mismo.
        return f"{marca}|AVISO:{motivo_final}"
    return marca
