"""semilla.py — Config inicial LIMPIA para el instalador.

[AUDITORÍA] El build copiaba el config/api_keys.json del desarrollador tal
cual dentro del paquete que se distribuye: con la contraseña de aplicación de
Gmail, el correo, la ubicación exacta (lat/lon), tokens de Telegram/GitHub…
Ahora solo viaja una lista blanca: las claves de Gemini "de fábrica" (que es lo
que se pretendía) y preferencias neutras.
"""
from __future__ import annotations

import json
from pathlib import Path

# Lo ÚNICO que se copia al paquete. Cualquier campo nuevo queda fuera por
# defecto, que es lo seguro: si hace falta, se agrega aquí a propósito.
CAMPOS_PERMITIDOS = (
    "gemini_api_key", "gemini_api_keys",
    "jarvis_voice", "language", "thinking_sound", "jarvis_theme", "gpu_acceleration",
    "live_model", "tools_disabled", "mic_gain_auto", "mic_gain_max", "mic_gain_target",
    "vad_silence_ms", "sismos_mag_voz", "continuous_listening",
)


def config_semilla(origen: Path) -> dict:
    """Lee `origen` y devuelve solo los campos permitidos."""
    try:
        datos = json.loads(Path(origen).read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(datos, dict):
        return {}
    return {k: datos[k] for k in CAMPOS_PERMITIDOS if k in datos}


def escribir_semilla(origen: Path, destino: Path) -> Path:
    destino = Path(destino)
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(json.dumps(config_semilla(origen), indent=4, ensure_ascii=False), encoding="utf-8")
    return destino
