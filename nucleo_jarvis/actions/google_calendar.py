"""google_calendar.py — Google Calendar para VIERNES, en una o varias cuentas.

Dos formas de conectarse (se usa la primera que esté configurada):

  1. CONTRASEÑA DE APLICACIÓN (recomendado, la misma que Gmail):
     Google Calendar acepta CalDAV con autenticación básica en
     https://www.google.com/calendar/dav/<correo>/events/ — así que cada cuenta
     configurada en Ajustes > Google (correo + 16 letras) sirve también para su
     calendario, sin Google Cloud Console ni OAuth. Ver actions/cuentas_google.py.
     Cada cuenta puede apagar su calendario ("calendario": false).

  2. OAuth 2.0 (respaldo de V3): config/google_credentials.json + token.
     Solo la cuenta que se autorizó.

Google NO expande los eventos que se repiten (devuelve el RRULE tal cual), así
que las repeticiones se calculan aquí con python-dateutil.
"""
from __future__ import annotations

import base64
import re
import threading
import urllib.error
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any
from urllib.parse import quote, unquote, urljoin

SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/calendar.events",
]

_lock = threading.Lock()

_DAV_BASE = "https://www.google.com/calendar/dav/{user}/events/"
_NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav"}
_DIAS = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")

# Última lista mostrada: "borra el evento 2" / "cambia el 1" se resuelven aquí.
_ULTIMOS_EVENTOS: list[dict[str, Any]] = []


# ── Zona horaria ──────────────────────────────────────────────────────────────

def _get_timezone():
    """Zona horaria IANA del sistema operativo (para la API OAuth de Google Calendar)."""
    try:
        tz_key = getattr(datetime.now().astimezone().tzinfo, "key", None)
        if tz_key:
            return tz_key
    except Exception:
        pass
    try:
        import tzlocal
        return str(tzlocal.get_localzone())
    except Exception:
        pass
    try:
        import subprocess
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "(Get-TimeZone).Id"],
            capture_output=True, text=True, timeout=5, creationflags=0x08000000,
        )
        win_tz = (out.stdout or "").strip()
        win_to_iana = {
            "SA Pacific Standard Time": "America/Bogota",
            "Pacific SA Standard Time": "America/Santiago",
            "SA Eastern Standard Time": "America/Cayenne",
            "Argentina Standard Time": "America/Argentina/Buenos_Aires",
            "E. South America Standard Time": "America/Sao_Paulo",
            "Central Standard Time (Mexico)": "America/Mexico_City",
            "Eastern Standard Time": "America/New_York",
            "Central Standard Time": "America/Chicago",
            "Mountain Standard Time": "America/Denver",
            "Pacific Standard Time": "America/Los_Angeles",
            "Venezuela Standard Time": "America/Caracas",
            "SA Western Standard Time": "America/La_Paz",
            "Romance Standard Time": "Europe/Madrid",
            "GMT Standard Time": "Europe/London",
            "W. Europe Standard Time": "Europe/Berlin",
        }
        if win_tz in win_to_iana:
            return win_to_iana[win_tz]
    except Exception:
        pass
    return "America/Bogota"


def _local_tz():
    return datetime.now().astimezone().tzinfo


def _zona(tzid: str | None):
    if not tzid:
        return None
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(tzid.strip('"'))
    except Exception:
        return None


# ── Fechas que dicta el usuario ───────────────────────────────────────────────

def _parse_datetime(dt_str):
    """Fecha/hora en varios formatos comunes (naive o con zona). None si no se entiende."""
    if not dt_str:
        return None
    dt_str = str(dt_str).strip()
    formats = [
        "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
        "%d/%m/%Y %H:%M", "%d-%m-%Y %H:%M", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y",
    ]
    for fmt in formats:
        try:
            return datetime.strptime(dt_str, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(dt_str.replace("Z", "+00:00").replace("z", "+00:00"))
    except Exception:
        return None


def _es_solo_fecha(dt_str: str) -> bool:
    return bool(re.fullmatch(r"\s*(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/-]\d{1,2}[/-]\d{4})\s*", str(dt_str or "")))


def _a_local(v: datetime | date) -> datetime:
    """Cualquier inicio/fin a datetime CON zona local (los días completos empiezan a las 00:00)."""
    if isinstance(v, datetime):
        return v.astimezone() if v.tzinfo else v.replace(tzinfo=_local_tz())
    return datetime.combine(v, dtime(0, 0)).replace(tzinfo=_local_tz())


def _fmt_utc(dt: datetime) -> str:
    return _a_local(dt).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _fmt_cuando(ev: dict[str, Any]) -> str:
    ini = ev["start"]
    if ev.get("all_day"):
        d = ini if not isinstance(ini, datetime) else ini.date()
        return f"{_DIAS[d.weekday()]} {d.strftime('%d/%m')} (todo el día)"
    loc = _a_local(ini)
    return f"{_DIAS[loc.weekday()]} {loc.strftime('%d/%m %H:%M')}"


# ── iCalendar mínimo (lo justo para Google) ───────────────────────────────────

def _desplegar(ics: str) -> list[str]:
    """Une las líneas plegadas (RFC 5545 §3.1)."""
    out: list[str] = []
    for linea in ics.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if linea[:1] in (" ", "\t") and out:
            out[-1] += linea[1:]
        elif linea:
            out.append(linea)
    return out


def _plegar(linea: str) -> str:
    """Pliega a 75 octetos sin partir caracteres UTF-8."""
    if len(linea.encode("utf-8")) <= 75:
        return linea
    partes, actual, tam = [], "", 0
    for ch in linea:
        n = len(ch.encode("utf-8"))
        if tam + n > (75 if not partes else 74):
            partes.append(actual)
            actual, tam = "", 0
        actual += ch
        tam += n
    partes.append(actual)
    return "\r\n ".join(partes)


def _escapar(t: str) -> str:
    return (t or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _desescapar(t: str) -> str:
    return re.sub(r"\\([\\;,nN])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), t or "")


def _partir(linea: str) -> tuple[str, dict[str, str], str]:
    """'DTSTART;TZID=America/Bogota:2026…' -> ('DTSTART', {'TZID': 'America/Bogota'}, '2026…')."""
    # Los dos puntos dentro de un parámetro entrecomillado no cuentan.
    m = re.match(r'^((?:[^:"]|"[^"]*")*):(.*)$', linea)
    if not m:
        return linea.upper(), {}, ""
    cabeza, valor = m.group(1), m.group(2)
    trozos = cabeza.split(";")
    params = {}
    for p in trozos[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            params[k.upper()] = v.strip('"')
    return trozos[0].upper(), params, valor


def _valor_fecha(params: dict[str, str], valor: str) -> datetime | date | None:
    valor = valor.strip()
    try:
        if params.get("VALUE", "").upper() == "DATE" or re.fullmatch(r"\d{8}", valor):
            return datetime.strptime(valor[:8], "%Y%m%d").date()
        if valor.endswith("Z"):
            return datetime.strptime(valor, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        dt = datetime.strptime(valor[:15], "%Y%m%dT%H%M%S")
        return dt.replace(tzinfo=_zona(params.get("TZID")) or _local_tz())
    except Exception:
        return None


def _vevents(lineas: list[str]) -> list[dict[str, Any]]:
    """Cada VEVENT como dict de propiedades: {'DTSTART': [(params, valor)], ...}."""
    eventos, actual, prof = [], None, 0
    for ln in lineas:
        nombre, params, valor = _partir(ln)
        if nombre == "BEGIN" and valor.upper() == "VEVENT":
            actual, prof = {}, 0
            continue
        if actual is None:
            continue
        if nombre == "BEGIN":
            prof += 1               # VALARM dentro del evento: se ignora
            continue
        if nombre == "END":
            if valor.upper() == "VEVENT" and prof == 0:
                eventos.append(actual)
                actual = None
            else:
                prof = max(0, prof - 1)
            continue
        if prof == 0:
            actual.setdefault(nombre, []).append((params, valor))
    return eventos


def _uno(ev: dict, prop: str) -> tuple[dict[str, str], str] | None:
    v = ev.get(prop)
    return v[0] if v else None


def _duracion(texto: str) -> timedelta | None:
    m = re.fullmatch(r"([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", texto.strip())
    if not m:
        return None
    sig, w, d, h, mi, s = m.groups()
    td = timedelta(weeks=int(w or 0), days=int(d or 0), hours=int(h or 0), minutes=int(mi or 0), seconds=int(s or 0))
    return -td if sig == "-" else td


def _ocurrencias(ics: str, desde: datetime, hasta: datetime) -> list[dict[str, Any]]:
    """Eventos (y repeticiones) de un .ics que caen entre desde y hasta (datetimes con zona)."""
    salida: list[dict[str, Any]] = []
    vevs = _vevents(_desplegar(ics))
    # Repeticiones movidas o canceladas de una serie (RECURRENCE-ID): ganan a la regla.
    excepciones: set[str] = set()
    for ev in vevs:
        rid = _uno(ev, "RECURRENCE-ID")
        if rid:
            v = _valor_fecha(*rid)
            if v is not None:
                excepciones.add(_fmt_utc(v) if isinstance(v, datetime) else v.isoformat())

    for ev in vevs:
        ds = _uno(ev, "DTSTART")
        if not ds:
            continue
        inicio = _valor_fecha(*ds)
        if inicio is None:
            continue
        de = _uno(ev, "DTEND")
        fin = _valor_fecha(*de) if de else None
        if fin is None:
            du = _uno(ev, "DURATION")
            dur = _duracion(du[1]) if du else None
            fin = inicio + (dur if dur is not None else (timedelta(days=1) if not isinstance(inicio, datetime)
                                                         else timedelta(0)))
        duracion = _a_local(fin) - _a_local(inicio)
        estado = (_uno(ev, "STATUS") or ({}, ""))[1].upper()
        if estado == "CANCELLED":
            continue
        base = {
            "uid": (_uno(ev, "UID") or ({}, ""))[1],
            "summary": _desescapar((_uno(ev, "SUMMARY") or ({}, "(sin título)"))[1]) or "(sin título)",
            "location": _desescapar((_uno(ev, "LOCATION") or ({}, ""))[1]),
            "all_day": not isinstance(inicio, datetime),
            "recurrente": bool(ev.get("RRULE")),
            "es_excepcion": bool(ev.get("RECURRENCE-ID")),
        }
        rr = _uno(ev, "RRULE")
        if rr and not base["es_excepcion"]:
            try:
                from dateutil.rrule import rrulestr
                # dateutil no admite DTSTART con TZID y UNTIL en UTC mezclados si uno es naive: todo con zona.
                dt0 = _a_local(inicio) if not isinstance(inicio, datetime) else inicio
                if not isinstance(inicio, datetime):
                    dt0 = dt0.replace(tzinfo=None)
                regla = rr[1]
                if not isinstance(inicio, datetime):
                    regla = re.sub(r"UNTIL=(\d{8})T\d{6}Z?", r"UNTIL=\1", regla)
                elif "UNTIL=" in regla and not re.search(r"UNTIL=\d{8}T\d{6}Z", regla):
                    regla = re.sub(r"UNTIL=(\d{8})(?:T(\d{6}))?",
                                   lambda m: "UNTIL=" + _fmt_utc(datetime.strptime(
                                       m.group(1) + (m.group(2) or "235959"), "%Y%m%d%H%M%S")
                                       .replace(tzinfo=inicio.tzinfo)), regla)
                regla_obj = rrulestr(regla, dtstart=dt0)
                exdates = set()
                for p, v in ev.get("EXDATE", []):
                    for trozo in v.split(","):
                        x = _valor_fecha(p, trozo)
                        if x is not None:
                            exdates.add(_fmt_utc(x) if isinstance(x, datetime) else x.isoformat())
                a = (desde - duracion) if isinstance(inicio, datetime) else (desde - duracion).replace(tzinfo=None)
                b = hasta if isinstance(inicio, datetime) else hasta.replace(tzinfo=None)
                for occ in regla_obj.between(a, b, inc=True)[:200]:
                    o = occ if isinstance(inicio, datetime) else occ.date()
                    clave = _fmt_utc(o) if isinstance(o, datetime) else o.isoformat()
                    if clave in exdates or clave in excepciones:
                        continue
                    if _a_local(o) + duracion <= desde and duracion > timedelta(0):
                        continue
                    salida.append({**base, "start": o, "end": _a_local(o) + duracion, "occ_start": o})
                continue
            except Exception as e:
                print(f"[CALENDAR] No pude expandir la repetición de '{base['summary']}': {e}")
        ini_l, fin_l = _a_local(inicio), _a_local(inicio) + duracion
        if ini_l < hasta and (fin_l > desde or (duracion == timedelta(0) and ini_l >= desde)):
            salida.append({**base, "start": inicio, "end": fin_l})
    return salida


# ── CalDAV ────────────────────────────────────────────────────────────────────

class _ErrorDav(Exception):
    def __init__(self, status: int, mensaje: str):
        super().__init__(mensaje)
        self.status = status


def _base(cfg: dict[str, Any]) -> str:
    return _DAV_BASE.format(user=quote(cfg["user"], safe=""))


def _dav(cfg: dict[str, Any], metodo: str, url: str, cuerpo: str | None = None,
         cabeceras: dict[str, str] | None = None, timeout: int = 20) -> tuple[int, str, dict[str, str]]:
    auth = base64.b64encode(f"{cfg['user']}:{cfg['password']}".encode("utf-8")).decode("ascii")
    h = {"Authorization": f"Basic {auth}", "User-Agent": "JARVIS-HRZ"}
    h.update(cabeceras or {})
    req = urllib.request.Request(url, data=cuerpo.encode("utf-8") if cuerpo is not None else None,
                                 method=metodo, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", errors="replace"), dict(r.headers)
    except urllib.error.HTTPError as e:
        texto = e.read().decode("utf-8", errors="replace")
        if e.code == 401:
            raise _ErrorDav(401, f"Google Calendar rechazó la contraseña de aplicación de {cfg['user']}. "
                                 "Revísala en Ajustes > Google.")
        if e.code == 403:
            raise _ErrorDav(403, f"La cuenta {cfg['user']} no permite el acceso a su calendario "
                                 "(en cuentas de empresa puede estar bloqueado por el administrador).")
        raise _ErrorDav(e.code, f"Google Calendar respondió {e.code}: {texto[:200]}")
    except urllib.error.URLError as e:
        raise _ErrorDav(0, f"No pude conectar con Google Calendar: {e.reason}")


def probar_calendario(user: str, password: str) -> dict[str, Any]:
    """Comprueba que el calendario de esa cuenta responde con esa contraseña de aplicación."""
    from actions.cuentas_google import limpiar_password
    cfg = {"user": (user or "").strip(), "password": limpiar_password(password)}
    if not cfg["user"] or not cfg["password"]:
        return {"ok": False, "error": "Faltan el correo o la contraseña de aplicación."}
    try:
        st, _t, _h = _dav(cfg, "PROPFIND", _base(cfg), None, {"Depth": "0"}, timeout=10)
        return {"ok": st in (200, 207), "error": "" if st in (200, 207) else f"Respuesta inesperada {st}"}
    except _ErrorDav as e:
        return {"ok": False, "error": str(e)}


def _consultar(cfg: dict[str, Any], desde: datetime, hasta: datetime) -> list[dict[str, Any]]:
    cuerpo = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
        '<d:prop><d:getetag/><c:calendar-data/></d:prop>'
        '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">'
        f'<c:time-range start="{_fmt_utc(desde)}" end="{_fmt_utc(hasta)}"/>'
        '</c:comp-filter></c:comp-filter></c:filter></c:calendar-query>'
    )
    _st, texto, _h = _dav(cfg, "REPORT", _base(cfg), cuerpo,
                          {"Depth": "1", "Content-Type": "application/xml; charset=utf-8"})
    eventos = []
    raiz = ET.fromstring(texto)
    for resp in raiz.findall("d:response", _NS):
        href = (resp.findtext("d:href", "", _NS) or "").strip()
        etag = resp.findtext(".//d:getetag", "", _NS) or ""
        ics = resp.findtext(".//c:calendar-data", "", _NS) or ""
        if not ics:
            continue
        for ev in _ocurrencias(ics, desde, hasta):
            ev.update({"href": urljoin(_base(cfg), href), "etag": etag, "account": cfg["user"]})
            eventos.append(ev)
    return eventos


def _cfg_por_usuario(cuentas: list[dict[str, Any]], user: str) -> dict[str, Any] | None:
    return next((c for c in cuentas if c["user"].lower() == (user or "").lower()), None)


def _dav_listar(cuentas: list[dict[str, Any]], params: dict[str, Any]) -> str:
    global _ULTIMOS_EVENTOS
    from actions.cuentas_google import etiqueta
    try:
        dias = max(1, min(int(float(params.get("days_ahead") or 7)), 366))
    except (TypeError, ValueError):
        dias = 7
    ahora = datetime.now().astimezone()
    desde = ahora
    if params.get("start"):
        d = _parse_datetime(params["start"])
        if d is not None:
            desde = _a_local(d)
            if _es_solo_fecha(params["start"]):
                desde = desde.replace(hour=0, minute=0)
    hasta = desde + timedelta(days=dias)

    from concurrent.futures import ThreadPoolExecutor

    def _uno_cfg(c):
        try:
            return c, _consultar(c, desde, hasta), ""
        except _ErrorDav as e:
            return c, [], str(e)
        except Exception as e:
            return c, [], f"Error leyendo el calendario de {c['user']}: {e}"

    with ThreadPoolExecutor(max_workers=min(4, len(cuentas))) as ex:
        resultados = list(ex.map(_uno_cfg, cuentas))

    varias = len(cuentas) > 1
    errores = [f"{etiqueta(c)}: {err}" for c, _e, err in resultados if err]
    if not varias and errores:
        return resultados[0][2]
    eventos = [ev for _c, evs, _err in resultados for ev in evs]
    eventos.sort(key=lambda e: _a_local(e["start"]))

    rango = (f"los próximos {dias} días" if desde == ahora
             else f"{dias} día(s) desde el {desde.strftime('%d/%m/%Y')}")
    if not eventos:
        txt = f"No hay eventos en {rango}" + (f" en ninguna de tus {len(cuentas)} cuentas" if varias else "") + "."
        return txt + ("\n" + "\n".join(errores) if errores else "")

    _ULTIMOS_EVENTOS = []
    lineas = [f"Eventos en {rango}" + (f" ({len(cuentas)} calendarios)" if varias else "") + ":"]
    nombres = {c["user"]: (c.get("nombre") or c["user"]) for c in cuentas}
    for i, ev in enumerate(eventos[:40], 1):
        ev["index"] = i
        _ULTIMOS_EVENTOS.append(ev)
        extra = f" @ {ev['location']}" if ev.get("location") else ""
        rep = " (se repite)" if ev.get("recurrente") else ""
        de = f" [{nombres.get(ev['account'], ev['account'])}]" if varias else ""
        lineas.append(f"  {i}. {_fmt_cuando(ev)} — {ev['summary']}{extra}{rep}{de}")
    if len(eventos) > 40:
        lineas.append(f"  … y {len(eventos) - 40} más.")
    if errores:
        lineas.append("\n" + "\n".join(errores))
    lineas.append("\nPara cambiar o borrar uno, di su número ('borra el evento 2').")
    return "\n".join(lineas)


def _ics_nuevo(uid: str, summary: str, ini: datetime | date, fin: datetime | date,
               descripcion: str = "", lugar: str = "") -> str:
    ahora = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if isinstance(ini, datetime):
        fechas = [f"DTSTART:{_fmt_utc(ini)}", f"DTEND:{_fmt_utc(fin)}"]
    else:
        fechas = [f"DTSTART;VALUE=DATE:{ini.strftime('%Y%m%d')}", f"DTEND;VALUE=DATE:{fin.strftime('%Y%m%d')}"]
    lineas = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//JARVIS-HRZ//ES", "CALSCALE:GREGORIAN",
              "BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{ahora}", *fechas, f"SUMMARY:{_escapar(summary)}"]
    if descripcion:
        lineas.append(f"DESCRIPTION:{_escapar(descripcion)}")
    if lugar:
        lineas.append(f"LOCATION:{_escapar(lugar)}")
    lineas += ["END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(_plegar(l) for l in lineas) + "\r\n"


def _fechas_de(params: dict[str, Any]) -> tuple[Any, Any, str]:
    """(inicio, fin, error) a partir de start/end. Solo fecha = evento de todo el día."""
    start_str = str(params.get("start") or "").strip()
    if not start_str:
        return None, None, "Necesito la fecha/hora de inicio (start). Ej: '2026-12-15 14:00' o '15/12/2026'."
    ini = _parse_datetime(start_str)
    if ini is None:
        return None, None, f"No pude interpretar la fecha '{start_str}'. Usa YYYY-MM-DD HH:MM o DD/MM/YYYY HH:MM."
    end_str = str(params.get("end") or "").strip()
    if _es_solo_fecha(start_str):
        d0 = ini.date()
        d1 = _parse_datetime(end_str).date() + timedelta(days=1) if end_str and _parse_datetime(end_str) else d0 + timedelta(days=1)
        return d0, max(d1, d0 + timedelta(days=1)), ""
    fin = _parse_datetime(end_str) if end_str else None
    if fin is None or _a_local(fin) <= _a_local(ini):
        fin = ini + timedelta(hours=1)
    return ini, fin, ""


def _dav_crear(cfg: dict[str, Any], params: dict[str, Any], varias: bool) -> str:
    summary = str(params.get("summary") or "").strip()
    if not summary:
        return "Necesito al menos el título del evento (summary)."
    ini, fin, err = _fechas_de(params)
    if err:
        return err
    uid = f"{uuid.uuid4().hex}@jarvis-hrz"
    ics = _ics_nuevo(uid, summary, ini, fin, str(params.get("description") or ""), str(params.get("location") or ""))
    _dav(cfg, "PUT", _base(cfg) + quote(uid, safe="") + ".ics", ics,
         {"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"})
    cuando = _fmt_cuando({"start": ini, "all_day": not isinstance(ini, datetime)})
    en = f" en el calendario de {cfg['user']}" if varias else ""
    return f"Evento creado{en}: '{summary}' el {cuando}."


def _resolver_evento(cuentas: list[dict[str, Any]], ref: Any, pedido_cuenta: list[dict[str, Any]]) -> dict[str, Any] | None:
    ref = str(ref or "").strip()
    if not ref:
        return None
    if _ULTIMOS_EVENTOS:
        if ref.isdigit():
            return next((e for e in _ULTIMOS_EVENTOS if e.get("index") == int(ref)), None)
        for e in _ULTIMOS_EVENTOS:
            if e["uid"].startswith(ref):
                return e
        clave = ref.lower()
        coinc = [e for e in _ULTIMOS_EVENTOS if clave in e["summary"].lower()]
        if len(coinc) == 1:
            return coinc[0]
    # Sin lista previa (o id que no está en ella): buscar en los próximos 60 días.
    ahora = datetime.now().astimezone()
    for c in (pedido_cuenta or cuentas):
        try:
            for e in _consultar(c, ahora - timedelta(days=1), ahora + timedelta(days=60)):
                if e["uid"].startswith(ref) or (not ref.isdigit() and ref.lower() in e["summary"].lower()):
                    return e
        except _ErrorDav:
            continue
    return None


def _reemplazar_prop(lineas: list[str], prop: str, nuevas: list[str]) -> list[str]:
    """Sustituye la propiedad `prop` del PRIMER VEVENT que no es una excepción (la serie).

    Solo toca las propiedades del propio evento, no las de sus avisos (VALARM también
    tiene DESCRIPTION), y las nuevas van antes del primer sub-bloque, como pide RFC 5545.
    """
    out: list[str] = []
    dentro, hecho, es_excepcion = False, False, False
    bloque: list[tuple[str, int]] = []      # (línea, profundidad dentro del VEVENT)
    prof = 0
    for ln in lineas:
        nombre, _p, valor = _partir(ln)
        if nombre == "BEGIN" and valor.upper() == "VEVENT" and not hecho and not dentro:
            dentro, bloque, prof, es_excepcion = True, [], 0, False
            out.append(ln)
            continue
        if not dentro:
            out.append(ln)
            continue
        if nombre == "END" and valor.upper() == "VEVENT" and prof == 0:
            if es_excepcion:
                out += [b.lstrip("\x00") for b, _d in bloque]
            else:
                propias = [b for b, d in bloque if d == 0 and not b.startswith("\x00")]
                resto = [b for b, d in bloque if d > 0 or b.startswith("\x00")]
                propias = [b for b in propias if _partir(b)[0] != prop]
                out += propias + nuevas + [b.lstrip("\x00") for b in resto]
                hecho = True
            out.append(ln)
            dentro = False
            continue
        if nombre == "BEGIN":
            # Marca: el BEGIN del sub-bloque pertenece al resto, aunque esté a profundidad 0.
            bloque.append(("\x00" + ln, prof))
            prof += 1
            continue
        if nombre == "END":
            prof = max(0, prof - 1)
            bloque.append(("\x00" + ln, prof))
            continue
        if prof == 0 and nombre == "RECURRENCE-ID":
            es_excepcion = True
        bloque.append((ln, prof))
    return out


def _dav_editar(cuentas, params, pedido_cuenta) -> str:
    ev = _resolver_evento(cuentas, params.get("event_id") or params.get("id"), pedido_cuenta)
    if not ev:
        return "No sé qué evento quieres cambiar. Pide primero la lista ('qué tengo esta semana') y dime su número."
    cfg = _cfg_por_usuario(cuentas, ev["account"])
    if cfg is None:
        return "La cuenta de ese evento ya no está configurada."
    _st, ics, cab = _dav(cfg, "GET", ev["href"])
    etag = cab.get("ETag") or cab.get("Etag") or ev.get("etag") or ""
    lineas = _desplegar(ics)

    cambios = []
    if params.get("summary"):
        lineas = _reemplazar_prop(lineas, "SUMMARY", [f"SUMMARY:{_escapar(str(params['summary']))}"])
        cambios.append("título")
    if params.get("description"):
        lineas = _reemplazar_prop(lineas, "DESCRIPTION", [f"DESCRIPTION:{_escapar(str(params['description']))}"])
        cambios.append("descripción")
    if params.get("location"):
        lineas = _reemplazar_prop(lineas, "LOCATION", [f"LOCATION:{_escapar(str(params['location']))}"])
        cambios.append("lugar")
    if params.get("start") or params.get("end"):
        if params.get("start"):
            ini, fin, err = _fechas_de(params)
            if err:
                return err
            if not params.get("end"):
                # Se conserva la duración que tenía.
                dur = ev["end"] - _a_local(ev["start"])
                if isinstance(ini, datetime) and dur > timedelta(0):
                    fin = _a_local(ini) + dur
        else:
            ini = ev.get("occ_start") or ev["start"]
            fin = _parse_datetime(params["end"])
            if fin is None:
                return f"No pude interpretar la fecha '{params['end']}'."
            if not isinstance(ini, datetime):
                ini = _a_local(ini)
        if isinstance(ini, datetime):
            nuevas_ini, nuevas_fin = [f"DTSTART:{_fmt_utc(ini)}"], [f"DTEND:{_fmt_utc(fin)}"]
        else:
            nuevas_ini = [f"DTSTART;VALUE=DATE:{ini.strftime('%Y%m%d')}"]
            nuevas_fin = [f"DTEND;VALUE=DATE:{fin.strftime('%Y%m%d')}"]
        lineas = _reemplazar_prop(lineas, "DTSTART", nuevas_ini)
        lineas = _reemplazar_prop(lineas, "DURATION", [])
        lineas = _reemplazar_prop(lineas, "DTEND", nuevas_fin)
        cambios.append("fecha")
    if not cambios:
        return "Dime qué cambiar: título (summary), fecha (start/end), lugar (location) o descripción."

    # SEQUENCE + 1 para que los invitados reciban el cambio.
    seq = 0
    for ln in lineas:
        n, _p, v = _partir(ln)
        if n == "SEQUENCE" and v.strip().isdigit():
            seq = int(v.strip())
            break
    lineas = _reemplazar_prop(lineas, "SEQUENCE", [f"SEQUENCE:{seq + 1}"])
    cab_put = {"Content-Type": "text/calendar; charset=utf-8"}
    if etag:
        cab_put["If-Match"] = etag
    _dav(cfg, "PUT", ev["href"], "\r\n".join(_plegar(l) for l in lineas) + "\r\n", cab_put)
    serie = " (es un evento que se repite: el cambio aplica a toda la serie)" if ev.get("recurrente") else ""
    return f"Evento '{params.get('summary') or ev['summary']}' actualizado: {', '.join(cambios)}{serie}."


def _dav_borrar(cuentas, params, pedido_cuenta) -> str:
    ev = _resolver_evento(cuentas, params.get("event_id") or params.get("id"), pedido_cuenta)
    if not ev:
        return "No sé qué evento quieres borrar. Pide primero la lista y dime su número."
    cfg = _cfg_por_usuario(cuentas, ev["account"])
    if cfg is None:
        return "La cuenta de ese evento ya no está configurada."
    todo_serie = bool(params.get("series") or params.get("serie"))
    if ev.get("recurrente") and ev.get("occ_start") is not None and not params.get("confirm"):
        return (f"[CONFIRMAR] '{ev['summary']}' se repite. Pregúntale al usuario si quiere borrar solo el del "
                f"{_fmt_cuando(ev)} o toda la serie. Luego vuelve a llamar con confirm=true "
                "(y series=true si es toda la serie). No borres nada todavía.")

    if ev.get("recurrente") and ev.get("occ_start") is not None and not todo_serie:
        # Solo esa repetición: se añade un EXDATE a la serie.
        _st, ics, cab = _dav(cfg, "GET", ev["href"])
        etag = cab.get("ETag") or cab.get("Etag") or ev.get("etag") or ""
        lineas = _desplegar(ics)
        occ = ev["occ_start"]
        ds = next((_partir(l) for l in lineas if _partir(l)[0] == "DTSTART"), None)
        if isinstance(occ, datetime):
            tzid = ds[1].get("TZID") if ds else None
            if tzid and _zona(tzid):
                ex = f"EXDATE;TZID={tzid}:{occ.astimezone(_zona(tzid)).strftime('%Y%m%dT%H%M%S')}"
            elif ds and ds[2].strip().endswith("Z"):
                ex = f"EXDATE:{_fmt_utc(occ)}"
            else:
                ex = f"EXDATE:{_a_local(occ).strftime('%Y%m%dT%H%M%S')}"
        else:
            ex = f"EXDATE;VALUE=DATE:{occ.strftime('%Y%m%d')}"
        existentes = [l for l in lineas if _partir(l)[0] == "EXDATE"]
        lineas = _reemplazar_prop(lineas, "EXDATE", existentes + [ex])
        cab_put = {"Content-Type": "text/calendar; charset=utf-8"}
        if etag:
            cab_put["If-Match"] = etag
        _dav(cfg, "PUT", ev["href"], "\r\n".join(_plegar(l) for l in lineas) + "\r\n", cab_put)
        return f"Borrado solo el '{ev['summary']}' del {_fmt_cuando(ev)}; el resto de la serie sigue."

    _dav(cfg, "DELETE", ev["href"])
    global _ULTIMOS_EVENTOS
    _ULTIMOS_EVENTOS = [e for e in _ULTIMOS_EVENTOS if e.get("href") != ev["href"]]
    serie = " (toda la serie)" if ev.get("recurrente") else ""
    return f"Evento '{ev['summary']}' eliminado{serie}."


def _calendario_dav(cuentas: list[dict[str, Any]], parameters: dict[str, Any]) -> str:
    from actions.cuentas_google import elegir
    action = str(parameters.get("action") or "list").lower().strip()
    elegidas, err = elegir(cuentas, parameters.get("account") or parameters.get("cuenta"))
    if err:
        return err
    try:
        if action in ("list", "listar", "ver", "agenda"):
            return _dav_listar(elegidas or cuentas, parameters)
        if action in ("create", "crear", "add", "nuevo"):
            return _dav_crear((elegidas or cuentas)[0], parameters, len(cuentas) > 1)
        if action in ("edit", "editar", "update", "mover", "cambiar"):
            return _dav_editar(cuentas, parameters, elegidas)
        if action in ("delete", "borrar", "eliminar", "cancelar"):
            return _dav_borrar(cuentas, parameters, elegidas)
        if action in ("status", "estado", "test"):
            from actions.cuentas_google import etiqueta
            return "Calendarios:\n" + "\n".join(
                f"{etiqueta(c)}: " + ("conectado" if (r := probar_calendario(c["user"], c["password"]))["ok"] else r["error"])
                for c in (elegidas or cuentas))
        return f"Acción '{action}' no reconocida. Usa: list, create, edit, delete."
    except _ErrorDav as e:
        return str(e)
    except Exception as e:
        return f"Error en Google Calendar: {e}"


# ── Punto de entrada ──────────────────────────────────────────────────────────

def google_calendar(parameters: dict, player=None) -> str:
    """Punto de entrada principal para la herramienta de Google Calendar."""
    from actions.cuentas_google import cargar_cuentas
    cuentas = [c for c in cargar_cuentas() if c.get("calendario", True)]
    if cuentas:
        with _lock:
            return _calendario_dav(cuentas, parameters or {})

    # Respaldo: OAuth de V3 (solo si el usuario subió google_credentials.json).
    try:
        from actions.google_auth import credentials_path
        hay_oauth = credentials_path() is not None
    except Exception:
        hay_oauth = False
    if not hay_oauth:
        return ("No tienes ningún calendario conectado. En Ajustes > Google añade tu cuenta con su contraseña de "
                "aplicación (la misma de Gmail) y deja activado 'Calendario'.")

    action = parameters.get("action", "list")
    with _lock:
        service, err = _get_service()
    if err:
        return err
    try:
        if action == "list":
            return _list_events(service, parameters)
        elif action == "create":
            return _create_event(service, parameters)
        elif action == "edit":
            return _edit_event(service, parameters)
        elif action == "delete":
            return _delete_event(service, parameters)
        else:
            return f"Accion '{action}' no reconocida. Usa: list, create, edit, delete."
    except Exception as e:
        return f"Error en Google Calendar: {e}"


# ── OAuth (respaldo de V3, sin cambios de comportamiento) ─────────────────────

def _get_service():
    from actions.google_auth import build_service
    return build_service("calendar", "v3", SCOPES, port=8091)


def _list_events(service, params):
    days = int(params.get("days_ahead", 7))
    tz = _get_timezone()
    _now_local = datetime.now().astimezone()
    now = _now_local.isoformat()
    time_max = (_now_local + timedelta(days=days)).isoformat()

    events_result = service.events().list(
        calendarId="primary", timeMin=now, timeMax=time_max, maxResults=15,
        singleEvents=True, orderBy="startTime", timeZone=tz,
    ).execute()
    events = events_result.get("items", [])
    if not events:
        return f"No hay eventos en los proximos {days} dias."

    lines = [f"Proximos eventos ({days} dias):"]
    for ev in events:
        start = ev["start"].get("dateTime", ev["start"].get("date", ""))
        try:
            dt = datetime.fromisoformat(start.replace("Z", "+00:00"))
            start_str = dt.strftime("%d/%m %H:%M")
        except Exception:
            start_str = start[:16]
        summary = ev.get("summary", "(sin titulo)")
        location = ev.get("location", "")
        loc_str = f" @ {location}" if location else ""
        lines.append(f"  [{ev['id'][:8]}] {start_str} — {summary}{loc_str}")
    return "\n".join(lines)


def _create_event(service, params):
    summary = params.get("summary", "")
    if not summary:
        return "Necesito al menos el titulo del evento (summary)."
    start_str = params.get("start", "")
    if not start_str:
        return "Necesito la fecha/hora de inicio (start). Ej: '2025-01-15 14:00' o '15/01/2025 14:00'."
    start_dt = _parse_datetime(start_str)
    if not start_dt:
        return f"No pude interpretar la fecha '{start_str}'. Usa formato YYYY-MM-DD HH:MM o DD/MM/YYYY HH:MM."
    end_str = params.get("end", "")
    end_dt = _parse_datetime(end_str) if end_str else None
    if not end_dt:
        end_dt = start_dt + timedelta(hours=1)

    tz = _get_timezone()
    event = {
        "summary": summary,
        "start": {"dateTime": start_dt.isoformat(), "timeZone": tz},
        "end": {"dateTime": end_dt.isoformat(), "timeZone": tz},
    }
    if params.get("description"):
        event["description"] = params["description"]
    if params.get("location"):
        event["location"] = params["location"]
    created = service.events().insert(calendarId="primary", body=event).execute()
    return f"Evento creado: '{summary}' el {start_dt.strftime('%d/%m/%Y %H:%M')}. ID: {created['id'][:8]}"


def _edit_event(service, params):
    event_id = params.get("event_id", "")
    if not event_id:
        return "Necesito el event_id del evento a editar. Usa action=list primero."
    full_id = _resolve_event_id(service, event_id)
    if not full_id:
        return f"No encontre un evento con id '{event_id}'."
    event = service.events().get(calendarId="primary", eventId=full_id).execute()
    if params.get("summary"):
        event["summary"] = params["summary"]
    if params.get("description"):
        event["description"] = params["description"]
    if params.get("location"):
        event["location"] = params["location"]
    tz = _get_timezone()
    if params.get("start"):
        dt = _parse_datetime(params["start"])
        if dt:
            event["start"] = {"dateTime": dt.isoformat(), "timeZone": tz}
    if params.get("end"):
        dt = _parse_datetime(params["end"])
        if dt:
            event["end"] = {"dateTime": dt.isoformat(), "timeZone": tz}
    service.events().update(calendarId="primary", eventId=full_id, body=event).execute()
    return f"Evento '{event.get('summary', '')}' actualizado."


def _delete_event(service, params):
    event_id = params.get("event_id", "")
    if not event_id:
        return "Necesito el event_id del evento a eliminar. Usa action=list primero."
    full_id = _resolve_event_id(service, event_id)
    if not full_id:
        return f"No encontre un evento con id '{event_id}'."
    service.events().delete(calendarId="primary", eventId=full_id).execute()
    return "Evento eliminado."


def _resolve_event_id(service, partial_id):
    if len(partial_id) > 12:
        return partial_id
    _now_local = datetime.now().astimezone()
    events_result = service.events().list(
        calendarId="primary", timeMin=_now_local.isoformat(),
        timeMax=(_now_local + timedelta(days=60)).isoformat(),
        maxResults=30, singleEvents=True, orderBy="startTime",
    ).execute()
    for ev in events_result.get("items", []):
        if ev["id"].startswith(partial_id):
            return ev["id"]
    return None
