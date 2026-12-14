"""Morning brief: genera datos exactos (hora, fecha, saludo, ubicación) usando
la hora REAL del sistema, para que VIERNES no invente la hora con su reloj UTC."""

import json
from pathlib import Path
from datetime import datetime

_BASE_DIR = Path(__file__).resolve().parent.parent


def _config_path() -> Path:
    """Ruta canónica de api_keys.json (válida también empaquetado)."""
    try:
        from config.paths import api_keys_path
        return api_keys_path()
    except Exception:
        return _BASE_DIR / "config" / "api_keys.json"

_MESES = {
    1: "enero", 2: "febrero", 3: "marzo", 4: "abril", 5: "mayo", 6: "junio",
    7: "julio", 8: "agosto", 9: "septiembre", 10: "octubre", 11: "noviembre", 12: "diciembre",
}
_DIAS = {
    0: "lunes", 1: "martes", 2: "miércoles", 3: "jueves",
    4: "viernes", 5: "sábado", 6: "domingo",
}


def _saludo(hour: int) -> str:
    if 5 <= hour < 12:
        return "Buenos días"
    elif 12 <= hour < 19:
        return "Buenas tardes"
    else:
        return "Buenas noches"


def _tratamiento() -> str:
    """Cómo quiere el usuario que VIERNES se dirija a él (configurable)."""
    try:
        cfg = json.loads(_config_path().read_text(encoding="utf-8"))
        valores = cfg.get("user_honorifics")
        if isinstance(valores, str):
            valores = [valores]
        if isinstance(valores, list):
            for v in valores:
                if str(v).strip():
                    return str(v).strip()
    except Exception:
        pass
    return "señor"


def _hora_12h(now: datetime) -> str:
    """Devuelve la hora en formato 12h en español: '9:50 de la noche'."""
    h = now.hour
    m = now.minute
    sufijo = "de la mañana" if 5 <= h < 12 else \
             "de la tarde" if 12 <= h < 19 else \
             "de la noche" if h >= 19 else "de la madrugada"
    h12 = h % 12
    if h12 == 0:
        h12 = 12
    return f"{h12}:{m:02d} {sufijo}"


def _hhmm_12h(hhmm: str) -> str:
    """'18:30' -> '6:30 pm'. Devuelve el original si no se puede interpretar."""
    try:
        h, m = str(hhmm).split(":")[:2]
        h, m = int(h), int(m)
        suf = "am" if h < 12 else "pm"
        h12 = h % 12 or 12
        return f"{h12}:{m:02d} {suf}"
    except Exception:
        return str(hhmm or "")


def _agenda_de_hoy(now: datetime) -> str:
    """Lo que el usuario tiene HOY: recordatorios, alarmas y tareas.

    Es la parte que convierte el informe en algo útil. Sin esto, el "informe
    matutino" era la hora, la fecha y unos titulares: nada que el usuario no
    supiera ya. Lo que hace falta al empezar el día es qué tiene por delante.

    Solo se incluye lo de HOY y lo que todavía no ha pasado ni se ha completado.
    Un recordatorio que ya sonó ayer no es agenda, es historial, y meterlo haría
    que VIERNES lea cosas viejas como si estuvieran pendientes.

    Cada bloque va en su propio try: si falla el módulo de tareas, los
    recordatorios tienen que salir igual. Un informe incompleto sirve; uno que
    revienta, no.
    """
    hoy = now.date()
    bloques = []

    # ── Recordatorios y alarmas de hoy ────────────────────────────────────
    try:
        from actions.recordatorios import _load as _load_rec

        pendientes = []
        for r in _load_rec() or []:
            if r.get("enabled") is False or r.get("fired"):
                continue
            try:
                dt = datetime.fromisoformat(r.get("trigger_at") or "")
            except Exception:
                continue
            # Los recurrentes (diarios, por días de semana) cuentan para hoy
            # aunque su fecha original sea vieja: es su hora lo que importa.
            recurrente = (r.get("recurrence") or "none") != "none"
            if not recurrente and dt.date() != hoy:
                continue
            if not recurrente and dt < now.replace(tzinfo=None):
                continue
            tipo = "Alarma" if r.get("kind") == "alarm" else "Recordatorio"
            pendientes.append(
                (dt.strftime("%H:%M"),
                 f"  - {tipo} a las {_hhmm_12h(dt.strftime('%H:%M'))}: "
                 f"{r.get('message') or '(sin descripción)'}")
            )
        if pendientes:
            pendientes.sort()
            bloques.append("Recordatorios y alarmas de hoy:\n"
                           + "\n".join(t for _, t in pendientes))
    except Exception:
        pass

    # ── Tareas de hoy (y las atrasadas, que son las que importan) ─────────
    try:
        from actions.tareas import _load as _load_tar

        de_hoy, atrasadas, sin_fecha = [], [], []
        for t in _load_tar() or []:
            if t.get("done"):
                continue
            desc = t.get("description") or "(sin descripción)"
            fecha = (t.get("date") or "").strip()
            hora = (t.get("time") or "").strip()
            sufijo = f" a las {_hhmm_12h(hora)}" if hora else ""
            if not fecha:
                sin_fecha.append(f"  - {desc}")
                continue
            try:
                d = datetime.strptime(fecha, "%Y-%m-%d").date()
            except Exception:
                sin_fecha.append(f"  - {desc}")
                continue
            if d == hoy:
                de_hoy.append(f"  - {desc}{sufijo}")
            elif d < hoy:
                atrasadas.append(f"  - {desc} (vencía el {d.strftime('%d/%m')})")

        if de_hoy:
            bloques.append("Tareas para hoy:\n" + "\n".join(de_hoy))
        if atrasadas:
            bloques.append("Tareas atrasadas (sin completar):\n" + "\n".join(atrasadas))
        if sin_fecha and not de_hoy and not atrasadas:
            # Solo se mencionan si no hay nada con fecha: si no, el informe se
            # llena de pendientes viejos sin plazo y tapa lo de hoy.
            bloques.append("Tareas pendientes sin fecha:\n" + "\n".join(sin_fecha[:5]))
    except Exception:
        pass

    if not bloques:
        return "Agenda de hoy: sin recordatorios, alarmas ni tareas pendientes.\n"
    return "\n".join(bloques) + "\n"


def morning_brief(parameters: dict, player=None) -> str:
    # Hora REAL del sistema operativo
    now = datetime.now().astimezone()

    saludo = _saludo(now.hour)
    hora_txt = _hora_12h(now)
    fecha_txt = f"{_DIAS.get(now.weekday(), '')} {now.day} de {_MESES.get(now.month, '')} de {now.year}"

    # Ubicación del usuario — se RECALCULA dinámicamente (el usuario puede viajar
    # con la computadora, así que no se usa una ciudad fija guardada).
    user_loc = ""
    try:
        from actions.geolocation import get_location_text
        user_loc = (get_location_text() or "").strip()
    except Exception:
        # Fallback: valor guardado en config si no hay internet o falla el módulo.
        try:
            cfg = json.loads(_config_path().read_text(encoding="utf-8"))
            user_loc = (cfg.get("user_location") or "").strip()
        except Exception:
            pass

    loc_line = f" en {user_loc}" if user_loc else ""

    # Lo que el usuario tiene por delante hoy. Es la información que de verdad
    # justifica un informe: el resto (hora, fecha) ya lo tiene a la vista.
    agenda_txt = _agenda_de_hoy(now)

    # Titulares reales del país del usuario: el informe del día incluye noticias,
    # así VIERNES no tiene que inventarlas ni omitirlas.
    noticias_txt = ""
    try:
        from actions.noticias import obtener_noticias
        from actions.geolocation import get_user_country
        pais = get_user_country()
        items = obtener_noticias(pais.get("code") or "US", "general", 5)
        if items:
            titulares = "\n".join(
                f"  - {it['title']}" + (f" ({it['source']})" if it.get("source") else "")
                for it in items
            )
            noticias_txt = (
                f"Titulares de hoy en {pais.get('name') or pais.get('code')}:\n{titulares}\n"
            )
    except Exception:
        pass

    # El resultado tiene DOS partes bien separadas, y la separación es el arreglo
    # de un fallo real: antes los datos y las instrucciones de presentación iban
    # en un mismo texto, y VIERNES daba el informe y después LEÍA EN VOZ ALTA las
    # instrucciones de cómo darlo («…da el reporte matutino de esta manera…»).
    # Ahora el cuerpo son SOLO datos y el «cómo presentarlo» va en el bloque
    # delimitado que main.py aparta antes de que nada llegue al usuario.
    from core.marcas import envolver_instrucciones

    datos = (
        f"Datos del informe de hoy (valores exactos del sistema):\n"
        f"Saludo correcto: {saludo}\n"
        f"Hora actual: son las {hora_txt}\n"
        f"Fecha: {fecha_txt}\n"
        f"Ubicación del usuario: {user_loc or 'no especificada'}\n"
        f"{agenda_txt}"
        f"{noticias_txt}"
    )

    instrucciones = (
        f"Con los datos de arriba, arma un informe matutino breve y natural, "
        f"con TUS palabras. Empieza por «{saludo}, {_tratamiento()}» e incluye la "
        f"hora ({hora_txt}) y la fecha ({fecha_txt}){loc_line}. Después cuéntale "
        f"qué tiene hoy según la agenda: recordatorios, alarmas y tareas, con su "
        f"hora. Si la agenda dice que no hay nada, dilo en una frase corta y no "
        f"te inventes pendientes."
        + (" Cierra resumiendo brevemente los titulares listados (sin inventar "
           "ninguno)." if noticias_txt else "")
        + f" No uses ninguna hora distinta de las indicadas. No leas los datos "
          f"como una lista ni digas los nombres de los campos: cuéntalo hablando."
    )

    return datos + envolver_instrucciones(instrucciones)


# ══════════════════════════════════════════════════════════════════════
#  Informe automático al arrancar
# ══════════════════════════════════════════════════════════════════════
#
# El informe es una ORDEN del usuario, no algo que VIERNES deba soltar por su
# cuenta. Por eso el automático viene APAGADO: lo normal es pedirlo ("dame el
# informe del día", "buenos días VIERNES") y que aparezca cuando se pide.
#
# Antes esto no era opcional y tampoco tenía memoria: `already_briefed_today`
# devolvía False siempre y `mark_briefed` no hacía nada, así que el único freno
# real era "una vez por arranque". Abrir VIERNES tres veces por la mañana daba
# tres informes seguidos de 80 segundos de voz que nadie había pedido.

# Hora tope para el informe automático. Es un saludo de comienzo de día: a las
# 11 de la mañana ya no aporta nada, el usuario lleva horas despierto.
HORA_TOPE_AUTO = 7

# Clave en config/api_keys.json que lo activa, y la que recuerda el último día.
CLAVE_AUTO = "morning_brief_auto"
CLAVE_ULTIMO = "morning_brief_last"


def _leer_cfg() -> dict:
    try:
        from config.paths import read_config
        return read_config() or {}
    except Exception:
        try:
            return json.loads(_config_path().read_text(encoding="utf-8"))
        except Exception:
            return {}


def auto_activado() -> bool:
    """¿Quiere el usuario el informe automático al arrancar? Por defecto NO."""
    return bool(_leer_cfg().get(CLAVE_AUTO, False))


def already_briefed_today() -> bool:
    """¿Ya se dio el informe automático hoy?

    Se persiste la FECHA en la configuración, no un booleano en memoria: el
    objetivo es que reabrir la app no vuelva a dispararlo, y eso solo funciona
    si sobrevive al reinicio.
    """
    try:
        ultimo = str(_leer_cfg().get(CLAVE_ULTIMO) or "")
        return ultimo[:10] == datetime.now().strftime("%Y-%m-%d")
    except Exception:
        return False


def mark_briefed() -> None:
    """Anota que el informe de hoy ya se dio."""
    try:
        from config.paths import update_config
        update_config({CLAVE_ULTIMO: datetime.now().strftime("%Y-%m-%d")})
    except Exception:
        pass


def toca_informe_automatico(now: datetime | None = None) -> tuple[bool, str]:
    """¿Corresponde dar el informe solo, al arrancar? Devuelve (sí/no, motivo).

    El motivo se devuelve para poder dejarlo en el log: "VIERNES no me saludó por
    la mañana" tiene tres causas posibles (apagado, tarde, ya se dio hoy) y
    conviene poder distinguirlas sin adivinar.
    """
    now = now or datetime.now().astimezone()
    if not auto_activado():
        return False, f"desactivado ({CLAVE_AUTO} no está en true)"
    if now.hour > HORA_TOPE_AUTO:
        return False, (f"son las {now.hour}:{now.minute:02d} y el informe "
                       f"automático solo va hasta las {HORA_TOPE_AUTO}:59")
    if already_briefed_today():
        return False, "ya se dio el informe de hoy"
    return True, "informe matutino del día"
