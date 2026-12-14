"""
Google Maps - Navegación profesional con rutas marcadas y búsqueda de lugares.
Abre Google Maps en el navegador y reporta los datos que Google muestra.
"""

import json
import webbrowser
import urllib.parse
from pathlib import Path

def _api_config_path() -> Path:
    """Ruta canónica de api_keys.json (válida también empaquetado)."""
    try:
        from config.paths import api_keys_path
        return api_keys_path()
    except Exception:
        return Path(__file__).parent.parent / "config" / "api_keys.json"


def _get_user_location() -> str:
    """
    Ubicación actual del usuario para Google Maps, recalculada dinámicamente
    (el usuario puede viajar con la computadora).
    Prioridad: ubicación manual fija > coordenadas detectadas > texto de ciudad.
    """
    try:
        from actions.geolocation import get_current_location
        info = get_current_location()
        lat, lon = info.get("lat", ""), info.get("lon", "")
        if lat and lon:
            return f"{lat},{lon}"
        if info.get("location"):
            return info["location"]
    except Exception:
        # Fallback: config estático.
        try:
            cfg = json.loads(_api_config_path().read_text(encoding="utf-8"))
            lat = cfg.get("user_lat", "")
            lon = cfg.get("user_lon", "")
            if lat and lon:
                return f"{lat},{lon}"
            loc = cfg.get("user_location", "")
            if loc:
                return loc.replace(" (aprox. por IP)", "")
        except Exception:
            pass

    return ""


def _get_user_location_text() -> str:
    """Devuelve la ubicación legible (nombre de ciudad/dirección) para búsquedas de contexto."""
    try:
        from actions.geolocation import get_location_text
        loc = get_location_text()
        if loc:
            return loc
    except Exception:
        pass
    try:
        cfg = json.loads(_api_config_path().read_text(encoding="utf-8"))
        loc = cfg.get("user_location", "")
        if loc:
            return loc.replace(" (aprox. por IP)", "")
    except Exception:
        pass
    return ""


def _refine_destination(destination: str) -> str:
    """
    Mejora la precisión del destino agregando la ciudad/región del usuario
    cuando el destino es un nombre de lugar corto sin contexto geográfico.

    Evita que Google Maps resuelva un lugar parecido pero equivocado
    (ej: "UNICO" -> que apunte al centro comercial correcto y no a otra
    dirección con nombre similar).
    """
    dest = (destination or "").strip()
    if not dest:
        return dest

    # Si el usuario ya dio coordenadas o una dirección completa, no tocar.
    # Indicadores de que ya trae contexto suficiente:
    #  - tiene coma (ej: "Calle 14a-30, Yumbo")
    #  - parece coordenadas
    #  - es muy largo (probablemente dirección completa)
    if "," in dest:
        return dest
    if any(c.isdigit() for c in dest) and dest.replace(".", "").replace("-", "").replace(" ", "").isdigit():
        return dest

    loc_text = _get_user_location_text()
    if not loc_text:
        return dest

    # No duplicar si la ciudad ya está mencionada en el destino.
    dest_low = dest.lower()
    for part in loc_text.split(","):
        part = part.strip().lower()
        if part and part in dest_low:
            return dest

    return f"{dest}, {loc_text}"


def _open_url(url: str) -> bool:
    """Abre URL en el navegador."""
    try:
        webbrowser.open(url)
        return True
    except Exception:
        return False


def google_maps(parameters: dict, player=None) -> str:
    """
    Google Maps profesional: abre el mapa con rutas/búsquedas y luego
    usa screen_vision para leer los datos reales que Google muestra.
    """
    action = parameters.get("action", "directions")
    user_location = _get_user_location()

    # ═══════════════════════════════════════════════════════════════
    # DIRECTIONS - Ruta marcada de A hasta B
    # ═══════════════════════════════════════════════════════════════
    if action == "directions":
        origin = parameters.get("origin", "")
        destination = parameters.get("destination", "")
        mode = parameters.get("mode", "car")

        if not destination:
            return "Error: necesito un destino para trazar la ruta."

        skip_keywords = (
            "", "current location", "mi ubicación", "ubicación actual",
            "mi ubicacion", "mi casa", "aquí", "aqui", "donde estoy"
        )
        if not origin or origin.lower().strip() in skip_keywords:
            origin = user_location

        if not origin:
            return "Error: no tengo tu ubicación guardada. Abre Configuración y detecta tu ubicación."

        mode_codes = {
            "car": "0", "driving": "0", "auto": "0",
            "bike": "1", "bicycling": "1", "bicicleta": "1",
            "walk": "2", "walking": "2", "caminando": "2",
            "transit": "3", "bus": "3", "transporte": "3",
        }
        mode_code = mode_codes.get(mode.lower(), "0")
        mode_names = {"0": "en auto", "1": "en bicicleta", "2": "caminando", "3": "en transporte público"}
        mode_text = mode_names.get(mode_code, "en auto")

        # Desambiguar el destino: si es un nombre de lugar corto sin ciudad,
        # agregar el contexto de ciudad/región del usuario para que Google
        # resuelva el lugar correcto y no uno parecido en otra zona.
        destination = _refine_destination(destination)

        origin_enc = urllib.parse.quote(origin)
        dest_enc = urllib.parse.quote(destination)
        url = f"https://www.google.com/maps/dir/{origin_enc}/{dest_enc}/data=!4m2!4m1!3e{mode_code}"

        if not _open_url(url):
            return "Error: no pude abrir el navegador."

        return (
            f"MAP_OPENED|directions|{origin}|{destination}|{mode_text}|"
            f"Ruta abierta en Google Maps desde {origin} hasta {destination} ({mode_text}). "
            f"Lee la pantalla para informar al usuario el tiempo y distancia exactos que muestra Google Maps."
        )

    # ═══════════════════════════════════════════════════════════════
    # DIRECTIONS_NEAREST - Ruta al más cercano de un tipo
    # ═══════════════════════════════════════════════════════════════
    elif action == "directions_nearest":
        query = parameters.get("query", "") or parameters.get("destination", "")
        origin = parameters.get("origin", "")
        mode = parameters.get("mode", "car")

        if not query:
            return "Error: necesito saber a qué tipo de lugar quieres ir (ej: D1, farmacia, banco)."

        skip_keywords = (
            "", "current location", "mi ubicación", "ubicación actual",
            "mi ubicacion", "mi casa", "aquí", "aqui", "donde estoy"
        )
        if not origin or origin.lower().strip() in skip_keywords:
            origin = user_location

        if not origin:
            return "Error: no tengo tu ubicación guardada."

        mode_codes = {
            "car": "0", "driving": "0", "auto": "0",
            "bike": "1", "bicycling": "1", "bicicleta": "1",
            "walk": "2", "walking": "2", "caminando": "2",
            "transit": "3", "bus": "3", "transporte": "3",
        }
        mode_code = mode_codes.get(mode.lower(), "0")
        mode_names = {"0": "en auto", "1": "en bicicleta", "2": "caminando", "3": "en transporte público"}
        mode_text = mode_names.get(mode_code, "en auto")

        # Google Maps resuelve el más cercano cuando pones el nombre + ciudad
        loc_text = _get_user_location_text()
        destination = f"{query}, {loc_text}" if loc_text else query

        origin_enc = urllib.parse.quote(origin)
        dest_enc = urllib.parse.quote(destination)
        url = f"https://www.google.com/maps/dir/{origin_enc}/{dest_enc}/data=!4m2!4m1!3e{mode_code}"

        if not _open_url(url):
            return "Error: no pude abrir el navegador."

        return (
            f"MAP_OPENED|directions_nearest|{origin}|{query}|{mode_text}|"
            f"Ruta al {query} más cercano abierta en Google Maps ({mode_text}). "
            f"Lee la pantalla para informar al usuario cuál es el más cercano, la dirección exacta, "
            f"el tiempo y la distancia que muestra Google Maps."
        )

    # ═══════════════════════════════════════════════════════════════
    # SEARCH / NEARBY / EXPLORE - Buscar con marcadores
    # ═══════════════════════════════════════════════════════════════
    elif action in ("search", "nearby", "explore"):
        query = parameters.get("query", "")
        if not query:
            return "Error: necesito saber qué buscar (ej: farmacias, restaurantes, bancos)."

        loc_text = ""   # [AUDITORÍA] sin ubicación daba UnboundLocalError abajo
        if user_location:
            loc_text = _get_user_location_text() or user_location
            search_term = f"{query} near {loc_text}"
        else:
            search_term = query

        encoded = urllib.parse.quote(search_term)
        url = f"https://www.google.com/maps/search/{encoded}/"

        if not _open_url(url):
            return "Error: no pude abrir el navegador."

        return (
            f"MAP_OPENED|search|{query}|{loc_text or user_location}|"
            f"Mapa abierto con resultados de '{query}' cerca de {loc_text or user_location}. "
            f"Lee la pantalla para informar al usuario los nombres, direcciones y calificaciones "
            f"de los lugares que aparecen marcados, empezando por el más cercano."
        )

    # ═══════════════════════════════════════════════════════════════
    # PLACE - Mostrar lugar específico
    # ═══════════════════════════════════════════════════════════════
    elif action == "place":
        query = parameters.get("query", "") or parameters.get("destination", "")
        if not query:
            return "Error: necesito el nombre del lugar."

        encoded = urllib.parse.quote(query)
        url = f"https://www.google.com/maps/search/{encoded}/"

        if not _open_url(url):
            return "Error: no pude abrir el navegador."

        return (
            f"MAP_OPENED|place|{query}|"
            f"Mapa abierto mostrando '{query}' con marcador. "
            f"Lee la pantalla para informar al usuario la dirección, calificación, "
            f"horarios y distancia desde su ubicación."
        )

    else:
        return f"Acción '{action}' no reconocida. Acciones: directions, directions_nearest, search, nearby, explore, place."
