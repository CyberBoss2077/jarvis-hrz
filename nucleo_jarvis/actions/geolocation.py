"""geolocation.py — Ubicación dinámica del usuario.

La ubicación se usa para el reporte matutino, el clima, Google Maps y cualquier
contexto basado en ubicación.

Prioridad de fuentes (de más a menos exacta):
  1. Ubicación manual fija guardada por el usuario (user_location_manual)
     -> nunca se sobreescribe automáticamente.
  2. Coordenadas GPS PRECISAS detectadas por el botón de configuración
     (user_lat/user_lon), igual que las que usa Google Maps. Se reverse-geocodean
     con Nominatim para obtener el nombre legible (ciudad/barrio/dirección).
  3. Detección dinámica por IP (menos precisa; útil al viajar sin GPS).
  4. Última ubicación conocida en config (fallback si no hay internet).

Nota: el botón de configuración obtiene coordenadas GPS de alta precisión desde
el navegador y las guarda con save_location_coords. Este módulo reutiliza ESAS
mismas coordenadas para que VIERNES reporte exactamente la misma ubicación.
"""

import json
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path

def _api_config_path() -> Path:
    """Ruta canónica de api_keys.json (válida también empaquetado)."""
    try:
        from config.paths import api_keys_path
        return api_keys_path()
    except Exception:
        return Path(__file__).parent.parent / "config" / "api_keys.json"


# Caché en memoria: evita consultar la IP en cada mensaje.
_CACHE_TTL_SECONDS = 15 * 60  # refresca la ubicación como máximo cada 15 min
_cache = {"ts": 0.0, "data": None}

# Campos de ubicación que este módulo puede actualizar. Se guarda SOLO esto,
# nunca el dict completo: si la lectura fallara, escribir todo el dict borraría
# las API keys del usuario.
_CAMPOS_UBICACION = (
    "user_location", "user_city", "user_lat", "user_lon",
    "user_coords_precise", "user_coords_updated", "user_country_code",
    # Ubicación estructurada (país -> estado/provincia -> municipio -> dirección).
    # Se guarda por separado para poder repoblar el formulario de Configuración
    # tal como lo dejó el usuario, en vez de intentar reconstruirlo partiendo el
    # texto por comas (que fallaba con direcciones tipo "Calle 5 #20-30").
    "user_country", "user_state", "user_address",
    # Ubicación fija manual y marca de tiempo de la última detección.
    "user_location_manual", "user_lat_manual", "user_lon_manual",
    "user_location_updated",
)

# Código ISO alpha-2 -> nombre del país en español. Se usa para saber de qué país
# es el usuario (noticias locales) y para mostrar el nombre legible.
_CC_TO_NAME = {
    "CO": "Colombia", "MX": "México", "AR": "Argentina", "CL": "Chile", "PE": "Perú",
    "VE": "Venezuela", "EC": "Ecuador", "BO": "Bolivia", "PY": "Paraguay", "UY": "Uruguay",
    "CR": "Costa Rica", "PA": "Panamá", "GT": "Guatemala", "HN": "Honduras",
    "NI": "Nicaragua", "SV": "El Salvador", "DO": "República Dominicana",
    "PR": "Puerto Rico", "CU": "Cuba", "ES": "España", "US": "Estados Unidos",
    "CA": "Canadá", "BR": "Brasil", "PT": "Portugal", "GB": "Reino Unido",
    "FR": "Francia", "DE": "Alemania", "IT": "Italia", "NL": "Países Bajos",
    "BE": "Bélgica", "CH": "Suiza", "AT": "Austria", "IE": "Irlanda", "SE": "Suecia",
    "NO": "Noruega", "DK": "Dinamarca", "FI": "Finlandia", "PL": "Polonia",
    "RU": "Rusia", "UA": "Ucrania", "TR": "Turquía", "GR": "Grecia", "IL": "Israel",
    "SA": "Arabia Saudita", "AE": "Emiratos Árabes Unidos", "EG": "Egipto",
    "ZA": "Sudáfrica", "MA": "Marruecos", "NG": "Nigeria", "KE": "Kenia",
    "IN": "India", "CN": "China", "JP": "Japón", "KR": "Corea del Sur",
    "TW": "Taiwán", "HK": "Hong Kong", "TH": "Tailandia", "VN": "Vietnam",
    "ID": "Indonesia", "MY": "Malasia", "PH": "Filipinas", "AU": "Australia",
    "NZ": "Nueva Zelanda", "CZ": "Chequia", "RO": "Rumania", "HU": "Hungría",
}

# Alias frecuentes (en español e inglés, sin acentos) -> código ISO.
_ALIAS_CC = {
    "usa": "US", "eeuu": "US", "ee uu": "US", "united states": "US", "america": "US",
    "estados unidos de america": "US", "uk": "GB", "united kingdom": "GB",
    "inglaterra": "GB", "england": "GB", "gran bretana": "GB", "spain": "ES",
    "brazil": "BR", "germany": "DE", "france": "FR", "italy": "IT", "japan": "JP",
    "netherlands": "NL", "holanda": "NL", "south korea": "KR", "corea": "KR",
    "russia": "RU", "dominican republic": "DO", "czech republic": "CZ",
    "new zealand": "NZ", "south africa": "ZA", "saudi arabia": "SA",
    "united arab emirates": "AE", "turkey": "TR", "greece": "GR", "sweden": "SE",
    "norway": "NO", "denmark": "DK", "finland": "FI", "poland": "PL",
    "switzerland": "CH", "belgium": "BE", "ireland": "IE", "austria": "AT",
    "hungary": "HU", "romania": "RO", "ukraine": "UA", "egypt": "EG",
    "morocco": "MA", "nigeria": "NG", "kenya": "KE", "thailand": "TH",
    "indonesia": "ID", "malaysia": "MY", "philippines": "PH", "taiwan": "TW",
}


def _norm_txt(s) -> str:
    """Minúsculas sin acentos, para comparar nombres de países de forma tolerante."""
    txt = unicodedata.normalize("NFD", str(s or "").lower())
    return "".join(c for c in txt if unicodedata.category(c) != "Mn").strip(" .,")


def country_name_from_code(cc: str) -> str:
    """Nombre legible del país a partir de su código ISO ('CO' -> 'Colombia')."""
    return _CC_TO_NAME.get(str(cc or "").strip().upper(), str(cc or "").upper())


def country_code_from_name(nombre: str) -> str:
    """Código ISO alpha-2 a partir de un nombre de país o de un texto de ubicación.

    Acepta 'Colombia', 'colombia', 'CO', 'EEUU' o incluso
    'Calle 5 #20, Cali, Valle del Cauca, Colombia'. Devuelve '' si no reconoce nada.
    """
    n = _norm_txt(nombre)
    if not n:
        return ""
    if len(n) == 2 and n.upper() in _CC_TO_NAME:
        return n.upper()
    if n in _ALIAS_CC:
        return _ALIAS_CC[n]
    for cc, name in _CC_TO_NAME.items():
        if _norm_txt(name) == n:
            return cc
    # Coincidencia parcial: el país suele ser la última parte de la dirección.
    for cc, name in _CC_TO_NAME.items():
        if _norm_txt(name) in n:
            return cc
    for alias, cc in _ALIAS_CC.items():
        if alias in n:
            return cc
    return ""


def _read_cfg() -> dict:
    try:
        from config.paths import read_config
        return read_config()
    except Exception:
        pass
    try:
        return json.loads(_api_config_path().read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_cfg(cfg: dict) -> None:
    """Guarda SOLO los campos de ubicación, mezclándolos con la config actual.

    Es una actualización parcial y atómica a propósito: así una escritura de
    geolocalización nunca puede pisar ni borrar las API keys guardadas.
    """
    cambios = {k: cfg[k] for k in _CAMPOS_UBICACION if k in cfg}
    if not cambios:
        return
    try:
        from config.paths import update_config
        update_config(cambios)
        return
    except Exception as e:
        print(f"[GEO] No pude guardar la ubicación por la vía normal: {e}")

    # Vía de reserva. AQUÍ ESTABA EL BUG QUE BORRÓ LA CONFIG DEL USUARIO.
    #
    # Antes, si no se podía leer api_keys.json, se hacía `actual = {}` y se
    # escribía encima. El resultado era un archivo con SOLO los campos de
    # ubicación: se llevaba por delante las claves de Gemini, la voz, el
    # micrófono y los atajos. Y como la escritura no era atómica ni hacía
    # respaldo, no quedaba de dónde recuperarlo.
    #
    # La regla ahora: si no se sabe con certeza qué había, NO se escribe. Perder
    # una actualización de ubicación no tiene ninguna importancia; perder las
    # claves del usuario, toda.
    try:
        ruta = _api_config_path()
        actual: dict = {}
        if ruta.exists():
            texto = ruta.read_text(encoding="utf-8").strip()
            if not texto:
                print("[GEO] api_keys.json está vacío; no escribo para no pisarlo.")
                return
            actual = json.loads(texto)
            if not isinstance(actual, dict):
                print("[GEO] api_keys.json no es un objeto; no escribo.")
                return
        actual.update(cambios)
        # Escritura atómica y con respaldo, igual que config.paths.
        import os
        import shutil
        import tempfile
        try:
            if ruta.exists() and ruta.stat().st_size > 0:
                shutil.copy2(ruta, ruta.with_suffix(".json.bak"))
        except Exception:
            pass
        fd, tmp = tempfile.mkstemp(prefix="geo_", suffix=".tmp", dir=str(ruta.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(actual, indent=4, ensure_ascii=False))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, ruta)
        except Exception:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
    except Exception as e:
        print(f"[GEO] Ubicación no guardada ({e}); la config queda intacta.")


def geocode_text(texto: str) -> dict | None:
    """Convierte un texto de ubicación en coordenadas + país usando Nominatim.

    Es la operación inversa de _reverse_geocode y es lo que permite que una
    ubicación ESCRITA A MANO en Configuración funcione igual que la detectada por
    GPS: sin esto, el texto cambiaba pero las coordenadas quedaban en la ciudad
    anterior, así que el clima y los mapas seguían apuntando al lugar viejo.

    Devuelve {'location', 'city', 'lat', 'lon', 'country_code'} o None.
    """
    texto = (texto or "").strip()
    if not texto:
        return None
    try:
        params = urllib.parse.urlencode({
            "q": texto,
            "format": "json",
            "addressdetails": "1",
            "accept-language": "es",
            "limit": "1",
        })
        url = f"https://nominatim.openstreetmap.org/search?{params}"
        req = urllib.request.Request(url, headers={"User-Agent": "VIERNES/1.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode())
        if not data:
            return None
        top = data[0]
        a = top.get("address") or {}
        city = (
            a.get("city") or a.get("town") or a.get("village")
            or a.get("municipality") or a.get("county") or ""
        )
        cc = (a.get("country_code") or "").upper()
        return {
            "location": top.get("display_name") or texto,
            "city": city or texto.split(",")[0].strip(),
            "lat": str(top.get("lat") or "").strip(),
            "lon": str(top.get("lon") or "").strip(),
            "country_code": cc,
        }
    except Exception:
        return None


def _reverse_geocode(lat: str, lon: str) -> str | None:
    """Convierte coordenadas GPS en un texto legible usando Nominatim.

    Es el MISMO servicio y formato que usa el botón de configuración, para que la
    ubicación de VIERNES coincida con la que ve el usuario allí.
    """
    if not lat or not lon:
        return None
    try:
        url = (
            f"https://nominatim.openstreetmap.org/reverse?lat={lat}&lon={lon}"
            f"&format=json&accept-language=es&addressdetails=1&zoom=18"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "VIERNES/1.0"})
        resp = urllib.request.urlopen(req, timeout=6)
        data = json.loads(resp.read().decode())
        a = data.get("address") or {}
        road = a.get("road") or a.get("street") or a.get("pedestrian") or ""
        hn = a.get("house_number") or ""
        nb = a.get("neighbourhood") or a.get("suburb") or a.get("quarter") or ""
        city = a.get("city") or a.get("town") or a.get("village") or a.get("municipality") or ""
        parts = []
        if road:
            parts.append(f"{road} #{hn}" if hn else road)
        if nb:
            parts.append(nb)
        if city:
            parts.append(city)
        if a.get("state"):
            parts.append(a["state"])
        if a.get("country"):
            parts.append(a["country"])
        loc = ", ".join(parts)
        if loc:
            # Guardar ciudad y país detectados. La ciudad se guarda aparte porque
            # el texto empieza por la CALLE: usar su primer trozo como ciudad
            # hacía que el clima se consultara con un nombre de calle.
            extra = {}
            cc = (a.get("country_code") or "").upper()
            if cc:
                extra["user_country_code"] = cc
            if city:
                extra["user_city"] = city
            if extra:
                try:
                    _write_cfg(extra)
                except Exception:
                    pass
        return loc or None
    except Exception:
        return None


def _detect_by_ip() -> dict | None:
    """Consulta la ubicación actual por IP. Devuelve dict o None si falla."""
    providers = (
        ("https://ipapi.co/json/", "city", "region", "country_name", "latitude", "longitude"),
        ("https://ipinfo.io/json", "city", "region", "country", "loc", None),
    )
    for url, city_k, region_k, country_k, lat_k, lon_k in providers:  # noqa: B007
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "VIERNES/1.0"})
            resp = urllib.request.urlopen(req, timeout=5)
            data = json.loads(resp.read().decode())

            city = (data.get(city_k) or "").strip()
            if not city:
                continue
            region = (data.get(region_k) or "").strip()
            country = (data.get(country_k) or "").strip()

            # Coordenadas: ipapi usa lat/lon separados, ipinfo usa "loc"="lat,lon"
            if lon_k:  # ipapi
                lat = str(data.get(lat_k) or "").strip()
                lon = str(data.get(lon_k) or "").strip()
            else:  # ipinfo
                loc = (data.get("loc") or "").strip()
                lat, _, lon = loc.partition(",")
                lat, lon = lat.strip(), lon.strip()

            # Código ISO del país: ipapi lo trae en country_code, ipinfo en country.
            cc = (data.get("country_code") or "").strip().upper()
            if len(cc) != 2:
                cc = (data.get("country") or "").strip().upper()
            if len(cc) != 2:
                cc = country_code_from_name(country)

            location = ", ".join(filter(None, [city, region, country]))
            return {
                "city": city, "location": location, "lat": lat, "lon": lon,
                "country_code": cc,
            }
        except Exception:
            continue
    return None


def _resolver_cc(cfg: dict, texto: str) -> str:
    """Código ISO del país: el guardado en config o, si no hay, deducido del texto."""
    cc = str(cfg.get("user_country_code") or "").strip().upper()
    if len(cc) == 2:
        return cc
    cc = country_code_from_name(texto)
    if cc:
        try:
            _write_cfg({"user_country_code": cc})
        except Exception:
            pass
    return cc


def _resolver_city(cfg: dict, texto: str) -> str:
    """Ciudad real del usuario.

    Prefiere la ciudad detectada por geocodificación (user_city) antes que el
    primer trozo del texto: con GPS la ubicación empieza por la CALLE, así que
    partir por comas devolvía cosas como 'Calle 23' y el clima fallaba.
    """
    city = str(cfg.get("user_city") or "").strip()
    if city:
        # [V4] El geocodificador devuelve a veces «Cali ciudad» / «Ciudad de …»: se deja solo el nombre.
        for basura in (" ciudad", " city", " municipio"):
            if city.lower().endswith(basura):
                city = city[: -len(basura)].strip()
        return city
    partes = [p.strip() for p in (texto or "").split(",") if p.strip()]
    if not partes:
        return ""
    # Descartar el primer trozo si parece una dirección (calle, número, etc.).
    primero = _norm_txt(partes[0])
    pistas = ("calle", "carrera", "avenida", "av ", "cra", "clle", "kilometro",
              "diagonal", "transversal", "autopista", "via", "camino", "paseo",
              "plaza", "rua", "street", "avenue", "road")
    if any(primero.startswith(p) or f" {p}" in f" {primero}" for p in pistas) or "#" in partes[0]:
        for p in partes[1:]:
            if not any(ch.isdigit() for ch in p):
                return p
    return partes[0]


def get_current_location(force_refresh: bool = False) -> dict:
    """Devuelve la ubicación actual del usuario, recalculándola si es necesario.

    Returns dict con: location (texto legible), city, lat, lon, country_code, source.
    """
    cfg = _read_cfg()

    # 1) Ubicación fija manual -> tiene prioridad absoluta, no se recalcula.
    manual = (cfg.get("user_location_manual") or "").strip()
    if manual:
        return {
            "location": manual,
            "city": _resolver_city(cfg, manual),
            "lat": str(cfg.get("user_lat_manual") or cfg.get("user_lat") or "").strip(),
            "lon": str(cfg.get("user_lon_manual") or cfg.get("user_lon") or "").strip(),
            "country_code": _resolver_cc(cfg, manual),
            "source": "manual",
        }

    # 2) Caché en memoria (evita llamadas repetidas por cada mensaje).
    now = time.time()
    if not force_refresh and _cache["data"] and (now - _cache["ts"]) < _CACHE_TTL_SECONDS:
        return _cache["data"]

    # 3) Coordenadas GPS PRECISAS del botón de configuración (máxima exactitud).
    if cfg.get("user_coords_precise"):
        lat = str(cfg.get("user_lat") or "").strip()
        lon = str(cfg.get("user_lon") or "").strip()
        if lat and lon:
            # Usar el nombre ya guardado si existe; si no, reverse-geocodear.
            loc = (cfg.get("user_location") or "").strip()
            if not loc or "(aprox. por IP)" in loc:
                loc = _reverse_geocode(lat, lon) or loc
                if loc:
                    cfg["user_location"] = loc
                    _write_cfg(cfg)
            result = {
                "location": loc,
                "city": _resolver_city(_read_cfg(), loc),
                "lat": lat,
                "lon": lon,
                "country_code": _resolver_cc(cfg, loc),
                "source": "gps",
            }
            _cache["ts"] = now
            _cache["data"] = result
            return result

    # 4) Ubicación configurada por el usuario (lo que muestra Configuración).
    #    Es la FUENTE DE VERDAD: NO se sobrescribe por IP. Así VIERNES siempre
    #    coincide con lo que el usuario ve/definió en Configuración.
    loc_cfg = (cfg.get("user_location") or "").strip()
    if loc_cfg and "(aprox. por IP)" not in loc_cfg:
        result = {
            "location": loc_cfg,
            "city": _resolver_city(cfg, loc_cfg),
            "lat": str(cfg.get("user_lat") or "").strip(),
            "lon": str(cfg.get("user_lon") or "").strip(),
            "country_code": _resolver_cc(cfg, loc_cfg),
            "source": "config",
        }
        _cache["ts"] = now
        _cache["data"] = result
        return result

    # 5) Detección dinámica por IP (solo si NO hay nada configurado).
    detected = _detect_by_ip()
    if detected:
        result = {
            "location": detected["location"],
            "city": detected["city"],
            "lat": detected["lat"],
            "lon": detected["lon"],
            "country_code": detected.get("country_code") or "",
            "source": "ip",
        }
        if result["country_code"]:
            cfg["user_country_code"] = result["country_code"]
        # Persistir en config para fallback offline y para Maps/clima.
        prev_city = (cfg.get("user_location") or "").split(",")[0].strip().lower()
        cfg["user_location"] = detected["location"]
        if detected["lat"] and detected["lon"]:
            cfg["user_lat"] = detected["lat"]
            cfg["user_lon"] = detected["lon"]
            # Las coords por IP NO son precisas: quitar el flag de GPS preciso.
            cfg["user_coords_precise"] = False
        cfg["user_location_updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        # Marca si el usuario cambió de ciudad (viajó) desde la última detección.
        result["changed"] = bool(prev_city and prev_city != detected["city"].strip().lower())
        _write_cfg(cfg)

        _cache["ts"] = now
        _cache["data"] = result
        return result

    # 6) Fallback: última ubicación conocida guardada en config.
    loc = (cfg.get("user_location") or "").strip()
    fallback = {
        "location": loc,
        "city": _resolver_city(cfg, loc),
        "lat": str(cfg.get("user_lat") or "").strip(),
        "lon": str(cfg.get("user_lon") or "").strip(),
        "country_code": _resolver_cc(cfg, loc),
        "source": "cache",
    }
    if loc:
        _cache["ts"] = now
        _cache["data"] = fallback
    return fallback


def get_location_text(force_refresh: bool = False) -> str:
    """Atajo: devuelve solo el texto legible de la ubicación actual."""
    return get_current_location(force_refresh=force_refresh).get("location", "")


def get_user_country(force_refresh: bool = False) -> dict:
    """País del usuario: {'code': 'CO', 'name': 'Colombia', 'city': 'Cali'}.

    Lo usan las noticias para traer la edición local. Si no se puede determinar,
    cae en US para no dejar al usuario sin resultados.
    """
    info = get_current_location(force_refresh=force_refresh)
    cc = str(info.get("country_code") or "").strip().upper()
    if len(cc) != 2:
        cc = country_code_from_name(info.get("location") or "") or "US"
    return {
        "code": cc,
        "name": country_name_from_code(cc),
        "city": (info.get("city") or "").strip(),
    }


# ---------------------------------------------------------------------------
#  Ubicación estructurada: país -> estado/provincia -> municipio -> dirección
# ---------------------------------------------------------------------------
#
# El campo único de texto libre obligaba al usuario a saber el formato exacto y
# cualquier error de tipeo terminaba en una geocodificación equivocada (o en
# ninguna). Con el flujo estructurado se elige el país de una lista cerrada y a
# partir de ahí las sugerencias de estado y municipio se piden ya filtradas por
# ese país, así que el resultado siempre es geocodificable.

# Etiqueta del nivel intermedio según el país. Es solo cosmético, pero llamarlo
# "Estado" en México y "Provincia" en Argentina hace que el formulario se sienta
# nativo en vez de traducido.
_ETIQUETA_ESTADO = {
    "AR": "Provincia", "ES": "Provincia", "PA": "Provincia", "CR": "Provincia",
    "EC": "Provincia", "PE": "Departamento", "CO": "Departamento",
    "BO": "Departamento", "PY": "Departamento", "UY": "Departamento",
    "NI": "Departamento", "HN": "Departamento", "SV": "Departamento",
    "GT": "Departamento", "MX": "Estado", "VE": "Estado", "BR": "Estado",
    "US": "Estado", "CA": "Provincia", "CL": "Región", "IT": "Región",
    "FR": "Región", "GB": "Condado", "DE": "Estado federado",
}
_ETIQUETA_ESTADO_DEFAULT = "Estado / Provincia / Región"

# Etiqueta del tercer nivel. En la mayoría de países hispanohablantes la
# división es el municipio; en otros, simplemente la ciudad.
_ETIQUETA_CIUDAD = {
    "CO": "Municipio", "MX": "Municipio", "ES": "Municipio", "VE": "Municipio",
    "BO": "Municipio", "GT": "Municipio", "HN": "Municipio", "SV": "Municipio",
    "NI": "Municipio", "CR": "Cantón", "PA": "Distrito", "BR": "Municipio",
    "CL": "Comuna", "AR": "Ciudad / Partido", "PE": "Distrito",
}
_ETIQUETA_CIUDAD_DEFAULT = "Ciudad / Municipio"

# Caché de sugerencias: el usuario teclea y borra varias veces sobre los mismos
# términos, y Nominatim pide no abusar de su servicio público.
_SUGERENCIAS_TTL = 30 * 60
_sugerencias_cache: dict[tuple, tuple[float, list]] = {}
_SUGERENCIAS_MAX = 200


def location_labels(country_code: str = "") -> dict:
    """Etiquetas del formulario para ese país (estado/municipio como se llamen allí)."""
    cc = str(country_code or "").strip().upper()
    return {
        "state": _ETIQUETA_ESTADO.get(cc, _ETIQUETA_ESTADO_DEFAULT),
        "city": _ETIQUETA_CIUDAD.get(cc, _ETIQUETA_CIUDAD_DEFAULT),
    }


def list_countries() -> list[dict]:
    """Países disponibles, ordenados por nombre en español.

    Sale de la misma tabla que usa el resto del módulo para resolver códigos
    ISO, así que lo que se elige en la lista es exactamente lo que después se
    sabe interpretar al leer la config.
    """
    paises = [
        {"code": cc, "name": nombre, **location_labels(cc)}
        for cc, nombre in _CC_TO_NAME.items()
    ]
    paises.sort(key=lambda p: _norm_txt(p["name"]))
    return paises


def _nominatim(endpoint: str, params: dict, timeout: int = 8):
    """Llamada a Nominatim con el User-Agent que exige su política de uso."""
    url = f"https://nominatim.openstreetmap.org/{endpoint}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "VIERNES/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def _photon(query: str, osm_tags: list[str], limit: int, timeout: int = 8) -> list[dict]:
    """Autocompletado de lugares con Photon (buscador OSM orientado a prefijos).

    Nominatim solo encuentra nombres COMPLETOS: con "Medell" no devuelve nada, y
    eso hacía inútiles las sugerencias mientras el usuario escribe. Photon está
    hecho para autocompletar, así que se usa como fuente principal y Nominatim
    queda como respaldo cuando el nombre ya está escrito entero.

    Devuelve la lista de `properties` de cada resultado (name, state, countrycode).
    """
    params = [("q", query), ("lang", "default"), ("limit", str(limit))]
    params += [("osm_tag", t) for t in osm_tags]
    url = "https://photon.komoot.io/api?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "VIERNES/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        datos = json.loads(resp.read().decode())
    return [f.get("properties") or {} for f in (datos.get("features") or [])]


def _cache_sugerencias(clave: tuple, calcular):
    """Memoiza sugerencias con TTL, para no golpear Nominatim en cada tecla."""
    ahora = time.time()
    hit = _sugerencias_cache.get(clave)
    if hit and (ahora - hit[0]) < _SUGERENCIAS_TTL:
        return hit[1]
    datos = calcular()
    if len(_sugerencias_cache) >= _SUGERENCIAS_MAX:
        _sugerencias_cache.clear()
    _sugerencias_cache[clave] = (ahora, datos)
    return datos


def _dedup(nombres: list[str], limite: int) -> list[str]:
    """Quita repetidos ignorando acentos y mayúsculas, conservando el orden."""
    vistos, salida = set(), []
    for n in nombres:
        n = (n or "").strip()
        clave = _norm_txt(n)
        if not clave or clave in vistos:
            continue
        vistos.add(clave)
        salida.append(n)
        if len(salida) >= limite:
            break
    return salida


def search_states(country_code: str, query: str = "", limit: int = 8) -> dict:
    """Sugerencias de estado/provincia/departamento dentro de un país.

    Devuelve {'ok', 'items': [nombre, ...]}. La búsqueda va acotada con
    `countrycodes`, así que nunca propone una provincia de otro país (el error
    más habitual del campo de texto libre: "Córdoba" existe en Argentina y en
    España).
    """
    cc = str(country_code or "").strip().upper()
    q = str(query or "").strip()
    if len(cc) != 2 or len(q) < 2:
        return {"ok": True, "items": []}

    def _buscar():
        nombres = []
        # Photon: acepta prefijos. El filtro por país se hace acá porque su API
        # no lo soporta, y aceptar resultados de otros países es justo el error
        # que este formulario viene a evitar.
        try:
            for p in _photon(q, ["place:state", "place:province", "place:region"],
                             max(limit * 4, 20)):
                if (p.get("countrycode") or "").upper() == cc:
                    nombres.append(p.get("name") or "")
        except Exception:
            pass
        # Respaldo: nombre ya escrito completo.
        if not nombres:
            try:
                datos = _nominatim("search", {
                    "q": q, "countrycodes": cc.lower(), "format": "json",
                    "addressdetails": "1", "accept-language": "es",
                    "featureType": "state", "limit": str(max(limit * 2, 10)),
                })
                for item in datos or []:
                    a = item.get("address") or {}
                    nombres.append(a.get("state") or a.get("region")
                                   or a.get("province")
                                   or (item.get("display_name") or "").split(",")[0])
            except Exception:
                pass
        return _dedup(nombres, limit)

    return {"ok": True, "items": _cache_sugerencias(("state", cc, _norm_txt(q)), _buscar)}


def search_cities(country_code: str, query: str = "", state: str = "", limit: int = 8) -> dict:
    """Sugerencias de municipio/ciudad, acotadas al país y al estado elegidos."""
    cc = str(country_code or "").strip().upper()
    q = str(query or "").strip()
    estado = str(state or "").strip()
    if len(cc) != 2 or len(q) < 2:
        return {"ok": True, "items": []}

    def _buscar():
        nombres = []
        try:
            crudos = _photon(
                q,
                ["place:city", "place:town", "place:municipality", "place:village"],
                max(limit * 5, 25),
            )
            # Del mismo país, y si ya eligió estado se priorizan los de ese
            # estado: en Colombia hay varios municipios con el mismo nombre en
            # departamentos distintos.
            delpais = [p for p in crudos if (p.get("countrycode") or "").upper() == cc]
            if estado:
                norm_estado = _norm_txt(estado)
                coincide = [p for p in delpais if _norm_txt(p.get("state") or "") == norm_estado]
                delpais = coincide + [p for p in delpais if p not in coincide]
            nombres = [p.get("name") or "" for p in delpais]
        except Exception:
            pass
        if not nombres:
            params = {
                "city": q, "country": country_name_from_code(cc), "format": "json",
                "addressdetails": "1", "accept-language": "es",
                "countrycodes": cc.lower(), "limit": str(max(limit * 2, 10)),
            }
            if estado:
                params["state"] = estado
            try:
                for item in _nominatim("search", params) or []:
                    a = item.get("address") or {}
                    nombres.append(
                        a.get("city") or a.get("town") or a.get("village")
                        or a.get("municipality") or a.get("county")
                        or (item.get("display_name") or "").split(",")[0]
                    )
            except Exception:
                pass
        return _dedup(nombres, limit)

    clave = ("city", cc, _norm_txt(estado), _norm_txt(q))
    return {"ok": True, "items": _cache_sugerencias(clave, _buscar)}


def compose_location(country: str = "", state: str = "", city: str = "",
                     address: str = "") -> str:
    """Arma el texto legible de la ubicación, de lo más específico a lo general.

    Mantiene el mismo formato "dirección, municipio, estado, país" que ya
    producían la detección por GPS y por IP, para que el clima, los mapas y las
    noticias sigan interpretándolo igual sin tocar nada.
    """
    partes = [str(p or "").strip() for p in (address, city, state, country)]
    return ", ".join(p for p in partes if p)


def geocode_structured(country: str = "", state: str = "", city: str = "",
                       address: str = "") -> dict | None:
    """Geocodifica una ubicación por campos separados (búsqueda estructurada).

    Es más fiable que mandar todo en un solo `q`: al indicarle a Nominatim qué
    es país, qué es estado y qué es calle, deja de confundir direcciones con
    nombres de lugares y de devolver resultados de otro país.
    """
    country = str(country or "").strip()
    if not country:
        return None
    params = {
        "country": country, "format": "json", "addressdetails": "1",
        "accept-language": "es", "limit": "1",
    }
    cc = country_code_from_name(country)
    if cc:
        params["countrycodes"] = cc.lower()
    if state:
        params["state"] = str(state).strip()
    if city:
        params["city"] = str(city).strip()
    if address:
        params["street"] = str(address).strip()

    # De lo más preciso a lo más general: si la dirección exacta no existe en
    # OSM (muy común fuera de las grandes ciudades) igual se resuelve el
    # municipio, y si el estado viene con un nombre que Nominatim no reconoce,
    # se resuelve por ciudad y país.
    #
    # Esto último era un agujero: la detección automática deja nombres como
    # "Valle del Cauca Department" (así lo devuelve el reverse geocoding en
    # inglés), y con ese valor en `state` la búsqueda estructurada no encuentra
    # NADA, ni siquiera con la ciudad correcta. Al no soltar nunca el estado,
    # toda la geocodificación fallaba y la ubicación quedaba sin coordenadas:
    # de ahí el "no pude determinar tu ubicación" en el panel de sismos.
    intentos = [params]

    def _sin(base: dict, *claves) -> dict:
        return {k: v for k, v in base.items() if k not in claves}

    if address:
        intentos.append(_sin(params, "street"))
    if state:
        # Sin el estado pero conservando la ciudad: es el caso más probable de
        # recuperación, porque la ciudad suele estar bien escrita.
        intentos.append(_sin(intentos[-1], "state"))
    if city:
        intentos.append(_sin(intentos[-1], "city"))
    # Último recurso: solo el país. Da coordenadas aproximadas, pero es mejor
    # que dejar al usuario sin ubicación.
    if len(intentos) > 1:
        intentos.append(_sin(params, "street", "state", "city"))

    for i, intento in enumerate(intentos):
        try:
            datos = _nominatim("search", intento)
        except Exception:
            continue
        if not datos:
            continue
        top = datos[0]
        a = top.get("address") or {}
        ciudad = (
            city or a.get("city") or a.get("town") or a.get("village")
            or a.get("municipality") or a.get("county") or ""
        )
        # Qué nivel de detalle se pudo resolver de verdad. Sirve para avisar al
        # usuario si su dirección exacta no se encontró y se cayó al municipio.
        if "street" in intento:
            nivel = "direccion"
        elif "city" in intento:
            nivel = "ciudad"
        elif "state" in intento:
            nivel = "estado"
        else:
            nivel = "pais"
        return {
            "location": compose_location(country, state, city, address),
            "display_name": top.get("display_name") or "",
            "city": str(ciudad).strip(),
            "lat": str(top.get("lat") or "").strip(),
            "lon": str(top.get("lon") or "").strip(),
            "country_code": (a.get("country_code") or cc or "").upper(),
            # Solo es preciso si se resolvió con TODO lo que dio el usuario.
            "precise": i == 0,
            "nivel": nivel,
        }
    return None


def set_structured_location(country: str = "", state: str = "", city: str = "",
                            address: str = "") -> dict:
    """Guarda la ubicación elegida en el formulario por niveles.

    Persiste los campos por separado (para repoblar el formulario) y además el
    texto compuesto en `user_location`, que es lo que ya consumen el clima, los
    mapas y las noticias.
    """
    country = str(country or "").strip()
    state = str(state or "").strip()
    city = str(city or "").strip()
    address = str(address or "").strip()

    if not country:
        return {"ok": False, "error": "Elegí un país."}

    texto = compose_location(country, state, city, address)
    geo = geocode_structured(country, state, city, address)

    cambios = {
        "user_country": country,
        "user_state": state,
        "user_address": address,
        "user_location": texto,
        "user_city": city,
        "user_coords_updated": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    if geo and geo.get("lat") and geo.get("lon"):
        cambios["user_lat"] = geo["lat"]
        cambios["user_lon"] = geo["lon"]
        # Coordenadas resueltas a partir de una elección explícita del usuario:
        # fiables, así que no se dejan pisar por la detección por IP.
        cambios["user_coords_precise"] = True
        cambios["user_city"] = city or geo.get("city") or ""
        cambios["user_country_code"] = geo.get("country_code") or country_code_from_name(country)
    else:
        # Sin coordenadas: se descartan las viejas en vez de arrastrarlas, que
        # era lo que hacía que el clima siguiera mostrando la ciudad anterior.
        cambios["user_lat"] = ""
        cambios["user_lon"] = ""
        cambios["user_coords_precise"] = False
        cambios["user_country_code"] = country_code_from_name(country)

    _write_cfg(cambios)
    invalidate_cache()
    return {
        "ok": True,
        "location": texto,
        "city": cambios.get("user_city", ""),
        "lat": cambios.get("user_lat", ""),
        "lon": cambios.get("user_lon", ""),
        "country_code": cambios.get("user_country_code", ""),
        "geocoded": bool(geo and geo.get("lat")),
        # Hasta qué nivel se pudo ubicar de verdad: la UI avisa si se quedó en
        # el país, porque con eso el clima y los sismos son poco útiles.
        "nivel": (geo or {}).get("nivel", ""),
        "display_name": (geo or {}).get("display_name", ""),
    }


def get_structured_location() -> dict:
    """Ubicación guardada en forma de campos, para repoblar el formulario.

    Si la ubicación se guardó antes de existir el formulario por niveles (o vino
    de la detección automática), se deduce lo que se pueda del texto para que el
    usuario no vea el formulario vacío teniendo una ubicación configurada.
    """
    cfg = _read_cfg()
    country = str(cfg.get("user_country") or "").strip()
    state = str(cfg.get("user_state") or "").strip()
    city = str(cfg.get("user_city") or "").strip()
    address = str(cfg.get("user_address") or "").strip()
    texto = str(cfg.get("user_location") or "").strip()

    if not country and texto:
        # Formato heredado "dirección, municipio, estado, país": el país es el
        # último trozo y la detección por IP añade el sufijo "(aprox. por IP)".
        limpio = texto.replace("(aprox. por IP)", "").strip(" ,")
        partes = [p.strip() for p in limpio.split(",") if p.strip()]
        cc = str(cfg.get("user_country_code") or "").strip().upper()
        if len(cc) == 2:
            country = country_name_from_code(cc)
        elif partes:
            cc = country_code_from_name(partes[-1])
            country = country_name_from_code(cc) if cc else partes[-1]
        if len(partes) >= 3 and not state:
            state = partes[-2]
        if not city and partes:
            city = _resolver_city(cfg, limpio)

    return {
        "ok": True,
        "country": country,
        "country_code": str(cfg.get("user_country_code") or "").strip().upper(),
        "state": state,
        "city": city,
        "address": address,
        "location": texto,
        "lat": str(cfg.get("user_lat") or "").strip(),
        "lon": str(cfg.get("user_lon") or "").strip(),
        "precise": bool(cfg.get("user_coords_precise")),
        # Las etiquetas van con nombre propio: usar 'state'/'city' aquí pisaba
        # los valores reales del usuario con el texto del formulario.
        "labels": location_labels(cfg.get("user_country_code") or ""),
    }


def clear_location() -> list[str]:
    """Borra TODA la ubicación guardada y devuelve las claves eliminadas.

    Se usa al restablecer VIERNES: si la ubicación sobrevive al borrado de
    credenciales, el asistente sigue dando el clima y las noticias del dueño
    anterior, que es justo lo que un restablecimiento debería evitar.
    """
    borradas = []
    try:
        cfg = _read_cfg()
        borradas = [k for k in _CAMPOS_UBICACION if k in cfg]
        if borradas:
            for k in borradas:
                cfg.pop(k, None)
            try:
                from config.paths import write_config
                write_config(cfg)
            except Exception:
                _api_config_path().write_text(
                    json.dumps(cfg, indent=4, ensure_ascii=False), encoding="utf-8"
                )
    except Exception:
        pass
    _sugerencias_cache.clear()
    invalidate_cache()
    return borradas


def set_manual_location(texto: str) -> dict:
    """Fija la ubicación del usuario a partir de un texto y la geocodifica.

    Resuelve el problema de "no me deja cambiar la ubicación": además de guardar
    el texto, recalcula coordenadas y país, e invalida la caché. Así el clima,
    los mapas y las noticias apuntan de inmediato al lugar nuevo en vez de
    seguir usando las coordenadas de la detección anterior.
    """
    texto = (texto or "").strip()
    if not texto:
        return {"ok": False, "error": "Ubicación vacía."}

    geo = geocode_text(texto)
    cambios = {"user_location": texto}
    if geo:
        if geo.get("lat") and geo.get("lon"):
            cambios["user_lat"] = geo["lat"]
            cambios["user_lon"] = geo["lon"]
            # Coordenadas de una ubicación escrita a mano: fiables, no vienen de IP.
            cambios["user_coords_precise"] = True
        cambios["user_city"] = geo.get("city") or _resolver_city({}, texto)
        if geo.get("country_code"):
            cambios["user_country_code"] = geo["country_code"]
    else:
        # Sin geocodificación: al menos deducir el país e invalidar las coords
        # viejas, para no mezclar el texto nuevo con coordenadas de otra ciudad.
        cc = country_code_from_name(texto)
        if cc:
            cambios["user_country_code"] = cc
        cambios["user_lat"] = ""
        cambios["user_lon"] = ""
        cambios["user_coords_precise"] = False

    cambios["user_coords_updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    _write_cfg(cambios)
    invalidate_cache()

    return {
        "ok": True,
        "location": texto,
        "lat": cambios.get("user_lat", ""),
        "lon": cambios.get("user_lon", ""),
        "country_code": cambios.get("user_country_code", ""),
        "geocoded": bool(geo),
    }


def invalidate_cache() -> None:
    """Limpia la caché en memoria (p.ej. tras guardar nuevas coordenadas GPS)."""
    _cache["ts"] = 0.0
    _cache["data"] = None
