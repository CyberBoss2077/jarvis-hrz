"""sismos_panel.py — Monitoreo de sismos en tiempo real según la ubicación del usuario.

Usa el servicio USGS (gratuito, sin API key) para traer los sismos recientes
alrededor de las coordenadas del usuario, calcula la distancia real a cada uno y
clasifica el nivel de alerta. Incluye un runner en segundo plano que avisa por
voz y con sonido cuando ocurre un sismo que supera el umbral configurado.

REGISTRO vs VOZ (son cosas distintas, a propósito):
  - El panel REGISTRA todos los sismos que reporta el servicio, sin filtrar por
    magnitud: así queda el historial completo de la zona a la vista.
  - La VOZ solo se dispara con los que superan `sismos_mag_voz`. Si no, VIERNES
    hablaría todo el día: en zonas sísmicas hay decenas de micro-sismos diarios
    que nadie siente.

Umbrales independientes:
  - VOZ CERCA:  magnitud mínima para avisar en voz alta dentro del radio.
  - VOZ MUNDO:  magnitud mínima para avisar de terremotos grandes en el mundo.

Configuración persistente en `config/api_keys.json`:
    sismos_alertas       (bool)  activar/desactivar los avisos por voz
    sismos_mag_voz       (float) magnitud mínima para avisar en voz alta
    sismos_radio_km      (int)   radio de vigilancia en km
    sismos_mag_global    (float) magnitud mínima para avisos mundiales (0 = off)
    sismos_sonido_todos  (bool)  sonido suave en los que no llegan al umbral

Los IDs ya avisados se guardan en `datos/sismos_alertados.json` para no repetir
el mismo aviso en cada revisión.
"""
import json
import math
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

_UA = "VIERNES/1.0"
_USGS = "https://earthquake.usgs.gov/fdsnws/event/1/query"
# El EMSC (centro sismológico euro-mediterráneo) recopila los catálogos de las
# redes nacionales, así que detecta muchos más sismos pequeños que el USGS fuera
# de Estados Unidos. Se consultan los dos y se fusionan.
_EMSC = "https://www.seismicportal.eu/fdsnws/event/1/query"

# Ventana para considerar que dos reportes son el MISMO sismo visto por dos
# redes distintas: cada una lo ubica con leve diferencia de hora y epicentro.
_DEDUP_SEGUNDOS = 90
_DEDUP_KM = 120.0
_DEDUP_MAG = 1.2

BASE_DIR = Path(__file__).resolve().parent.parent
DATOS_DIR = BASE_DIR / "datos"
ALERTADOS_PATH = DATOS_DIR / "sismos_alertados.json"

_lock = threading.Lock()

# Valores por defecto si el usuario no configuró nada.
DEF_ALERTAS = True
DEF_MAG_VOZ = 4.0
DEF_RADIO_KM = 500
DEF_MAG_GLOBAL = 7.0
DEF_SONIDO_TODOS = False

# El panel registra TODO: este es el piso técnico del servicio, no un filtro
# del usuario. Se manda a la API para que no recorte nada por magnitud.
MAG_REGISTRO = 0.1

# Cada cuánto revisa el runner (segundos). 45 s da sensación de tiempo real sin
# castigar a los servicios: los catálogos tardan de todos modos 1-3 min en
# publicar un sismo después de que ocurre.
_INTERVALO = 45

# FRESCURA: cuánto puede haber pasado desde que ocurrió el sismo para que
# VIERNES lo anuncie en voz alta. Es el filtro que decide si algo es NOTICIA o es
# HISTORIAL, y son dos cosas distintas:
#
#   · Noticia  -> se avisa en voz alta, interrumpiendo lo que el usuario esté
#                 haciendo, porque acaba de pasar y puede necesitar reaccionar.
#   · Historial-> se registra en el panel y punto. Está ahí para consultarlo.
#
# Antes esta ventana era de 6 horas (3 para los mundiales) y de ahí venía el
# problema: abrías VIERNES por la mañana y te anunciaba, con tono de urgencia y
# el texto "acaba de ocurrir", un sismo de la noche anterior. Para el usuario
# eso no es información, es ruido: ya pasó, no hay nada que hacer, y encima
# suena como si estuviera pasando ahora.
#
# 30 minutos es holgado para lo que tiene que cubrir: los catálogos publican
# 1-3 minutos después del evento, el runner revisa cada 45 s, y a veces una red
# corrige la magnitud de un evento un rato más tarde. Lo que ya no cubre es
# "estaba cerrado y al abrir me cuenta lo de anoche", que es justo lo que se
# quiere evitar.
_FRESCURA_MIN = 30
_FRESCURA_GLOBAL_MIN = 30

# Ventana que pide el vigilante de fondo a los catálogos. Es la frescura más un
# margen para las correcciones de magnitud y para los huecos entre pasadas.
#
# Antes pedía `dias=1` en cada pasada, cada 45 segundos: 24 horas de catálogo de
# DOS redes, todas las magnitudes, hasta 500 eventos, y todos normalizados con su
# cálculo de distancia... para poder usar únicamente los de la última media hora.
# Es el mismo trabajo que hacía falta, multiplicado por cincuenta.
_VENTANA_VIGILANCIA_MIN = max(_FRESCURA_MIN, _FRESCURA_GLOBAL_MIN) + 60

# Registro detallado del vigilante. Apagado: lo que se imprimía era una línea por
# cada sismo ANTIGUO descartado, o sea la descripción de algo que no iba a pasar.
# Se enciende con "sismos_debug": true en config/api_keys.json cuando haga falta
# depurar por qué no avisó de algo.
def _debug_activo() -> bool:
    try:
        from config.paths import read_config
        return bool((read_config() or {}).get("sismos_debug", False))
    except Exception:
        return False


_DEBUG_SISMOS = _debug_activo()

# Direcciones cardinales del USGS -> español.
_DIRS = {
    "N": "al norte", "S": "al sur", "E": "al este", "W": "al oeste",
    "NE": "al noreste", "NW": "al noroeste", "SE": "al sureste", "SW": "al suroeste",
    "NNE": "al nornoreste", "ENE": "al estenoreste", "ESE": "al estesureste",
    "SSE": "al sursureste", "SSW": "al sursuroeste", "WSW": "al oestesuroeste",
    "WNW": "al oestenoroeste", "NNW": "al nornoroeste",
}

# El USGS a veces escribe la dirección con palabras en vez de abreviarla.
_DIRS_PALABRA = {
    "north": "al norte", "south": "al sur", "east": "al este", "west": "al oeste",
    "northeast": "al noreste", "northwest": "al noroeste",
    "southeast": "al sureste", "southwest": "al suroeste",
}

# Países y regiones que más aparecen en los reportes, para no dejar spanglish.
_PAISES = {
    "Colombia": "Colombia", "Philippines": "Filipinas", "Japan": "Japón",
    "Chile": "Chile", "Peru": "Perú", "Mexico": "México", "Ecuador": "Ecuador",
    "Indonesia": "Indonesia", "Turkey": "Turquía", "Greece": "Grecia",
    "Italy": "Italia", "Iran": "Irán", "United States": "Estados Unidos",
    "New Zealand": "Nueva Zelanda", "Papua New Guinea": "Papúa Nueva Guinea",
    "Russia": "Rusia", "China": "China", "India": "India", "Nepal": "Nepal",
    "Argentina": "Argentina", "Bolivia": "Bolivia", "Venezuela": "Venezuela",
    "Panama": "Panamá", "Costa Rica": "Costa Rica", "Nicaragua": "Nicaragua",
    "Guatemala": "Guatemala", "El Salvador": "El Salvador", "Honduras": "Honduras",
    "Puerto Rico": "Puerto Rico", "Dominican Republic": "República Dominicana",
    "Haiti": "Haití", "Cuba": "Cuba", "Jamaica": "Jamaica", "Taiwan": "Taiwán",
    "Afghanistan": "Afganistán", "Pakistan": "Pakistán", "Morocco": "Marruecos",
    "Algeria": "Argelia", "Spain": "España", "Portugal": "Portugal",
    "France": "Francia", "Croatia": "Croacia", "Romania": "Rumanía",
}


# ══════════════════════════════════════════════════════════════════════
#  Configuración
# ══════════════════════════════════════════════════════════════════════

def _leer_cfg() -> dict:
    try:
        from config.paths import read_config
        return read_config() or {}
    except Exception:
        return {}


def obtener_config() -> dict:
    """Devuelve la configuración de alertas sísmicas, con valores por defecto."""
    cfg = _leer_cfg()

    def _num(clave, defecto):
        try:
            v = cfg.get(clave, None)
            return defecto if v is None or v == "" else float(v)
        except Exception:
            return defecto

    activas = cfg.get("sismos_alertas", None)
    # Compatibilidad: la versión anterior guardaba el umbral como
    # `sismos_mag_minima` y servía para filtrar el panel. Ahora es el umbral de
    # voz, así que se reutiliza el valor que el usuario ya había elegido y se
    # persiste con el nombre nuevo para no arrastrar la clave vieja.
    mag_voz = cfg.get("sismos_mag_voz", None)
    if mag_voz is None or mag_voz == "":
        mag_voz = _num("sismos_mag_minima", DEF_MAG_VOZ)
        try:
            from config.paths import update_config
            update_config({"sismos_mag_voz": mag_voz})
        except Exception:
            pass
    else:
        try:
            mag_voz = float(mag_voz)
        except Exception:
            mag_voz = DEF_MAG_VOZ

    todos = cfg.get("sismos_sonido_todos", None)
    return {
        "alertas": DEF_ALERTAS if activas is None else bool(activas),
        "mag_voz": round(float(mag_voz), 1),
        "radio_km": int(_num("sismos_radio_km", DEF_RADIO_KM)),
        "mag_global": round(_num("sismos_mag_global", DEF_MAG_GLOBAL), 1),
        "sonido_todos": DEF_SONIDO_TODOS if todos is None else bool(todos),
    }


def guardar_config(alertas=None, mag_voz=None, radio_km=None, mag_global=None,
                   sonido_todos=None) -> dict:
    """Actualiza solo lo que se pase y devuelve la configuración resultante."""
    cambios = {}
    if alertas is not None:
        cambios["sismos_alertas"] = bool(alertas)
    if mag_voz is not None:
        cambios["sismos_mag_voz"] = max(1.0, min(10.0, float(mag_voz)))
    if radio_km is not None:
        cambios["sismos_radio_km"] = max(50, min(20000, int(radio_km)))
    if mag_global is not None:
        # 0 desactiva los avisos mundiales.
        g = float(mag_global)
        cambios["sismos_mag_global"] = 0.0 if g <= 0 else max(4.0, min(10.0, g))
    if sonido_todos is not None:
        cambios["sismos_sonido_todos"] = bool(sonido_todos)
    if cambios:
        try:
            from config.paths import update_config
            update_config(cambios)
        except Exception:
            pass
    return obtener_config()


# ══════════════════════════════════════════════════════════════════════
#  Utilidades
# ══════════════════════════════════════════════════════════════════════

def _distancia_km(lat1, lon1, lat2, lon2) -> float:
    """Distancia en km entre dos puntos (haversine)."""
    try:
        r = 6371.0
        p1, p2 = math.radians(float(lat1)), math.radians(float(lat2))
        dp = p2 - p1
        dl = math.radians(float(lon2) - float(lon1))
        a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
        return round(2 * r * math.asin(math.sqrt(a)), 1)
    except Exception:
        return -1.0


def _traducir_zona(txt: str) -> str:
    """Traduce el nombre de la zona sin romper los nombres propios.

    Solo se cambia el país final (si está en la tabla) y los sustantivos
    genéricos del final ('Islands region' -> 'región de las Islas'). El resto
    del topónimo se deja tal cual: 'South Sandwich' es un nombre propio y
    traducirlo palabra por palabra daría un resultado peor que dejarlo.
    """
    t = (txt or "").strip()
    if not t:
        return t

    # Artículo inglés al inicio: sobra en español.
    if t.lower().startswith("the "):
        t = t[4:]

    # País al final (respetando el nombre propio que lo precede).
    for en, es in _PAISES.items():
        if t.lower().endswith(en.lower()) and en.lower() != es.lower():
            return t[: len(t) - len(en)] + es

    # Sufijos genéricos: en español el sustantivo va DELANTE del nombre propio
    # ("Kermadec Islands" -> "islas Kermadec"). Del más largo al más corto para
    # no cortar de más.
    for en, es in (
        (" Islands region", "región de las islas"),
        (" Island region", "región de la isla"),
        (" Islands", "islas"),
        (" Island", "isla"),
        (" Ridge", "dorsal"),
        (" Rise", "dorsal"),
        (" region", "región de"),
    ):
        if t.lower().endswith(en.lower()):
            nombre = t[: len(t) - len(en)].strip()
            return f"{es} {nombre}" if nombre else es
    return t


def _traducir_lugar(place: str) -> str:
    """Pasa el texto del USGS ('12 km SSW of Cali, Colombia') a algo legible en español."""
    txt = (place or "").strip()
    if not txt:
        return "Ubicación desconocida"

    # "Off the coast of X" / "off the east coast of X": frase hecha del USGS.
    bajo = txt.lower()
    if bajo.startswith("off ") and " coast of " in bajo:
        destino = txt[bajo.index(" coast of ") + len(" coast of "):]
        return f"frente a la costa de {_traducir_zona(destino)}"

    partes = txt.split(" of ", 1)
    if len(partes) == 2:
        izq, der = partes[0].strip(), partes[1].strip()
        tokens = izq.split()
        if tokens:
            # La dirección puede venir abreviada ("SSW") o en palabra ("south").
            dir_txt = _DIRS.get(tokens[-1].upper()) or _DIRS_PALABRA.get(tokens[-1].lower())
            if dir_txt:
                dist = " ".join(tokens[:-1]).strip()
                zona = _traducir_zona(der)
                return f"{dist} {dir_txt} de {zona}" if dist else f"{dir_txt} de {zona}"
    return _traducir_zona(txt)


def _hace_texto(dt: datetime, ahora: datetime) -> str:
    seg = max(0, int((ahora - dt).total_seconds()))
    if seg < 60:
        return "hace instantes"
    mins = seg // 60
    if mins < 60:
        return f"hace {mins} min"
    horas = mins // 60
    if horas < 24:
        return f"hace {horas} h"
    dias = horas // 24
    return "hace 1 día" if dias == 1 else f"hace {dias} días"


def _nivel(mag: float, distancia_km: float) -> tuple:
    """Nivel de alerta (clave, etiqueta) según magnitud y cercanía."""
    if mag >= 7.0:
        return ("roja", "Fuerte")
    if mag >= 6.0:
        return ("naranja", "Considerable")
    if mag >= 5.0:
        return ("amarilla", "Moderado")
    if mag >= 4.0 and 0 <= distancia_km <= 150:
        return ("amarilla", "Moderado")
    return ("verde", "Leve")


def _sensible(mag: float, distancia_km: float) -> bool:
    """Estimación simple de si el sismo pudo sentirse en la ubicación del usuario."""
    if mag is None or distancia_km is None or distancia_km < 0:
        return False
    # Radio aproximado de percepción: crece con la magnitud.
    return distancia_km <= max(30.0, (mag ** 3) * 1.6)


def _recomendaciones(sismos: list, cfg: dict) -> list:
    """Consejos según lo que esté pasando alrededor del usuario."""
    recs = []
    if not sismos:
        recs.append("Sin sismos registrados en tu zona en este período. Todo tranquilo.")
        recs.append(f"Vigilando {cfg['radio_km']} km a la redonda. Te avisaré en voz alta "
                    f"desde magnitud {cfg['mag_voz']}.")
        return recs

    fuertes = [s for s in sismos if (s.get("magnitud") or 0) >= 6.0]
    cercanos = [s for s in sismos if 0 <= (s.get("distancia_km") or -1) <= 100]
    sentidos = [s for s in sismos if s.get("sensible")]

    if fuertes:
        recs.append("Hubo un sismo fuerte cerca: revisá grietas en paredes y evitá estructuras dañadas.")
    if cercanos:
        recs.append("Movimientos a menos de 100 km: tené listo tu kit de emergencia y una salida despejada.")
    if sentidos:
        recs.append("Alguno pudo sentirse en tu zona. Si hubo replicas, alejate de ventanas y objetos altos.")
    if len(sismos) >= 10:
        recs.append("Actividad sísmica seguida en la región: mantené el celular cargado y a mano.")
    micro = [s for s in sismos if (s.get("magnitud") or 0) < 3.0]
    if len(micro) >= 5 and not fuertes:
        recs.append(f"{len(micro)} micro-sismos registrados: normales en zona sísmica, "
                    "no se sienten y no requieren acción.")
    if not recs:
        recs.append("Actividad leve y lejana. Nada que requiera acción por ahora.")
    return recs[:4]


# ══════════════════════════════════════════════════════════════════════
#  Consulta a la API del USGS
# ══════════════════════════════════════════════════════════════════════

def _consultar_usgs(params: dict) -> dict:
    url = f"{_USGS}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _consultar_emsc(lat, lon, radio_km: float, desde: str, mag_min: float,
                    limite: int = 500) -> list:
    """Consulta el EMSC y devuelve sus features en formato GeoJSON-like.

    El EMSC usa nombres de parámetro distintos al USGS (`lat`/`lon`/`maxradius`
    en GRADOS y `minmag`), y su respuesta trae los datos en propiedades planas,
    así que se adapta a la misma forma que el USGS para reutilizar el normalizador.
    """
    params = {
        "format": "json",
        "lat": lat,
        "lon": lon,
        # El EMSC espera el radio en grados: ~111 km por grado.
        "maxradius": round(max(0.5, min(180.0, float(radio_km) / 111.0)), 3),
        "minmag": max(0.0, float(mag_min)),
        "start": desde,
        "limit": int(limite),
    }
    url = f"{_EMSC}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8", "replace"))

    features = []
    for f in data.get("features") or []:
        p = f.get("properties") or {}
        # `time` viene ISO (2026-08-13T14:42:32.192Z); el normalizador espera ms.
        ms = 0
        try:
            iso = str(p.get("time") or "").replace("Z", "+00:00")
            ms = int(datetime.fromisoformat(iso).timestamp() * 1000)
        except Exception:
            pass
        region = p.get("flynn_region") or ""
        features.append({
            "id": f"emsc:{p.get('unid') or p.get('source_id') or ''}",
            "properties": {
                "mag": p.get("mag"),
                "place": _region_legible(region),
                "time": ms,
                "tsunami": 0,
                "url": f"https://www.seismicportal.eu/eventdetails.html?unid={p.get('unid', '')}",
            },
            "geometry": {
                "coordinates": [p.get("lon"), p.get("lat"), p.get("depth")],
            },
        })
    return features


def _region_legible(region: str) -> str:
    """El EMSC da la zona en mayúsculas ('COLOMBIA-ECUADOR BORDER REGION').

    Se pasa a un texto natural en español, ya listo para mostrar y para leer en
    voz alta. No pasa por `_traducir_lugar` porque su formato es distinto al
    del USGS.
    """
    r = (region or "").strip()
    if not r:
        return "Ubicación desconocida"
    if r.isupper():
        r = r.title()

    # "Colombia-Ecuador Border Region" -> "frontera Colombia - Ecuador".
    bajo = r.lower()
    for sufijo in (" border region", " border"):
        if bajo.endswith(sufijo):
            nucleo = r[: len(r) - len(sufijo)].strip()
            partes = [_PAISES.get(p.strip(), p.strip()) for p in nucleo.split("-")]
            return "frontera " + " - ".join(partes)

    if bajo.endswith(" region"):
        nucleo = r[: -len(" region")].strip()
        return f"región de {_PAISES.get(nucleo, nucleo)}"

    if bajo.startswith("near coast of "):
        z = r[len("near coast of "):].strip()
        return f"cerca de la costa de {_PAISES.get(z, z)}"
    if bajo.startswith("off coast of "):
        z = r[len("off coast of "):].strip()
        return f"frente a la costa de {_PAISES.get(z, z)}"

    # Modificadores geográficos al inicio: "Southern Peru" -> "sur de Perú".
    for en, es in (("northern ", "norte de"), ("southern ", "sur de"),
                   ("eastern ", "este de"), ("western ", "oeste de"),
                   ("central ", "centro de"), ("north of ", "al norte de"),
                   ("south of ", "al sur de")):
        if bajo.startswith(en):
            z = r[len(en):].strip()
            return f"{es} {_PAISES.get(z, z)}"

    return _PAISES.get(r, r)


def _fusionar(listas: list) -> list:
    """Une los reportes de varias redes descartando los duplicados.

    Un mismo sismo suele estar en los dos catálogos con hora y epicentro algo
    distintos, así que no sirve comparar IDs. Se consideran el mismo evento si
    ocurrieron casi a la vez, cerca y con magnitud parecida. Se conserva el
    primero (las listas llegan ordenadas por prioridad de fuente).
    """
    fusionados = []
    for grupo in listas:
        for s in grupo:
            dup = False
            for ya in fusionados:
                try:
                    dt_a = datetime.fromisoformat(s["iso"])
                    dt_b = datetime.fromisoformat(ya["iso"])
                    if abs((dt_a - dt_b).total_seconds()) > _DEDUP_SEGUNDOS:
                        continue
                except Exception:
                    continue
                if s.get("lat") is None or ya.get("lat") is None:
                    continue
                if _distancia_km(s["lat"], s["lon"], ya["lat"], ya["lon"]) > _DEDUP_KM:
                    continue
                ma, mb = s.get("magnitud"), ya.get("magnitud")
                if ma is not None and mb is not None and abs(ma - mb) > _DEDUP_MAG:
                    continue
                dup = True
                # Si el duplicado aporta más detalle en el lugar, se aprovecha:
                # el USGS describe "12 km al sur de X", el EMSC solo la región.
                if len(str(s.get("lugar") or "")) > len(str(ya.get("lugar") or "")):
                    ya["lugar"] = s["lugar"]
                break
            if not dup:
                fusionados.append(s)
    return fusionados


def _normalizar(feature: dict, lat_user, lon_user, ahora: datetime) -> dict | None:
    """Convierte un feature GeoJSON del USGS al formato que usa el panel."""
    props = feature.get("properties") or {}
    coords = (feature.get("geometry") or {}).get("coordinates") or [None, None, None]
    mag = props.get("mag")
    if mag is None:
        return None

    lon, lat = coords[0], coords[1]
    prof = coords[2] if len(coords) > 2 else None

    # Hora de ORIGEN del evento. Si no se puede determinar, se usa "ahora" para
    # que el panel pueda mostrar algo, pero se marca como NO FIABLE.
    #
    # Esa distinción importa: sin ella, un evento al que le falta el timestamp
    # (pasa con algún catálogo nacional) quedaba fechado en este instante y se
    # colaba por el filtro de frescura como si acabara de ocurrir, aunque fuera
    # de hace días. Es el único camino por el que un sismo viejo podía llegar a
    # anunciarse en voz alta, y no dejaba ni rastro en el log.
    hora_fiable = True
    try:
        ms = props.get("time")
        if not ms:
            raise ValueError("el evento no trae hora de origen")
        dt = datetime.fromtimestamp(float(ms) / 1000, tz=timezone.utc).astimezone()
    except Exception:
        dt = ahora
        hora_fiable = False

    dist = -1.0
    if lat is not None and lon is not None and lat_user and lon_user:
        dist = _distancia_km(lat_user, lon_user, lat, lon)

    mag = round(float(mag), 1)
    nivel, etiqueta = _nivel(mag, dist)

    return {
        "id": feature.get("id") or props.get("code") or "",
        "magnitud": mag,
        "profundidad_km": round(float(prof), 1) if prof is not None else None,
        "lugar": _traducir_lugar(props.get("place")),
        "lat": lat,
        "lon": lon,
        "distancia_km": dist if dist >= 0 else None,
        "hora": dt.strftime("%I:%M %p").lstrip("0"),
        "fecha": dt.strftime("%d/%m/%Y"),
        "iso": dt.isoformat(),
        "hora_fiable": hora_fiable,
        "hace": _hace_texto(dt, ahora),
        "nivel": nivel,
        "etiqueta": etiqueta,
        "sensible": _sensible(mag, dist),
        "tsunami": bool(props.get("tsunami")),
        "url": props.get("url") or "",
    }


def obtener_sismos(dias: int = 7, mag_minima: float = None, radio_km: int = None,
                   lat: str = "", lon: str = "", minutos: int = 0) -> dict:
    """Devuelve los sismos recientes cerca del usuario, listos para el panel.

    Por defecto trae TODAS las magnitudes: el panel es un registro completo.
    `mag_minima` solo se usa cuando alguien pide expresamente filtrar.

    `minutos` acota la ventana a algo mucho más corto que un día. Lo usa el
    vigilante de fondo, que solo puede anunciar lo ocurrido en la última media
    hora: pedir 24 h de catálogo cada 45 s era traerse (y normalizar, con su
    cálculo de distancia por evento) unas cincuenta veces más datos de los que
    puede usar. El panel sigue pidiendo días, que para eso es un historial.
    """
    cfg = obtener_config()
    mag_min = MAG_REGISTRO if mag_minima is None else float(mag_minima)
    radio = cfg["radio_km"] if radio_km is None else int(radio_km)

    ciudad = ""
    if not (lat and lon):
        try:
            from actions.geolocation import get_current_location
            info = get_current_location()
            lat = lat or info.get("lat", "")
            lon = lon or info.get("lon", "")
            ciudad = info.get("location", "") or info.get("city", "")
        except Exception:
            pass
    if not (lat and lon):
        return {"ok": False, "error": "No pude determinar tu ubicación. Usá el botón para recalcularla."}

    ahora = datetime.now().astimezone()
    if minutos and int(minutos) > 0:
        _atras = timedelta(minutes=int(minutos))
    else:
        _atras = timedelta(days=max(1, int(dias)))
    desde = (ahora - _atras).strftime("%Y-%m-%dT%H:%M:%S")

    # Se consultan las dos redes en paralelo. Fuera de EE.UU. el USGS solo
    # publica los sismos medianos y grandes, mientras el EMSC recoge los
    # catálogos nacionales y baja mucho más en magnitud. Con una sola fuente se
    # perdían la mayoría de los eventos locales.
    de_usgs, de_emsc, fallos = [], [], []

    def _cargar_usgs():
        try:
            data = _consultar_usgs({
                "format": "geojson",
                "latitude": lat,
                "longitude": lon,
                # El USGS espera el radio en kilómetros con maxradiuskm.
                "maxradiuskm": max(50, min(20001, radio)),
                "minmagnitude": max(0.0, mag_min),
                "starttime": desde,
                "orderby": "time",
                "limit": 500,
            })
            for f in data.get("features") or []:
                s = _normalizar(f, lat, lon, ahora)
                if s:
                    s["fuente"] = "USGS"
                    de_usgs.append(s)
        except Exception as e:
            fallos.append(f"USGS: {e}")

    def _cargar_emsc():
        try:
            for f in _consultar_emsc(lat, lon, radio, desde, mag_min):
                s = _normalizar(f, lat, lon, ahora)
                if s:
                    s["fuente"] = "EMSC"
                    de_emsc.append(s)
        except Exception as e:
            fallos.append(f"EMSC: {e}")

    hilos = [threading.Thread(target=_cargar_usgs, daemon=True),
             threading.Thread(target=_cargar_emsc, daemon=True)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join(timeout=25)

    if not de_usgs and not de_emsc and fallos:
        return {"ok": False, "error": f"No pude consultar los sismos ({'; '.join(fallos)})"}

    # El USGS va primero porque describe mejor el lugar ("12 km al sur de X"),
    # y de la fusión se queda con esa descripción cuando hay duplicado.
    sismos = _fusionar([de_usgs, de_emsc])

    for s in sismos:
        # Marca si este sismo habría disparado un aviso por voz. Sirve para
        # que el panel distinga de un vistazo lo que "suena" de lo que solo
        # queda registrado.
        s["notificable"] = (s.get("magnitud") or 0) >= cfg["mag_voz"]

    # El más reciente primero.
    sismos.sort(key=lambda s: s.get("iso") or "", reverse=True)

    mayor = max(sismos, key=lambda s: s.get("magnitud") or 0) if sismos else None

    # Últimas 24 h por la hora de origen real, no adivinando por el texto «hace…».
    def _en_24h(s):
        try:
            return (ahora - datetime.fromisoformat(s.get("iso") or "")) <= timedelta(hours=24)
        except Exception:
            return False
    ultimas24 = [s for s in sismos if _en_24h(s)]
    notificables = [s for s in sismos if s.get("notificable")]

    if not sismos:
        resumen = f"Sin sismos registrados en {radio} km durante los últimos {dias} días."
    else:
        n = len(sismos)
        palabra = "sismo" if n == 1 else "sismos"
        resumen = f"{n} {palabra} registrados en {radio} km durante los últimos {dias} días."
        if mayor:
            resumen += f" El mayor fue de magnitud {mayor['magnitud']} ({mayor['lugar']})."
        # Aclarar por qué no los escuchó todos: el registro es completo, la voz no.
        silenciosos = n - len(notificables)
        if silenciosos > 0:
            resumen += (f" {silenciosos} por debajo de tu umbral de voz "
                        f"(M {cfg['mag_voz']}), registrados sin avisar.")

    return {
        "ok": True,
        "ciudad": ciudad or "Tu ubicación",
        "lat": lat,
        "lon": lon,
        "sismos": sismos[:80],
        "total": len(sismos),
        "ultimas_24h": len(ultimas24),
        "notificables": len(notificables),
        "fuentes": ("USGS + EMSC" if de_usgs and de_emsc
                    else ("USGS" if de_usgs else ("EMSC" if de_emsc else "—"))),
        "mayor_magnitud": mayor["magnitud"] if mayor else None,
        "mayor_nivel": mayor["nivel"] if mayor else "verde",
        "mayor_lugar": mayor["lugar"] if mayor else "",
        "mayor_hace": mayor["hace"] if mayor else "",
        "mas_cercano_km": min((s["distancia_km"] for s in sismos if s.get("distancia_km") is not None), default=None),
        "vigilancia": estado_vigilancia(),
        "resumen": resumen,
        "recomendaciones": _recomendaciones(sismos, cfg),
        "config": cfg,
        "dias": int(dias),
        "actualizado": ahora.strftime("%I:%M %p").lstrip("0"),
    }


def sismos_globales(dias: int = 3, mag_minima: float = 6.0,
                    minutos: int = 0) -> dict:
    """Terremotos grandes en cualquier parte del mundo.

    `minutos` acota la ventana igual que en `obtener_sismos`: el vigilante solo
    puede anunciar lo reciente, así que no tiene sentido traerle días enteros.
    """
    ahora = datetime.now().astimezone()
    if minutos and int(minutos) > 0:
        _atras = timedelta(minutes=int(minutos))
    else:
        _atras = timedelta(days=max(1, int(dias)))
    desde = (ahora - _atras).strftime("%Y-%m-%dT%H:%M:%S")
    lat = lon = ""
    try:
        from actions.geolocation import get_current_location
        info = get_current_location()
        lat, lon = info.get("lat", ""), info.get("lon", "")
    except Exception:
        pass
    try:
        data = _consultar_usgs({
            "format": "geojson",
            "minmagnitude": max(4.0, float(mag_minima)),
            "starttime": desde,
            "orderby": "magnitude",
            "limit": 30,
        })
    except Exception as e:
        return {"ok": False, "error": f"No pude consultar los sismos mundiales: {e}"}

    sismos = []
    for f in data.get("features") or []:
        s = _normalizar(f, lat, lon, ahora)
        if s:
            sismos.append(s)
    return {"ok": True, "sismos": sismos, "total": len(sismos),
            "actualizado": ahora.strftime("%I:%M %p").lstrip("0")}


# ══════════════════════════════════════════════════════════════════════
#  Historial de avisos (para no repetir el mismo sismo)
# ══════════════════════════════════════════════════════════════════════

def _cargar_alertados() -> dict:
    try:
        with _lock:
            if not ALERTADOS_PATH.exists():
                return {}
            return json.loads(ALERTADOS_PATH.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def _guardar_alertados(datos: dict) -> None:
    try:
        with _lock:
            DATOS_DIR.mkdir(parents=True, exist_ok=True)
            # Conservar solo lo de los últimos 15 días: el archivo no debe crecer sin fin.
            limite = (datetime.now() - timedelta(days=15)).isoformat()
            recorte = {k: v for k, v in datos.items() if str(v) >= limite}
            ALERTADOS_PATH.write_text(
                json.dumps(recorte, indent=2, ensure_ascii=False), encoding="utf-8"
            )
    except Exception:
        pass


# ══════════════════════════════════════════════════════════════════════
#  Runner en segundo plano
# ══════════════════════════════════════════════════════════════════════

_runner_started = False
# El hilo no se puede matar, así que «apagar la vigilancia» desde el panel lo
# deja en pausa: sigue vivo pero no consulta los catálogos.
_runner_pausado = False
_ultima_revision = None      # datetime de la última pasada completada
_ultimo_error = ""           # texto del último fallo de la pasada (vacío si fue bien)


def pausar_runner(pausado: bool) -> None:
    global _runner_pausado
    _runner_pausado = bool(pausado)


def estado_vigilancia() -> dict:
    """Lo que el panel necesita para decir si la vigilancia en tiempo real funciona."""
    return {
        "activa": bool(_runner_started and not _runner_pausado),
        "iniciada": bool(_runner_started),
        "pausada": bool(_runner_pausado),
        "intervalo_s": _INTERVALO,
        "frescura_min": _FRESCURA_MIN,
        "ultima_revision": (_ultima_revision.strftime("%I:%M:%S %p").lstrip("0")
                            if _ultima_revision else ""),
        "error": _ultimo_error,
    }


def _frescura(s: dict, ventana_min: int) -> tuple[bool, str]:
    """¿Este sismo es noticia ahora mismo, o ya es historial?

    Devuelve (avisar, motivo). El motivo se usa para el log cuando se decide NO
    avisar: si el usuario dice "hubo un sismo y no me avisaste", hay que poder
    distinguir "no llegó al umbral de magnitud" de "llegó tarde al catálogo".

    Se mira SIEMPRE la hora de origen del evento (`iso`), nunca cuándo se
    publicó ni cuándo lo vio VIERNES. Es la única medida que responde a la
    pregunta que importa: ¿esto está pasando o ya pasó?
    """
    if not s.get("hora_fiable", True):
        return False, "no se pudo determinar cuándo ocurrió"

    iso = s.get("iso") or ""
    if not iso:
        return False, "sin hora de origen"
    try:
        dt = datetime.fromisoformat(iso)
    except Exception:
        return False, f"hora de origen ilegible ({iso})"

    edad = datetime.now().astimezone() - dt
    if edad > timedelta(minutes=ventana_min):
        return False, f"ya había ocurrido ({s.get('hace') or 'hace rato'})"
    # Un evento fechado en el futuro es un reloj desajustado (el del equipo o el
    # del catálogo). Se tolera un margen corto y se descarta el resto: avisar de
    # algo que "va a pasar" no tiene sentido.
    if edad < timedelta(minutes=-5):
        return False, "la hora de origen está en el futuro"
    return True, ""


def _texto_aviso(s: dict, global_: bool = False) -> str:
    """Arma la instrucción de voz que VIERNES le dirá al usuario."""
    mag = s.get("magnitud")
    lugar = s.get("lugar", "")
    dist = s.get("distancia_km")
    prof = s.get("profundidad_km")

    if global_:
        base = (
            "[ALERTA SÍSMICA MUNDIAL] Acaba de registrarse un terremoto de magnitud "
            f"{mag} en {lugar}, {s.get('hace', '')}. "
        )
        if prof is not None:
            base += f"Profundidad de {prof} kilómetros. "
        if s.get("tsunami"):
            base += "El reporte incluye aviso de tsunami. "
        base += (
            "Informale al usuario de forma breve, clara y con calma, como un reporte "
            "urgente pero sin alarmarlo. No inventes datos que no estén acá."
        )
        return base

    base = (
        "[ALERTA SÍSMICA CERCA DEL USUARIO] Acaba de ocurrir un sismo de magnitud "
        f"{mag} en {lugar}, {s.get('hace', '')}. "
    )
    if dist is not None:
        base += f"A unos {int(dist)} kilómetros de la ubicación del usuario. "
    if prof is not None:
        base += f"Profundidad de {prof} kilómetros. "
    if s.get("sensible"):
        base += "Es probable que se haya sentido donde está el usuario. "
    if s.get("tsunami"):
        base += "El reporte incluye aviso de tsunami. "
    base += (
        "Avisale de inmediato de forma breve y con calma: decile la magnitud, dónde fue "
        "y a qué distancia está. Si la magnitud es 6 o más, agregá una recomendación "
        "corta de seguridad. No inventes datos que no estén acá."
    )
    return base


def _reproducir_tono(fuerte: bool = False):
    """Suena la alerta sísmica: tono de emergencia, no de notificación.

    Un sismo no debe sonar como un recordatorio. Se usan los tonos dedicados
    `quake` / `quake_strong`, que imitan el patrón de las alertas oficiales.
    """
    try:
        from actions.sonidos import reproducir_evento
        reproducir_evento("quake_strong" if fuerte else "quake")
    except Exception:
        try:
            import winsound
            winsound.PlaySound("SystemExclamation", winsound.SND_ALIAS | winsound.SND_ASYNC)
        except Exception:
            pass


def _registrar_silencioso(s: dict, player, cfg: dict):
    """Anota un sismo que NO llega al umbral de voz.

    Queda en el log y refresca el panel, pero VIERNES no dice nada. Es lo que
    evita que hable todo el día en zonas con actividad constante.
    """
    if not player:
        return
    mag = s.get("magnitud")
    try:
        player.write_log(f"[sismo] M{mag} — {s.get('lugar', '')} (bajo el umbral, sin aviso)")
    except Exception:
        pass
    if cfg.get("sonido_todos"):
        # Un sismo bajo el umbral es informativo: merece un toque discreto, no
        # el tono de emergencia.
        try:
            from actions.sonidos import reproducir
            reproducir("clic")
        except Exception:
            pass
    try:
        player._eval_js("if(window.recargarSismos) window.recargarSismos();")
    except Exception:
        pass


def _disparar(s: dict, inject_fn, player, jarvis, global_: bool = False):
    """Avisa de un sismo: sonido, log, despertar a VIERNES y hablar."""
    mag = s.get("magnitud") or 0
    _reproducir_tono(mag >= 6.0)

    if player:
        try:
            etiqueta = "SISMO MUNDIAL" if global_ else "SISMO"
            player.write_log(f"[{etiqueta}] Magnitud {mag} — {s.get('lugar', '')}")
        except Exception:
            pass
        # Refrescar el panel si está abierto y mostrar el aviso visual.
        try:
            payload = json.dumps({
                "magnitud": mag,
                "lugar": s.get("lugar", ""),
                "distancia_km": s.get("distancia_km"),
                "profundidad_km": s.get("profundidad_km"),
                "hace": s.get("hace", ""),
                "hora": s.get("hora", ""),
                "nivel": s.get("nivel", "amarilla"),
                "etiqueta": s.get("etiqueta", ""),
                "sensible": bool(s.get("sensible")),
                "tsunami": bool(s.get("tsunami")),
                "fuente": s.get("fuente", ""),
                "global": bool(global_),
            }, ensure_ascii=False)
            player._eval_js(f"if(window.sismoAlerta) window.sismoAlerta({payload});")
            player._eval_js("if(window.recargarSismos) window.recargarSismos();")
        except Exception:
            pass

    # Despertar a VIERNES si estaba en suspensión, para que pueda hablar.
    if jarvis is not None:
        try:
            if getattr(jarvis, "is_sleeping", False):
                jarvis.is_sleeping = False
                if player:
                    try:
                        player.set_state("SPEAKING")
                    except Exception:
                        pass
        except Exception:
            pass

    if inject_fn:
        try:
            inject_fn(_texto_aviso(s, global_))
        except Exception:
            pass


def _revisar_una_vez(inject_fn, player, jarvis) -> int:
    """Una pasada de revisión. Devuelve cuántos avisos disparó."""
    cfg = obtener_config()
    if not cfg["alertas"]:
        return 0

    alertados = _cargar_alertados()
    ahora_iso = datetime.now().isoformat()
    disparados = 0
    nuevos = {}

    # 1) Sismos cerca del usuario. Se revisan TODAS las magnitudes: los que no
    #    llegan al umbral se registran en silencio, los que sí se anuncian.
    #
    #    La ventana es corta A PROPÓSITO: solo puede anunciarse lo ocurrido en los
    #    últimos `_FRESCURA_MIN` minutos, así que traer un día entero de catálogo
    #    cada 45 segundos era pedir cincuenta veces más datos de los utilizables,
    #    normalizarlos todos (con su cálculo de distancia) y descartarlos.
    try:
        r = obtener_sismos(minutos=_VENTANA_VIGILANCIA_MIN)
        if r.get("ok"):
            for s in r.get("sismos") or []:
                sid = s.get("id")
                if not sid or sid in alertados:
                    continue
                # Solo lo que está ocurriendo AHORA. Al abrir la app no se
                # anuncia lo de anoche ni lo de ayer: eso queda en el panel, que
                # es donde se consulta el historial.
                #
                # Va ANTES del umbral de magnitud a propósito, para que un evento
                # viejo no dispare ni el sonido suave de `_registrar_silencioso`.
                # Igualmente se marca como visto: ya se evaluó y no hay que
                # volver a mirarlo en cada pasada.
                fresco, porque = _frescura(s, _FRESCURA_MIN)
                if not fresco:
                    # Se marca como visto y se sigue, EN SILENCIO. Antes esto
                    # imprimía una línea por cada sismo viejo, y eso es ruido
                    # puro: describe algo que no va a pasar («no voy a avisar de
                    # algo de ayer»), aparece en ráfagas al arrancar y se mete en
                    # medio del log justo cuando se está siguiendo una
                    # conversación. Lo que ya pasó no es un evento.
                    nuevos[sid] = ahora_iso
                    if _DEBUG_SISMOS:
                        print(f"[Sismos] descartado por antigüedad: "
                              f"M{s.get('magnitud')} {s.get('lugar')} ({porque})")
                    continue

                if (s.get("magnitud") or 0) < cfg["mag_voz"]:
                    _registrar_silencioso(s, player, cfg)
                    nuevos[sid] = ahora_iso
                    continue

                _disparar(s, inject_fn, player, jarvis, global_=False)
                nuevos[sid] = ahora_iso
                disparados += 1
                time.sleep(3)   # espaciar avisos si hay varios
    except Exception as e:
        print(f"[Sismos] Error revisando sismos cercanos: {e}")

    # 2) Terremotos grandes en el mundo (si el usuario lo dejó activo).
    if cfg["mag_global"] > 0:
        try:
            g = sismos_globales(minutos=_VENTANA_VIGILANCIA_MIN,
                                mag_minima=cfg["mag_global"])
            if g.get("ok"):
                for s in g.get("sismos") or []:
                    sid = s.get("id")
                    if not sid or sid in alertados or sid in nuevos:
                        continue
                    fresco, porque = _frescura(s, _FRESCURA_GLOBAL_MIN)
                    if not fresco:
                        nuevos[sid] = ahora_iso
                        if _DEBUG_SISMOS:
                            print(f"[Sismos] mundial descartado por antigüedad: "
                                  f"M{s.get('magnitud')} {s.get('lugar')} ({porque})")
                        continue
                    _disparar(s, inject_fn, player, jarvis, global_=True)
                    nuevos[sid] = ahora_iso
                    disparados += 1
                    time.sleep(3)
        except Exception as e:
            print(f"[Sismos] Error revisando sismos mundiales: {e}")

    if nuevos:
        alertados.update(nuevos)
        _guardar_alertados(alertados)
    return disparados


def _loop_runner(inject_fn, player, jarvis):
    """Revisa periódicamente si ocurrió un sismo que supere el umbral.

    Lo que evita que al arrancar se cuenten cosas viejas NO es esta espera
    inicial (el comentario que había aquí decía eso y no era verdad: la primera
    pasada siempre pudo hablar). Es el filtro de `_frescura`, que descarta todo
    lo que no haya ocurrido en los últimos minutos. Los 20 segundos son solo
    para no competir con el arranque de la sesión.
    """
    global _ultima_revision, _ultimo_error
    time.sleep(20)
    while True:
        if not _runner_pausado:
            try:
                _revisar_una_vez(inject_fn, player, jarvis)
                _ultimo_error = ""
            except Exception as e:
                _ultimo_error = str(e)[:160]
                print(f"[Sismos] Error en runner: {e}")
            _ultima_revision = datetime.now()
        time.sleep(_INTERVALO)


def start_runner(inject_fn=None, player=None, jarvis=None) -> None:
    """Inicia el hilo de vigilancia sísmica. Idempotente."""
    global _runner_started
    if _runner_started:
        return
    _runner_started = True
    # Dejar el inyector a mano en la UI: el botón de prueba del panel lo necesita
    # para que la simulación también se escuche por voz, no solo el sonido.
    if player is not None and inject_fn is not None:
        try:
            player._sismos_inject_fn = inject_fn
        except Exception:
            pass
    threading.Thread(
        target=_loop_runner,
        args=(inject_fn, player, jarvis),
        daemon=True,
        name="jarvis-sismos",
    ).start()
    print("[VIERNES] Monitor de sismos iniciado.")


# ══════════════════════════════════════════════════════════════════════
#  Entrada para la herramienta de VIERNES (voz / chat)
# ══════════════════════════════════════════════════════════════════════

def _describir(s: dict) -> str:
    partes = [f"magnitud {s.get('magnitud')}", s.get("lugar", "")]
    if s.get("distancia_km") is not None:
        partes.append(f"a {int(s['distancia_km'])} km de ti")
    partes.append(s.get("hace", ""))
    return ", ".join(p for p in partes if p)


def sismos(parameters: dict = None, player=None) -> str:
    """Herramienta de sismos: consultar, configurar umbrales y activar/desactivar avisos."""
    p = parameters or {}
    action = str(p.get("action", "check") or "check").strip().lower()

    # Refrescar el panel si está abierto tras cualquier cambio.
    def _refrescar():
        if player:
            try:
                player._eval_js("if(window.recargarSismos) window.recargarSismos();")
            except Exception:
                pass

    if action in ("config", "configure", "set", "configurar"):
        cfg = guardar_config(
            alertas=p.get("enabled", None),
            mag_voz=p.get("min_magnitude", None),
            radio_km=p.get("radius_km", None),
            mag_global=p.get("global_magnitude", None),
        )
        _refrescar()
        estado = "activadas" if cfg["alertas"] else "desactivadas"
        txt = (f"Alertas sísmicas {estado}. Registro todos los sismos de la zona, pero solo "
               f"te avisaré en voz alta desde magnitud {cfg['mag_voz']} dentro de {cfg['radio_km']} km.")
        if cfg["mag_global"] > 0:
            txt += f" También de terremotos de magnitud {cfg['mag_global']} o mayor en cualquier parte del mundo."
        return txt

    if action in ("test", "probar", "prueba", "demo"):
        r = probar_alerta(
            nivel=p.get("level") or p.get("nivel") or "moderado",
            inject_fn=None, player=player, jarvis=None,
        )
        # El aviso por voz lo da VIERNES con el texto que devuelve esta función,
        # así que acá se devuelve la instrucción en vez de inyectarla aparte.
        s = r.get("sismo") or {}
        return (
            "[PRUEBA DE ALERTA SÍSMICA — SIMULACIÓN] Aclarale al usuario que esto es solo una "
            "prueba y que no está ocurriendo ningún sismo. Luego dale el aviso de ejemplo tal "
            f"como lo darías en una alerta real: magnitud {s.get('magnitud')}, {s.get('lugar')}, "
            f"a unos {int(s.get('distancia_km') or 0)} kilómetros de distancia, profundidad "
            f"{s.get('profundidad_km')} kilómetros. Breve y natural."
        )

    if action in ("on", "enable", "activar"):
        cfg = guardar_config(alertas=True)
        _refrescar()
        return (f"Alertas sísmicas activadas. Te avisaré en voz alta desde magnitud "
                f"{cfg['mag_voz']} en {cfg['radio_km']} km a la redonda.")

    if action in ("off", "disable", "desactivar"):
        guardar_config(alertas=False)
        _refrescar()
        return ("Alertas por voz desactivadas. Seguiré registrando los sismos en el panel, "
                "pero no diré nada.")

    if action in ("status", "estado"):
        cfg = obtener_config()
        estado = "activadas" if cfg["alertas"] else "desactivadas"
        txt = (f"Alertas por voz {estado}. Registro todas las magnitudes en el panel y te aviso "
               f"hablando desde magnitud {cfg['mag_voz']} dentro de {cfg['radio_km']} km.")
        txt += (f" Avisos mundiales desde magnitud {cfg['mag_global']}."
                if cfg["mag_global"] > 0 else " Avisos mundiales desactivados.")
        return txt

    if action in ("world", "global", "mundial"):
        mag = p.get("min_magnitude") or 6.0
        r = sismos_globales(dias=int(p.get("days") or 3), mag_minima=float(mag))
        if not r.get("ok"):
            return r.get("error", "No pude consultar los sismos mundiales.")
        lista = r.get("sismos") or []
        if not lista:
            return f"No hay terremotos de magnitud {mag} o mayor en los últimos días."
        top = lista[:5]
        detalle = "; ".join(_describir(s) for s in top)
        return f"{len(lista)} terremotos de magnitud {mag} o mayor recientemente: {detalle}."

    # Por defecto: consultar la zona del usuario.
    r = obtener_sismos(
        dias=int(p.get("days") or 7),
        mag_minima=p.get("min_magnitude", None),
        radio_km=p.get("radius_km", None),
    )
    if not r.get("ok"):
        return r.get("error", "No pude consultar los sismos.")
    _refrescar()

    lista = r.get("sismos") or []
    if not lista:
        return r.get("resumen", "No hay sismos relevantes en tu zona.")
    top = lista[:5]
    detalle = "; ".join(_describir(s) for s in top)
    return f"{r.get('resumen', '')} Los más recientes: {detalle}."


# ══════════════════════════════════════════════════════════════════════
#  Simulación de alerta (para escuchar cómo suena antes de que pase)
# ══════════════════════════════════════════════════════════════════════

# Escenarios de prueba: magnitud, distancia y profundidad plausibles para cada
# nivel, así el usuario escucha la diferencia real entre un leve y uno fuerte.
_ESCENARIOS = {
    "leve": (3.2, 45.0, 12.0),
    "moderado": (5.1, 80.0, 25.0),
    "fuerte": (6.5, 30.0, 18.0),
    "severo": (7.6, 60.0, 22.0),
}


def probar_alerta(nivel: str = "moderado", inject_fn=None, player=None, jarvis=None) -> dict:
    """Dispara una alerta DE PRUEBA: mismo sonido, mismo aviso visual, misma voz.

    No toca el historial de avisados ni inventa un sismo en el panel: es solo
    una demostración para que el usuario sepa qué esperar cuando pase de verdad.
    """
    clave = str(nivel or "moderado").strip().lower()
    if clave not in _ESCENARIOS:
        clave = "moderado"
    mag, dist, prof = _ESCENARIOS[clave]

    ciudad = "tu zona"
    try:
        from actions.geolocation import get_current_location
        info = get_current_location()
        bruto = (info.get("city") or info.get("location") or "").strip()
        if bruto:
            # La geolocalización puede devolver "Cali ciudad" o una dirección
            # completa; para el ejemplo alcanza con el primer tramo.
            bruto = bruto.split(",")[0].strip()
            for sufijo in (" ciudad", " city", " municipio", " department", " departamento"):
                if bruto.lower().endswith(sufijo):
                    bruto = bruto[: -len(sufijo)].strip()
            if bruto:
                ciudad = bruto
    except Exception:
        pass

    nivel_key, etiqueta = _nivel(mag, dist)
    demo = {
        "id": f"demo-{clave}",
        "magnitud": mag,
        "profundidad_km": prof,
        "lugar": f"{int(dist)} km al oeste de {ciudad}",
        "distancia_km": dist,
        "hace": "hace instantes",
        "hora": datetime.now().strftime("%I:%M %p").lstrip("0"),
        "nivel": nivel_key,
        "etiqueta": etiqueta,
        "sensible": _sensible(mag, dist),
        "tsunami": False,
        "es_prueba": True,
    }

    # Sonido igual que en una alerta real, para que la comparación sirva.
    _reproducir_tono(mag >= 6.0)

    if player:
        try:
            player.write_log(f"[PRUEBA DE SISMO] Magnitud {mag} — {demo['lugar']} (simulación)")
        except Exception:
            pass
        try:
            payload = json.dumps({
                "magnitud": mag,
                "lugar": demo["lugar"],
                "distancia_km": dist,
                "profundidad_km": prof,
                "hace": demo["hace"],
                "hora": demo["hora"],
                "nivel": nivel_key,
                "etiqueta": etiqueta,
                "sensible": demo["sensible"],
                "tsunami": False,
                "fuente": "Simulación",
                "global": False,
                "es_prueba": True,
            }, ensure_ascii=False)
            player._eval_js(f"if(window.sismoAlerta) window.sismoAlerta({payload});")
        except Exception:
            pass

    # Voz: se marca claramente como simulación para que VIERNES no alarme.
    if inject_fn:
        try:
            inject_fn(
                "[PRUEBA DE ALERTA SÍSMICA — SIMULACIÓN, NO ES REAL] El usuario pidió escuchar "
                "cómo suena un aviso de sismo. Decile CLARAMENTE que esto es una prueba y que no "
                f"está ocurriendo ningún sismo, y después dale el aviso de ejemplo: magnitud {mag}, "
                f"{demo['lugar']}, a unos {int(dist)} kilómetros, profundidad {prof} kilómetros. "
                "Sé breve y natural, tal como lo dirías en una alerta real."
            )
        except Exception:
            pass

    return {"ok": True, "nivel": clave, "sismo": demo,
            "mensaje": f"Prueba de alerta {clave} (magnitud {mag}) enviada."}
