"""clima_panel.py — Datos de clima enriquecidos para el panel visual.

Usa Open-Meteo (gratuito, sin API key) con las coordenadas del usuario para dar
temperatura, condición, humedad, viento, sensación térmica, máximas/mínimas y
pronóstico. Incluye recomendaciones generadas según las condiciones actuales.
"""
import json
import urllib.request
import urllib.parse
from datetime import datetime

_UA = "VIERNES/1.0"

# Mapa de códigos WMO (Open-Meteo) a condición legible + clave de animación/ícono.
# clave: (texto español, tipo de animación)
_WMO = {
    0:  ("Despejado", "soleado"),
    1:  ("Mayormente despejado", "soleado"),
    2:  ("Parcialmente nublado", "nube-sol"),
    3:  ("Nublado", "nublado"),
    45: ("Niebla", "niebla"),
    48: ("Niebla con escarcha", "niebla"),
    51: ("Llovizna ligera", "lluvia"),
    53: ("Llovizna moderada", "lluvia"),
    55: ("Llovizna intensa", "lluvia"),
    56: ("Llovizna helada", "lluvia"),
    57: ("Llovizna helada intensa", "lluvia"),
    61: ("Lluvia ligera", "lluvia"),
    63: ("Lluvia moderada", "lluvia"),
    65: ("Lluvia fuerte", "lluvia-fuerte"),
    66: ("Lluvia helada", "lluvia"),
    67: ("Lluvia helada fuerte", "lluvia-fuerte"),
    71: ("Nieve ligera", "nieve"),
    73: ("Nieve moderada", "nieve"),
    75: ("Nieve intensa", "nieve"),
    77: ("Granos de nieve", "nieve"),
    80: ("Chubascos ligeros", "lluvia"),
    81: ("Chubascos moderados", "lluvia"),
    82: ("Chubascos violentos", "lluvia-fuerte"),
    85: ("Chubascos de nieve", "nieve"),
    86: ("Chubascos de nieve intensos", "nieve"),
    95: ("Tormenta eléctrica", "tormenta"),
    96: ("Tormenta con granizo", "tormenta"),
    99: ("Tormenta con granizo fuerte", "tormenta"),
}

_DIAS_CORTO = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"]


def _condicion(code: int):
    return _WMO.get(int(code), ("Desconocido", "nube-sol"))


def _recomendaciones(temp, code, viento, humedad, uv, prob_lluvia, es_dia):
    """Genera recomendaciones tipo IA según las condiciones."""
    recs = []
    _, anim = _condicion(code)

    if anim in ("lluvia", "lluvia-fuerte", "tormenta"):
        recs.append("Lleva paraguas o impermeable, hay lluvia en el ambiente.")
    if anim == "tormenta":
        recs.append("Hay tormenta eléctrica: evita espacios abiertos y desconecta aparatos sensibles.")
    if prob_lluvia is not None and prob_lluvia >= 50 and anim not in ("lluvia", "lluvia-fuerte", "tormenta"):
        recs.append(f"Alta probabilidad de lluvia ({int(prob_lluvia)}%): mejor lleva paraguas por si acaso.")

    if temp is not None:
        if temp <= 8:
            recs.append("Hace bastante frío: abrígate bien con capas y evita salir sin chaqueta.")
        elif temp <= 15:
            recs.append("Ambiente fresco: una chaqueta ligera te vendrá bien.")
        elif temp >= 32:
            recs.append("Calor intenso: hidrátate con frecuencia y evita el sol del mediodía.")
        elif temp >= 27:
            recs.append("Hace calor: usa ropa ligera y mantente hidratado.")

    if uv is not None and uv >= 6 and es_dia:
        recs.append("Índice UV alto: aplica protector solar y usa gafas de sol.")
    if viento is not None and viento >= 35:
        recs.append("Viento fuerte: asegura objetos sueltos y conduce con precaución.")
    if humedad is not None and humedad >= 85 and (temp or 0) >= 25:
        recs.append("Humedad alta con calor: la sensación será más sofocante, busca lugares ventilados.")

    if anim in ("soleado",) and temp is not None and 18 <= temp <= 27:
        recs.append("Clima agradable: buen momento para actividades al aire libre.")

    if not recs:
        recs.append("Condiciones estables. Nada especial que tener en cuenta por ahora.")
    return recs[:4]


def obtener_clima(lat: str = "", lon: str = "", ciudad: str = "") -> dict:
    """Devuelve un dict enriquecido del clima actual + pronóstico para el panel."""
    # Resolver ubicación si no se dio.
    if not (lat and lon):
        try:
            from actions.geolocation import get_current_location
            info = get_current_location()
            lat = lat or info.get("lat", "")
            lon = lon or info.get("lon", "")
            ciudad = ciudad or info.get("location", "") or info.get("city", "")
        except Exception:
            pass
    if not (lat and lon):
        return {"ok": False, "error": "No pude determinar tu ubicación. Usa el botón para recalcularla."}

    try:
        params = urllib.parse.urlencode({
            "latitude": lat,
            "longitude": lon,
            "current": "temperature_2m,relative_humidity_2m,apparent_temperature,"
                       "is_day,precipitation,weather_code,wind_speed_10m,"
                       "wind_direction_10m,wind_gusts_10m,surface_pressure,cloud_cover",
            "hourly": "temperature_2m,precipitation_probability,uv_index,weather_code,"
                      "is_day,visibility,dew_point_2m",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                     "precipitation_probability_max,precipitation_sum,sunrise,sunset,"
                     "uv_index_max,wind_speed_10m_max",
            "timezone": "auto",
            "forecast_days": 7,
            "wind_speed_unit": "kmh",
        })
        url = f"https://api.open-meteo.com/v1/forecast?{params}"
        req = urllib.request.Request(url, headers={"User-Agent": _UA})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as e:
        return {"ok": False, "error": f"No pude obtener el clima: {e}"}

    cur = data.get("current", {})
    code = cur.get("weather_code", 0)
    texto, anim = _condicion(code)
    es_dia = bool(cur.get("is_day", 1))
    temp = cur.get("temperature_2m")
    sensacion = cur.get("apparent_temperature")
    humedad = cur.get("relative_humidity_2m")
    viento = cur.get("wind_speed_10m")
    viento_dir = cur.get("wind_direction_10m")
    rafagas = cur.get("wind_gusts_10m")
    presion = cur.get("surface_pressure")
    nubes = cur.get("cloud_cover")

    hourly = data.get("hourly", {}) or {}
    horas = hourly.get("time", []) or []

    def _h(clave, i):
        try:
            return (hourly.get(clave) or [])[i]
        except Exception:
            return None

    # Índice de la hora actual EN LA ZONA HORARIA DE LA UBICACIÓN. Antes se usaba
    # la hora del PC, y si el equipo y la ubicación no compartían zona horaria la
    # lluvia y el UV salían vacíos. `current.time` viene ya en la hora local del
    # lugar (timezone=auto), así que se redondea a la hora y se busca en el array.
    idx = -1
    try:
        t_local = str(cur.get("time") or "")[:13] + ":00"
        if t_local in horas:
            idx = horas.index(t_local)
        else:
            ahora_iso = datetime.now().strftime("%Y-%m-%dT%H:00")
            idx = horas.index(ahora_iso) if ahora_iso in horas else -1
    except Exception:
        idx = -1

    prob_lluvia = _h("precipitation_probability", idx) if idx >= 0 else None
    uv = _h("uv_index", idx) if idx >= 0 else None
    visibilidad = _h("visibility", idx) if idx >= 0 else None
    rocio = _h("dew_point_2m", idx) if idx >= 0 else None

    # Próximas 24 horas, para la franja horaria y la gráfica de temperatura.
    por_hora = []
    if idx >= 0:
        for i in range(idx, min(idx + 24, len(horas))):
            t = _h("temperature_2m", i)
            if t is None:
                continue
            c = _h("weather_code", i)
            _, a = _condicion(c if c is not None else 0)
            try:
                etiqueta = "Ahora" if i == idx else datetime.fromisoformat(horas[i]).strftime("%H:%M")
            except Exception:
                etiqueta = horas[i][-5:]
            por_hora.append({
                "hora": etiqueta,
                "temp": round(t),
                "anim": a,
                "es_dia": bool(_h("is_day", i) if _h("is_day", i) is not None else 1),
                "prob_lluvia": _h("precipitation_probability", i),
            })

    # Pronóstico diario.
    pronostico = []
    sol = {"amanecer": None, "atardecer": None}
    try:
        d = data.get("daily", {})
        fechas = d.get("time", [])

        def _d(clave, i):
            try:
                return (d.get(clave) or [])[i]
            except Exception:
                return None

        for i, f in enumerate(fechas):
            dt = datetime.fromisoformat(f)
            dtxt, danim = _condicion(d["weather_code"][i])
            pronostico.append({
                "dia": "Hoy" if i == 0 else ("Mañana" if i == 1 else _DIAS_CORTO[dt.weekday()]),
                "fecha": dt.strftime("%d/%m"),
                "max": round(d["temperature_2m_max"][i]),
                "min": round(d["temperature_2m_min"][i]),
                "cond": dtxt,
                "anim": danim,
                "prob_lluvia": _d("precipitation_probability_max", i),
                "lluvia_mm": _d("precipitation_sum", i),
                "uv_max": _d("uv_index_max", i),
                "viento_max": round(_d("wind_speed_10m_max", i)) if _d("wind_speed_10m_max", i) is not None else None,
            })
        for clave, nombre in (("sunrise", "amanecer"), ("sunset", "atardecer")):
            v = _d(clave, 0)
            if v:
                sol[nombre] = datetime.fromisoformat(v).strftime("%H:%M")
    except Exception:
        pass

    recs = _recomendaciones(temp, code, viento, humedad, uv, prob_lluvia, es_dia)
    hoy = pronostico[0] if pronostico else {}

    return {
        "ok": True,
        "ciudad": ciudad or "Tu ubicación",
        "temp": round(temp) if temp is not None else None,
        "sensacion": round(sensacion) if sensacion is not None else None,
        "condicion": texto,
        "anim": anim,
        "es_dia": es_dia,
        "humedad": humedad,
        "viento": round(viento) if viento is not None else None,
        "viento_dir": round(viento_dir) if viento_dir is not None else None,
        "viento_dir_txt": _rumbo(viento_dir),
        "rafagas": round(rafagas) if rafagas is not None else None,
        "presion": round(presion) if presion is not None else None,
        "nubes": nubes,
        "visibilidad_km": round(visibilidad / 1000, 1) if visibilidad is not None else None,
        "punto_rocio": round(rocio) if rocio is not None else None,
        "uv": round(uv) if uv is not None else None,
        "uv_txt": _uv_texto(uv),
        "prob_lluvia": prob_lluvia,
        "max_hoy": hoy.get("max"),
        "min_hoy": hoy.get("min"),
        "amanecer": sol["amanecer"],
        "atardecer": sol["atardecer"],
        "por_hora": por_hora,
        "pronostico": pronostico,
        "recomendaciones": recs,
        "zona_horaria": data.get("timezone_abbreviation") or data.get("timezone") or "",
        "hora_local": str(cur.get("time") or "")[11:16],
        "actualizado": datetime.now().strftime("%I:%M %p").lstrip("0"),
    }


_RUMBOS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
           "S", "SSO", "SO", "OSO", "O", "ONO", "NO", "NNO"]


def _rumbo(grados) -> str:
    """Grados meteorológicos (de dónde viene el viento) a punto cardinal en español."""
    if grados is None:
        return ""
    try:
        return _RUMBOS[int((float(grados) % 360) / 22.5 + 0.5) % 16]
    except Exception:
        return ""


def _uv_texto(uv) -> str:
    if uv is None:
        return ""
    if uv < 3:
        return "Bajo"
    if uv < 6:
        return "Moderado"
    if uv < 8:
        return "Alto"
    if uv < 11:
        return "Muy alto"
    return "Extremo"
