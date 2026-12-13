"""archivos.py — Escritura segura de archivos de datos del usuario.

[AUDITORÍA] Varios módulos guardaban JSON con `path.write_text(...)` directo.
Si VIERNES se cerraba a mitad (apagado, corte de luz, cierre forzado) el archivo
quedaba truncado; al leerlo fallaba el parseo, se trataba como "vacío" y el
siguiente guardado borraba definitivamente tareas, memoria o la sesión.
Aquí se escribe a un temporal y se sustituye de golpe (os.replace es atómico
en el mismo volumen): o queda la versión vieja entera o la nueva entera.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path


def escribir_atomico(path, texto: str, encoding: str = "utf-8") -> None:
    destino = Path(path)
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{destino.name}.", suffix=".tmp", dir=str(destino.parent))
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="") as f:
            f.write(texto)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        # En Windows os.replace puede fallar un instante si un antivirus o el
        # indexador tiene el archivo abierto: unos reintentos cortos.
        for intento in range(5):
            try:
                os.replace(tmp, destino)
                return
            except PermissionError:
                if intento == 4:
                    raise
                import time
                time.sleep(0.05 * (intento + 1))
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
