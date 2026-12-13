"""smart_home.py — Control de dispositivos inteligentes del hogar para VIERNES.

Soporta integración con Home Assistant, Tuya/Smart Life y Philips Hue.
Si no hay credenciales configuradas, entrega una guía paso a paso clara
en lugar de respuestas simuladas o vacías.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def _get_config() -> dict:
    try:
        if getattr(sys, "frozen", False):
            base = Path(sys.executable).parent
        else:
            base = Path(__file__).resolve().parent.parent
        cfg_file = base / "config" / "api_keys.json"
        if cfg_file.exists():
            return json.loads(cfg_file.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


_COLORES = {
    "rojo": "red", "azul": "blue", "verde": "green", "amarillo": "yellow", "blanco": "white",
    "naranja": "orange", "morado": "purple", "violeta": "violet", "rosa": "pink", "rosado": "pink",
    "celeste": "lightblue", "cian": "cyan", "calido": "warm", "cálido": "warm", "frio": "cold", "frío": "cold",
}


def _ha(url: str, token: str, metodo: str, ruta: str, cuerpo: dict | None = None):
    import urllib.request
    req = urllib.request.Request(
        f"{url.rstrip('/')}{ruta}",
        data=json.dumps(cuerpo).encode("utf-8") if cuerpo is not None else None,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method=metodo,
    )
    with urllib.request.urlopen(req, timeout=6) as resp:
        return json.loads(resp.read().decode("utf-8") or "null")


def _resolver_entidades(url: str, token: str, device: str) -> list[dict]:
    """Nombre libre ('sala', 'lámpara principal') -> entidades de luz/enchufe de HA."""
    estados = _ha(url, token, "GET", "/api/states") or []
    utiles = [e for e in estados if str(e.get("entity_id", "")).split(".")[0] in ("light", "switch", "fan")]
    if not device or device.lower() in ("todos", "todas", "todo", "todos los dispositivos", "todas las luces"):
        return utiles
    if "." in device and any(e["entity_id"] == device for e in utiles):
        return [e for e in utiles if e["entity_id"] == device]
    import unicodedata

    def _n(t):
        return "".join(c for c in unicodedata.normalize("NFKD", t.lower()) if not unicodedata.combining(c))
    clave = _n(device)
    return [e for e in utiles
            if clave in _n(e["entity_id"]) or clave in _n(str(e.get("attributes", {}).get("friendly_name", "")))]


def _home_assistant(url: str, token: str, action: str, p: dict) -> str:
    """[AUDITORÍA] Antes cualquier acción distinta de 'on' APAGABA el dispositivo
    (color, brillo, status...), se mandaba el nombre libre como entity_id y el
    brillo/color nunca se enviaban."""
    device = str(p.get("device") or "").strip()
    try:
        ents = _resolver_entidades(url, token, device)
    except Exception as e:
        return f"No pude conectar con Home Assistant: {e}"
    if not ents:
        return f"No encontré en Home Assistant ningún dispositivo que coincida con '{device or 'todos'}'."
    ids = [e["entity_id"] for e in ents]
    nombres = ", ".join(str(e.get("attributes", {}).get("friendly_name") or e["entity_id"]) for e in ents[:6])

    if action in ("status", "estado", "list", "listar"):
        return "Estado: " + "; ".join(
            f"{e.get('attributes', {}).get('friendly_name') or e['entity_id']}: {e.get('state')}" for e in ents[:15])

    datos: dict = {"entity_id": ids}
    if action in ("on", "encender", "prender", "enciende", "prende"):
        servicio = "homeassistant/turn_on"
    elif action in ("off", "apagar", "apaga"):
        servicio = "homeassistant/turn_off"
    elif action in ("toggle", "alternar"):
        servicio = "homeassistant/toggle"
    elif action in ("brightness", "brillo", "color", "temperature", "temperatura"):
        servicio = "light/turn_on"
        datos["entity_id"] = [i for i in ids if i.startswith("light.")]
        if not datos["entity_id"]:
            return f"{nombres} no son luces regulables."
        val = p.get("brightness") or p.get("value")
        if action in ("brightness", "brillo"):
            try:
                datos["brightness_pct"] = max(1, min(100, int(float(val))))
            except (TypeError, ValueError):
                return "Dime el brillo en porcentaje (1 a 100)."
        elif action in ("temperature", "temperatura"):
            try:
                datos["kelvin"] = max(1700, min(9000, int(float(val))))
            except (TypeError, ValueError):
                return "Dime la temperatura de color en Kelvin (1700 a 9000)."
        else:
            c = str(p.get("color") or "").strip().lower()
            if c.startswith("#") and len(c) == 7:
                datos["rgb_color"] = [int(c[i:i + 2], 16) for i in (1, 3, 5)]
            elif c in ("warm", "calido", "cálido"):
                datos["kelvin"] = 2700
            elif c in ("cold", "frio", "frío"):
                datos["kelvin"] = 6000
            elif c:
                datos["color_name"] = _COLORES.get(c, c)
            else:
                return "Dime qué color quieres."
    elif action in ("scene", "escena"):
        escena = str(p.get("scene") or "").strip()
        if not escena:
            return "Dime qué escena activar."
        try:
            _ha(url, token, "POST", "/api/services/scene/turn_on", {"entity_id": f"scene.{escena.lower().replace(' ', '_')}"})
            return f"Escena '{escena}' activada."
        except Exception as e:
            return f"No pude activar la escena '{escena}': {e}"
    else:
        return f"La acción '{action}' no está soportada. Usa on, off, toggle, brightness, color, temperature, scene o status."

    try:
        _ha(url, token, "POST", f"/api/services/{servicio}", datos)
    except Exception as e:
        return f"Home Assistant rechazó la orden: {e}"
    return f"Listo: {action} en {nombres}."


def smart_home(parameters: dict, player=None) -> str:
    """Ejecuta acciones de domótica y control de luces."""
    action = (parameters.get("action") or "status").lower().strip()
    device = parameters.get("device") or "todos los dispositivos"

    cfg = _get_config()
    ha_url = cfg.get("home_assistant_url")
    ha_token = cfg.get("home_assistant_token")

    # Si hay Home Assistant configurado, enviar comando vía REST API
    if ha_url and ha_token:
        return _home_assistant(ha_url, ha_token, action, parameters)

    # Si no hay backend configurado, dar respuesta verídica y útil
    if action in ("setup", "configurar", "ayuda"):
        return (
            "Para controlar luces y enchufes inteligentes con VIERNES, puedes conectar tu servidor "
            "de Home Assistant agregando 'home_assistant_url' y 'home_assistant_token' en config/api_keys.json."
        )

    return (
        f"Aviso de domótica: No tienes un controlador de hogar configurado aún para '{device}'. "
        f"VIERNES soporta Home Assistant y Tuya/Smart Life mediante API local."
    )
