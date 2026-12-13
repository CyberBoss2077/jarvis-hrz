"""tratamiento.py — Cómo VIERNES se dirige al usuario.

El tratamiento ("señor", "jefe", "señora", lo que el usuario elija) se
configura en Configuración → "Cómo te llama VIERNES" y se guarda en
`user_honorifics`. Este módulo lo expone para que ningún texto lo deje fijo:
no todos los usuarios quieren que les digan "señor".

Uso típico en un módulo de actions:

    from actions.tratamiento import trato
    return f"No encontré esa tarea, {trato()}."
"""
from __future__ import annotations

import json
import time
from pathlib import Path

_BASE_DIR = Path(__file__).resolve().parent.parent

DEFAULTS = ("señor", "jefe")

# Caché corta: estas funciones se llaman en cada respuesta de herramienta y no
# hace falta leer el JSON del disco cada vez.
_cache: dict = {"ts": 0.0, "valores": None}
_TTL = 5.0


def _config_path() -> Path:
    """Ruta canónica de api_keys.json (válida también empaquetado)."""
    try:
        from config.paths import api_keys_path
        return api_keys_path()
    except Exception:
        return _BASE_DIR / "config" / "api_keys.json"


def tratamientos() -> list:
    """Lista de formas de tratamiento configuradas. Nunca vuelve vacía."""
    ahora = time.time()
    if _cache["valores"] is not None and (ahora - _cache["ts"]) < _TTL:
        return _cache["valores"]

    valores = None
    try:
        cfg = json.loads(_config_path().read_text(encoding="utf-8"))
        crudos = cfg.get("user_honorifics")
        if isinstance(crudos, str):
            crudos = [crudos]
        if isinstance(crudos, list):
            limpios = [str(v).strip() for v in crudos if str(v).strip()]
            if limpios:
                valores = limpios[:6]
    except Exception:
        pass

    if not valores:
        valores = list(DEFAULTS)

    _cache["valores"] = valores
    _cache["ts"] = ahora
    return valores


def trato() -> str:
    """El tratamiento principal, para textos fijos de las herramientas."""
    return tratamientos()[0]


def invalidar_cache() -> None:
    """Fuerza a releer la config (se llama al guardar los ajustes)."""
    _cache["valores"] = None
    _cache["ts"] = 0.0
