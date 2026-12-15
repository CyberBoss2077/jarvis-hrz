"""motor/persona.py — arma el prompt de VIERNES por capas, con presupuesto de tokens medido.

Problema que resuelve: el prompt de V3 tenía ~3.000 tokens de reglas de herramientas mezcladas con la
personalidad. Aquí solo va la personalidad + datos del momento (fecha, tratamiento, pantallas). Las reglas de
cada herramienta viven en la descripción de su esquema, no aquí.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parent
_DIAS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
_MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
          "octubre", "noviembre", "diciembre")


def _saludo(hora: int) -> str:
    if 5 <= hora < 12:
        return "Buenos días"
    if 12 <= hora < 19:
        return "Buenas tardes"
    return "Buenas noches"


def _franja(hora: int) -> str:
    """La parte del día que acompaña a una hora de 12 h («las 9 de la mañana»). Mismos cortes que `_saludo`; la hora de la
    medianoche se dice «de la noche» («las 12:30 de la noche»), como se dice hablando."""
    if hora == 0:
        return "de la noche"
    if hora < 5:
        return "de la madrugada"
    if hora < 12:
        return "de la mañana"
    if hora == 12:
        return "del mediodía"
    if hora < 19:
        return "de la tarde"
    return "de la noche"


def hora_hablada(ahora: datetime) -> str:
    """«Son las 9:41 de la mañana», «Es la 1 de la tarde»: ya en 12 h y sin minutos si es en punto, lista para decir."""
    h12 = ahora.hour % 12 or 12
    minutos = f":{ahora.minute:02d}" if ahora.minute else ""
    return f"{'Es la' if h12 == 1 else 'Son las'} {h12}{minutos} {_franja(ahora.hour)}"


def bloque_hora(ahora: datetime | None = None, al_conectar: bool = False) -> str:
    """Fecha/hora YA resueltas en la zona del usuario. Si el reloj UTC del modelo ya marca otro día, se le avisa
    (medido en V3: a las 10 pm de Colombia el modelo decía «30» siendo 29).

    Se usa en dos sitios: en el prompt (`al_conectar=True`) y como resultado de `hora_del_sistema` (la hora de ese
    momento). El prompt se arma UNA vez por conexión y la sesión dura muchos minutos (se reanuda con el mismo handle),
    así que una hora escrita en él envejece. Visto el 30/10/2026: VIERNES decía la hora de cuando se abrió la sesión, y en
    10 días de métricas no llamó NI UNA vez a `hora_del_sistema` (el prompt le decía que contestara sin herramientas).
    Por eso el prompt ya no lleva la hora exacta: la hora sale siempre del reloj, en el momento en que se pide."""
    ahora = ahora or datetime.now().astimezone()
    fecha = f"{_DIAS[ahora.weekday()]} {ahora.day} de {_MESES[ahora.month - 1]} de {ahora.year}"
    hora12 = ahora.strftime("%I:%M %p").lstrip("0")
    zona = f"UTC{ahora.strftime('%z')}"
    otro_dia = datetime.now(timezone.utc).date() != ahora.date()
    saludo = _saludo(ahora.hour)
    txt = (f"[HORA Y SALUDO]\nHOY ES {fecha}. Esa es la fecha para el usuario: úsala tal cual en todo "
           "(búsquedas, respuestas, recordatorios).\n")
    if otro_dia:
        txt += (f"OJO: tu reloj interno (UTC) ya marca el día siguiente; para el usuario SIGUE siendo {fecha}. "
                "Nunca digas ni busques la fecha de tu reloj.\n")
    txt += f"SALUDO QUE CORRESPONDE AHORA: «{saludo}». Si tienes que saludar, di exactamente ese; no lo recalcules.\n"
    if al_conectar:
        txt += (f"DATOS (internos, no son texto para decir) — fecha: {fecha} | zona: {zona} | "
                "hora exacta: pídela siempre a hora_del_sistema\n")
    else:
        txt += (f"HORA ACTUAL, recién leída del reloj del equipo: {hora_hablada(ahora)}. Esta es la buena; "
                "cualquier hora anterior de la conversación ya no vale.\n"
                f"DATOS (internos, no son texto para decir) — hora local: {hora12} | fecha: {fecha} | zona: {zona}\n")
    return txt

_ESPANOL_MX = (" Si hablas en español, usa español de México: "
               "nada de voseo (vos, tenés, querés) ni modismos colombianos o argentinos.")


def _bloque_idioma(code) -> str:
    """Instrucción de idioma, a partir de lo que el usuario eligió.

    Antes esta línea decía "español (Colombia)" a secas, escrito a mano: daba
    igual lo que se eligiera en Configuración, la personalidad siempre pedía
    español y acababa peleándose con el idioma de la sesión.

    En modo automático no se nombra ningún idioma: se le pide que conteste en
    el del usuario y que cambie con él dentro de la misma conversación.
    """
    try:
        from config.idiomas import IDIOMAS_JARVIS, IDIOMA_AUTO, normalizar_idioma
    except Exception:
        return ("[IDIOMA] Responde en el idioma en el que te hable el usuario.")
    code = normalizar_idioma(code)
    if not code or code == IDIOMA_AUTO:
        return (
            "[IDIOMA] Responde SIEMPRE en el idioma en el que te hable el usuario, y cambia con él "
            "dentro de la misma conversación. No anuncies el cambio ni preguntes qué idioma quiere." + _ESPANOL_MX
        )
    nombre = IDIOMAS_JARVIS.get(code, code)
    return (
        f"[IDIOMA] Responde en {nombre} ({code}), salvo que el usuario te pida otro idioma "
        "explícitamente o te escriba en otro. Que diga tu nombre en inglés («Friday») o una palabra suelta en "
        "inglés no es cambiar de idioma: sigue en el tuyo." + _ESPANOL_MX
    )


def construir(cfg: dict, mapa_pantallas: str = "", perfil: str = "", ubicacion: str = "") -> str:
    base = (RAIZ / "persona.txt").read_text(encoding="utf-8")
    trat = cfg.get("tratamientos") or ["señor", "jefe"]
    partes = [
        bloque_hora(al_conectar=True),
        base,
        "[TRATAMIENTO — OBLIGATORIO] Dirígete al usuario solo como: " + ", ".join(f"«{t}»" for t in trat)
        + ". Alterna entre ellas.",
        _bloque_idioma(cfg.get("idioma")),
    ]
    if ubicacion:
        partes.append(f"[UBICACIÓN ACTUAL DEL USUARIO] {ubicacion} (la que guardó en Configuración). Es la que vale para "
                      "clima, mapas y noticias locales, por encima de cualquier ciudad de la memoria. Para el clima llama "
                      "a weather_report SIN ciudad.")
    if perfil:
        partes.append("[LO QUE SABES DEL USUARIO]\n" + perfil)
    if mapa_pantallas:
        partes.append(mapa_pantallas)
    return "\n\n".join(partes)


def tokens_aprox(texto: str) -> int:
    """Estimación barata (1 token ≈ 3,6 caracteres en español). Se usa solo para vigilar el presupuesto."""
    return int(len(texto) / 3.6)
