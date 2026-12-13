"""image_generation.py — Generación real de imágenes con IA para VIERNES.

Utiliza Pollinations.ai (sin API key, gratuito y de alta calidad con FLUX / SDXL).
Guarda la imagen en ~/Pictures/JARVIS_Generadas/ y la muestra automáticamente
en el widget y chat de VIERNES.
"""
from __future__ import annotations

import os
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path


def _get_save_dir() -> Path:
    pictures = Path.home() / "Pictures" / "JARVIS_Generadas"
    try:
        pictures.mkdir(parents=True, exist_ok=True)
        return pictures
    except Exception:
        fallback = Path.home() / "Downloads" / "Archivos Viernes" / "Imagenes"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def image_generation(parameters: dict, player=None) -> str:
    """Genera una imagen con IA y la proyecta en la interfaz de VIERNES."""
    prompt = (parameters.get("prompt") or "").strip()
    if not prompt:
        return "Por favor describe la imagen que deseas que genere."

    aspect_ratio = (parameters.get("aspect_ratio") or "1:1").strip()
    dims = {
        "1:1": (1024, 1024),
        "16:9": (1280, 720),
        "9:16": (720, 1280),
        "4:3": (1024, 768),
        "3:4": (768, 1024),
    }
    width, height = dims.get(aspect_ratio, (1024, 1024))

    try:
        cfg_path = Path("config/api_keys.json")
        poll_key = ""
        if cfg_path.exists():
            cfg_data = json.loads(cfg_path.read_text(encoding="utf-8"))
            poll_key = (cfg_data.get("pollinations_api_key") or "").strip()
    except Exception:
        poll_key = ""

    encoded_prompt = urllib.parse.quote(prompt)
    seed = int(time.time() * 1000) % 100000

    if poll_key:
        image_url = f"https://gen.pollinations.ai/image/{encoded_prompt}?key={poll_key}&model=flux&seed={seed}"
    else:
        # Intento sin clave en la pasarela estándar con modelo sana
        image_url = f"https://image.pollinations.ai/prompt/{encoded_prompt}?model=sana&seed={seed}"

    try:
        req = urllib.request.Request(
            image_url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
                "Accept": "image/*",
            }
        )
        with urllib.request.urlopen(req, timeout=30) as response:
            image_data = response.read()

        if not image_data or len(image_data) < 1000:
            return "No se pudo generar la imagen. Intenta con una descripción diferente."

        save_dir = _get_save_dir()
        safe_name = re.sub(r'[^a-zA-Z0-9_-]', '_', prompt[:25]).strip('_') or "imagen"
        filename = f"{safe_name}_{int(time.time())}.jpg"
        file_path = save_dir / filename
        file_path.write_bytes(image_data)

        # Mostrar en la interfaz visual de VIERNES si la UI está disponible
        if player is not None:
            try:
                if hasattr(player, "widget_mostrar_imagen"):
                    player.widget_mostrar_imagen(str(file_path), prompt)
                elif hasattr(player, "widget_set_imagen"):
                    player.widget_set_imagen(str(file_path), prompt)
            except Exception as e:
                print(f"[IMAGEN] Error mostrando en widget: {e}")

        return f"Imagen generada con éxito y mostrada en pantalla: {prompt} (guardada en {file_path.name})"
    except urllib.error.HTTPError as http_err:
        if http_err.code in (401, 402):
            return (
                "Para generar imágenes personalizadas en alta resolución, la pasarela de Pollinations "
                "requiere una clave gratuita. Obtén tu clave en https://enter.pollinations.ai y "
                "agrégala en config/api_keys.json como 'pollinations_api_key'."
            )
        return f"Error al generar la imagen ({http_err.code}): {http_err.reason}"
    except Exception as e:
        return f"Error al generar la imagen: {e}"
