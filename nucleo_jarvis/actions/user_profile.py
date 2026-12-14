"""user_profile.py — Perfil del usuario y rendición de cuentas de lo aprendido.

Este módulo tenía un problema de fondo: `record_action` contaba cuántas veces se
había llamado a cada herramienta y TIRABA el argumento, así que el perfil decía
«open_app: 4» y nada más. Sin el detalle («qué app») y sin la hora, ese dato no
sirve para anticiparse a nada. Y encima nadie lo leía nunca.

El aprendizaje de verdad vive ahora en `core/habitos.py` (histogramas por hora y
día, con detalle). Aquí se conserva el perfil simple —nombre, preferencias,
notas— y se expone lo aprendido para que el usuario pueda PREGUNTARLO y
BORRARLO. Eso último no es un extra: si VIERNES mide cómo usas el equipo, tienes
derecho a ver qué tiene y a borrarlo de una frase.
"""
import json
import threading
from pathlib import Path
from core.archivos import escribir_atomico

BASE_DIR = Path(__file__).resolve().parent.parent
PROFILE_PATH = BASE_DIR / "config" / "user_profile.json"

# El perfil se escribía desde el pool de herramientas sin cerrojo: dos acciones
# a la vez podían dejar el JSON a medias.
_lock = threading.Lock()


def user_profile(parameters: dict, player=None) -> str:
    """Consulta y edita el perfil, y rinde cuentas de lo aprendido."""
    action = (parameters.get("action") or "").lower().strip()

    if action in ("habits", "habitos", "hábitos"):
        # Lo que de verdad sabe de ella, en una frase legible.
        try:
            from core import habitos
            return habitos.como_texto()
        except Exception as e:
            return f"No pude leer las costumbres aprendidas: {e}"

    if action in ("reset", "forget_habits", "olvidar"):
        try:
            from core import habitos
            return habitos.olvidar_todo()
        except Exception as e:
            return f"No pude borrar las costumbres: {e}"

    if action in ("get", "view"):
        perfil = _load_profile()
        # Se devuelve legible, no como JSON crudo: antes el modelo recibía el
        # volcado entero y se lo leía en voz alta tal cual.
        nombre = perfil.get("name") or "sin nombre guardado"
        prefs = perfil.get("preferences") or {}
        notas = perfil.get("notes") or []
        partes = [f"Nombre guardado: {nombre}."]
        if prefs:
            partes.append("Preferencias: "
                          + ", ".join(f"{k}={v}" for k, v in prefs.items()) + ".")
        if notas:
            partes.append(f"Notas: {len(notas)} guardadas.")
        try:
            from core import habitos
            partes.append(habitos.como_texto())
        except Exception:
            pass
        return " ".join(partes)

    if action == "set_name":
        nombre = (parameters.get("name") or "").strip()
        if not nombre:
            return "Falta el nombre."
        _update({"name": nombre})
        return f"Anotado: {nombre}."

    if action == "set_preference":
        clave = (parameters.get("key") or "").strip()
        valor = (parameters.get("value") or "").strip()
        if not clave:
            return "Falta la clave de la preferencia."
        perfil = _load_profile()
        prefs = dict(perfil.get("preferences") or {})
        prefs[clave] = valor
        _update({"preferences": prefs})
        return f"Preferencia guardada: {clave} = {valor}."

    if action == "add_note":
        nota = (parameters.get("note") or "").strip()
        if not nota:
            return "Falta el texto de la nota."
        perfil = _load_profile()
        notas = list(perfil.get("notes") or [])
        notas.append(nota)
        _update({"notes": notas[-50:]})
        return "Nota guardada."

    if action == "notes":
        notas = _load_profile().get("notes") or []
        if not notas:
            return "No hay notas guardadas."
        return "Notas: " + " | ".join(notas[-10:])

    return (f"Acción '{action}' no reconocida. Válidas: view, habits, set_name, "
            f"set_preference, add_note, notes, reset.")


def _load_profile() -> dict:
    if not PROFILE_PATH.exists():
        return {"name": "", "habits": {}}
    try:
        return json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"name": "", "habits": {}}


def _save_profile(profile: dict) -> None:
    try:
        PROFILE_PATH.parent.mkdir(parents=True, exist_ok=True)
        escribir_atomico(PROFILE_PATH, json.dumps(profile, indent=2, ensure_ascii=False),
                                encoding="utf-8")
    except Exception:
        pass


def _update(cambios: dict) -> None:
    with _lock:
        perfil = _load_profile()
        perfil.update(cambios)
        _save_profile(perfil)


def record_action(name: str, args: dict) -> None:
    """Contador simple por herramienta, con cerrojo.

    Se mantiene por compatibilidad y porque el total acumulado sigue siendo un
    dato barato y útil. El aprendizaje con hora y detalle lo hace
    `core/habitos.py`, que es quien recibe los argumentos.
    """
    try:
        with _lock:
            profile = _load_profile()
            habits = profile.setdefault("habits", {})
            habits[name] = habits.get(name, 0) + 1
            _save_profile(profile)
    except Exception:
        pass
