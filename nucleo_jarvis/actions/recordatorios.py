"""recordatorios.py — Recordatorios y alarmas persistentes.

Se dispara en un momento exacto (fecha + hora) y hace que VIERNES avise al usuario
por voz y con un sonido. Se soportan expresiones naturales como 'en 5 minutos',
'en 2 horas', 'mañana a las 10', 'el lunes a las 9', etc.

- RECORDATORIO (kind=reminder): al sonar, VIERNES solo avisa el mensaje.
- ALARMA (kind=alarm): al sonar, suena el tono y VIERNES ejecuta una instrucción
  (decir la hora, noticias, abrir apps, YouTube...) guardada en 'action_prompt'.

El almacenamiento está SEPARADO por tipo, dentro de la carpeta `datos/`:
  - `datos/recordatorios.json`  -> recordatorios
  - `datos/alarmas.json`        -> alarmas

Sobreviven a los reinicios: un runner en segundo plano los revisa cada pocos seg.
"""
import json
import re
import threading
import time
import uuid
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path
from actions.tratamiento import trato

BASE_DIR = Path(__file__).resolve().parent.parent
REM_DIR = BASE_DIR / "datos"
REM_PATH = REM_DIR / "recordatorios.json"   # solo recordatorios (kind=reminder)
ALARM_PATH = REM_DIR / "alarmas.json"       # solo alarmas (kind=alarm)

# RLock: el runner toma el lock para el ciclo completo cargar→modificar→guardar
# y dentro llama a _load/_save, que también lo toman.
_lock = threading.RLock()


def _naive(dt: datetime) -> datetime:
    """Hora local sin zona. Un ISO con "-05:00" o "Z" (p. ej. desde la interfaz)
    hacía fallar la comparación con datetime.now() y el runner dejaba de
    disparar TODO lo que venía después en la lista."""
    if dt.tzinfo is not None:
        return dt.astimezone().replace(tzinfo=None)
    return dt

_DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
_DIAS_NORM = ["lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo"]
_MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
          "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
_MESES_NORM = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
               "agosto", "septiembre", "octubre", "noviembre", "diciembre"]


def _quitar_tildes(texto: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", texto)
        if unicodedata.category(c) != "Mn"
    )


# ══════════════════════════════════════════════════════════════════════
#  Parseo de fecha/hora en lenguaje natural  ->  datetime
# ══════════════════════════════════════════════════════════════════════

def _parse_hora(texto: str, base_date):
    """Extrae una hora del texto ('a las 10', 'a las 3 de la tarde', '22:30').

    Devuelve (hour, minute) o None si no hay hora explícita.
    """
    # [AUDITORÍA] Antes se tomaba como hora CUALQUIER número: "2026-07-11"
    # daba las 20:00 y "el 11 de julio" las 11:00; y "am" se detectaba dentro
    # de palabras ("llamar", "cama"). Ahora se quitan primero las fechas y solo
    # cuentan HH:MM, "a la(s) N", o "N am/pm / de la tarde…".
    t = re.sub(r"\d{4}-\d{2}-\d{2}(?:t\d{2}:\d{2}(?::\d{2})?)?", " ", texto)
    t = re.sub(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b", " ", t)
    t = re.sub(rf"\b\d{{1,2}}\s+(?:de\s+)?(?:{'|'.join(_MESES_NORM)})\b(?:\s+(?:de\s+)?\d{{4}})?", " ", t)
    t = re.sub(r"\ben\s+\d+\s*(?:segundo|seg|minuto|min|hora|hr|dia|semana)\w*", " ", t)

    pm = bool(re.search(r"de la tarde|de la noche|en la tarde|en la noche|por la tarde|por la noche"
                        r"|\bp\.?\s?m\b\.?", t))
    am = bool(re.search(r"de la manana|en la manana|por la manana|de la madrugada|\ba\.?\s?m\b\.?", t))
    mediodia = bool(re.search(r"mediodia|medio dia", t))

    m = (re.search(r"\b(\d{1,2}):(\d{2})\b", t)
         or re.search(r"\b(?:a\s+)?la[s]?\s+(\d{1,2})(?:\s*y\s*(\d{1,2}))?\b", t)
         or re.search(r"\b(\d{1,2})\s*(?:h|hrs|horas)?\s*(?=de la|en la|por la|\ba\.?\s?m\b|\bp\.?\s?m\b)", t))
    if not m:
        return None
    hour = int(m.group(1))
    minute = int(m.group(2)) if m.lastindex and m.lastindex >= 2 and m.group(2) else 0
    if hour > 23 or minute > 59:
        return None
    if "y media" in t[m.end():m.end() + 10]:
        minute = 30
    elif "y cuarto" in t[m.end():m.end() + 10]:
        minute = 15
    # Ajuste am/pm. "12 de la noche" es medianoche; "12 del mediodía", las 12.
    if pm and hour < 12:
        hour += 12
    elif pm and hour == 12 and "noche" in t:
        hour = 0
    if am and hour == 12:
        hour = 0
    if mediodia and hour == 0:
        hour = 12
    return (hour, minute)


def _resolver_fecha_base(t: str):
    """Resuelve la parte de FECHA del texto a un objeto date. Devuelve (date, encontrada)."""
    hoy = datetime.now().date()

    if "pasado manana" in t:
        return (hoy + timedelta(days=2), True)
    # [AUDITORÍA] "de/en/por la mañana" es una franja horaria, no el día de
    # mañana: "hoy a las 8 de la mañana" se programaba para MAÑANA.
    t_dia = re.sub(r"\b(?:de|en|por)\s+la\s+manana\b", " ", t)
    if re.search(r"\bmanana\b", t_dia):
        return (hoy + timedelta(days=1), True)
    if "hoy" in t or "esta noche" in t or "esta tarde" in t:
        return (hoy, True)

    # "el 11 de julio" / "11 de julio de 2026"
    m = re.search(r"(\d{1,2})\s+(?:de\s+)?([a-z]+)(?:\s+(?:de\s+)?(\d{4}))?", t)
    if m and m.group(2) in _MESES_NORM:
        dia = int(m.group(1))
        idx = _MESES_NORM.index(m.group(2)) + 1
        anio = int(m.group(3)) if m.group(3) else hoy.year
        try:
            cand = datetime(anio, idx, dia).date()
            if not m.group(3) and cand < hoy:
                cand = datetime(anio + 1, idx, dia).date()
            return (cand, True)
        except ValueError:
            pass

    # ISO / numérico dentro del texto
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", t)
    if m:
        try:
            return (datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).date(), True)
        except ValueError:
            pass

    # Día de la semana: próxima ocurrencia
    for idx, dia in enumerate(_DIAS_NORM):
        if re.search(rf"\b{dia}\b", t):
            delta = (idx - hoy.weekday()) % 7
            if delta == 0:
                delta = 7
            return (hoy + timedelta(days=delta), True)

    return (hoy, False)


def resolver_datetime(texto: str, hora_param: str = "") -> datetime | None:
    """Convierte una expresión natural a un datetime concreto.

    Soporta: 'en N segundos/minutos/horas', 'en 1 hora y 30 minutos',
    'mañana a las 10', 'hoy a las 22:00', 'a las 15:30', 'el lunes a las 9',
    '11 de julio a las 8', ISO. `hora_param` es una hora HH:MM opcional aparte.
    Devuelve None si no logra interpretarlo.
    """
    if not texto and not hora_param:
        return None
    # Fecha y hora ya exactas en ISO («2026-10-12T20:00», con o sin zona): se usan tal cual.
    # Antes el parser de horas borraba «T20:00» junto con la fecha y lo programaba a las 9:00.
    iso = (texto or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?", iso):
        try:
            return _naive(datetime.fromisoformat(iso.replace("Z", "+00:00").replace(" ", "T", 1)))
        except ValueError:
            pass
    t = _quitar_tildes((texto or "").strip().lower())
    ahora = datetime.now()

    # Expresiones especiales de duración (antes del mapeo genérico).
    t = t.replace("media hora", "30 minutos").replace("medio hora", "30 minutos")
    t = t.replace("un cuarto de hora", "15 minutos").replace("cuarto de hora", "15 minutos")
    t = t.replace("hora y media", "90 minutos")

    # Normalizar números escritos con palabras a dígitos ('un minuto' -> '1 minuto').
    _palabras_num = {
        "un": "1", "una": "1", "uno": "1", "dos": "2", "tres": "3", "cuatro": "4",
        "cinco": "5", "seis": "6", "siete": "7", "ocho": "8", "nueve": "9",
        "diez": "10", "once": "11", "doce": "12", "quince": "15", "veinte": "20",
        "treinta": "30",
    }
    _t_tokens = t.split()
    t = " ".join(_palabras_num.get(w, w) for w in _t_tokens)

    # ── Duraciones relativas: "en X ..." ──
    if t.startswith("en ") or "dentro de" in t:
        total = timedelta()
        encontrado = False
        for val, unit in re.findall(r"(\d+)\s*(segundo|seg|minuto|min|hora|hr|dia|semana)", t):
            n = int(val)
            encontrado = True
            if unit.startswith("seg"):
                total += timedelta(seconds=n)
            elif unit.startswith("min"):
                total += timedelta(minutes=n)
            elif unit.startswith("h"):
                total += timedelta(hours=n)
            elif unit.startswith("dia"):
                total += timedelta(days=n)
            elif unit.startswith("semana"):
                total += timedelta(weeks=n)
        if encontrado:
            # "en 3 días a las 8": la duración fija el DÍA y la hora se respeta.
            if total >= timedelta(days=1):
                hm_rel = _parse_hora(t, None)
                if hm_rel:
                    d = (ahora + total).date()
                    return datetime(d.year, d.month, d.day, hm_rel[0], hm_rel[1], 0)
            return ahora + total

    # ── Fecha + hora ──
    fecha, fecha_encontrada = _resolver_fecha_base(t)

    # Hora: primero el parámetro explícito HH:MM, luego el texto
    hm = None
    if hora_param and re.fullmatch(r"\d{1,2}:\d{2}", hora_param.strip()):
        h, mi = hora_param.strip().split(":")
        hm = (int(h), int(mi))
    if hm is None:
        hm = _parse_hora(t, fecha)

    if hm is None:
        # Sin hora explícita: si había fecha, usar 9:00 por defecto; si no, no se puede.
        if not fecha_encontrada:
            return None
        hm = (9, 0)

    dt = datetime(fecha.year, fecha.month, fecha.day, hm[0], hm[1], 0)

    # Si no se especificó fecha y la hora ya pasó hoy, pasar a mañana
    if not fecha_encontrada and dt <= ahora:
        dt += timedelta(days=1)

    return dt


# ══════════════════════════════════════════════════════════════════════
#  Persistencia
# ══════════════════════════════════════════════════════════════════════

def _read_file(path: Path) -> list:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception as e:
        # Se aparta el archivo dañado en vez de tratarlo como vacío y
        # sobrescribirlo en el próximo guardado.
        try:
            import shutil as _sh
            _sh.copy2(path, path.with_suffix(path.suffix + ".corrupto"))
            print(f"[Recordatorios] {path.name} ilegible ({e}); copia en .corrupto")
        except Exception:
            pass
        return []


def _write_file(path: Path, items: list) -> None:
    try:
        REM_DIR.mkdir(parents=True, exist_ok=True)
        # Escritura atómica: un cierre a mitad dejaba el JSON truncado, se leía
        # como lista vacía y el siguiente guardado borraba TODO.
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
        import os as _os
        _os.replace(tmp, path)
    except Exception as e:
        print(f"[Recordatorios] Error al guardar {path.name}: {e}")


def _migrar_si_hace_falta():
    """Migra alarmas antiguas guardadas en recordatorios.json a alarmas.json."""
    rem = _read_file(REM_PATH)
    if not any(r.get("kind") == "alarm" for r in rem):
        return
    solo_rem = [r for r in rem if r.get("kind") != "alarm"]
    alarmas_viejas = [r for r in rem if r.get("kind") == "alarm"]
    alarmas = _read_file(ALARM_PATH)
    ids = {a.get("id") for a in alarmas}
    for a in alarmas_viejas:
        # Quitar campos obsoletos (sound) de versiones anteriores.
        a.pop("sound", None)
        if a.get("id") not in ids:
            alarmas.append(a)
    _write_file(REM_PATH, solo_rem)
    _write_file(ALARM_PATH, alarmas)


def _load() -> list:
    """Carga TODOS los elementos (recordatorios + alarmas) unificados."""
    with _lock:
        _migrar_si_hace_falta()
        return _read_file(REM_PATH) + _read_file(ALARM_PATH)


def _save(items: list) -> None:
    """Guarda separando por tipo: recordatorios en un archivo, alarmas en otro."""
    with _lock:
        recordatorios_l = [r for r in items if r.get("kind") != "alarm"]
        alarmas_l = [r for r in items if r.get("kind") == "alarm"]
        _write_file(REM_PATH, recordatorios_l)
        _write_file(ALARM_PATH, alarmas_l)


def _con_lock(fn):
    """Cargar → modificar → guardar bajo el MISMO lock que el runner.

    Antes solo `_load` y `_save` tomaban el lock por separado: si el runner
    guardaba entre medias (al disparar otro aviso), un recordatorio recién
    creado o borrado se perdía."""
    import functools

    @functools.wraps(fn)
    def envuelta(*a, **k):
        with _lock:
            return fn(*a, **k)
    return envuelta


def _ordenar(items: list) -> list:
    """Ordena por momento de disparo (más próximo primero); disparados al final."""
    def clave(r):
        return (bool(r.get("fired")), r.get("trigger_at", "") or "9999")
    return sorted(items, key=clave)


# ══════════════════════════════════════════════════════════════════════
#  Formateo legible
# ══════════════════════════════════════════════════════════════════════

def _formatear_hora_12h(dt: datetime) -> str:
    h = dt.hour
    sufijo = "am" if h < 12 else "pm"
    h12 = h % 12
    if h12 == 0:
        h12 = 12
    if dt.minute == 0:
        return f"{h12} {sufijo}"
    return f"{h12}:{dt.minute:02d} {sufijo}"


def _etiqueta_cuando(dt: datetime) -> str:
    """Ej: 'hoy a las 9 pm', 'mañana a las 10 am', 'el sábado 11 de julio a las 8 am'."""
    hoy = datetime.now().date()
    delta = (dt.date() - hoy).days
    hora_txt = f"a las {_formatear_hora_12h(dt)}"
    if delta == 0:
        return f"hoy {hora_txt}"
    if delta == 1:
        return f"mañana {hora_txt}"
    dia_sem = _DIAS[dt.weekday()]
    fecha_exacta = f"{dt.day} de {_MESES[dt.month - 1]}"
    if 2 <= delta <= 7:
        return f"el próximo {dia_sem} {fecha_exacta} {hora_txt}"
    return f"el {dia_sem} {fecha_exacta} {hora_txt}"


def _resumen(r: dict) -> str:
    msg = r.get("message", "(sin descripción)")
    try:
        dt = datetime.fromisoformat(r.get("trigger_at", ""))
        cuando = _etiqueta_cuando(dt)
    except Exception:
        cuando = ""
    tipo = "alarma" if r.get("kind") == "alarm" else "recordatorio"
    rec = ""
    recur = r.get("recurrence")
    if recur == "daily":
        rec = " (cada día)"
    elif recur == "weekly":
        rec = " (cada semana)"
    elif recur == "weekdays":
        dias = r.get("weekdays") or []
        nombres = [_DIAS[d] for d in sorted(set(dias)) if 0 <= d <= 6]
        if nombres:
            rec = " (cada " + ", ".join(nombres) + ")"
    if cuando:
        return f"{tipo}: '{msg}' — {cuando}{rec}"
    return f"{tipo}: '{msg}'{rec}"


# ══════════════════════════════════════════════════════════════════════
#  CRUD
# ══════════════════════════════════════════════════════════════════════

def _norm_weekdays(weekdays) -> list:
    """Normaliza la lista de días (0=lunes..6=domingo), únicos y ordenados."""
    if not weekdays:
        return []
    try:
        return sorted(set(int(d) for d in weekdays if 0 <= int(d) <= 6))
    except Exception:
        return []


def _parse_weekdays_texto(texto: str) -> list:
    """Convierte nombres de días en español a índices (0=lunes..6=domingo).

    Acepta 'lunes, miércoles y viernes', 'lun mié vie', 'entre semana', 'fin de
    semana', 'todos los días', etc.
    """
    t = _quitar_tildes((texto or "").lower())
    if not t:
        return []
    if "entre semana" in t or "dias laborales" in t or "laborables" in t:
        return [0, 1, 2, 3, 4]
    if "fin de semana" in t or "finde" in t:
        return [5, 6]
    if "todos los dias" in t or "diario" in t or "cada dia" in t:
        return [0, 1, 2, 3, 4, 5, 6]
    dias = []
    for idx, nombre in enumerate(_DIAS_NORM):
        # Emparejar por prefijo de 3 letras (lun, mar, mie...) o nombre completo.
        if nombre in t or nombre[:3] in t:
            dias.append(idx)
    return sorted(set(dias))


@_con_lock
def crear_recordatorio(message: str, when: str = "", time_param: str = "",
                       kind: str = "reminder", recurrence: str = "none",
                       action_prompt: str = "", weekdays=None,
                       trigger_at_iso: str = "") -> dict | None:
    """Crea y persiste un recordatorio/alarma. Devuelve el objeto o None si la fecha es inválida.

    - reminder: al sonar, VIERNES anuncia `message`.
    - alarm: al sonar, suena el tono y VIERNES ejecuta `action_prompt` con sus
      herramientas (decir la hora, noticias, abrir apps, YouTube, etc.).

    recurrence: none | daily | weekly | weekdays. Si es 'weekdays', `weekdays` es
    una lista de enteros 0=lunes .. 6=domingo con los días a repetir.

    trigger_at_iso: si se da, fija el instante exacto directamente (ISO), sin
    interpretar `when` (lo usa la interfaz, evita placeholders en el pasado).
    """
    if trigger_at_iso:
        try:
            dt = _naive(datetime.fromisoformat(trigger_at_iso.replace("Z", "+00:00")))
        except Exception:
            return None
    else:
        dt = resolver_datetime(when or "", time_param or "")
    if dt is None:
        return None
    wd = _norm_weekdays(weekdays)
    rec = recurrence if recurrence in ("daily", "weekly", "weekdays") else "none"
    if rec == "weekdays" and not wd:
        rec = "none"
    item = {
        "id": uuid.uuid4().hex[:12],
        "message": (message or "").strip(),
        "trigger_at": dt.replace(microsecond=0).isoformat(),
        "kind": "alarm" if str(kind).lower() == "alarm" else "reminder",
        "recurrence": rec,
        "weekdays": wd,
        "action_prompt": (action_prompt or "").strip(),
        "enabled": True,   # activada; se puede desactivar sin borrarla
        "fired": False,
        "created_at": datetime.now().isoformat(),
    }
    items = _load()
    items.append(item)
    _save(items)
    return item


@_con_lock
def set_enabled(rem_id: str, enabled: bool) -> dict | None:
    """Activa o desactiva una alarma/recordatorio sin eliminarlo.

    Al reactivar una alarma de una sola vez que ya sonó (o cuya hora ya pasó),
    se reprograma automáticamente al próximo momento válido.
    """
    items = _load()
    encontrado = None
    for r in items:
        if r.get("id") == rem_id:
            encontrado = r
            break
    if not encontrado:
        return None
    encontrado["enabled"] = bool(enabled)
    if enabled:
        # Reactivar: si ya sonó o la hora pasó, reprogramar al futuro.
        encontrado["fired"] = False
        try:
            dt = datetime.fromisoformat(encontrado.get("trigger_at", ""))
            if dt <= datetime.now():
                nuevo = _reprogramar_futuro(encontrado, dt)
                if nuevo is not None:
                    encontrado["trigger_at"] = nuevo.replace(microsecond=0).isoformat()
        except Exception:
            pass
    _save(items)
    return encontrado


def _reprogramar_futuro(item: dict, dt: datetime):
    """Devuelve el próximo datetime futuro para reactivar una alarma vencida.

    - Con recurrencia: usa la lógica de recurrencia hasta pasar el momento actual.
    - Sin recurrencia: mueve a hoy/mañana conservando la hora.
    """
    ahora = datetime.now()
    rec = item.get("recurrence", "none")
    if rec in ("daily", "weekly", "weekdays"):
        cur = dt
        for _ in range(1200):  # límite de seguridad (~3 años de diarios)
            nxt = _siguiente_disparo(item, cur)
            if nxt is None:
                break
            if nxt > ahora:
                return nxt
            cur = nxt
        return None
    # Sin recurrencia: misma hora, hoy si aún no pasó, si no mañana.
    candidato = dt.replace(year=ahora.year, month=ahora.month, day=ahora.day)
    if candidato <= ahora:
        candidato += timedelta(days=1)
    return candidato


@_con_lock
def editar_recordatorio(rem_id: str, message: str = None, when: str = None,
                        time_param: str = None, recurrence: str = None,
                        kind: str = None, action_prompt: str = None, weekdays=None) -> dict | None:
    items = _load()
    encontrado = None
    for r in items:
        if r.get("id") == rem_id:
            encontrado = r
            break
    if not encontrado:
        return None
    if message is not None and str(message).strip():
        encontrado["message"] = str(message).strip()
    if (when is not None and str(when).strip()) or (time_param is not None and str(time_param).strip()):
        dt = resolver_datetime(when or "", time_param or "")
        if dt is not None:
            encontrado["trigger_at"] = dt.replace(microsecond=0).isoformat()
            encontrado["fired"] = False  # reprogramado
            encontrado["enabled"] = True
    if kind is not None and str(kind).lower() in ("alarm", "reminder"):
        encontrado["kind"] = str(kind).lower()
    if action_prompt is not None:
        encontrado["action_prompt"] = str(action_prompt).strip()
    if weekdays is not None:
        if isinstance(weekdays, str):
            weekdays = _parse_weekdays_texto(weekdays)
        encontrado["weekdays"] = _norm_weekdays(weekdays)
    if recurrence is not None and recurrence in ("daily", "weekly", "weekdays", "none"):
        rec = recurrence
        if rec == "weekdays" and not encontrado.get("weekdays"):
            rec = "none"
        encontrado["recurrence"] = rec
    _save(items)
    return encontrado


@_con_lock
def editar_recordatorio_exacto(rem_id: str, message: str = None,
                               trigger_at_iso: str = None, recurrence: str = None,
                               kind: str = None, action_prompt: str = None,
                               weekdays=None) -> dict | None:
    """Edición directa desde la interfaz con fecha/hora ya en ISO (input date+time)."""
    items = _load()
    encontrado = None
    for r in items:
        if r.get("id") == rem_id:
            encontrado = r
            break
    if not encontrado:
        return None
    if message is not None and str(message).strip():
        encontrado["message"] = str(message).strip()
    if trigger_at_iso:
        try:
            dt = _naive(datetime.fromisoformat(str(trigger_at_iso).replace("Z", "+00:00")))
            encontrado["trigger_at"] = dt.replace(microsecond=0).isoformat()
            encontrado["fired"] = False
        except Exception:
            pass
    if weekdays is not None:
        encontrado["weekdays"] = _norm_weekdays(weekdays)
    if recurrence is not None and recurrence in ("daily", "weekly", "weekdays", "none"):
        rec = recurrence
        if rec == "weekdays" and not encontrado.get("weekdays"):
            rec = "none"
        encontrado["recurrence"] = rec
    if kind is not None and str(kind).lower() in ("alarm", "reminder"):
        encontrado["kind"] = str(kind).lower()
    if action_prompt is not None:
        encontrado["action_prompt"] = str(action_prompt).strip()
    _save(items)
    return encontrado


@_con_lock
def eliminar_recordatorio(rem_id: str) -> dict | None:
    items = _load()
    eliminado = None
    nuevos = []
    for r in items:
        if r.get("id") == rem_id and eliminado is None:
            eliminado = r
            continue
        nuevos.append(r)
    if eliminado:
        _save(nuevos)
    return eliminado


def _ordenar_lista(items: list) -> list:
    """Ordena: activas y próximas primero; desactivadas al final."""
    def clave(r):
        # (desactivada?, ya sonó?, momento)
        return (r.get("enabled") is False, bool(r.get("fired")),
                r.get("trigger_at", "") or "9999")
    return sorted(items, key=clave)


def listar_pendientes() -> list:
    # Recordatorios: mostrar solo los que aún no han sonado (comportamiento previo).
    return _ordenar([r for r in _load()
                     if r.get("kind", "reminder") != "alarm" and not r.get("fired")])


_HISTORIAL_DIAS = 30


def listar_todo() -> list:
    """Lo que ve la interfaz: recordatorios pendientes, TODAS las alarmas (activas y
    desactivadas) y el historial de recordatorios que ya sonaron (últimos 30 días).

    Antes la interfaz pedía «todo» pero recibía `listar_pendientes()`, que dejaba
    fuera todas las alarmas y lo que ya había sonado: se creaban, se guardaban en
    disco y funcionaban, pero la lista nunca las mostraba.
    """
    limite = datetime.now() - timedelta(days=_HISTORIAL_DIAS)

    def reciente(r):
        try:
            return _naive(datetime.fromisoformat(str(r.get("trigger_at", "")))) >= limite
        except Exception:
            return True

    items = _load()
    # Próximos (recordatorios y alarmas activas) por hora; luego alarmas apagadas; al final el historial.
    activos = [r for r in items if not r.get("fired") and r.get("enabled") is not False]
    historial = [r for r in items if r.get("kind") != "alarm" and r.get("fired") and reciente(r)]
    apagadas = [r for r in items if r not in activos and not (r.get("kind") != "alarm" and r.get("fired"))]
    activos.sort(key=lambda r: r.get("trigger_at", "") or "9999")
    apagadas.sort(key=lambda r: r.get("trigger_at", ""), reverse=True)
    historial.sort(key=lambda r: r.get("trigger_at", ""), reverse=True)
    return activos + apagadas + historial


def listar_pendientes_por_tipo(kind: str) -> list:
    """Lista de un tipo. Las ALARMAS se muestran SIEMPRE (activas y desactivadas)
    para poder reactivarlas; los recordatorios solo mientras estén pendientes."""
    k = "alarm" if str(kind).lower() == "alarm" else "reminder"
    if k == "alarm":
        return _ordenar_lista([r for r in _load() if r.get("kind") == "alarm"])
    return _ordenar([r for r in _load()
                     if r.get("kind", "reminder") == "reminder" and not r.get("fired")])


@_con_lock
def eliminar_varios(ids: list) -> list:
    """Borra de una vez (una sola carga y un solo guardado) los elementos con esos ids. Devuelve los borrados."""
    quitar = {str(i) for i in ids}
    items = _load()
    borrados = [r for r in items if r.get("id") in quitar]
    if borrados:
        _save([r for r in items if r.get("id") not in quitar])
    return borrados


# ══════════════════════════════════════════════════════════════════════
#  Qué elemento nombró el usuario (editar / borrar por voz)
# ══════════════════════════════════════════════════════════════════════
# Antes se buscaba `message` como subcadena exacta y se tomaba el PRIMERO del archivo, aunque ya hubiera sonado.
# Probado el 30/10/2026 con 8 formas típicas de pedir un borrado, solo 1 funcionaba: «el recordatorio de llamar a
# mamá» (palabras de más), «llamar a mama» (sin tilde), «borra el 1» (número de la lista), «todos» y «la alarma de
# las 6» (por la hora) no encontraban nada, y «apagar la luz» borraba uno viejo que ya había sonado y dejaba el pendiente.

# Palabras que el modelo arrastra de la frase del usuario y que no identifican nada.
_RELLENO = frozenset("""el la los las lo un una unos unas de del al a para que mi mis su sus tu tus y o e por favor con
    recordatorio recordatorios recordar recuerdame alarma alarmas aviso avisos borra borrar borrame borralos borralas
    elimina eliminar eliminalos eliminalas cancela cancelar cancelalos cancelalas quita quitar quitalos quitalas limpia
    limpiar vacia vaciar lista tambien este esta estos estas ese esa esos esas ya""".split())
# Palabras de momento: identifican por la FECHA o la HORA, no por el texto.
_TIEMPO = frozenset("""hoy manana pasado tarde noche madrugada mediodia medio dia am pm punto media cuarto en semana
    lunes martes miercoles jueves viernes sabado domingo""".split()) | frozenset(_MESES_NORM)
# En qué estado están los que nombra: «los que ya sonaron», «las alarmas apagadas», «los pendientes».
_ESTADOS = {
    "sonado": frozenset("""sono sonaron sonado sonados sonadas viejo viejos vieja viejas antiguos antiguas pasados
        pasadas vencidos vencidas caducados caducadas historial""".split()),
    "apagado": frozenset("apagados apagadas desactivados desactivadas inactivos inactivas".split()),
    "pendiente": frozenset("pendientes proximos proximas activos activas faltan".split()),
}
_PAL_ESTADO = frozenset().union(*_ESTADOS.values())
_TODOS = frozenset({"todo", "todos", "todas"})
_ORDINALES = {"primero": 1, "primer": 1, "primera": 1, "segundo": 2, "segunda": 2, "tercero": 3, "tercer": 3,
              "tercera": 3, "cuarta": 4, "quinto": 5, "quinta": 5, "ultimo": -1, "ultima": -1}
_AMPM = re.compile(r"(?:de|en|por) la (?:manana|tarde|noche|madrugada)|mediodia|medio dia|\b[ap]\.?\s?m\b")
# Franjas del día («los de la noche», «los de esta tarde»), con los mismos cortes que el saludo de VIERNES.
_FRANJAS = (
    (re.compile(r"(?:de|en|por) la madrugada"), frozenset(range(0, 5))),
    (re.compile(r"(?:de|en|por) la manana"), frozenset(range(5, 12))),
    (re.compile(r"(?:de|en|por) la tarde|esta tarde"), frozenset(range(12, 19))),
    (re.compile(r"(?:de|en|por) la noche|esta noche"), frozenset(range(19, 24)) | frozenset(range(0, 5))),
)
# «todos MENOS el de mamá»
_EXCEPTO = re.compile(r"\b(?:menos|excepto|salvo|sin contar|pero no)\b")
# Corte entre varios nombrados juntos («el de la luz y el de mamá», «el 1, el 3»). Solo delante de un artículo (o de un
# número tras coma), para no partir un recordatorio que lleva «y» («Despertar y encender la luz») ni «las 6 y 30».
_Y_VARIOS = re.compile(r"\s*,\s*(?=(?:el|la|los|las|lo)\b|\d)|\s+(?:y|e)\s+(?:tambien\s+)?(?=(?:el|la|los|las|lo)\b)")
_NUMEROS = re.compile(r"(?:(?:el|la|los|las|numeros?)\s+)?\d{1,2}(?:\s*(?:,|y|e)\s*(?:el\s+|la\s+)?\d{1,2})+")


def _norm(texto: str) -> str:
    return _quitar_tildes(str(texto or "").lower()).strip()


def _raiz(w: str) -> str:
    """Plural → singular de andar por casa («luces» → «luz», «reuniones» → «reunion»): basta para comparar."""
    if len(w) > 4 and w.endswith("ces"):
        return w[:-3] + "z"
    if len(w) > 4 and w.endswith("es") and w[-3] not in "aeiou":
        return w[:-2]
    if len(w) > 3 and w.endswith("s"):
        return w[:-1]
    return w


def _palabras(texto: str) -> list:
    """Las palabras que de verdad nombran algo (sin relleno, sin palabras de hora, sin números)."""
    return [_raiz(w) for w in re.findall(r"[a-z0-9]+", _norm(texto))
            if w not in _RELLENO and w not in _TIEMPO and w not in _TODOS and w not in _PAL_ESTADO and not w.isdigit()]


def _coincide(a: str, b: str) -> bool:
    return a == b or (min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a)))


def _puntaje(busca: list, r: dict) -> float:
    """Qué parte de lo que dijo el usuario está en el texto del elemento (1 = todo)."""
    suyas = _palabras(r.get("message", ""))
    if not busca or not suyas:
        return 0.0
    return sum(1 for w in busca if any(_coincide(w, s) for s in suyas)) / len(busca)


def _posicion(valor: str):
    """«2», «el 2», «el segundo», «la última» → número en la lista que lee VIERNES (-1 = la última)."""
    m = re.fullmatch(r"(?:el |la )?(?:numero |num )?(\d{1,2}|[a-z]+)(?: (?:recordatorio|alarma))?", _norm(valor))
    if not m:
        return None
    w = m.group(1)
    return int(w) if w.isdigit() else _ORDINALES.get(w)


def _filtros(t: str, hora_hhmm: str = "") -> dict:
    """Lo que acota la frase (ya normalizada): hora («la de las 6»), día («mañana», «el lunes», «el 5 de noviembre»),
    mes («los de noviembre»), franja («los de la noche») y estado («los que ya sonaron»). Antes solo contaba la hora: con
    «todos los de mañana» el «mañana» se ignoraba y se borraba TODO."""
    f: dict = {}
    hhmm = str(hora_hhmm or "").strip()
    if re.fullmatch(r"\d{1,2}:\d{2}", hhmm):
        h, mi = (int(x) for x in hhmm.split(":"))
        f["hora"] = (h, mi, True, True)
    else:
        hm = _parse_hora(t, None)
        if hm:
            ampm = bool(_AMPM.search(t)) or hm[0] == 0 or hm[0] > 12
            con_minutos = bool(re.search(r"\d:\d{2}|y media|y cuarto|\by \d{1,2}\b", t))
            f["hora"] = (hm[0], hm[1], ampm, con_minutos)
    fecha, con_fecha = _resolver_fecha_base(t)
    if con_fecha:
        f["fecha"] = fecha
    else:
        m = re.search(r"\b(?:de|en|del mes de)\s+(" + "|".join(_MESES_NORM) + r")\b", t)
        if m:
            f["mes"] = _MESES_NORM.index(m.group(1)) + 1
    if "hora" not in f:
        for patron, horas in _FRANJAS:
            if patron.search(t):
                f["franja"] = horas
                break
    palabras = set(t.split())
    for estado, ws in _ESTADOS.items():
        if palabras & ws:
            f["estado"] = estado
            break
    return f


def _pasa(r: dict, f: dict) -> bool:
    """¿El elemento cumple lo que acota la frase?"""
    if any(k in f for k in ("hora", "fecha", "mes", "franja")):
        try:
            dt = _naive(datetime.fromisoformat(str(r.get("trigger_at", ""))))
        except Exception:
            return False
        if "hora" in f:
            h, mi, ampm, con_minutos = f["hora"]
            horas = {h} if ampm else {h % 12, h % 12 + 12}       # «las 6» sin am/pm: las 6 o las 18
            if dt.hour not in horas or (con_minutos and dt.minute != mi):
                return False
        if "fecha" in f and dt.date() != f["fecha"]:
            return False
        if "mes" in f and dt.month != f["mes"]:
            return False
        if "franja" in f and dt.hour not in f["franja"]:
            return False
    estado = f.get("estado")
    if estado == "sonado" and not r.get("fired"):
        return False
    if estado == "apagado" and r.get("enabled") is not False:
        return False
    if estado == "pendiente" and (r.get("fired") or r.get("enabled") is False):
        return False
    return True


def _tipo(t: str, kind: str = "") -> str:
    """alarm / reminder / "" (los dos). Lo que dice la frase manda sobre `kind`."""
    al, rec = bool(re.search(r"\balarmas?\b", t)), bool(re.search(r"\b(?:recordatorios?|avisos?)\b", t))
    if al and rec:
        return ""
    if al or rec:
        return "alarm" if al else "reminder"
    k = str(kind or "").strip().lower()
    return k if k in ("alarm", "reminder") else ""


def _en_bloque(t: str) -> bool:
    """«todos», «los de mañana», «las alarmas», «mis recordatorios»: habla de VARIOS a la vez, no de uno."""
    return bool(re.search(r"\b(?:todo|todos|todas|recordatorios|alarmas|avisos)\b", t)
                or re.match(r"(?:los|las|mis|tus|sus|estos|estas|esos|esas)\b(?!\s+\d)", t))


def _pendientes_voz() -> list:
    """Lo que VIERNES lee al listar, en el mismo orden: el número que diga el usuario («borra el 2») sale de aquí."""
    return _ordenar(listar_pendientes() + [
        a for a in listar_pendientes_por_tipo("alarm")
        if a.get("enabled") is not False and not a.get("fired")
    ])


def _unicos(lista: list) -> list:
    vistos, out = set(), []
    for r in lista:
        if r.get("id") not in vistos:
            vistos.add(r.get("id"))
            out.append(r)
    return out


def _por_ids(valor: str, items: list, pendientes: list):
    """Ids reales o números de la lista, uno o varios («abc123», «2», «1, 3», «el 1 y el 3»). Devuelve (elegidos, faltan)."""
    por_id = {r.get("id"): r for r in items}
    elegidos, faltan = [], []
    for tk in re.split(r"[\s,;]+", _norm(valor)):
        if not tk or tk in ("el", "la", "los", "las", "y", "e", "numero", "numeros", "num"):
            continue
        if tk in por_id:
            elegidos.append(por_id[tk])
            continue
        pos = _posicion(tk)
        if pos is not None and pendientes and (pos == -1 or 1 <= pos <= len(pendientes)):
            elegidos.append(pendientes[pos - 1 if pos > 0 else -1])
            continue
        faltan.append(tk)
    return _unicos(elegidos), faltan


def _buscar(parameters: dict, hora_en_parametros: bool = True):
    """A qué elemento(s) se refiere el usuario. Devuelve (elegidos, motivo, nota):
      motivo: "" (uno claro), "todos" (varios, pedidos así), "varios" (hay que preguntar cuál) o "ninguno";
      nota: si falló, la parte de la frase que no se encontró; si no, una aclaración para la respuesta.
    Entiende uno («el de la luz»), varios a la vez («todos», «los de mañana», «las alarmas que ya sonaron», «el de la luz
    y el de mamá», «el 1 y el 3») y excepciones («todos menos el de mamá»).
    Con UNO prioriza lo PENDIENTE: lo que ya sonó solo se toca si no hay un pendiente que encaje.
    `hora_en_parametros=False` (al editar): `when`/`time` son la hora NUEVA, no sirven para identificar."""
    items = _load()
    pendientes = _pendientes_voz()
    ids_pend = {r.get("id") for r in pendientes}
    resto = [r for r in items if r.get("id") not in ids_pend]
    rem_id = str(parameters.get("id", "") or parameters.get("task_id", "")).strip()
    texto = str(parameters.get("message", "") or "").strip()
    kind = parameters.get("kind", "")
    cuando = _norm(" ".join(str(parameters.get(k, "") or "") for k in ("when", "date"))) if hora_en_parametros else ""
    hora = parameters.get("time", "") if hora_en_parametros else ""

    if rem_id:
        elegidos, faltan = _por_ids(rem_id, items, pendientes)
        if elegidos and not faltan:
            return elegidos, ("todos" if len(elegidos) > 1 else ""), ""
        if not texto:
            return [], "ninguno", ""             # un id que no existe: no se adivina cuál quería

    def una(parte: str, bloque: bool):
        """(elegidos, motivo, que_se_repiten_y_no_se_tocaron) para UNA referencia."""
        pos = _posicion(parte)
        if pos is not None:
            if pendientes and (pos == -1 or 1 <= pos <= len(pendientes)):
                return [pendientes[pos - 1 if pos > 0 else -1]], "", []
            return [], "ninguno", []
        f = _filtros(f"{cuando} {parte}".strip(), hora)
        tipo = _tipo(parte, kind)
        busca = _palabras(parte)

        def encajan(pool, con_tipo=True):
            out = []
            for r in pool:
                if con_tipo and tipo and r.get("kind", "reminder") != tipo:
                    continue
                if not _pasa(r, f):
                    continue
                p = _puntaje(busca, r) if busca else 1.0
                if p >= 0.6:
                    out.append((p, r))
            return out

        if bloque:
            # Varios a la vez: todo lo que encaje, pendiente o ya sonado, y aquí el tipo SÍ filtra.
            elegidos = [r for _, r in encajan(items)]
            saltados = []
            if not busca and ("fecha" in f or "mes" in f):
                # «Los de mañana» habla de lo de ese día: una alarma que se repite cada día no se borra entera
                # solo porque su próximo aviso cae mañana.
                saltados = [r for r in elegidos if r.get("recurrence", "none") != "none"]
                elegidos = [r for r in elegidos if r not in saltados]
            return elegidos, ("todos" if elegidos else "ninguno"), saltados
        if not busca and not f:
            # «borra el recordatorio» sin más: solo vale si hay uno solo pendiente.
            pool = [r for r in pendientes if not tipo or r.get("kind", "reminder") == tipo] or pendientes
            return pool, ("" if len(pool) == 1 else "varios" if pool else "ninguno"), []
        for pool in (pendientes, resto):
            # Con uno, el tipo es preferencia, no filtro: el modelo pone kind=reminder por defecto aunque sea una alarma.
            cand = encajan(pool) or encajan(pool, con_tipo=False)
            if cand:
                mejor = max(p for p, _ in cand)
                tops = [r for p, r in cand if p == mejor]
                return tops, ("" if len(tops) == 1 else "varios"), []
        return [], "ninguno", []

    t = _norm(texto)
    partes = _EXCEPTO.split(t, maxsplit=1)
    base, excepto = partes[0].strip(), (partes[1].strip() if len(partes) > 1 else "")
    saltados: list = []
    if _NUMEROS.fullmatch(base):
        elegidos, faltan = _por_ids(base, items, pendientes)
        if faltan or not elegidos:
            return [], "ninguno", f"«{' '.join(faltan) or base}»"
        motivo = "todos" if len(elegidos) > 1 else ""
    else:
        bloque = _en_bloque(base) or bool(excepto)
        elegidos, motivo, saltados = una(base, bloque)
        trozos = [p.strip() for p in _Y_VARIOS.split(base) if p.strip()]
        if not bloque and motivo == "ninguno" and len(trozos) > 1:
            # La frase entera no es UNO: ¿nombró varios? («el de la luz y el de mamá»). Si alguno no está claro, no
            # se borra nada y se pregunta por ese.
            juntos = []
            for p in trozos:
                e, m, s = una(p, _en_bloque(p))
                if m in ("ninguno", "varios"):
                    return e, m, f"«{p}»"
                juntos += e
                saltados += s
            elegidos, motivo = _unicos(juntos), "todos"
    if excepto and elegidos:
        # Lo que se excluye se busca en bloque: si «el de mamá» encaja con dos, se salvan los dos (lo seguro).
        quitar = set()
        for p in [x.strip() for x in _Y_VARIOS.split(excepto) if x.strip()]:
            e, _, _ = una(p, True)
            quitar |= {r.get("id") for r in e}
        elegidos = [r for r in elegidos if r.get("id") not in quitar]
        if not elegidos:
            motivo = "ninguno"
    nota = ""
    if saltados and motivo == "todos":
        nombres = ", ".join(f"'{r.get('message')}'" for r in saltados[:3])
        nota = f" No toqué {len(saltados)} que se repiten ({nombres}); si también quiere borrarlos, que los nombre."
    return elegidos, motivo, nota


def _linea(i: int, r: dict) -> str:
    estado = " (ya sonó)" if r.get("fired") else (" (apagada)" if r.get("enabled") is False else "")
    return f"{i}. {_resumen(r)}{estado} [id: {r.get('id')}]"


def _no_claro(motivo: str, candidatos: list, que: str, borrar: bool = False, parte: str = "") -> str:
    """Respuesta cuando no hay un único elemento claro: le da al modelo con qué preguntar (y los ids para la 2.ª vuelta).
    `parte`: el trozo de la frase que falló cuando nombró varios («el de la luz y el de la tía») — no se borró nada."""
    de = f"Con {parte} " if parte else ""
    if motivo == "varios":
        lineas = [f"{de}{'hay' if parte else 'Hay'} {len(candidatos)} que encajan; pregúntale cuál {que}"
                  f"{' (o si son todos)' if borrar else ''}{'; todavía no borré nada' if parte else ''}:"]
        lineas += [_linea(i, r) for i, r in enumerate(candidatos[:8], 1)]
        lineas.append("[Cuando lo diga, llama otra vez con el id de ese"
                      + (", o con message='todos'.]" if borrar else ".]"))
        return "\n".join(lineas)
    hay = _pendientes_voz()
    otros = [r for r in _ordenar(_load()) if r not in hay]
    if not hay and not otros:
        return f"No hay ningún recordatorio ni alarma guardado, {trato()}."
    lineas = [(f"No encontré {parte}, así que no borré nada." if parte and borrar else
               f"No encontré {parte}." if parte else "No encontré ninguno que encaje con lo que pidió.")
              + " Lo que hay guardado ahora:"]
    lineas += [_linea(i, r) for i, r in enumerate((hay + otros)[:10], 1)]
    lineas.append("[Pregúntale cuál de estos es, o vuelve a llamar con su id.]")
    return "\n".join(lineas)


def _cuando(r: dict) -> str:
    try:
        return _etiqueta_cuando(datetime.fromisoformat(r.get("trigger_at", "")))
    except Exception:
        return ""


def _refrescar_ui(player) -> None:
    if player:
        try:
            player._eval_js("if(window.recargarRecordatorios) window.recargarRecordatorios();")
        except Exception:
            pass


# ══════════════════════════════════════════════════════════════════════
#  Herramienta (para la IA)
# ══════════════════════════════════════════════════════════════════════

def recordatorios(parameters: dict, player=None) -> str:
    """Gestiona recordatorios y alarmas. Acciones: list | add | edit | delete."""
    action = str(parameters.get("action", "list")).lower().strip()

    if action in ("list", "read", "leer", "listar"):
        # Recordatorios pendientes + alarmas ACTIVAS (antes las alarmas nunca
        # salían aunque el mensaje dijera "ni alarmas").
        pend = _pendientes_voz()
        # Lo que ya sonó o está apagado no se lee, pero sigue en la lista de la interfaz: si el usuario lo ve ahí
        # y pide borrarlo, el modelo tiene que saber que existe.
        otros = len(_load()) - len(pend)
        nota = (f"\n[Además hay {otros} que ya sonaron o están apagados; siguen en la lista de la interfaz. "
                "Si pide borrarlos: delete con su nombre, con message='los que ya sonaron' o con message='todos'.]"
                ) if otros else ""
        if not pend:
            return f"No tienes recordatorios ni alarmas pendientes, {trato()}." + nota
        lineas = [f"Tienes {len(pend)} recordatorio(s)/alarma(s) pendiente(s):"]
        lineas += [_linea(i, r) for i, r in enumerate(pend, 1)]
        return "\n".join(lineas) + nota

    if action in ("add", "create", "crear", "nuevo", "agregar", "set"):
        message = str(parameters.get("message", "") or parameters.get("description", "")).strip()
        when = str(parameters.get("when", "") or parameters.get("date", "")).strip()
        time_param = str(parameters.get("time", "")).strip()
        kind = str(parameters.get("kind", "reminder")).strip().lower()
        recurrence = str(parameters.get("recurrence", "none")).strip().lower()
        action_prompt = str(parameters.get("action_prompt", "")).strip()
        weekdays = parameters.get("weekdays", None)
        # Aceptar días como texto: 'lunes,miercoles' o lista de nombres.
        if isinstance(weekdays, str):
            weekdays = _parse_weekdays_texto(weekdays)
        elif isinstance(weekdays, list) and weekdays and isinstance(weekdays[0], str):
            weekdays = _parse_weekdays_texto(",".join(weekdays))
        # Para una alarma, si no hay action_prompt explícito, usar el message como instrucción.
        if kind == "alarm" and not action_prompt and message:
            action_prompt = message
        if not message and action_prompt:
            message = action_prompt
        if not message:
            return f"¿Qué quieres que te recuerde o qué debe hacer la alarma, {trato()}?"
        if not when and not time_param:
            return f"¿Para cuándo lo programo, {trato()}? (ej: en 5 minutos, mañana a las 10)"
        item = crear_recordatorio(message, when, time_param, kind, recurrence, action_prompt, weekdays)
        if item is None:
            return (f"No pude entender la fecha u hora, {trato()}. "
                    "Prueba con algo como 'en 10 minutos', 'hoy a las 9 de la noche' o 'mañana a las 8'.")
        cuando = _etiqueta_cuando(datetime.fromisoformat(item["trigger_at"]))
        tipo = "Alarma" if item["kind"] == "alarm" else "Recordatorio"
        if player:
            try:
                player.write_log(f"[{tipo}] creado: {message} — {cuando}")
                player._eval_js("if(window.recargarRecordatorios) window.recargarRecordatorios();")
            except Exception:
                pass
        return f"{tipo} {'programada' if item['kind'] == 'alarm' else 'programado'}: '{message}', {cuando}."

    if action in ("edit", "editar", "update", "actualizar", "modificar"):
        # El texto nuevo SOLO sale de new_message: antes, si no venía, se usaba `message` (lo que identifica) y el
        # recordatorio quedaba renombrado como «el de la luz».
        message = parameters.get("new_message", None)
        when = parameters.get("when", None) or parameters.get("date", None)
        time_param = parameters.get("time", None)
        recurrence = parameters.get("recurrence", None)
        elegidos, motivo, nota = _buscar(parameters, hora_en_parametros=False)
        if motivo == "todos" and len(elegidos) == 1:
            motivo = ""
        if motivo:
            return _no_claro("varios" if motivo == "todos" else motivo, elegidos, "quiere cambiar",
                             parte=nota if motivo in ("varios", "ninguno") else "")
        rem_id = elegidos[0]["id"]
        r = editar_recordatorio(rem_id, message=message, when=when,
                                time_param=time_param, recurrence=recurrence,
                                kind=parameters.get("kind", None),
                                action_prompt=parameters.get("action_prompt", None),
                                weekdays=parameters.get("weekdays", None))
        if r is None:
            return _no_claro("ninguno", [], "quiere cambiar")
        _refrescar_ui(player)
        return f"{'Alarma actualizada' if r.get('kind') == 'alarm' else 'Recordatorio actualizado'}: {_resumen(r)}."

    if action in ("delete", "eliminar", "borrar", "remove", "cancel", "cancelar"):
        elegidos, motivo, nota = _buscar(parameters)
        if motivo in ("varios", "ninguno"):
            return _no_claro(motivo, elegidos, "quiere borrar", borrar=True, parte=nota)
        borrados = eliminar_varios([r["id"] for r in elegidos])
        if not borrados:
            return _no_claro("ninguno", [], "quiere borrar", borrar=True)
        _refrescar_ui(player)
        if len(borrados) == 1:
            r = borrados[0]
            tipo = "Alarma eliminada" if r.get("kind") == "alarm" else "Recordatorio eliminado"
            cuando = _cuando(r)
            detalle = " (ya había sonado)" if r.get("fired") else (f" ({cuando})" if cuando else "")
            return f"{tipo}: '{r.get('message')}'{detalle}.{nota}"
        n_al = sum(1 for r in borrados if r.get("kind") == "alarm")
        n_rec = len(borrados) - n_al
        partes = [p for p in (f"{n_rec} recordatorio(s)" if n_rec else "", f"{n_al} alarma(s)" if n_al else "") if p]
        cuales = ", ".join(f"'{r.get('message')}'" for r in borrados[:4]) + (
            f" y {len(borrados) - 4} más" if len(borrados) > 4 else "")
        quedan = len(_pendientes_voz())
        return (f"Eliminados {len(borrados)} ({' y '.join(partes)}): {cuales}. "
                + (f"Quedan {quedan} pendiente(s)." if quedan else "No queda ninguno pendiente.") + nota)

    return f"Acción de recordatorios '{action}' no soportada."


# ══════════════════════════════════════════════════════════════════════
#  Runner en segundo plano
# ══════════════════════════════════════════════════════════════════════

_runner_started = False


def _reproducir_tono(alarma: bool = False):
    """Reproduce el tono de aviso, el que el usuario eligió en Configuración.

    Los tonos se generan con winsound.Beep, así suenan aunque los sonidos del
    sistema estén desactivados. Si el usuario eligió "Sin sonido" para ese tipo
    de aviso, no suena nada (el aviso visual y por voz se mantienen).
    """
    try:
        from actions.sonidos import reproducir_evento
        reproducir_evento("alarm" if alarma else "reminder")
    except Exception:
        # Respaldo mínimo por si el módulo de sonidos no está disponible.
        try:
            import winsound
            winsound.PlaySound("SystemExclamation", winsound.SND_ALIAS | winsound.SND_ASYNC)
        except Exception:
            pass


def _disparar(item: dict, inject_fn, player, jarvis=None):
    """Dispara un recordatorio o alarma que venció.

    Suena SIEMPRE (aunque VIERNES esté inactivo/dormido/silenciado) y despierta a
    VIERNES para que hable. Para RECORDATORIOS, VIERNES anuncia el mensaje. Para
    ALARMAS, VIERNES ejecuta la instrucción que el usuario dejó (decir la hora,
    noticias, abrir apps, reproducir YouTube, etc.) usando sus herramientas.
    """
    msg = item.get("message", "")
    es_alarma = item.get("kind") == "alarm"
    action_prompt = (item.get("action_prompt") or "").strip()

    # 1) Tono de aviso. El módulo de sonidos ya lo toca en su propio hilo,
    #    así que acá no hace falta crear otro.
    _reproducir_tono(es_alarma)

    # 2) Aviso visual en el log.
    if player:
        try:
            etiqueta = "ALARMA" if es_alarma else "RECORDATORIO"
            player.write_log(f"[{etiqueta}] {msg}")
        except Exception:
            pass

    # 3) Despertar a VIERNES si está en suspensión, para que pueda hablar/actuar.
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

    # 4) Aviso/acción por voz inyectando en la sesión.
    if inject_fn is None:
        _log_rec(player, "[Recordatorios] Sin conexión con la voz: solo sonó el tono.")
    if inject_fn:
        try:
            if es_alarma:
                # Las alarmas usan action_prompt (o el nombre si no hay) como instrucción.
                instruccion = action_prompt or msg
                inject_fn(
                    "[ALARMA PROGRAMADA] Ha sonado una alarma que el usuario programó. "
                    "Primero salúdalo brevemente indicando que es su alarma, y luego atiende "
                    "EXACTAMENTE esta petición usando tus herramientas si hace falta "
                    "(decir la hora, buscar y leer noticias del tema pedido, abrir aplicaciones, "
                    "reproducir un video o canción de YouTube, etc.). "
                    f"La petición del usuario es: '{instruccion}'."
                )
            elif action_prompt:
                # Recordatorio CON instrucción opcional: avisar y luego ejecutar la acción.
                inject_fn(
                    "[RECORDATORIO PROGRAMADO] Ha llegado el momento de un recordatorio que el "
                    f"usuario programó, sobre: '{msg}'. Avísale de forma breve y natural y, "
                    "además, atiende EXACTAMENTE esta petición usando tus herramientas si hace "
                    "falta (decir la hora, leer noticias de un tema, abrir aplicaciones, "
                    f"reproducir YouTube, etc.): '{action_prompt}'."
                )
            elif item.get("_tarde"):
                # VIERNES estaba cerrado a esa hora: se avisa igual, diciendo que llega tarde.
                inject_fn(
                    "[RECORDATORIO PROGRAMADO, CON RETRASO] VIERNES estaba cerrado cuando tocaba avisar "
                    f"(era para {item['_tarde']}). Avísale al usuario de forma breve y natural, "
                    f"mencionando que llega tarde, sobre lo siguiente: '{msg}'."
                )
            else:
                # Recordatorio simple: solo avisar.
                inject_fn(
                    "[RECORDATORIO PROGRAMADO] Ha llegado el momento de un recordatorio que el "
                    "usuario programó. Avísale de forma natural, directa y breve sobre lo "
                    f"siguiente: '{msg}'."
                )
        except Exception:
            pass


def _siguiente_disparo(item: dict, dt: datetime):
    """Calcula el próximo disparo según la recurrencia. None = no se repite.

    - daily: al día siguiente, misma hora.
    - weekly: a la semana siguiente, misma hora.
    - weekdays: al próximo día de la semana marcado en item['weekdays']
      (lista de enteros 0=lunes .. 6=domingo), misma hora.
    """
    rec = item.get("recurrence", "none")
    if rec == "daily":
        return dt + timedelta(days=1)
    if rec == "weekly":
        return dt + timedelta(weeks=1)
    if rec == "weekdays":
        dias = item.get("weekdays") or []
        dias = sorted(set(int(d) for d in dias if 0 <= int(d) <= 6))
        if not dias:
            return None
        # Buscar el próximo día marcado a partir del día siguiente.
        for i in range(1, 8):
            cand = dt + timedelta(days=i)
            if cand.weekday() in dias:
                return cand
        return None
    return None


_ALARMA_TOLERANCIA_S = 20 * 60


def _log_rec(player, texto: str) -> None:
    """Al registro de VIERNES (datos/registro.log), no solo a la consola: así se puede auditar si sonó."""
    try:
        if player is not None and hasattr(player, "write_log"):
            player.write_log(texto)
            return
    except Exception:
        pass
    print(texto)


def _loop_runner(inject_fn, speaking_fn, player, jarvis):
    """Revisa periódicamente los recordatorios y dispara los que vencen.

    [AUDITORÍA] Dos fallos corregidos:
    - Carrera: antes cargaba la lista, disparaba (con 2 s de pausa por aviso) y
      al final guardaba la lista VIEJA, pisando lo que el usuario hubiera
      creado/borrado mientras tanto. Ahora el estado se actualiza y se guarda
      bajo el lock ANTES de disparar, y el disparo ocurre fuera del lock.
    - Recurrentes atrasados: una alarma diaria con 5 días sin abrir VIERNES
      sonaba 5 veces seguidas (avanzaba un día por vuelta). Ahora suena una vez
      y se reprograma directamente a su próxima ocurrencia FUTURA.
    Guardar antes de disparar también evita que suene dos veces si la app se
    cierra justo en medio.
    """
    while True:
        vencidos = []
        cambiados = False
        try:
            with _lock:
                ahora = datetime.now()
                items = _load()
                for item in items:
                    if item.get("fired") or item.get("enabled") is False:
                        continue
                    try:
                        dt = _naive(datetime.fromisoformat(str(item.get("trigger_at", "")).replace("Z", "+00:00")))
                    except Exception:
                        continue
                    if dt > ahora:
                        continue
                    atraso = (ahora - dt).total_seconds()
                    # Una ALARMA es para una hora concreta: si VIERNES estaba cerrado y ya
                    # pasaron más de 20 min, sonar ahora no sirve de nada (despertaba horas
                    # tarde). Se da por perdida. Un RECORDATORIO sí se avisa, diciendo que llega tarde.
                    perdida = item.get("kind") == "alarm" and atraso > _ALARMA_TOLERANCIA_S
                    if not perdida:
                        aviso = dict(item)
                        if atraso > 120:
                            aviso["_tarde"] = _etiqueta_cuando(dt)
                        vencidos.append(aviso)
                    else:
                        _log_rec(player, f"[Recordatorios] Alarma «{item.get('message')}» de "
                                         f"{_etiqueta_cuando(dt)} no sonó (VIERNES estaba cerrado).")
                    cambiados = True
                    proximo = None
                    if item.get("recurrence", "none") in ("daily", "weekly", "weekdays"):
                        proximo = _reprogramar_futuro(item, dt)
                    if proximo is not None:
                        item["trigger_at"] = proximo.replace(microsecond=0).isoformat()
                    else:
                        # Sin recurrencia: queda guardada como sonada y
                        # desactivada, para poder reactivarla luego.
                        item["fired"] = True
                        item["enabled"] = False
                    item["last_fired_at"] = ahora.replace(microsecond=0).isoformat()
                if cambiados:
                    _save(items)
        except Exception as e:
            _log_rec(player, f"[Recordatorios] Error en runner: {e}")

        for item in vencidos:
            try:
                _log_rec(player, f"[Recordatorios] Sonando {'alarma' if item.get('kind') == 'alarm' else 'recordatorio'} "
                                 f"«{item.get('message')}» (programado {item.get('trigger_at')}).")
                _disparar(item, inject_fn, player, jarvis)
            except Exception as e:
                _log_rec(player, f"[Recordatorios] Falló el aviso «{item.get('message')}»: {e}")
            # Espaciar avisos si varios vencen a la vez.
            time.sleep(2)
        if cambiados and player:
            try:
                player._eval_js("if(window.recargarRecordatorios) window.recargarRecordatorios();")
            except Exception:
                pass
        time.sleep(10)

def start_runner(inject_fn=None, speaking_fn=None, player=None, jarvis=None) -> None:
    """Inicia el hilo que dispara los recordatorios. Idempotente."""
    global _runner_started
    if _runner_started:
        return
    _runner_started = True
    threading.Thread(
        target=_loop_runner,
        args=(inject_fn, speaking_fn, player, jarvis),
        daemon=True,
    ).start()
    print("[VIERNES] Runner de recordatorios iniciado.")
