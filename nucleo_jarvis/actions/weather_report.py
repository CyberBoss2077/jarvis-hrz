"""weather_report.py — Clima por voz.

[V4] Antes el modelo estaba OBLIGADO a dar una ciudad (`city` requerido): inventaba una (p. ej. la de la memoria) y la
ubicación guardada en Configuración nunca se usaba. Además se consultaba wttr.in por el texto («Cali ciudad»),
tirando a la basura las coordenadas exactas. Ahora:
  - sin `city` (o si es la ciudad del usuario) -> coordenadas guardadas en Configuración + Open-Meteo (como el panel);
  - con otra ciudad -> se geocodifica con Open-Meteo y se consulta igual;
  - si Open-Meteo falla -> wttr.in como último recurso.
"""
import json
import unicodedata
import urllib.parse
import urllib.request

_UA = "JARVIS-HRZ/4 (clima)"


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFD", str(s or "").lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn").strip(" .,")


def _ubicacion_usuario() -> dict:
    try:
        from actions.geolocation import get_current_location
        return get_current_location() or {}
    except Exception:
        return {}


def _es_la_del_usuario(city: str, info: dict) -> bool:
    """«Cali», «mi ciudad», «aquí»… o el nombre que coincide con la ubicación guardada."""
    c = _norm(city)
    if not c or c in ("aqui", "aca", "mi ciudad", "mi ubicacion", "donde estoy", "casa", "mi casa", "local"):
        return True
    textos = [_norm(info.get("city")), _norm(info.get("location"))]
    return any(t and (c == t or c in [p.strip() for p in t.split(",")]) for t in textos)


def _geocodificar(city: str) -> tuple[str, str, str]:
    """Ciudad -> (lat, lon, nombre legible) con el geocodificador gratuito de Open-Meteo."""
    nombre = city.split(",")[0].strip()
    q = urllib.parse.urlencode({"name": nombre, "count": 1, "language": "es", "format": "json"})
    req = urllib.request.Request(f"https://geocoding-api.open-meteo.com/v1/search?{q}", headers={"User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=6) as r:
        res = (json.loads(r.read().decode("utf-8", "replace")).get("results") or [])
    if not res:
        return "", "", ""
    g = res[0]
    legible = ", ".join(p for p in (g.get("name"), g.get("admin1"), g.get("country")) if p)
    return str(g.get("latitude", "")), str(g.get("longitude", "")), legible


def _texto(d: dict) -> str:
    partes = [f"Clima actual en {d.get('ciudad')}: {d.get('condicion', '').lower()}, {d.get('temp')} °C"]
    if d.get("sensacion") is not None and d.get("sensacion") != d.get("temp"):
        partes.append(f"sensación de {d['sensacion']} °C")
    if d.get("humedad") is not None:
        partes.append(f"humedad {d['humedad']} %")
    if d.get("viento") is not None:
        partes.append(f"viento {d['viento']} km/h")
    if d.get("prob_lluvia") is not None:
        partes.append(f"probabilidad de lluvia {d['prob_lluvia']} %")
    txt = ", ".join(partes) + "."
    hoy = (d.get("pronostico") or [None])[0]
    if hoy:
        txt += f" Hoy: máxima {hoy['max']} °C, mínima {hoy['min']} °C."
    if len(d.get("pronostico") or []) > 1:
        m = d["pronostico"][1]
        txt += f" Mañana: {m['cond'].lower()}, {m['min']}–{m['max']} °C."
    return txt + " Responde breve con estos datos (temperatura primero), sin leer la lista."


def _wttr(city: str) -> str:
    q = urllib.parse.quote(city.split(",")[0].strip())
    req = urllib.request.Request(f"https://wttr.in/{q}?format=%C+%t+%h+%w&lang=es", headers={"User-Agent": "curl/8.0"})
    with urllib.request.urlopen(req, timeout=6) as r:
        data = r.read().decode("utf-8").strip()
    if data.startswith("<") or len(data) > 200:
        raise ValueError("respuesta no válida de wttr.in")
    return f"Clima actual en {city}: {data}"


def _mostrar(player, d: dict) -> None:
    """El clima en pantalla mientras VIERNES lo cuenta: en el teléfono si es el que se está usando; si no, la
    ventana del clima del PC (la misma del botón «Clima» del panel lateral)."""
    if player is None:
        return
    try:
        tarjeta = getattr(player, "tarjeta", None)
        en_telefono = bool(tarjeta("clima", d)) if callable(tarjeta) else False
        if not en_telefono and hasattr(player, "_eval_js"):
            import json
            player._eval_js("window.climaMostrar && window.climaMostrar(" + json.dumps(d, ensure_ascii=False) + ");")
    except Exception as e:
        try:
            player.write_log(f"[Clima] no pude mostrar el panel: {e}")
        except Exception:
            pass


def weather_action(parameters: dict, player=None) -> str:
    city = str((parameters or {}).get("city", "") or "").strip()
    info = _ubicacion_usuario()
    lat = lon = etiqueta = ""
    if _es_la_del_usuario(city, info):
        lat, lon = str(info.get("lat") or "").strip(), str(info.get("lon") or "").strip()
        etiqueta = (info.get("city") or city or "su ubicación").strip()
    else:
        try:
            lat, lon, etiqueta = _geocodificar(city)
        except Exception:
            pass
        etiqueta = etiqueta or city

    try:
        if not (lat and lon):
            raise ValueError("sin coordenadas")
        from actions.clima_panel import obtener_clima
        d = obtener_clima(lat, lon, etiqueta)
        if not d.get("ok"):
            raise ValueError(d.get("error") or "sin datos")
        report = _texto(d)
        _mostrar(player, d)
    except Exception as e:
        try:
            report = _wttr(etiqueta or city or "Cali")
        except Exception as e2:
            msg = f"No pude obtener el clima de {etiqueta or city}: {e} / {e2}"
            if player:
                player.write_log(f"[Clima] {msg}")
            return (f"[ERROR] No pude conectar con el servicio de clima para {etiqueta or city or 'su ubicación'}. "
                    "Díselo en una frase y ofrece buscarlo en la web.")
    if player:
        player.write_log(f"[Clima] {report}")
    return report
