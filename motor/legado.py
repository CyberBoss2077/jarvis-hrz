"""motor/legado.py — deja listo el código heredado de V3 (carpeta `nucleo_jarvis/`) para importarlo desde el motor V4.

Problema que resuelve: las herramientas de V3 hacen `from config.paths import ...`, `from core import ...`, `from actions...`.
Esos nombres chocan con la V4 (que tiene su propia carpeta `config/`), así que el código de V3 vive aislado en `nucleo_jarvis/`
y aquí se prepara una sola vez: ruta de importación y ubicación de las llaves (que NO se copian a V4, regla 11).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
CARPETA = RAIZ / "nucleo_jarvis"
_listo = False


def preparar(cfg: dict) -> Path:
    """Idempotente. Debe llamarse antes de importar `actions`, `core`, `config` (de V3) o `ui`."""
    global _listo
    if _listo:
        return CARPETA
    if not CARPETA.exists():
        raise FileNotFoundError(f"No existe {CARPETA}: falta copiar el código de V3.")
    if str(CARPETA) not in sys.path:
        sys.path.insert(0, str(CARPETA))          # delante: el `config` de V3 es paquete; el de V4 es solo una carpeta de datos
    llaves = cfg.get("llaves_desde")
    if llaves and "JARVIS_V4_LLAVES" not in os.environ:
        os.environ["JARVIS_V4_LLAVES"] = str(llaves)
    _listo = True
    return CARPETA
