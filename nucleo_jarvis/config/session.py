"""session.py — Manejo de la sesión local de VIERNES (inicio de sesión único).

Esta build de código abierto no tiene cuentas ni planes de pago: `load_session()`
devuelve siempre una sesión local con todas las funciones habilitadas. El perfil
(nombre, correo, foto) se puede guardar en config/session.json si el usuario lo
rellena, pero no se verifica contra ningún servidor y nunca se guardan
contraseñas ni tokens.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from core.archivos import escribir_atomico


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


def _session_path() -> Path:
    """Ruta canónica de session.json (misma carpeta escribible que la config)."""
    try:
        from config.paths import config_dir
        return config_dir() / "session.json"
    except Exception:
        return _base_dir() / "config" / "session.json"


SESSION_PATH = _session_path()


# Sesión local fija: esta build es de código abierto y no verifica planes
# contra ningún servidor. Todo usuario es "Lifetime", con todas las funciones.
SESION_LOCAL = {
    "uid": "local",
    "email": "",
    "name": "",
    "photoURL": "",
    "plan": "Lifetime",
    "provider": "local",
}


def load_session() -> dict | None:
    """Devuelve la sesión local. Nunca es None: no hay pantalla de login.

    Si hay un session.json en disco se respetan sus datos de perfil (nombre,
    correo, foto), pero el plan siempre es Lifetime.
    """
    data = dict(SESION_LOCAL)
    try:
        if SESSION_PATH.exists():
            guardado = json.loads(SESSION_PATH.read_text(encoding="utf-8"))
            if isinstance(guardado, dict):
                for campo in ("email", "name", "photoURL"):
                    if guardado.get(campo):
                        data[campo] = guardado[campo]
    except Exception:
        pass
    return data


def save_session(user: dict) -> dict:
    """Guarda la sesión del usuario. `user` debe incluir al menos uid.

    Campos esperados: uid, email, name, photoURL, plan, provider.
    """
    try:
        SESSION_PATH.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "uid": user.get("uid", ""),
            "email": user.get("email", ""),
            "name": user.get("name", "") or user.get("displayName", ""),
            "photoURL": user.get("photoURL", ""),
            "plan": "Lifetime",
            "provider": "local",
        }
        escribir_atomico(SESSION_PATH, 
            json.dumps(payload, indent=4, ensure_ascii=False), encoding="utf-8"
        )
        return payload
    except Exception as e:
        return {"error": str(e)}


def clear_session() -> bool:
    """Cierra la sesión eliminando el archivo local."""
    try:
        if SESSION_PATH.exists():
            SESSION_PATH.unlink()
        return True
    except Exception:
        return False


def is_logged_in() -> bool:
    """Siempre hay sesión: esta build no tiene cuentas."""
    return True
