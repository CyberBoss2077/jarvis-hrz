import os
import re
import shutil
import difflib
import unicodedata
from pathlib import Path


def _normalize(text: str) -> str:
    """Minúsculas + sin acentos + separadores unificados, para comparar nombres."""
    text = (text or "").lower()
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    for ch in ("_", "-", ".", ","):
        text = text.replace(ch, " ")
    return " ".join(text.split())


# ---------------------------------------------------------------------------
# Resolución de rutas y alias
# ---------------------------------------------------------------------------
def _home() -> str:
    return os.environ.get("USERPROFILE") or os.path.expanduser("~")


def _carpeta_shell(valor_registro: str, defecto: str) -> str:
    """Ruta REAL de una carpeta del usuario (Escritorio, Documentos…).

    [AUDITORÍA] Con OneDrive o carpetas redirigidas, Escritorio y Documentos no
    están en %USERPROFILE%\\Desktop: se lee la ubicación que usa el Explorador.
    """
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
            val, _ = winreg.QueryValueEx(k, valor_registro)
        ruta = os.path.expandvars(str(val))
        if ruta and os.path.isdir(ruta):
            return ruta
    except Exception:
        pass
    return defecto


def _desktop() -> str:
    home = _home()
    d = _carpeta_shell("Desktop", os.path.join(home, "Desktop"))
    if os.path.isdir(d):
        return d
    alt = os.path.join(home, "Escritorio")
    return alt if os.path.isdir(alt) else d


def _known_dirs() -> dict:
    home = _home()
    docs = _carpeta_shell("Personal", os.path.join(home, "Documents"))
    descargas = _carpeta_shell("{374DE290-123F-4565-9164-39C4925E467B}", os.path.join(home, "Downloads"))
    imgs = _carpeta_shell("My Pictures", os.path.join(home, "Pictures"))
    musica = _carpeta_shell("My Music", os.path.join(home, "Music"))
    videos = _carpeta_shell("My Video", os.path.join(home, "Videos"))
    return {
        "desktop": _desktop(),
        "escritorio": _desktop(),
        "documents": docs,
        "documentos": docs,
        "downloads": descargas,
        "descargas": descargas,
        "pictures": imgs,
        "imagenes": imgs,
        "imágenes": imgs,
        "fotos": imgs,
        "music": musica,
        "musica": musica,
        "música": musica,
        "videos": videos,
        "vídeos": videos,
        "home": home,
        "casa": home,
        "user": home,
    }


def _resolve_path(path: str) -> str:
    """
    Resuelve alias ('desktop/x.txt'), '~', variables de entorno y separadores.
    """
    if not path:
        return ""
    path = str(path).strip().strip('"').strip("'")
    aliases = _known_dirs()

    norm = path.replace("\\", "/")
    parts = norm.split("/", 1)
    first = parts[0].lower()

    # Alias tipo "~"
    if first in ("~",) and len(parts) > 1:
        return os.path.normpath(os.path.join(_home(), parts[1]))
    if first in ("~",):
        return _home()

    if first in aliases:
        base = aliases[first]
        rest = parts[1] if len(parts) > 1 else ""
        return os.path.normpath(os.path.join(base, rest)) if rest else base

    # ~ pegado (~/Desktop) o variables
    expanded = os.path.expandvars(os.path.expanduser(path))
    if expanded.startswith("~"):
        expanded = os.path.join(_home(), expanded.lstrip("~/\\"))
    return os.path.normpath(expanded)


# ---------------------------------------------------------------------------
# Búsqueda de archivos
# ---------------------------------------------------------------------------
_SKIP_DIRS = {"node_modules", ".git", "__pycache__", ".venv", "venv",
              "AppData", "$Recycle.Bin", "System Volume Information"}


def _search_dirs(path_hint: str) -> list:
    """Directorios donde buscar. Si no se da pista, busca en carpetas comunes."""
    if path_hint:
        resolved = _resolve_path(path_hint)
        if os.path.isdir(resolved):
            return [resolved]
    # Sin pista: lugares habituales
    home = _home()
    candidates = [_desktop(),
                  os.path.join(home, "Downloads"),
                  os.path.join(home, "Documents")]
    return [c for c in candidates if os.path.isdir(c)]


def _parse_extensions(extension: str) -> tuple:
    """
    Acepta '.pdf', 'pdf', '.png, .jpg, .jpeg' o 'png jpg' y devuelve
    una tupla de extensiones normalizadas ('.png', '.jpg', ...) para usar con endswith.
    """
    if not extension:
        return ()
    raw = extension.replace(",", " ").replace(";", " ").split()
    out = []
    for e in raw:
        e = e.strip().lower()
        if not e:
            continue
        if not e.startswith("."):
            e = "." + e
        out.append(e)
    return tuple(out)


def _score_name(query_norm: str, fname: str) -> float:
    """Puntúa qué tan bien coincide un nombre de archivo con la búsqueda (0-1)."""
    base_norm = _normalize(os.path.splitext(fname)[0])
    full_norm = _normalize(fname)
    if not query_norm:
        return 0.5
    if query_norm == base_norm or query_norm == full_norm:
        return 1.0
    if query_norm in full_norm:
        return 0.9
    q_words = [w for w in query_norm.split() if len(w) > 2]
    if q_words:
        hits = sum(1 for w in q_words if w in full_norm)
        if hits == len(q_words):
            return 0.8
        if hits >= 1:
            # coincidencia parcial de palabras: score proporcional
            return 0.45 + 0.3 * (hits / len(q_words))
    return difflib.SequenceMatcher(None, query_norm, base_norm).ratio()


def _scan_files(query: str, path_hint: str = "", extension: str = "",
                recursive: bool = True, include_dirs: bool = False):
    """
    Recorre las carpetas y devuelve TODAS las (score, path) evaluadas.
    Si recursive=False, solo mira el nivel directo (no entra en subcarpetas).
    Si include_dirs=True, también evalúa carpetas (además de archivos).
    """
    query_norm = _normalize(query)
    exts = _parse_extensions(extension)

    def ext_ok(fname: str) -> bool:
        if not exts:
            return True
        return fname.lower().endswith(exts)

    scored = []
    for root_dir in _search_dirs(path_hint):
        if not recursive:
            try:
                for entry in os.listdir(root_dir):
                    fp = os.path.join(root_dir, entry)
                    is_dir = os.path.isdir(fp)
                    if is_dir and not include_dirs:
                        continue
                    if not is_dir and not os.path.isfile(fp):
                        continue
                    # extensión solo aplica a archivos
                    if not is_dir and not ext_ok(entry):
                        continue
                    scored.append((_score_name(query_norm, entry), fp))
            except OSError:
                pass
            continue
        for root, dirs, files in os.walk(root_dir):
            dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not d.startswith(".")]
            depth = root[len(root_dir):].count(os.sep)
            if depth > 5:
                dirs[:] = []
                continue
            if include_dirs:
                for dname in dirs:
                    scored.append((_score_name(query_norm, dname), os.path.join(root, dname)))
            for fname in files:
                if not ext_ok(fname):
                    continue
                scored.append((_score_name(query_norm, fname), os.path.join(root, fname)))
    scored.sort(key=lambda x: x[0], reverse=True)
    return scored


def _find_files(query: str, path_hint: str = "", extension: str = "",
                max_results: int = 15, threshold: float = 0.75,
                include_dirs: bool = True) -> list:
    """
    Busca archivos/carpetas por nombre (sin acentos, difuso) de forma recursiva.
    Devuelve rutas que superan el umbral, ordenadas por relevancia.
    """
    scored = _scan_files(query, path_hint, extension, include_dirs=include_dirs)
    seen, result = set(), []
    for score, p in scored:
        if score < threshold:
            break
        if p not in seen:
            seen.add(p)
            result.append(p)
        if len(result) >= max_results:
            break
    return result


def _suggest_similar(query: str, path_hint: str = "", extension: str = "",
                     limit: int = 5, include_dirs: bool = True) -> list:
    """Devuelve archivos/carpetas parecidos para sugerir cuando no hay match exacto."""
    scored = _scan_files(query, path_hint, extension, include_dirs=include_dirs)
    out, seen = [], set()
    for score, p in scored:
        if score < 0.35:
            break
        if p not in seen:
            seen.add(p)
            out.append(p)
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------
def _human_size(num: float) -> str:
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if abs(num) < 1024.0:
            return f"{num:.1f} {unit}"
        num /= 1024.0
    return f"{num:.1f} PB"


def _locate_or_hint(query: str, path_hint: str):
    """
    Intenta localizar un único archivo. Devuelve:
      (ruta, None)          -> encontrado 1
      (None, mensaje)       -> 0 o varios: mensaje con sugerencias/opciones
    """
    found = _find_files(query, path_hint)
    if len(found) == 1:
        return found[0], None
    if len(found) > 1:
        listado = "\n".join(f"- {r}" for r in found[:8])
        return None, f"Hay varios archivos que coinciden con '{query}', especifica cuál:\n{listado}"
    # ninguno exacto: sugerir similares
    sims = _suggest_similar(query, path_hint)
    if sims:
        listado = "\n".join(f"- {s}" for s in sims)
        return None, (f"No encontré '{query}' exacto. ¿Quisiste decir alguno de estos?\n{listado}")
    return None, f"No encontré ningún archivo parecido a '{query}'."


def _delete_to_trash(target: str) -> str:
    try:
        from send2trash import send2trash
        send2trash(target)
        return f"Enviado a la papelera: {target}"
    except ImportError:
        # [AUDITORÍA] Antes se borraba PERMANENTEMENTE sin avisar (y delete_many
        # decía igual "enviados a la papelera"). Se usa la papelera nativa de
        # Windows; si tampoco se puede, no se borra nada.
        if _papelera_windows(target):
            return f"Enviado a la papelera: {target}"
        raise RuntimeError("no pude enviarlo a la papelera (instala send2trash); no borré nada")


_HECHO_POR_VIERNES = re.compile(r"_\d{8}_\d{6}\.\w+$")   # document_creator: nombre_AAAAMMDD_HHMMSS.ext


def _archivos_de_viernes() -> list:
    """Documentos que document_creator dejó en el Escritorio (no toca nada más).

    Mira los dos Escritorios: document_creator guarda en %USERPROFILE%\\Desktop y OneDrive puede mover el real.
    """
    out = set()
    for d in {_desktop(), os.path.join(_home(), "Desktop")}:
        try:
            out.update(os.path.join(d, f) for f in os.listdir(d)
                       if _HECHO_POR_VIERNES.search(f) and os.path.isfile(os.path.join(d, f)))
        except OSError:
            pass
    return sorted(out, key=os.path.getmtime)


def _papelera_windows(ruta: str) -> bool:
    """SHFileOperationW con FOF_ALLOWUNDO: manda a la papelera sin librerías extra."""
    try:
        import ctypes
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT),
                        ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR),
                        ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                        ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]
        FO_DELETE, FOF_ALLOWUNDO, FOF_NOCONFIRMATION, FOF_SILENT, FOF_NOERRORUI = 3, 0x40, 0x10, 0x4, 0x400
        op = SHFILEOPSTRUCTW(None, FO_DELETE, os.path.abspath(ruta) + "\0", None,
                             FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI, False, None, None)
        return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0 and not os.path.exists(ruta)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Punto de entrada
# ---------------------------------------------------------------------------
def file_controller(parameters: dict, player=None) -> str:
    action = str(parameters.get("action", "")).lower().strip()
    path = parameters.get("path", "") or ""
    name = parameters.get("name", "") or ""
    content = parameters.get("content", "") or ""
    destination = parameters.get("destination", "") or ""
    new_name = parameters.get("new_name", "") or ""
    extension = parameters.get("extension", "") or ""
    count = parameters.get("count", 10) or 10

    # Normalizar sinónimos de acción
    alias = {
        "buscar": "find", "search": "find", "encontrar": "find", "locate": "find",
        "crear_archivo": "create_file", "nuevo_archivo": "create_file",
        "crear_carpeta": "create_folder", "nueva_carpeta": "create_folder", "mkdir": "create_folder",
        "borrar": "delete", "eliminar": "delete", "remove": "delete",
        "leer": "read", "abrir": "read",
        "mover": "move", "copiar": "copy",
        "renombrar": "rename", "listar": "list", "ls": "list", "dir": "list",
        "escribir": "write", "editar": "edit", "info": "info", "informacion": "info",
    }
    action = alias.get(action, action)

    resolved_path = _resolve_path(path) if path else ""
    full_path = os.path.join(resolved_path, name) if (resolved_path and name) else (resolved_path or name)

    confirm = bool(parameters.get("confirm", False))
    try:
        # ---------------- LO QUE CREÓ VIERNES (para liberar espacio) ----------------
        if action in ("viernes_files", "limpiar_viernes"):
            hechos = _archivos_de_viernes()
            if not hechos:
                return "No hay documentos creados por VIERNES en el Escritorio."
            total = _human_size(sum(os.path.getsize(p) for p in hechos))
            listado = "\n".join(f"- {os.path.basename(p)} ({_human_size(os.path.getsize(p))})" for p in hechos[:30])
            if action == "viernes_files" or not confirm:
                return (f"{len(hechos)} documentos que creé en el Escritorio ({total}):\n{listado}\n"
                        "[FALTA CONFIRMAR] Pregúntale al usuario si los mando todos a la papelera y llama con "
                        "action='limpiar_viernes' y confirm=true solo si dijo que sí.")
            errores = []
            for p in hechos:
                try:
                    _delete_to_trash(p)
                except Exception as e:
                    errores.append(f"{os.path.basename(p)}: {e}")
            return (f"Mandé a la papelera {len(hechos) - len(errores)} documentos ({total})."
                    + (" No pude con: " + "; ".join(errores) if errores else ""))

        # ---------------- FIND / SEARCH ----------------
        if action == "find":
            query = name or path  # a veces el modelo pone el nombre en 'path'
            hint = path if name else ""
            results = _find_files(query, hint, extension)
            if results:
                if len(results) == 1:
                    return f"Encontrado: {results[0]}"
                listado = "\n".join(f"- {r}" for r in results[:10])
                return f"Encontré {len(results)} coincidencias para '{query}':\n{listado}"
            # No hubo match fuerte: sugerir similares en vez de rendirse
            similares = _suggest_similar(query, hint, extension)
            if similares:
                listado = "\n".join(f"- {s}" for s in similares)
                return (f"No encontré un archivo exacto para '{query}', "
                        f"pero hay estos parecidos:\n{listado}\n"
                        f"¿Alguno es el que buscas?")
            where = _resolve_path(path) if path else "las carpetas habituales (Escritorio, Descargas, Documentos)"
            return f"No encontré ningún archivo parecido a '{query}' en {where}."

        # ---------------- MOVE/COPY/DELETE VARIOS POR TEMA ----------------
        elif action in ("move_many", "copy_many", "delete_many"):
            query = name or parameters.get("query", "")
            hint = path or "desktop"
            # Búsqueda SOLO en el nivel directo (no saca archivos de subcarpetas)
            # y umbral alto para no arrastrar cosas poco relacionadas.
            # Incluye carpetas: permite borrar/mover carpetas por nombre.
            scored = _scan_files(query, hint, extension, recursive=False, include_dirs=True)
            targets = [p for s, p in scored if s >= 0.7]
            base_dir = _resolve_path(hint)

            def _tag(p):
                return f"{os.path.basename(p)}{'/' if os.path.isdir(p) else ''}"

            if not targets:
                # relajar un poco pero seguir en el nivel directo
                loose = [(s, p) for s, p in scored if s >= 0.55]
                if loose:
                    listado = "\n".join(f"- {_tag(p)}" for s, p in loose[:12])
                    return (f"No hay coincidencias claras con '{query}' en {base_dir}. "
                            f"Posibles relacionados:\n{listado}\n"
                            "Confirma cuáles quieres o dame un término más preciso.")
                return f"No encontré archivos ni carpetas relacionados con '{query}' en {base_dir}."

            # Seguridad: borrar siempre pide OK; mover/copiar, solo si son muchos
            if (action == "delete_many" or len(targets) > 6) and not confirm:
                listado = "\n".join(f"- {_tag(p)}" for p in targets[:20])
                verbo = {"move_many": "mover", "copy_many": "copiar",
                         "delete_many": "enviar a la papelera"}[action]
                return (f"Encontré {len(targets)} elementos que coinciden con '{query}' en {base_dir}. "
                        f"Antes de {verbo} tantos, confirma:\n{listado}\n"
                        "[FALTA CONFIRMAR] Pregúntale al usuario y vuelve a llamar con confirm=true solo si dijo que sí.")

            done, errors = [], []
            if action == "delete_many":
                for t in targets:
                    try:
                        _delete_to_trash(t)
                        done.append(_tag(t))
                    except Exception as e:
                        errors.append(f"{os.path.basename(t)}: {e}")
                msg = f"Enviados a la papelera ({len(done)}): " + ", ".join(done)
            else:
                dest = _resolve_path(destination)
                if not dest:
                    return "Falta 'destination' para mover/copiar."
                os.makedirs(dest, exist_ok=True)
                for t in targets:
                    try:
                        target = os.path.join(dest, os.path.basename(t))
                        if action == "move_many":
                            shutil.move(t, target)
                        elif os.path.isdir(t):
                            shutil.copytree(t, target, dirs_exist_ok=True)
                        else:
                            shutil.copy2(t, target)
                        done.append(_tag(t))
                    except Exception as e:
                        errors.append(f"{os.path.basename(t)}: {e}")
                verbo = "Movidos" if action == "move_many" else "Copiados"
                msg = f"{verbo} {len(done)} elemento(s) a {dest}: " + ", ".join(done)
            if errors:
                msg += "\nErrores: " + "; ".join(errors)
            return msg

        # ---------------- CREATE FILE ----------------
        elif action == "create_file":
            if not full_path:
                return "Falta la ruta/nombre para crear el archivo."
            parent = os.path.dirname(full_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(full_path, "w", encoding="utf-8") as f:
                f.write(content)
            return f"Archivo creado: {full_path}"

        # ---------------- CREATE FOLDER ----------------
        elif action == "create_folder":
            if not full_path:
                return "Falta la ruta para crear la carpeta."
            os.makedirs(full_path, exist_ok=True)
            return f"Carpeta creada: {full_path}"

        # ---------------- DELETE (papelera) ----------------
        elif action == "delete":
            if not os.path.exists(full_path):
                located, hint = _locate_or_hint(name or os.path.basename(full_path), path)
                if not located:
                    return hint
                full_path = located
            if not confirm:
                return (f"[FALTA CONFIRMAR] Voy a mandar a la papelera: {full_path}. Pregúntale al usuario y vuelve a "
                        "llamar con confirm=true solo si dijo que sí.")
            return _delete_to_trash(full_path)

        # ---------------- READ ----------------
        elif action == "read":
            if not os.path.isfile(full_path):
                located, hint = _locate_or_hint(name or os.path.basename(full_path), path)
                if not located:
                    return hint
                full_path = located
            with open(full_path, "r", encoding="utf-8", errors="replace") as f:
                data = f.read()
            return data if len(data) < 8000 else data[:8000] + "\n... (truncado)"

        # ---------------- WRITE (sobrescribe) ----------------
        elif action == "write":
            if not full_path:
                return "Falta la ruta/nombre para escribir."
            parent = os.path.dirname(full_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(full_path, "w", encoding="utf-8") as f:
                f.write(content)
            return f"Archivo escrito: {full_path}"

        # ---------------- EDIT ----------------
        elif action == "edit":
            if not os.path.isfile(full_path):
                located, hint = _locate_or_hint(name or os.path.basename(full_path), path)
                if not located:
                    return hint
                full_path = located
            mode = str(parameters.get("mode", "replace")).lower()
            old_text = parameters.get("old_text", "") or ""
            new_text = parameters.get("new_text", "") or parameters.get("content", "") or ""
            with open(full_path, "r", encoding="utf-8", errors="replace") as f:
                current = f.read()
            if mode == "append":
                current = current + new_text
            elif mode == "prepend":
                current = new_text + current
            elif mode == "overwrite":
                current = new_text
            else:  # replace
                if not old_text:
                    return "Para 'replace' necesito old_text."
                if old_text not in current:
                    return f"No encontré el texto a reemplazar en {os.path.basename(full_path)}."
                current = current.replace(old_text, new_text)
            with open(full_path, "w", encoding="utf-8") as f:
                f.write(current)
            return f"Archivo editado ({mode}): {full_path}"

        # ---------------- MOVE ----------------
        elif action == "move":
            if not os.path.exists(full_path):
                located, hint = _locate_or_hint(name or os.path.basename(full_path), path)
                if not located:
                    return hint
                full_path = located
            resolved_dest = _resolve_path(destination)
            if not resolved_dest:
                return "Falta 'destination': ¿a qué carpeta lo muevo?"
            # Si destino es carpeta existente, mover dentro conservando el nombre
            if os.path.isdir(resolved_dest):
                resolved_dest = os.path.join(resolved_dest, os.path.basename(full_path))
            else:
                os.makedirs(os.path.dirname(resolved_dest) or ".", exist_ok=True)
            shutil.move(full_path, resolved_dest)
            return f"Movido a: {resolved_dest}"

        # ---------------- COPY ----------------
        elif action == "copy":
            if not os.path.exists(full_path):
                located, hint = _locate_or_hint(name or os.path.basename(full_path), path)
                if not located:
                    return hint
                full_path = located
            resolved_dest = _resolve_path(destination)
            if not resolved_dest:
                return "Falta 'destination': ¿a qué carpeta lo copio?"
            if os.path.isdir(full_path):
                # Copiar una carpeta DENTRO de otra existente crea destino/nombre
                # (antes mezclaba el contenido con lo que ya había en destino).
                if os.path.isdir(resolved_dest):
                    resolved_dest = os.path.join(resolved_dest, os.path.basename(full_path.rstrip("\\/")))
                shutil.copytree(full_path, resolved_dest, dirs_exist_ok=True)
            else:
                if os.path.isdir(resolved_dest):
                    resolved_dest = os.path.join(resolved_dest, os.path.basename(full_path))
                os.makedirs(os.path.dirname(resolved_dest) or ".", exist_ok=True)
                shutil.copy2(full_path, resolved_dest)
            return f"Copiado a: {resolved_dest}"

        # ---------------- RENAME ----------------
        elif action == "rename":
            if not os.path.exists(full_path):
                located, hint = _locate_or_hint(name or os.path.basename(full_path), path)
                if not located:
                    return hint
                full_path = located
            if not new_name:
                return "Falta new_name para renombrar."
            if any(c in new_name for c in '\\/:*?"<>|') or new_name.strip(". ") in ("", ".."):
                return "El nuevo nombre no puede tener rutas ni los caracteres \\ / : * ? \" < > |."
            target = os.path.join(os.path.dirname(full_path), new_name)
            os.rename(full_path, target)
            return f"Renombrado a: {target}"

        # ---------------- LIST ----------------
        elif action == "list":
            target = resolved_path or _desktop()
            if not os.path.isdir(target):
                return f"'{target}' no es una carpeta."
            items = sorted(os.listdir(target))
            if not items:
                return "Carpeta vacía."
            folders = [f"[carpeta] {i}" for i in items if os.path.isdir(os.path.join(target, i))]
            files = [i for i in items if os.path.isfile(os.path.join(target, i))]
            return f"Contenido de {target}:\n" + "\n".join(folders + files)

        # ---------------- LARGEST ----------------
        elif action == "largest":
            target = resolved_path or _desktop()
            if not os.path.isdir(target):
                return f"'{target}' no es una carpeta."
            sizes = []
            for root, dirs, files in os.walk(target):
                dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
                for fn in files:
                    fp = os.path.join(root, fn)
                    try:
                        sizes.append((os.path.getsize(fp), fp))
                    except OSError:
                        pass
            sizes.sort(reverse=True)
            top = sizes[:int(count)]
            if not top:
                return "No hay archivos."
            return "Archivos más grandes:\n" + "\n".join(
                f"- {_human_size(s)}  {p}" for s, p in top)

        # ---------------- DISK USAGE ----------------
        elif action == "disk_usage":
            drive = resolved_path or os.path.splitdrive(_home())[0] + os.sep
            usage = shutil.disk_usage(drive)
            return (f"Disco {drive}: "
                    f"total {_human_size(usage.total)}, "
                    f"usado {_human_size(usage.used)}, "
                    f"libre {_human_size(usage.free)}.")

        # ---------------- INFO ----------------
        elif action == "info":
            if not os.path.exists(full_path):
                located, hint = _locate_or_hint(name or os.path.basename(full_path), path)
                if not located:
                    return hint
                full_path = located
            import datetime
            st = os.stat(full_path)
            tipo = "carpeta" if os.path.isdir(full_path) else "archivo"
            mod = datetime.datetime.fromtimestamp(st.st_mtime).strftime("%d/%m/%Y %H:%M")
            return (f"{tipo}: {full_path}\n"
                    f"tamaño: {_human_size(st.st_size)}\n"
                    f"modificado: {mod}")

        else:
            return (f"Acción '{action}' desconocida. Disponibles: find, create_file, "
                    "create_folder, delete, read, write, edit, move, copy, rename, "
                    "list, largest, disk_usage, info.")

    except Exception as e:
        return f"Error en '{action}': {e}"
