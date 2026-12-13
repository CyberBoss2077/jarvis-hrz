"""actualizaciones.py — ¿Hay una versión de VIERNES más nueva que la instalada?

Esta build es de código abierto: no consulta ningún servidor de versiones.
Las versiones se publican en GitHub, así que aquí no hay nada que comprobar y
`comprobar()` siempre responde que no hay actualización. El botón «Buscar
actualizaciones» de la interfaz sigue funcionando: abre la página de releases.

shortcut: sin aviso automático de versiones nuevas; si algún día hay un feed
público (p. ej. la API de releases de GitHub), léelo aquí.
"""
from __future__ import annotations

import re

URL_ACTUALIZAR = "https://github.com/CyberBoss2077/jarvis-hrz/releases"
_FORMATO = re.compile(r"^\d{1,4}\.\d{1,4}\.\d{1,4}$")


def valida(v: str) -> bool:
    return bool(_FORMATO.match(str(v or "").strip()))


def tupla(v: str) -> tuple[int, int, int]:
    a, b, c = (int(x) for x in str(v).strip().split("."))
    return a, b, c


def versiones_publicadas() -> list[dict]:
    """Sin feed de versiones: lista vacía."""
    return []


def comprobar(instalada: str, forzar: bool = False) -> dict:
    """Siempre «al día». Misma forma de respuesta que antes, para la interfaz."""
    instalada = str(instalada or "").strip().lstrip("vV")
    return {
        "ok": True,
        "instalada": instalada,
        "ultima": instalada,
        "hay_actualizacion": False,
        "url": URL_ACTUALIZAR,
    }
