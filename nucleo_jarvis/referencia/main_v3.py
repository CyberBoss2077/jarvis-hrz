import os   
import json
import sys
from pathlib import Path

# Load config early
_gpu_enabled = False
try:
    from config.paths import read_config
    _gpu_enabled = read_config().get("gpu_acceleration", False)
except Exception:
    pass
  
if _gpu_enabled:
    print("[VIERNES] GPU Acceleration enabled.")
else:
    print("[VIERNES] Standard rendering mode.")

import asyncio
from concurrent.futures import ThreadPoolExecutor
from config.beta_config import is_pro_tool, check_daily_limit, increment_calls, pro_tool_message, daily_limit_message
from memory.conversation_manager import create_conversation, add_message, add_message_bg
# Separación entre lo que VIERNES dice y lo que se le ordena. Ver core/marcas.py:
# es lo que evita que recite en voz alta las instrucciones internas.
from core.marcas import MARCA_INICIO, separar_instrucciones
from core import metricas_voz as _mv  # [MEJORA] Fase 0: medir la voz (solo local)
import re
import collections
import importlib
import threading
import time
import json
import sys
try:
    import pygetwindow as gw
except ImportError:
    gw = None
import traceback
from pathlib import Path

#  Dedicated thread pool for tool execution — prevents starvation 
_TOOL_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="jarvis-tool")


# ── Identificación de la ventana del usuario ────────────────────────────────
# De esto dependen minimizar, maximizar, restaurar, cambiar de ventana, el
# scroll y la escritura de código: todos actúan sobre self._last_user_hwnd.

# Ventanas del sistema que nunca son "la ventana del usuario".
_VENTANAS_SISTEMA = {
    "program manager", "windows input experience", "msctfime ui",
    "default ime", "windows shell experience host",
    "microsoft text input application", "start", "search",
    "experiencia de entrada de windows", "shell input", "nvidia geforce overlay",
    # Ventanas técnicas que el sistema mantiene permanentemente minimizadas y
    # que se colaban al buscar "la ventana minimizada" para restaurar.
    "dwm notification window", "gdi+ window", "shell handwriting canvas",
}


def _ct_user32():
    import ctypes
    return ctypes.windll.user32


def _es_ventana_del_usuario(hwnd) -> bool:
    """¿Es una ventana real del usuario, y no de VIERNES ni del sistema?

    El descarte se hace por PID, no por título. Filtrar por la palabra "jarvis"
    descartaba ventanas legítimas del usuario: el editor abierto en la carpeta
    del proyecto ("main.py - JARVIS-HRZ-V3 - Kiro"), una pestaña del navegador
    llamada "Jarvis_HRZ - YouTube", etc. Con esas en primer plano,
    _last_user_hwnd se quedaba obsoleto y "minimiza la ventana" no hacía nada
    visible o minimizaba otra cosa.
    """
    if not hwnd:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32

        if not user32.IsWindowVisible(hwnd):
            return False

        # Ventanas de este propio proceso (VIERNES): fuera.
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == ctypes.windll.kernel32.GetCurrentProcessId():
            return False

        # Ventanas "cloaked": el sistema las marca visibles pero no se dibujan.
        try:
            cloaked = ctypes.c_int(0)
            ctypes.windll.dwmapi.DwmGetWindowAttribute(
                hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
            )  # 14 = DWMWA_CLOAKED
            if cloaked.value != 0:
                return False
        except Exception:
            pass

        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return False
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        titulo = (buf.value or "").strip()
        if not titulo:
            return False
        return titulo.lower() not in _VENTANAS_SISTEMA
    except Exception:
        return False


def _titulo_ventana(hwnd) -> str:
    """Título de una ventana, o cadena vacía."""
    try:
        import ctypes
        user32 = ctypes.windll.user32
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        return (buf.value or "").strip()
    except Exception:
        return ""


def _esta_minimizada(hwnd) -> bool:
    try:
        import ctypes
        return bool(ctypes.windll.user32.IsIconic(hwnd))
    except Exception:
        return False


def _area_restaurada(hwnd) -> int:
    """Tamaño que tendrá la ventana al restaurarse.

    Estando minimizada, GetWindowRect devuelve coordenadas fuera de pantalla, así
    que se usa GetWindowPlacement, que guarda la posición normal.
    """
    try:
        import ctypes
        from ctypes import wintypes

        class WINDOWPLACEMENT(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_uint),
                ("flags", ctypes.c_uint),
                ("showCmd", ctypes.c_uint),
                ("ptMinPosition", wintypes.POINT),
                ("ptMaxPosition", wintypes.POINT),
                ("rcNormalPosition", wintypes.RECT),
            ]

        pl = WINDOWPLACEMENT()
        pl.length = ctypes.sizeof(WINDOWPLACEMENT)
        if ctypes.windll.user32.GetWindowPlacement(hwnd, ctypes.byref(pl)):
            r = pl.rcNormalPosition
            return max(0, (r.right - r.left) * (r.bottom - r.top))
    except Exception:
        pass
    return 0


def _buscar_ventana_minimizada() -> int | None:
    """La ventana minimizada más grande del usuario.

    Respaldo para "restaura la ventana" cuando no hay memoria de qué minimizó
    VIERNES (por ejemplo si la minimizó el usuario a mano).
    """
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        candidatos = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb(h, _):
            if user32.IsIconic(h) and _es_ventana_del_usuario(h):
                area = _area_restaurada(h)
                # Descarta ventanas técnicas (DWM Notification Window y
                # similares) que el sistema mantiene minimizadas y sin tamaño.
                if area >= 30000:
                    candidatos.append((area, h))
            return True

        user32.EnumWindows(cb, 0)
        if candidatos:
            candidatos.sort(reverse=True)
            return candidatos[0][1]
    except Exception:
        pass
    return None


def _buscar_ventana_usuario() -> int | None:
    """Respaldo: la ventana visible más grande que no sea de VIERNES ni del sistema.

    Se usa cuando _last_user_hwnd está vacío o ya no es válido (la ventana se
    cerró), para que minimizar/maximizar no se queden sin hacer nada.
    """
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        candidatos = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb(h, _):
            if user32.IsIconic(h) or not _es_ventana_del_usuario(h):
                return True
            r = wintypes.RECT()
            user32.GetWindowRect(h, ctypes.byref(r))
            area = (r.right - r.left) * (r.bottom - r.top)
            if area > 60000:
                candidatos.append((area, h))
            return True

        user32.EnumWindows(cb, 0)
        if candidatos:
            candidatos.sort(reverse=True)
            return candidatos[0][1]
    except Exception:
        pass
    return None

try:
    from zoneinfo import ZoneInfo as _ZoneInfo
    _BA_TZ = _ZoneInfo("America/Bogota")
except Exception:
    from datetime import timezone as _tz, timedelta as _td
    _BA_TZ = _tz(_td(hours=-5))


def _load_tz():
    """Zona horaria: SIEMPRE se usa la del sistema operativo (ya no se lee del config)."""
    global _BA_TZ
    try:
        from datetime import datetime as _dt
        _BA_TZ = _dt.now().astimezone().tzinfo
        print(f"[TZ] Usando zona horaria del sistema: {_BA_TZ}")
    except Exception as e:
        print(f"[TZ] Error obteniendo zona horaria del sistema: {e}")


# Herramientas que no se anuncian en el chat: son instantáneas y se usan tan
# seguido que mostrar un "Trabajando en eso" sería solo ruido.
# sleep_mode va aquí porque entrar en reposo debe ser mudo de principio a fin:
# un "Trabajando en eso" girando en el chat contradice el silencio que se pidió.
_TOOLS_SILENCIOSAS = {"hora_del_sistema", "sleep_mode"}

# Herramientas cuyo resultado NUNCA se vuelca crudo al chat.
#
# Con el TTS apagado se mostraba el resultado completo de la herramienta para
# que el usuario no se perdiera lo que VIERNES solo iba a resumir. El problema es
# que estas devuelven CONTEXTO para el modelo, no texto para leer: el bloque
# "HORA REAL DEL EQUIPO DEL USUARIO... NUNCA la digas así" apareció tal cual en
# el chat, con instrucciones internas incluidas. Y las de búsqueda devuelven los
# extractos en bruto que el modelo va a redactar acto seguido, así que la
# respuesta salía dos veces: primero cruda y después redactada.
_TOOLS_SIN_VOLCADO = {
    "hora_del_sistema",
    "web_search",
    "deep_research",
    "openrouter_agent",
    # Ya escribe ella misma la solución formateada en el chat: su retorno son
    # solo instrucciones para VIERNES ("no la leas, decí una frase").
    "resolver_ejercicio",
    # Entrar en reposo es mudo: su resultado es contexto interno con marcas
    # entre corchetes. Volcarlo al chat mostraría esas instrucciones al usuario
    # y, encima, un anuncio escrito justo cuando pidió silencio.
    "sleep_mode",
    # El informe matutino devuelve DATOS en bruto ("Saludo correcto: ...",
    # "Hora actual: ...") que el modelo convierte en un informe hablado. Volcar
    # esa ficha al chat mostraba la materia prima y encima duplicaba el informe.
    "morning_brief",
}

# ── PRESUPUESTO DE VOZ ───────────────────────────────────────────────────────
# El problema que resuelve todo este bloque: la voz la genera el modelo de audio
# nativo DENTRO de su turno, y un turno no da para leer un texto largo. Cuando el
# material no cabe, el modelo no avisa: corta a mitad de frase y se queda callado,
# o se salta el final y resume. Desde fuera parece que VIERNES se colgó.
#
# La solución es no pedirle nunca más de lo que cabe en un turno: el texto se
# parte en TRAMOS con un presupuesto medido, se le da UNO por turno, y en cuanto
# termina de sonar ese tramo se abre un turno nuevo con el siguiente. Habla,
# calla un instante, sigue. Nunca llega al límite porque nunca se le acerca.
#
# Los números: la voz nativa va a unos 15 caracteres por segundo de habla. 420
# caracteres son ~28 segundos de voz continua, que es un tramo cómodo y bien
# lejos del techo de un turno. El umbral de troceo está por encima del tramo a
# propósito: un texto de 500 caracteres entra de una y partirlo en dos solo
# agregaría una pausa sin ganar nada.
_VOZ_CHARS_POR_SEG = 15.0    # ritmo medido de la voz nativa
_VOZ_TRAMO_CHARS   = 420     # presupuesto por tramo (~28 s de habla)
_VOZ_TRAMO_MIN     = 140     # un último tramo más corto que esto se pega al anterior
_VOZ_UMBRAL_TROCEO = 560     # por debajo de esto se lee de una sola vez
_VOZ_MAX_TRAMOS    = 24      # tope de seguridad (~11 min de lectura)

# Herramientas cuyo resultado VIERNES LEE en voz alta casi tal cual. Solo estas se
# trocean: el resto (web_search, screen_vision...) devuelve material en bruto que
# el modelo va a REDACTAR, y trocear eso lo obligaría a recitar los extractos.
_TOOLS_LECTURA = {
    "openrouter_agent", "deep_research", "gmail_control", "google_calendar",
    "git_control", "noticias", "tareas", "knowledge_base",
}
# `morning_brief` NO está en la lista, y es justamente el criterio de arriba: su
# resultado es una ficha de datos que el modelo REDACTA, no un texto para leer
# tal cual. Al trocearlo se le ordenaba «leé este tramo COMPLETO y TAL CUAL» y
# obedecía: recitaba la ficha entera, nombres de campo incluidos.

# Cortes naturales del habla: fin de frase o salto de párrafo. Los dos puntos NO
# cuentan como fin de frase: en una lista de correos ("asunto: revisión del
# contrato") partían el ítem por la mitad y el tramo arrancaba en mitad de una
# idea. Si hace falta cortar ahí, ya lo hace _corte_suave.
_RE_FIN_FRASE = re.compile(r"(?<=[.!?…])\s+|\n+")


def _corte_suave(texto: str, limite: int) -> int:
    """Posición donde partir `texto` sin cortar una palabra por la mitad.

    Se busca de atrás hacia adelante dentro del presupuesto: primero comas y
    guiones (una pausa que ya existe al hablar), y como último recurso un
    espacio. El `limite // 2` evita el caso tonto de partir en la primera coma
    del texto y dejar un tramo de tres palabras.
    """
    ventana = texto[:limite]
    for sep in (", ", "; ", " — ", " - ", " "):
        i = ventana.rfind(sep)
        if i >= limite // 2:
            return i + len(sep)
    return limite


def _partir_para_voz(texto: str,
                     limite: int = _VOZ_TRAMO_CHARS,
                     minimo: int = _VOZ_TRAMO_MIN) -> list[str]:
    """Parte un texto en tramos hablables, cortando siempre donde se respira.

    El orden de preferencia para cortar es el de la prosodia: fin de frase,
    después coma o guión, y solo si no queda otra, un espacio. Nunca se corta una
    palabra: un tramo que acaba a mitad de palabra suena exactamente igual que el
    fallo que esto viene a arreglar.
    """
    texto = (texto or "").strip()
    if not texto:
        return []

    # 1) Unidades mínimas: frases. Las que no caben en un tramo se subdividen.
    unidades: list[str] = []
    for pieza in _RE_FIN_FRASE.split(texto):
        pieza = (pieza or "").strip()
        while len(pieza) > limite:
            corte = _corte_suave(pieza, limite)
            trozo = pieza[:corte].strip()
            if trozo:
                unidades.append(trozo)
            pieza = pieza[corte:].strip()
        if pieza:
            unidades.append(pieza)

    # 2) Se van juntando frases hasta llenar el presupuesto.
    tramos: list[str] = []
    actual = ""
    for u in unidades:
        if not actual:
            actual = u
        elif len(actual) + 1 + len(u) <= limite:
            actual = f"{actual} {u}"
        else:
            tramos.append(actual)
            actual = u
    if actual:
        # Una coletilla de dos palabras no merece un turno propio: se pega al
        # tramo anterior aunque se pase un poco del presupuesto.
        if (tramos and len(actual) < minimo
                and len(tramos[-1]) + 1 + len(actual) <= limite + minimo):
            tramos[-1] = f"{tramos[-1]} {actual}"
        else:
            tramos.append(actual)

    # 3) Tope de seguridad. Un texto absurdamente largo no puede convertir a
    #    VIERNES en un lector de audiolibros del que no se puede salir.
    if len(tramos) > _VOZ_MAX_TRAMOS:
        tramos = tramos[:_VOZ_MAX_TRAMOS]
        tramos[-1] += (" Hasta acá llega lo principal; si querés, seguimos con "
                       "el resto.")
    return tramos


def _segundos_de_habla(texto: str) -> float:
    """Duración aproximada en segundos de un texto dicho en voz alta."""
    return len(texto or "") / _VOZ_CHARS_POR_SEG


_DIAS_ES = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
_MESES_ES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
             "agosto", "septiembre", "octubre", "noviembre", "diciembre")


def _saludo_por_hora(h: int) -> str:
    """Franja de saludo según la hora local (0-23)."""
    if 5 <= h < 12:
        return "Buenos días"
    if 12 <= h < 19:
        return "Buenas tardes"
    return "Buenas noches"


# Cómo se dirige VIERNES al usuario. Por defecto "señor" y "jefe", pero es
# configurable: no todo el mundo quiere que le digan "señor".
TRATAMIENTOS_DEFAULT = ["señor", "jefe"]


def _get_tratamientos(cfg: dict | None = None) -> list:
    """Lista de formas de tratamiento configuradas por el usuario.

    Se guardan en `user_honorifics`. Si está vacío o no existe, se usan los de
    por defecto. Alternar entre varios suena más natural que repetir siempre
    el mismo.
    """
    # Fuente compartida con los módulos de actions, para no tener dos lecturas
    # distintas de la misma preferencia.
    if cfg is None:
        try:
            from actions.tratamiento import tratamientos as _tratos
            return _tratos()
        except Exception:
            pass
    try:
        if cfg is None:
            cfg = _leer_config_segura()
        valores = cfg.get("user_honorifics")
        if isinstance(valores, str):
            valores = [valores]
        if isinstance(valores, list):
            limpios = [str(v).strip() for v in valores if str(v).strip()]
            if limpios:
                return limpios[:6]
    except Exception:
        pass
    return list(TRATAMIENTOS_DEFAULT)


def _tratamiento_principal(cfg: dict | None = None) -> str:
    """El primer tratamiento configurado. Se usa en mensajes fijos del sistema."""
    return _get_tratamientos(cfg)[0]


# Idiomas en los que VIERNES puede hablar. La clave es el código BCP-47 que
# entiende la API; el valor, el nombre para el prompt y para la interfaz.
#
# IMPORTANTE: esta lista es EXACTAMENTE la que soporta la Live API de Gemini con
# audio nativo. Mandar un código que no esté acá cierra el socket con un 1007
# ("Unsupported language code") y la sesión entra en bucle de reconexión, así
# que no se agregan códigos "razonables" sin confirmar que la API los acepta.
# Ojo con el español: el código válido es es-US, NO es-ES.
IDIOMAS_JARVIS = {
    "es-US": "español",
    "en-US": "inglés",
    "en-IN": "inglés (India)",
    "pt-BR": "portugués (Brasil)",
    "fr-FR": "francés",
    "it-IT": "italiano",
    "de-DE": "alemán",
    "nl-NL": "neerlandés",
    "pl-PL": "polaco",
    "ro-RO": "rumano",
    "ru-RU": "ruso",
    "uk-UA": "ucraniano",
    "tr-TR": "turco",
    "ar-EG": "árabe (Egipto)",
    "hi-IN": "hindi",
    "bn-BD": "bengalí",
    "mr-IN": "maratí",
    "ta-IN": "tamil",
    "te-IN": "telugu",
    "ja-JP": "japonés",
    "ko-KR": "coreano",
    "id-ID": "indonesio",
    "th-TH": "tailandés",
    "vi-VN": "vietnamita",
}
IDIOMA_DEFAULT = "es-US"

# Códigos que se guardaron antes de conocer la lista real de la API. Se traducen
# al vuelo para que a nadie le quede una config que rompe la conexión.
_IDIOMAS_MIGRACION = {
    "es-ES": "es-US",
    "es-419": "es-US",
    "en-GB": "en-US",
    "zh-CN": "en-US",   # el chino no está soportado por el modelo de audio
    "ar-XA": "ar-EG",
}

# Modo automático: VIERNES contesta en el idioma en el que le hablen, cambiando
# de uno a otro dentro de la misma conversación. Se guarda con este valor en
# lugar de un código BCP-47 porque no es un idioma, es una regla de conducta.
IDIOMA_AUTO = "auto"

# Idioma que se le pasa a la API cuando el modo es automático. La sesión Live
# necesita un `language_code` concreto (no acepta "auto"), así que se usa el del
# sistema como punto de partida para el reconocimiento de voz; el cambio de
# idioma en caliente lo maneja el modelo por prompt.
def _idioma_base_del_sistema() -> str:
    """Idioma del sistema, si está entre los soportados. Si no, español."""
    try:
        import locale
        code = (locale.getdefaultlocale()[0] or "").replace("_", "-")
    except Exception:
        code = ""
    # normalizar_idioma ya resuelve por prefijo ("es-CO" -> "es-US").
    return normalizar_idioma(code) or IDIOMA_DEFAULT


def normalizar_idioma(code: str) -> str:
    """Devuelve un código que la API acepta, o cadena vacía si no se reconoce.

    Traduce los códigos viejos (es-ES, en-GB...) a su equivalente soportado.
    """
    code = str(code or "").strip()
    if code == IDIOMA_AUTO or code in IDIOMAS_JARVIS:
        return code
    if code in _IDIOMAS_MIGRACION:
        return _IDIOMAS_MIGRACION[code]
    # Último intento por prefijo: "es-MX" -> el español soportado.
    prefijo = code.split("-")[0].lower()
    if prefijo:
        for c in IDIOMAS_JARVIS:
            if c.split("-")[0].lower() == prefijo:
                return c
    return ""


def _get_idioma(cfg: dict | None = None) -> str:
    """Idioma configurado: un código BCP-47 soportado o IDIOMA_AUTO.

    Cae en español si lo guardado no existe o no lo acepta la API.
    """
    try:
        if cfg is None:
            cfg = _leer_config_segura()
        code = normalizar_idioma(cfg.get("jarvis_language"))
        if code:
            return code
    except Exception:
        pass
    return IDIOMA_DEFAULT


def _idioma_para_api(cfg: dict | None = None) -> str:
    """Código BCP-47 que se le pasa a la sesión Live (nunca "auto")."""
    code = _get_idioma(cfg)
    return _idioma_base_del_sistema() if code == IDIOMA_AUTO else code


def _instruccion_idioma(cfg: dict | None = None) -> str:
    """Bloque de prompt que fija en qué idioma responde VIERNES.

    El `language_code` de la sesión orienta al reconocimiento de voz, pero no
    garantiza que el modelo CONTESTE en ese idioma, así que se le dice también
    por prompt.

    Hay dos comportamientos:
      · Idioma fijo: contesta SIEMPRE en ese idioma, sin importar en cuál le
        hablen. Con español no se añade nada, porque el prompt base ya está en
        español y repetirlo solo gasta contexto.
      · Automático: contesta en el idioma de cada mensaje, cambiando dentro de
        la misma conversación.
    """
    code = _get_idioma(cfg)

    if code == IDIOMA_AUTO:
        return (
            "[IDIOMA — SEGUIR AL USUARIO]\n"
            "Respondé SIEMPRE en el mismo idioma en el que te habla el usuario, "
            "mensaje por mensaje. Si te habla en español, contestá en español; "
            "si te habla en inglés, contestá en inglés; y así con cualquier "
            "idioma.\n"
            "El idioma puede cambiar EN MEDIO de la conversación: fijate en el "
            "último mensaje, no en los anteriores. Si cambia de idioma, cambiá "
            "con él en la misma respuesta, sin comentarlo ni preguntar.\n"
            "Si un mensaje es demasiado corto o ambiguo para saber el idioma "
            "(por ejemplo «ok» o un nombre propio), seguí con el idioma que "
            "venías usando.\n"
            "No mezcles idiomas en una misma respuesta: contestá entera en uno "
            "solo. Los nombres propios y los términos técnicos se dejan como "
            "están.\n"
        )

    if code == IDIOMA_DEFAULT:
        return ""

    nombre = IDIOMAS_JARVIS.get(code, code)
    return (
        f"[IDIOMA — REGLA MÁXIMA, POR ENCIMA DE TODO LO ANTERIOR]\n"
        f"Hablá y escribí SIEMPRE en {nombre} ({code}).\n"
        f"Esto NO depende del idioma del usuario: incluso si te escribe o te "
        f"habla en español o en cualquier otro idioma, respondé igualmente en "
        f"{nombre}. No cambies de idioma ni para una sola frase, y no aclares "
        f"que estás respondiendo en otro idioma.\n"
        f"TODAS las instrucciones que recibiste antes están redactadas en "
        f"español por comodidad, y varias traen frases de ejemplo en español "
        f"(saludos, «son las...», etiquetas, confirmaciones). Esos ejemplos "
        f"indican QUÉ decir, no en qué idioma: traducilos a {nombre} siempre. "
        f"Lo mismo con lo que devuelvan las herramientas: los datos vienen en "
        f"español, tu respuesta va en {nombre}.\n"
        f"Esto incluye el saludo inicial, las horas y fechas, los títulos de la "
        f"terminal y cualquier texto que le muestres al usuario.\n"
    )


def _instruccion_tratamiento(cfg: dict | None = None) -> str:
    """Bloque de prompt que le dice a VIERNES cómo dirigirse al usuario."""
    tratos = _get_tratamientos(cfg)
    if len(tratos) == 1:
        unico = tratos[0]
        return (
            f"[FORMA DE DIRIGIRSE AL USUARIO — OBLIGATORIO]\n"
            f"Dirigite al usuario SIEMPRE como «{unico}». Es la única forma que "
            f"aceptó, así que no uses ninguna otra: nada de «señor», «jefe» ni "
            f"variantes que no haya elegido. Ejemplo: «Listo, {unico}.»\n"
            f"NUNCA uses su nombre propio.\n"
        )
    listado = ", ".join(f"«{t}»" for t in tratos)
    ejemplos = " / ".join(f"«Listo, {t}.»" for t in tratos[:3])
    return (
        f"[FORMA DE DIRIGIRSE AL USUARIO — OBLIGATORIO]\n"
        f"Alterná entre estas formas, según lo que suene más natural en cada "
        f"frase: {listado}. No repitas siempre la misma. "
        f"Está PROHIBIDO usar cualquier otra forma que no esté en esa lista "
        f"(si «señor» no aparece, no lo digas nunca).\n"
        f"Ejemplos: {ejemplos}\n"
        f"NUNCA uses su nombre propio.\n"
    )


def _contexto_hora_actual() -> str:
    """Hora real del sistema, lista para que el modelo la lea.

    El reloj interno del modelo está en UTC, así que a las 5 PM en Colombia
    creía que eran las 10 PM y saludaba con "buenas noches". Esta función es
    la fuente única de verdad: la usan tanto el contexto que se inyecta al
    conectar como la herramienta `hora_del_sistema`.
    """
    from datetime import datetime as _dt
    ahora = _dt.now().astimezone()
    hora_12 = ahora.strftime("%I:%M %p").lstrip("0")
    saludo = _saludo_por_hora(ahora.hour)
    fecha = (f"{_DIAS_ES[ahora.weekday()]} {ahora.day} de "
             f"{_MESES_ES[ahora.month - 1]} de {ahora.year}")

    # Si VIERNES habla en otro idioma, el saludo y la fecha de arriba son solo el
    # DATO (qué franja del día es, qué día es), no el texto a decir. Sin esta
    # aclaración el modelo copiaba «Buenos días, señor» literal y contestaba en
    # español aunque tuviera configurado inglés: esta herramienta se llama antes
    # de cada saludo, así que pesaba más que la instrucción de idioma.
    _code = _get_idioma()
    if _code == IDIOMA_DEFAULT:
        _nota_idioma = (
            f"Al hablar, decí la hora SIEMPRE en formato 12 horas ({hora_12}). "
            f"Si vas a saludar, usá exactamente «{saludo}, {_tratamiento_principal()}»."
        )
    else:
        _nombre = IDIOMAS_JARVIS.get(_code, _code) if _code != IDIOMA_AUTO else ""
        _en_idioma = ("en tu idioma de respuesta" if _code == IDIOMA_AUTO
                      else f"en {_nombre}")
        _nota_idioma = (
            f"Al hablar, decí la hora SIEMPRE en formato 12 horas ({hora_12}).\n"
            f"OJO: la fecha y el saludo de arriba están escritos en español "
            f"porque son DATOS internos, NO el texto que tenés que decir. "
            f"Traducilos {_en_idioma} y respondé {_en_idioma}: «{saludo}» solo "
            f"te indica qué franja del día es (mañana / tarde / noche), usá el "
            f"saludo equivalente {_en_idioma} junto al tratamiento del usuario."
        )
    return (
        f"HORA REAL DEL EQUIPO DEL USUARIO (fuente única de verdad, "
        f"ignorá tu reloj interno):\n"
        f"- Hora actual: son las {hora_12}\n"
        f"- Fecha: {fecha}\n"
        f"- Saludo que corresponde ahora: «{saludo}»\n"
        f"- Zona horaria: {ahora.tzinfo} (UTC{ahora.strftime('%z')})\n"
        f"- Hora en 24h (solo para tus cálculos, NUNCA la digas así): "
        f"{ahora.strftime('%H:%M')}\n"
        f"{_nota_idioma}"
    )

import numpy as np
import sounddevice as sd
from google import genai
from google.genai import types
from ui.ui import JarvisUI

def _patch_settings_ui():
    pass

_patch_settings_ui()

from memory.memory_manager import (
    load_memory, update_memory, format_memory_for_prompt,
)

try:
    from actions.file_processor import file_processor
except ImportError:
    file_processor = None
try:
    from actions.flight_finder     import flight_finder
except ImportError:
    flight_finder = None
try:
    from actions.open_app          import open_app
except ImportError:
    open_app = None
try:
    from actions.app_control       import app_control
except ImportError:
    app_control = None
try:
    from actions.weather_report    import weather_action
except ImportError:
    weather_action = None
try:
    from actions.send_message      import send_message
except ImportError:
    send_message = None
try:
    from actions.reminder          import reminder
except ImportError:
    reminder = None
try:
    from actions.computer_settings import computer_settings
except ImportError:
    computer_settings = None
try:
    from actions.screen_vision import screen_vision
except ImportError:
    screen_vision = None
try:
    from actions.resolver_ejercicio import resolver_ejercicio
except ImportError:
    resolver_ejercicio = None
try:
    from actions.youtube_video     import youtube_video
except ImportError:
    youtube_video = None
try:
    from actions.desktop           import desktop_control
except ImportError:
    desktop_control = None
try:
    from actions.browser_control   import browser_control
except ImportError:
    browser_control = None
try:
    from actions.visual_click import visual_click
except ImportError:
    visual_click = None
try:
    from actions.file_controller   import file_controller
except ImportError:
    file_controller = None
try:
    from actions.code_helper       import code_helper
except ImportError:
    code_helper = None
try:
    from actions.code_agent        import code_agent
except ImportError:
    code_agent = None
try:
    from actions.dev_agent         import dev_agent
except ImportError:
    dev_agent = None
try:
    from actions.web_search        import web_search as web_search_action
except ImportError:
    web_search_action = None
try:
    from actions.computer_control  import computer_control
except ImportError:
    computer_control = None
try:
    from actions.game_updater      import game_updater
except ImportError:
    game_updater = None
try:
    from actions.google_calendar   import google_calendar
except ImportError:
    google_calendar = None
try:
    from actions.spotify_control   import spotify_control
except ImportError:
    spotify_control = None
try:
    from actions.rgb_control       import rgb_control
except ImportError:
    rgb_control = None
try:
    from actions.scheduler         import scheduler, start_runner
except ImportError:
    scheduler = None; start_runner = None
try:
    from actions.google_drive      import google_drive
except ImportError:
    google_drive = None
try:
    from actions.gmail_control     import gmail_control
except ImportError:
    gmail_control = None
try:
    from actions.google_maps       import google_maps
except ImportError:
    google_maps = None
try:
    from actions.rules_engine      import rules_engine, start_rules_runner, check_phrase_triggers, _run_action as _rules_run_action
except ImportError:
    rules_engine = None; start_rules_runner = None; check_phrase_triggers = None; _rules_run_action = None
try:
    from actions.social_media      import social_media
except ImportError:
    social_media = None
try:
    from actions.whatsapp          import whatsapp
except ImportError:
    whatsapp = None
try:
    from actions.user_profile      import user_profile, record_action
except ImportError:
    user_profile = None; record_action = None
try:
    from actions.goals             import goals
except ImportError:
    goals = None
try:
    from actions.tareas            import tareas
except ImportError:
    tareas = None
try:
    from actions.recordatorios     import recordatorios, start_runner as start_recordatorios_runner
except ImportError:
    recordatorios = None; start_recordatorios_runner = None
try:
    from actions.sismos_panel      import sismos, start_runner as start_sismos_runner
except ImportError:
    sismos = None; start_sismos_runner = None
try:
    from actions.git_control       import git_control
except ImportError:
    git_control = None
try:
    from actions.codebase          import codebase
except ImportError:
    codebase = None
try:
    from actions.knowledge_base    import knowledge_base
except ImportError:
    knowledge_base = None
try:
    from actions.windows_settings  import windows_settings
except ImportError:
    windows_settings = None
try:
    from actions.document_creator  import document_creator
except ImportError:
    document_creator = None
try:
    from actions.document_manager  import document_manager
except ImportError:
    document_manager = None
try:
    from actions.web_navigation    import web_navigation
except ImportError:
    web_navigation = None
try:
    from actions.image_generation  import image_generation
except ImportError:
    image_generation = None
try:
    from actions.smart_home        import smart_home
except ImportError:
    smart_home = None
try:
    from actions.system_monitor    import system_monitor
except ImportError:
    system_monitor = None
try:
    from actions.tiktok_analyzer   import tiktok_analyzer
except ImportError:
    tiktok_analyzer = None
try:
    from actions.arca_invoice      import arca_invoice
except ImportError:
    arca_invoice = None
try:
    from actions.terminal_agent    import terminal_agent
except ImportError:
    terminal_agent = None
try:
    from actions.native_ui         import native_ui
except ImportError:
    native_ui = None
try:
    from actions.accessibility          import accessibility, eye_tracking, micro_movement, task_simplify, routine_gamify
except ImportError:
    accessibility = None
    eye_tracking = None
    micro_movement = None
    task_simplify = None
    routine_gamify = None
try:
    from actions.screen_reader          import screen_reader
except ImportError:
    screen_reader = None
try:
    from actions.accessibility_overlay  import accessibility_overlay
except ImportError:
    accessibility_overlay = None
try:
    from actions.morning_brief     import (morning_brief, already_briefed_today,
                                           mark_briefed, toca_informe_automatico)
except ImportError:
    morning_brief = None; already_briefed_today = None; mark_briefed = None
    toca_informe_automatico = None
try:
    from actions.noticias          import noticias_action
except ImportError:
    noticias_action = None
try:
    from actions.vision_guardian   import vision_guardian, start as _start_vision_guardian
except ImportError:
    vision_guardian = None; _start_vision_guardian = None
try:
    from actions.openrouter_agent  import openrouter_agent
except ImportError:
    openrouter_agent = None
try:
    from actions.telegram_bot      import start_telegram_bot
except ImportError:
    start_telegram_bot = None



def get_base_dir():
    """Carpeta de DATOS ESCRIBIBLES (config, logs, sesión). Junto al .exe
    cuando está empaquetado, para que persistan entre ejecuciones."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent


def get_resource_dir():
    """Carpeta de RECURSOS DE SOLO LECTURA empaquetados (prompt, modelos, etc.).

    PyInstaller extrae los recursos empaquetados a sys._MEIPASS (onefile) o a la
    carpeta interna del bundle. Para archivos de solo lectura hay que buscar ahí,
    NO junto al .exe. En desarrollo es la misma carpeta del proyecto.
    """
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", None)
        if base:
            return Path(base)
    return Path(__file__).resolve().parent


def resource_path(rel: str) -> Path:
    """Resuelve un recurso de solo lectura. Busca primero en los recursos
    empaquetados (_MEIPASS) y, si no está, junto al .exe (por si se distribuyó
    aparte). Así funciona tanto empaquetado como en desarrollo."""
    p = get_resource_dir() / rel
    if p.exists():
        return p
    alt = get_base_dir() / rel
    return alt if alt.exists() else p


BASE_DIR        = get_base_dir()
RESOURCE_DIR    = get_resource_dir()

# Ruta canónica de api_keys.json: la MISMA para toda la app (ver config/paths.py).
# Antes cada módulo la resolvía por su cuenta y en la versión empaquetada no
# coincidían, por eso las API keys "no se guardaban".
try:
    from config.paths import api_keys_path as _api_keys_path
    API_CONFIG_PATH = _api_keys_path()
except Exception:
    API_CONFIG_PATH = BASE_DIR / "config" / "api_keys.json"
PROMPT_PATH     = resource_path("core/prompt.txt")
LOG_PATH        = BASE_DIR / "jarvis.log"


def _bootstrap_user_data():
    """Prepara los DATOS ESCRIBIBLES junto al .exe la primera vez que se ejecuta
    la app empaquetada.

    PyInstaller solo coloca los recursos empaquetados en _internal/ (solo
    lectura). Los archivos que la app necesita escribir (config, datos) deben
    vivir junto al .exe para persistir. Aquí los "sembramos" copiándolos desde
    los recursos empaquetados si aún no existen. En desarrollo no hace nada
    (los archivos ya están en su sitio).
    """
    if not getattr(sys, "frozen", False):
        return

    try:
        # config/paths.py decide la carpeta escribible (junto al .exe, o
        # %LOCALAPPDATA% si esa es de solo lectura) y siembra la config inicial
        # desde el bundle sin sobrescribir nunca la del usuario.
        from config.paths import data_dir, seed_config_if_missing
        seed_config_if_missing()
        raiz = data_dir()
        print(f"[BOOTSTRAP] Datos de usuario en: {raiz}")

        # Asegurar carpetas de datos escribibles.
        for carpeta in ("config", "datos", "conversations", "memory"):
            (raiz / carpeta).mkdir(parents=True, exist_ok=True)
    except Exception as e:
        print(f"[BOOTSTRAP] Error preparando datos de usuario: {e}")


_bootstrap_user_data()

#  Redirect output to log file (pythonw.exe has no console) 
try:
    import io as _io
    # [ESTABILIDAD] El registro anterior se conserva (jarvis.prev.log): antes cada
    # arranque lo borraba y lo ocurrido en la sesión previa era imposible de revisar.
    try:
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > 0:
            import shutil as _sh
            _sh.copyfile(LOG_PATH, LOG_PATH.with_name("jarvis.prev.log"))
    except Exception:
        pass
    _log_fh = open(LOG_PATH, "w", encoding="utf-8", buffering=1)

    class _TeeStream:
        def __init__(self, *streams):
            self._streams = [s for s in streams if s is not None]
        def write(self, data):
            for s in self._streams:
                try: s.write(data)
                except Exception: pass
        def flush(self):
            for s in self._streams:
                try: s.flush()
                except Exception: pass
        @property
        def encoding(self): return "utf-8"
        def fileno(self): raise _io.UnsupportedOperation("fileno")

    sys.stdout = _TeeStream(sys.stdout, _log_fh)
    sys.stderr = _TeeStream(sys.stderr, _log_fh)
except Exception:
    pass

#  Suppress console windows from all child subprocesses 
if sys.platform == "win32":
    try:
        import ctypes as _ctypes
        if _ctypes.windll.kernel32.GetConsoleWindow() == 0:
            import subprocess as _sp
            _CREATE_NO_WINDOW = 0x08000000
            _orig_Popen = _sp.Popen
            class _NoCmdPopen(_orig_Popen):
                def __init__(self, *args, **kwargs):
                    kwargs["creationflags"] = kwargs.get("creationflags", 0) | _CREATE_NO_WINDOW
                    super().__init__(*args, **kwargs)
            _sp.Popen = _NoCmdPopen
            # La consola de operaciones (actions/terminal_agent.py) necesita una
            # ventana VISIBLE, justo lo contrario de este parche. Se le deja aquí
            # la clase original para que pueda saltárselo a propósito.
            _sp._JARVIS_ORIG_POPEN = _orig_Popen
            print("[VIERNES] subprocess.Popen patched: CREATE_NO_WINDOW active")
    except Exception as _e:
        print(f"[VIERNES] Could not patch subprocess: {_e}")

# ── Modelo de voz en vivo ────────────────────────────────────────────────────
# [MEJORA] Se usa el modelo nuevo (más rápido y natural). Si la cuenta no lo tiene
# o lo rechaza, VIERNES vuelve SOLO al anterior sin que el usuario haga nada.
# Se puede forzar uno en config/api_keys.json:  "live_model": "models/..."
LIVE_MODEL_ANTERIOR = "models/gemini-2.5-flash-native-audio-preview-12-2025"
LIVE_MODEL          = "models/gemini-3.8-live"
_ESTADO_MODELO = {"respaldo": False, "compat": False}


def _modelo_live() -> str:
    """Modelo con el que se conecta la sesión en vivo (config > nuevo > anterior si falló)."""
    if _ESTADO_MODELO["respaldo"]:
        return LIVE_MODEL_ANTERIOR
    try:
        cfg = json.loads(API_CONFIG_PATH.read_text(encoding="utf-8"))
        forzado = (cfg.get("live_model") or "").strip()
        if forzado:
            return forzado
    except Exception:
        pass
    return LIVE_MODEL


def _con_rol(turns):
    """Añade role="user" a los turnos que no lo traen (dict, lista de dicts o Content)."""
    if turns is None:
        return turns
    if isinstance(turns, (list, tuple)):
        return [_con_rol(t) for t in turns]
    if isinstance(turns, dict):
        return turns if turns.get("role") else {**turns, "role": "user"}
    if isinstance(turns, str):
        return {"role": "user", "parts": [{"text": turns}]}
    try:
        if getattr(turns, "role", "x") is None:
            turns.role = "user"
    except Exception:
        pass
    return turns


def _poner_rol_a_mensajes(session) -> None:
    """Envuelve session.send_client_content para que todo texto salga con rol."""
    original = getattr(session, "send_client_content", None)
    if original is None or getattr(original, "_con_rol", False):
        return

    async def _enviar(*args, turns=None, **kwargs):
        return await original(*args, turns=_con_rol(turns), **kwargs)

    _enviar._con_rol = True
    try:
        session.send_client_content = _enviar
    except Exception as e:
        print(f"[VIERNES] No pude ajustar el envío de texto: {e}")


def _pasar_a_modelo_anterior(motivo: str) -> bool:
    """Si el modelo nuevo rechaza la conexión: 1º reintenta con configuración compatible
    (sin los ajustes extra que un modelo nuevo puede no aceptar); 2º pasa al anterior."""
    if _ESTADO_MODELO["respaldo"] or _modelo_live() == LIVE_MODEL_ANTERIOR:
        return False
    if not _ESTADO_MODELO["compat"]:
        _ESTADO_MODELO["compat"] = True
        print(f"[VIERNES] El modelo {LIVE_MODEL} rechazó la configuración ({motivo[:100]}); "
              f"reintento con configuración compatible.")
        return True
    _ESTADO_MODELO["respaldo"] = True
    print(f"[VIERNES] El modelo {LIVE_MODEL} no está disponible ({motivo[:100]}); "
          f"vuelvo a {LIVE_MODEL_ANTERIOR}.")
    return True

CHANNELS            = 1
SEND_SAMPLE_RATE    = 16000
RECEIVE_SAMPLE_RATE = 24000
CHUNK_SIZE          = 256      # 16ms chunks  mic input (keep small for low latency)
PLAY_CHUNK_SIZE     = 480      # 20ms chunks  playback (smaller = lower latency)

_cached_api_key: str | None = None

def _get_api_key() -> str:
    """Clave de Gemini activa del pool (soporta varias claves con rotación)."""
    global _cached_api_key
    if _cached_api_key:
        return _cached_api_key
    try:
        from config.api_pool import get_active_key
        _cached_api_key = get_active_key("gemini")
    except Exception:
        try:
            with open(API_CONFIG_PATH, "r", encoding="utf-8") as f:
                _cached_api_key = (json.load(f).get("gemini_api_key") or "").strip()
        except Exception:
            _cached_api_key = ""
    return _cached_api_key


def _rotate_api_key(reason: str = "") -> str:
    """Pasa a la siguiente clave de Gemini del pool cuando la actual falla."""
    global _cached_api_key
    try:
        from config.api_pool import rotate_key
        _cached_api_key = rotate_key("gemini", reason)
    except Exception:
        pass
    return _cached_api_key or ""


JARVIS_VOICES = {
    "Aoede":  ("Femenina", "Cálida y sofisticada  ideal para asistente IA"),
    "Kore":   ("Femenina", "Suave y precisa"),
    "Leda":   ("Femenina", "Natural y fluida"),
    "Zephyr": ("Femenina", "Dinámica y expresiva"),
    "Charon": ("Masculina", "Profunda y seria  voz original de VIERNES"),
    "Puck":   ("Masculina", "Ágil y versátil"),
    "Fenrir": ("Masculina", "Grave y autoritaria"),
    "Orus":   ("Masculina", "Clásica y equilibrada"),
}

def _get_jarvis_voice() -> str:
    try:
        cfg = json.loads(API_CONFIG_PATH.read_text(encoding="utf-8"))
        return cfg.get("jarvis_voice", "Aoede")
    except Exception:
        return "Aoede"


def _buscar_modelo_vosk():
    """Ruta del modelo de voz local, o None si aún no está.

    Se mira primero en los recursos empaquetados (la app distribuida lo trae
    dentro) y después en la carpeta de datos escribibles, que es donde lo deja
    la descarga automática en la instalación desde código fuente.
    """
    try:
        empaquetado = resource_path("config/vosk_model")
        if empaquetado.exists() and (empaquetado / "am").exists():
            return empaquetado
    except Exception:
        pass
    try:
        from config.vosk_setup import ruta_modelo
        return ruta_modelo()
    except Exception:
        return None


def _leer_config_segura() -> dict:
    """Lee api_keys.json sin lanzar nunca. Para leer preferencias sueltas."""
    try:
        from config.paths import read_config
        return read_config() or {}
    except Exception:
        pass
    try:
        return json.loads(API_CONFIG_PATH.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


# Caché del plan del usuario (evita leer sesión de disco en cada herramienta).
_plan_cache: dict = {"ts": 0.0, "plan": "Free"}
_PLAN_TTL = 30.0        # segundos que se reutiliza el plan ya leído


def _plan_actual() -> str:
    """Plan del usuario, con caché corta.

    Se consultaba con `load_session()` en CADA llamada a herramienta, o sea una
    lectura de disco síncrona dentro del bucle de asyncio justo cuando el usuario
    está esperando la respuesta. El plan no cambia entre una frase y la
    siguiente, así que se reutiliza durante 30 s.
    """
    ahora = time.monotonic()
    if _plan_cache["plan"] and (ahora - _plan_cache["ts"]) < _PLAN_TTL:
        return _plan_cache["plan"]
    try:
        from config.session import load_session
        plan = (load_session() or {}).get("plan", "Free")
    except Exception:
        plan = _plan_cache["plan"] or "Free"
    _plan_cache["ts"] = ahora
    _plan_cache["plan"] = plan
    return plan


def invalidar_plan_cache() -> None:
    """Fuerza a releer el plan (tras iniciar sesión o cambiar de suscripción)."""
    _plan_cache["ts"] = 0.0


# Caché del prompt del sistema (32 KB en disco). Se reconstruye la config en cada
# reconexión, y releer y decodificar el archivo cada vez es trabajo puro en el
# camino crítico de la reconexión. Se invalida por fecha de modificación, así que
# editar el prompt sigue surtiendo efecto sin reiniciar.
_prompt_cache: dict = {"mtime": 0.0, "texto": ""}


def _load_system_prompt() -> str:
    try:
        _mt = PROMPT_PATH.stat().st_mtime
        if _prompt_cache["texto"] and _prompt_cache["mtime"] == _mt:
            return _prompt_cache["texto"]
        _texto = PROMPT_PATH.read_text(encoding="utf-8")
        _prompt_cache["mtime"] = _mt
        _prompt_cache["texto"] = _texto
        return _texto
    except Exception:
        return (
            "You are VIERNES, Tony Stark's AI assistant. "
            "Be concise, direct, and always use the provided tools to complete tasks. "
            "Never simulate or guess results  always call the appropriate tool."
        )

_CTRL_RE = re.compile(r"<ctrl\d+>", re.IGNORECASE)

# Diagnóstico del micrófono: transmisión y cambios de estado de escucha. APAGADO
# por defecto. Sirvió para encontrar que se estaba enviando silencio a la nube de
# forma continua, pero en uso normal es ruido en el log. Se enciende con
# "mic_debug": true en config/api_keys.json cuando haya que volver a mirar.
def _mic_debug_activo() -> bool:
    try:
        from config.paths import read_config
        return bool((read_config() or {}).get("mic_debug", False))
    except Exception:
        return False


_MIC_DEBUG = _mic_debug_activo()

# Marcadores INTERNOS que el modelo nunca debería decir, pero a veces recita.
# Pasó de verdad: VIERNES leyó en voz alta «[TIME UPDATE] Wednesday, 09 September
# 2026 06:59:33 PM (Hora est. Pacífico, Sudamérica UTC-0500)» antes del saludo.
# La causa se corrigió en el prompt (ya no se le nombran estos marcadores), pero
# esto queda como red de seguridad: el audio no se puede retirar, y al menos el
# chat y el subtítulo no muestran las tripas.
_MARCAS_INTERNAS = re.compile(
    r"\[\s*(?:TIME\s*UPDATE|CURRENT\s+DATE\s*(?:&|Y)?\s*TIME|CONTEXTO\s+DEL\s+SISTEMA"
    r"|SISTEMA|DATOS?\s+INTERNOS?|HORA\s+Y\s+SALUDO|USER\s+LOCATION"
    r"|ESCRITO_OK|NO_HABLAR|PLAN_LISTO"
    # Añadidas después de verlas recitadas: la cabecera del troceo de lectura, el
    # disparo del informe automático, la ficha del informe y las marcas de fallo.
    r"|LECTURA\s*\d+\s*/\s*\d+|AUTO|DATOS\s+EXACTOS[^\]]*"
    r"|COSTUMBRES\s+DEL\s+USUARIO[^\]]*"
    r"|TIMEOUT|ERROR|PARA\s+VIERNES[^\]]*)[^\]]*\]\s*",
    re.IGNORECASE,
)

# El bloque de instrucciones internas por si alguna vez se cuela hasta el texto
# visible: se borra desde la marca hasta el final, porque todo lo que va después
# es orden para el modelo y nada de eso es para el usuario.
_BLOQUE_INSTRUCCIONES = re.compile(
    r"\[\[\s*PARA\s+VIERNES.*", re.IGNORECASE | re.DOTALL
)


def _sin_instrucciones_internas(text: str) -> str:
    """Quita del texto todo lo que era una orden para el modelo.

    Es la red de seguridad común a los dos caminos por los que algo puede llegar
    al usuario: la transcripción de lo que dice VIERNES y el volcado del resultado
    de una herramienta al chat. Antes cada camino tenía su propio filtro y el del
    chat solo conocía tres marcas de las diez que existen.
    """
    text = _BLOQUE_INSTRUCCIONES.sub("", text or "")
    return _MARCAS_INTERNAS.sub("", text).strip()


_RE_PARAR = re.compile(
    r"^(?:(?:oye|ey|hey)\s+)?(?:jarvis\s+)?"
    r"(?:para(?:\s+ya)?|p[aá]rale|detente|det[eé]nte|alto|basta(?:\s+ya)?|ya\s+basta|silencio|"
    r"c[aá]llate|stop|suficiente|ya\s+est[aá]|ya|no\s+sigas|deja\s+de\s+hablar|cancela|"
    r"cancelar|espera|calla)"
    r"(?:\s+(?:jarvis|por\s+favor|ya|ahí|ahi))*$"
)


def _es_orden_de_parar(texto: str) -> bool:
    """¿La frase ENTERA del usuario es una orden de callarse? ("para", "detente, Viernes")."""
    import unicodedata
    t = unicodedata.normalize("NFC", (texto or "").lower())
    t = re.sub(r"[^\wáéíóúñü\s]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return bool(t) and len(t) <= 40 and bool(_RE_PARAR.match(t))


def _clean_transcript(text: str) -> str:
    text = _CTRL_RE.sub("", text)
    text = re.sub(r"[\x00-\x08\x0b-\x1f]", "", text)
    return _sin_instrucciones_internas(text)

TOOL_DECLARATIONS = [
    {
        "name": "jarvis_ui_control",
        "description": (
            "Control ONLY for VIERNES's own interface window and dashboard widgets. "
            "Use ONLY when user explicitly says 'minimize VIERNES', 'hide VIERNES', or wants to control VIERNES widgets.\n"
            "DO NOT use this when user says 'minimize' or 'maximize' without mentioning VIERNES — use computer_settings or app_control instead.\n"
            "Widgets disponibles: weather (clima), spotify (música), system (sistema), "
            "notes (notas), todo (tareas), maps (mapas), image (imágenes), camera (cámara)."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "minimize (minimizar ventana de VIERNES) | restore (restaurar ventana de VIERNES) | show (mostrar widget) | hide (ocultar widget) | hide_all (ocultar todos los widgets) | toggle (alternar widget)"
                },
                "widget": {
                    "type": "STRING",
                    "description": "Nombre del widget (solo para show/hide/toggle): weather | spotify | system | notes | todo | maps | image | camera"
                }
            },
            "required": ["action"]
        }
    },
    {
        "name": "resolver_ejercicio",
        "description": (
            "Resuelve un EJERCICIO con desarrollo paso a paso y lo ESCRIBE en el chat con las "
            "fórmulas renderizadas (fracciones, raíces, integrales, matrices), como en un libro.\n"
            "USALA SIEMPRE, sin preguntar, cuando el usuario pida resolver, calcular, derivar, "
            "integrar, factorizar, simplificar, despejar, demostrar o verificar algo de: álgebra, "
            "cálculo, trigonometría, geometría, ecuaciones, sistemas de ecuaciones, límites, "
            "matrices, probabilidad, estadística, física o química. También cuando pregunte "
            "'¿cómo se resuelve esto?', '¿cuánto da?', 'explicame paso a paso' o adjunte una FOTO "
            "de un ejercicio (pasá la ruta de la imagen en 'imagen').\n"
            "NO uses `openrouter_agent` para esto: esta herramienta da el formato correcto.\n"
            "El resultado completo lo escribe ella misma en el chat. Vos SOLO decís una frase "
            "corta con el resultado — NUNCA leas el desarrollo ni los comandos de LaTeX en voz alta."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "enunciado": {
                    "type": "STRING",
                    "description": (
                        "El ejercicio completo tal como lo dio el usuario, con todos los datos "
                        "(ej: 'resolver x^2 + 2x - 8 = 0' o 'derivar f(x) = sen(3x)·ln(x)'). "
                        "Si viene de una foto, podés dejarlo vacío."
                    )
                },
                "imagen": {
                    "type": "STRING",
                    "description": "Ruta del archivo de imagen con el ejercicio, si el usuario adjuntó una foto o captura."
                },
                "materia": {
                    "type": "STRING",
                    "description": "matemáticas | álgebra | cálculo | trigonometría | física | química | estadística"
                },
                "nivel": {
                    "type": "STRING",
                    "description": "primaria | secundaria | preparatoria | universidad (opcional)"
                },
                "indicacion": {
                    "type": "STRING",
                    "description": "Pedido extra del usuario: 'solo el resultado', 'por sustitución', 'sin calculadora', 'explicalo fácil'."
                }
            },
            "required": ["enunciado"]
        }
    },
    {
        "name": "open_app",
        "description": (
            "Opens any application on the computer. "
            "Use this whenever the user asks to open, launch, or start any app, "
            "website, or program. Always call this tool  never just say you opened it."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "app_name": {
                    "type": "STRING",
                    "description": "Exact name of the application (e.g. 'WhatsApp', 'Chrome', 'Spotify')"
                }
            },
            "required": ["app_name"]
        }
    },
    {
        "name": "app_control",
        "description": (
            "ÚNICA herramienta para ventanas y aplicaciones: cerrar, matar, minimizar, maximizar, "
            "restaurar, enfocar, cambiar de ventana, pantalla completa o listar apps abiertas. "
            "Llamala de verdad; nunca digas que lo hiciste sin llamarla.\n"
            "app_name es OPCIONAL: si el usuario dice 'minimizá la ventana', 'maximizá', "
            "'restaurala' sin nombrar una app, llamá sin app_name y actúa sobre la ventana que "
            "tiene delante. No preguntes cuál es. Para restaurar, la herramienta RECUERDA cuál "
            "minimizó: nunca pidas el nombre.\n"
            "'cerrá Word' → close | app colgada → kill | 'pasame a Chrome' → focus | 'alt tab' → "
            "switch_window | 'minimizá todo'/'mostrame el escritorio' → minimize_all | "
            "fullscreen / exit_fullscreen.\n"
            "NO uses computer_settings ni computer_control para minimizar o maximizar ventanas."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "close | kill | minimize | maximize | restore | minimize_all | focus | switch_window | fullscreen | exit_fullscreen | list"
                },
                "app_name": {
                    "type": "STRING",
                    "description": "Nombre de la app (ej. 'Word', 'Spotify', 'Chrome'). OPCIONAL: déjalo vacío para minimize/maximize/restore y se actuará sobre la ventana actual del usuario. No hace falta para list, switch_window ni minimize_all."
                }
            },
            "required": ["action"]
        }
    },
    {
        "name": "web_search",
        "description": (
            "Busca en la web información actual: personas, hechos, precios, versiones, "
            "definiciones, noticias, comparativas. Devuelve una respuesta YA REDACTADA y "
            "lista para decir en voz alta. "
            "Úsala una sola vez por pregunta y responde con lo que te devuelva. "
            "NO llames después a openrouter_agent ni a otra herramienta para lo mismo: "
            "el resultado de web_search ya es la respuesta final. "
            "Si devuelve que no encontró nada, dilo al usuario en una frase; no te quedes callado."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query":  {"type": "STRING", "description": "Search query"},
                "mode":   {"type": "STRING", "description": "search (default) or compare"},
                "items":  {"type": "ARRAY", "items": {"type": "STRING"}, "description": "Items to compare"},
                "aspect": {"type": "STRING", "description": "price | specs | reviews"}
            },
            "required": ["query"]
        }
    },
    {
        "name": "weather_report",
        "description": "Gives the weather report to user",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "city": {"type": "STRING", "description": "City name"}
            },
            "required": ["city"]
        }
    },
    {
        "name": "whatsapp",
        "description": (
            "Integración completa con WhatsApp. "
            "SIEMPRE usar para CUALQUIER pedido de WhatsApp: enviar mensajes, "
            "enviar imágenes/archivos, leer conversaciones, ver mensajes sin leer, "
            "guardar/listar contactos con su número de teléfono. "
            "Para enviar, primero verificar si el contacto está guardado con su teléfono. "
            "Si no está, pedir el número al usuario o usar add_contact primero."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":    {"type": "STRING",  "description": "send | send_image | read | unread | add_contact | list_contacts | delete_contact"},
                "receiver":  {"type": "STRING",  "description": "Nombre del contacto o número de teléfono con código de país (ej: 5491155551234)"},
                "message":   {"type": "STRING",  "description": "Texto del mensaje a enviar"},
                "image_path":{"type": "STRING",  "description": "Ruta de la imagen para send_image"},
                "caption":   {"type": "STRING",  "description": "Descripción de la imagen (opcional)"},
                "count":     {"type": "INTEGER", "description": "Cantidad de mensajes a leer (default: 10)"},
                "name":      {"type": "STRING",  "description": "Nombre del contacto para add_contact/delete_contact"},
                "phone":     {"type": "STRING",  "description": "Número de teléfono con código de país (ej: 5491155551234) para add_contact"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "send_message",
        "description": ("Sends a text message via Telegram (bot configurado) or Discord (webhook). "
                        "For WhatsApp use the 'whatsapp' tool; for e-mail use 'gmail_control'. "
                        "Signal y Messenger NO están soportados: dilo al usuario."),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "receiver":     {"type": "STRING", "description": "Telegram: id numérico del chat (o 'yo' para el dueño). Discord: URL del webhook."},
                "message_text": {"type": "STRING", "description": "The message to send"},
                "platform":     {"type": "STRING", "description": "telegram | discord"}
            },
            "required": ["receiver", "message_text", "platform"]
        }
    },
    {
        "name": "reminder",
        "description": "Atajo de 'recordatorios' (action=add) con fecha y hora exactas. Prefiere 'recordatorios'.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "date":    {"type": "STRING", "description": "Date in YYYY-MM-DD format"},
                "time":    {"type": "STRING", "description": "Time in HH:MM format (24h)"},
                "message": {"type": "STRING", "description": "Reminder message text"}
            },
            "required": ["date", "time", "message"]
        }
    },
    {
        "name": "youtube_video",
        "description": (
            "Controls YouTube. Use for: playing videos, summarizing a video's content, "
            "getting video info, or showing trending videos. "
            "IMPORTANT: for action='play' you MUST provide 'query' with what to play "
            "(e.g. the song/video name). NEVER call play with an empty query; if you don't "
            "know what to play, ask the user first."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "play | summarize | get_info | trending (default: play)"},
                "query":  {"type": "STRING", "description": "REQUIRED for play/summarize/get_info: what to search or play on YouTube, e.g. 'Back in Black AC/DC'. Extract it from the user's request."},
                "save":   {"type": "BOOLEAN", "description": "Save summary to Notepad (summarize only)"},
                "region": {"type": "STRING", "description": "Country code for trending e.g. TR, US"},
                "url":    {"type": "STRING", "description": "Video URL for summarize/get_info (optional if query is given)"},
            },
            # trending no lleva query: exigirla obligaba al modelo a inventarla.
            "required": ["action"]
        }
    },
    {
        "name": "screen_process",
        "description": (
            "Mira la pantalla o la cámara del usuario. [AUDITORÍA] Si la vista en vivo ya está activa, "
            "NO hace falta: ya te llegan las imágenes, responde directamente mirándolas. "
            "Al usarla se activa la vista en vivo (angle='camera' para la cámara) y recibes la imagen al "
            "instante; después RESPONDE tú mismo en voz alta lo que ves."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "angle": {"type": "STRING", "description": "'screen' to capture display, 'camera' for webcam. Default: 'screen'"},
                "text":  {"type": "STRING", "description": "The question or instruction about the captured image"}
            },
            "required": ["text"]
        }
    },
    {
        "name": "computer_settings",
        "description": (
            "Ajustes del sistema: volumen, brillo, modo oscuro, WiFi, reiniciar, apagar, "
            "bloquear pantalla, vaciar la papelera, limpiar temporales y espacio en disco. "
            "Úsala para ajustes del equipo, no para ventanas. "
            "Para MINIMIZAR, MAXIMIZAR o RESTAURAR ventanas usa app_control, no esta. "
            "Para escribir texto en pantalla usa computer_control (o code_agent si es código)."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "The action to perform"},
                "description": {"type": "STRING", "description": "Natural language description of what to do"},
                "value":       {"type": "STRING", "description": "Optional value: volume level, text to type, etc."}
            },
            "required": []
        }
    },
    {
        "name": "browser_control",
        "description": (
            "Controla el navegador activo del usuario (Chrome, Edge, Firefox, etc.) sin abrir uno nuevo. "
            "Usa esta herramienta cuando el usuario te pida interactuar con la web. "
            "Acciones soportadas: navegar a una URL, buscar en Google, abrir o cerrar pestañas, scrollear, "
            "y controlar reproducción de medios en el navegador (YouTube, etc.). "
            "Para play/pause/siguiente/anterior en YouTube u otro video en el navegador, usar action='media_play_pause', 'media_next', 'media_prev'. "
            "Para saber qué se está reproduciendo, usar action='media_info'."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "Acciones permitidas: go_to | search | new_tab | close_tab | scroll | media_play_pause | media_next | media_prev | media_info | media_fullscreen | media_mute"},
                "amount":      {"type": "INTEGER", "description": "Cantidad de scroll (1=poco, 5=normal, 15=mucho). Por defecto 5."},
                "url":         {"type": "STRING", "description": "URL para las acciones go_to o new_tab"},
                "query":       {"type": "STRING", "description": "Término de búsqueda para la acción search"},
                "direction":   {"type": "STRING", "description": "Dirección de scroll: up | down | end (hasta el final) | home (hasta arriba)"}
            },
            "required": ["action"]
        }
    },
    {
        "name": "code_agent",
        "description": (
            "AGENTE DE CÓDIGO CON VISIÓN Y ACCIÓN. Lee el ejercicio que hay en la pantalla "
            "(web tipo LeetCode/AdventJS/HackerRank o VS Code), lo resuelve y lo TECLEA en el "
            "editor con ediciones MÍNIMAS, respetando el estilo del archivo. Compila y verifica "
            "antes y después de escribir.\n"
            "DECIDÍ PRIMERO DÓNDE VA LA SOLUCIÓN, porque teclear PISA lo que el usuario tenga:\n"
            "A) EN EL EDITOR (solo si lo dijo así: 'resolvelo', 'completalo aquí', 'corregí el "
            "error del editor') → action='solve' y después action='apply'.\n"
            "B) EN UN ARCHIVO, o solo LEER/EXPLICAR → action='solve' con target='file': lee y "
            "resuelve sin teclear nada. Después creás el archivo con code_helper o "
            "file_controller. NUNCA llames a 'apply' en este caso. Son B: 'creá un archivo con la "
            "solución', 'guardala en el escritorio', y también 'mirá el ejercicio de la pantalla' "
            "sin decir dónde escribirlo (pedir que MIRES no es pedir que ESCRIBAS).\n"
            "REGLA: si nombró un archivo, una carpeta o el escritorio, el editor NO se toca. Si no "
            "queda claro, usá target='file' y preguntá una vez.\n"
            "No uses screen_process (solo describe), ni code_helper (guarda en Descargas), ni "
            "computer_control type (no maneja la indentación) para esto.\n"
            "FLUJO del caso A: 'solve' devuelve un PLAN; contalo en 2-3 frases e INMEDIATAMENTE "
            "llamá a 'apply'. No pidas permiso ni esperes confirmación. Al contar el plan decí lo "
            "que la herramienta dice que va a hacer (si cambia unas líneas, no digas que reescribe todo).\n"
            "Otras acciones: 'read' cuenta qué hay en pantalla; 'explain' resuelve y explica sin "
            "escribir; 'fix' corrige el error visible (también en dos pasos); 'write' teclea un "
            "código que ya tenés.\n"
            "REGLAS: una llamada a la vez, esperando su resultado. Mientras escribe no uses "
            "computer_control ni visual_click. Nunca le pidas al usuario que escriba o corrija el "
            "código él mismo; si falla, contale qué pasó en una frase y ofrecé reintentar. "
            "Si el resultado empieza por [ESCRITO_OK] el trabajo YA está hecho: confirmá en una "
            "frase, no leas el código en voz alta y no vuelvas a llamar. Si empieza por "
            "[NO_HABLAR], seguí la instrucción que trae dentro."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "solve (paso 1: analiza y devuelve el plan) | apply (paso 2: teclea el plan) | read | explain | fix | write"},
                "target":      {"type": "STRING", "description": (
                    "DÓNDE va la solución. 'editor' (por defecto) si el usuario la quiere "
                    "tecleada en el editor que tiene delante. 'file' si la quiere en un "
                    "archivo, o si solo pidió mirar/leer el ejercicio: con 'file' la "
                    "herramienta lee y resuelve pero NO teclea nada. Ante la duda, 'file'."
                )},
                "instruction": {"type": "STRING", "description": "Matiz del usuario: 'sin usar filter', 'con recursividad', 'optimízalo', 'en TypeScript'"},
                "code":        {"type": "STRING", "description": "Solo para action='write': el código exacto a escribir en el editor"},
                "speed":       {"type": "STRING", "description": "Ritmo del tecleado: lento | normal (default) | rapido | instantaneo. Usa 'rapido' o 'instantaneo' solo si el usuario pide prisa."},
            },
            "required": []
        }
    },
    {
        "name": "visual_click",
        "description": (
            "Utiliza Visión Espacial para encontrar y hacer clic en un elemento de la pantalla. "
            "IMPORTANTE: La descripción debe ser lo más específica y visual posible. "
            "Incluir ubicación relativa (arriba, abajo, esquina, centro, barra lateral), "
            "color, forma, texto visible, y contexto de la app. "
            "BUENO: 'el botón azul Send en la esquina inferior derecha del chat de WhatsApp' "
            "BUENO: 'la X de cerrar en la esquina superior derecha de la ventana de Chrome' "
            "BUENO: 'el ícono de Spotify en la barra de tareas de Windows en la parte inferior' "
            "MALO: 'botón enviar' (demasiado vago) "
            "MALO: 'Inicio' (sin contexto visual)"
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "element_description": {
                    "type": "STRING",
                    "description": (
                        "Descripción DETALLADA y VISUAL del elemento. Incluir: "
                        "1) Qué es (botón, ícono, link, tab, campo de texto) "
                        "2) Texto visible o etiqueta "
                        "3) Ubicación en pantalla (arriba/abajo/izquierda/derecha/centro, en qué app/ventana) "
                        "4) Color o forma si es relevante. "
                        "Ejemplo: 'the close X button in the top-right corner of the Brave browser window'"
                    )
                }
            },
            "required": ["element_description"]
        }
    },
    {
        "name": "sleep_mode",
        "description": (
            "Entra en REPOSO. Usar SOLO cuando el usuario pida EXPLÍCITAMENTE reposo o dejar de "
            "escuchar ('entrá en reposo', 'modo reposo', 'duérmete', 'no me escuches', 'no me "
            "molestes por un rato'). NUNCA para 'para', 'detente', 'basta', 'silencio', 'cállate' "
            "o 'espera': eso solo significa que dejes de hablar AHORA y escuches lo siguiente; ahí "
            "no llames ninguna herramienta, calla y espera. Corta la transmisión a la "
            "nube y silencia todo lo proactivo. El micrófono SIGUE oyendo en local: con que diga "
            "'VIERNES' volvés, sin tocar el teclado; también lo rompen sus alarmas y recordatorios. "
            "Es la ÚNICA forma correcta de 'apagarte' por voz: nunca uses comandos que desactiven "
            "el micrófono del sistema.\n"
            "ENTRAR EN REPOSO ES MUDO: después de llamarla NO digas absolutamente nada, ni "
            "despedida ni confirmación, ni por voz ni por texto. Un pitido lo confirma. Callate."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {}
        }
    },
    {
        "name": "file_controller",
        "description": (
            "Archivos y carpetas del PC: find, list, create_file, create_folder, delete (papelera), "
            "move, copy, rename, read, write, edit, info, largest, disk_usage. Usala SIEMPRE para "
            "esto; NUNCA la terminal ('find', 'dir', 'ls').\n"
            "action='find' con name (y path opcional como 'desktop') busca recursivo y difuso, "
            "ignorando acentos y mayúsculas; si no hay match exacto sugiere parecidos en vez de "
            "fallar. move/copy/delete/rename/read encuentran el archivo solos si no das la ruta. "
            "Atajos de path: desktop/escritorio, downloads/descargas, documents/documentos, home, '~'. "
            "find, delete, move, copy y *_many funcionan con archivos Y carpetas.\n"
            "Para varios elementos de un tema a la vez usá move_many/copy_many/delete_many con "
            "name=tema (no hagas bucles ni uses agent_task). *_many solo toca el nivel DIRECTO de la "
            "carpeta y coincidencias claras; si hay más de 6 los lista y pide confirm=true.\n"
            "Para mover algo a una carpeta, pasá la carpeta en destination."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "find | list | create_file | create_folder | delete (papelera) | move | copy | rename | read | write | edit | largest | disk_usage | info | move_many | copy_many | delete_many"},
                "path":        {"type": "STRING", "description": "File/folder path or shortcut: desktop, downloads, documents, home"},
                "destination": {"type": "STRING", "description": "Destination path for move/copy"},
                "new_name":    {"type": "STRING", "description": "New name for rename"},
                "content":     {"type": "STRING", "description": "Content for create_file/write"},
                "name":        {"type": "STRING", "description": "File name to search for"},
                "extension":   {"type": "STRING", "description": "File extension to search (e.g. .pdf)"},
                "count":       {"type": "INTEGER", "description": "Number of results for largest"},
                "old_text":    {"type": "STRING",  "description": "Texto a reemplazar (para edit)"},
                "new_text":    {"type": "STRING",  "description": "Nuevo texto o contenido (para edit)"},
                "mode":        {"type": "STRING",  "description": "replace | append | prepend | overwrite (para edit)"},
                "confirm":     {"type": "BOOLEAN", "description": "true para confirmar eliminaciones"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "desktop_control",
        "description": (
            "Controls the desktop: wallpaper, organize, clean, list, stats. "
            "When the user says to use a file from a directory (e.g. 'el archivo X del escritorio'), "
            "use search_name + search_path to auto-find the file before applying the action."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "wallpaper | wallpaper_url | organize | clean | list | stats | task"},
                "path":        {"type": "STRING", "description": "Image path for wallpaper"},
                "url":         {"type": "STRING", "description": "Image URL for wallpaper_url"},
                "mode":        {"type": "STRING", "description": "by_type or by_date for organize"},
                "task":        {"type": "STRING", "description": "Natural language desktop task"},
                "search_name": {"type": "STRING", "description": "Filename to search for in a directory (auto-finds full path)"},
                "search_path": {"type": "STRING", "description": "Directory to search: desktop, downloads, documents, pictures, home (default: desktop)"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "code_helper",
        "description": (
            "Writes, edits, explains, runs, or builds code files. "
            "Use action='show' when the user only wants to SEE the code in chat "
            "(says 'dame', 'muéstrame', 'pásame el código'). "
            "Use action='write' when the user wants to CREATE/SAVE a file "
            "(says 'creá', 'guardá', 'creame el archivo'). "
            "If the user says WHERE to save it ('en el escritorio', 'en documentos', "
            "a full path), you MUST pass that location in output_path. "
            "The tool returns RUTA_ABSOLUTA: reuse that exact path (quoted) with "
            "terminal_agent to run the file. Never guess or rebuild the path."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "show (only display, no save) | write | edit | explain | run | build | auto (default: auto)"},
                "description": {"type": "STRING", "description": "What the code should do or what change to make"},
                "language":    {"type": "STRING", "description": "Programming language, FULL NAME: 'python', 'javascript', 'java', 'csharp', 'rust'. The file extension is derived from this, so a Python exercise is saved as .py, NEVER as .txt. Infer it from the code if the user did not say it ('def'/'print()' -> python, 'function'/'const' -> javascript). Default: python."},
                "output_path": {"type": "STRING", "description": "Where to save the file. Accepts absolute paths, '~/Desktop/x.py', or folder aliases like 'desktop/x.py', 'escritorio/x.py', 'documentos/x.py', 'descargas/x.py'. If the user names a folder ('en el escritorio'), ALWAYS set it here. Include the extension the user asked for ('solucion.py'): it takes priority over 'language'. Omit only when the location does not matter."},
                "file_path":   {"type": "STRING", "description": "Path to existing file for edit/explain/run/build"},
                "code":        {"type": "STRING", "description": "Raw code string for explain"},
                "args":        {"type": "STRING", "description": "CLI arguments for run/build"},
                "timeout":     {"type": "INTEGER", "description": "Execution timeout in seconds (default: 30)"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "dev_agent",
        "description": "Builds complete multi-file projects from scratch: plans, writes files, installs deps, opens VSCode, runs and fixes errors.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "description":  {"type": "STRING", "description": "What the project should do"},
                "language":     {"type": "STRING", "description": "Programming language (default: python)"},
                "project_name": {"type": "STRING", "description": "Optional project folder name"},
                "timeout":      {"type": "INTEGER", "description": "Run timeout in seconds (default: 30)"},
            },
            "required": ["description"]
        }
    },
    {
        "name": "agent_task",
        "description": (
            "Executes complex multi-step tasks requiring multiple different tools. "
            "Examples: 'research X and save to file', 'find and organize files'. "
            "DO NOT use for single commands. NEVER use for Steam/Epic  use game_updater."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "goal":     {"type": "STRING", "description": "Complete description of what to accomplish"},
                "priority": {"type": "STRING", "description": "low | normal | high (default: normal)"}
            },
            "required": ["goal"]
        }
    },
    {
        "name": "computer_control",
        "description": (
            "Control directo del ordenador: escribir, clic, atajos de teclado, SCROLL, "
            "mover el ratón, capturas y buscar elementos en pantalla. "
            "USAR SIEMPRE para scroll cuando el usuario diga: 'baja', 'sube', 'desliza', "
            "'scrollea', 'bajá un poco', 'sube arriba', 'baja hasta el final', "
            "'ve al principio', 'sigue bajando', 'muéstrame más abajo'. "
            "Para eso: action='scroll' con direction=down|up|end|home y amount "
            "(1 poco, 5 normal, 15 mucho). El scroll se aplica a la ventana que el "
            "usuario tenía delante, no a la de VIERNES. "
            "BLOQUEOS DEL TECLADO: action='caps_lock' o 'num_lock' con state='on'|'off'|'status' "
            "(sin state, conmuta). Úsalo cuando el usuario pida activar o apagar el Bloq Mayús, "
            "o cuando necesites escribir en MAYÚSCULAS sostenidas. No hace falta usarlo antes de "
            "escribir texto normal ni código: action='type' y code_agent ya apagan el Bloq Mayús "
            "por su cuenta mientras teclean y lo dejan como estaba al terminar."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "type | smart_type | click | double_click | right_click | hotkey | press | scroll | move | copy | paste | screenshot | wait | clear_field | focus_window | screen_find | screen_click | random_data | user_data | caps_lock | num_lock"},
                "text":        {"type": "STRING", "description": "Text to type or paste"},
                "state":       {"type": "STRING", "description": "Solo para caps_lock/num_lock: on | off | status. Si se omite, conmuta."},
                "x":           {"type": "INTEGER", "description": "X coordinate"},
                "y":           {"type": "INTEGER", "description": "Y coordinate"},
                "keys":        {"type": "STRING", "description": "Key combination e.g. 'ctrl+c'"},
                "key":         {"type": "STRING", "description": "Single key e.g. 'enter'"},
                "direction":   {"type": "STRING", "description": "up | down | left | right | end (hasta el final) | home (hasta arriba) | page_down | page_up"},
                "amount":      {"type": "INTEGER", "description": "Cantidad de scroll: 1=poco, 5=normal (default), 15=mucho"},
                "seconds":     {"type": "NUMBER",  "description": "Seconds to wait"},
                "title":       {"type": "STRING",  "description": "Window title for focus_window"},
                "description": {"type": "STRING",  "description": "Element description for screen_find/screen_click"},
                "type":        {"type": "STRING",  "description": "Data type for random_data"},
                "field":       {"type": "STRING",  "description": "Field for user_data: name|email|city"},
                "clear_first": {"type": "BOOLEAN", "description": "Clear field before typing (default: true)"},
                "path":        {"type": "STRING",  "description": "Save path for screenshot"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "game_updater",
        "description": (
            "THE ONLY tool for ANY Steam or Epic Games request. "
            "Use for: installing, downloading, updating games, listing installed games, "
            "checking download status, scheduling updates. "
            "ALWAYS call directly for any Steam/Epic/game request. "
            "NEVER use agent_task, browser_control, or web_search for Steam/Epic."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":    {"type": "STRING",  "description": "update | install | list | download_status | schedule | cancel_schedule | schedule_status (default: update)"},
                "platform":  {"type": "STRING",  "description": "steam | epic | both (default: both)"},
                "game_name": {"type": "STRING",  "description": "Game name (partial match supported)"},
                "app_id":    {"type": "STRING",  "description": "Steam AppID for install (optional)"},
                "hour":      {"type": "INTEGER", "description": "Hour for scheduled update 0-23 (default: 3)"},
                "minute":    {"type": "INTEGER", "description": "Minute for scheduled update 0-59 (default: 0)"},
                "shutdown_when_done": {"type": "BOOLEAN", "description": "Shut down PC when download finishes"},
            },
            "required": []
        }
    },
    {
        "name": "flight_finder",
        "description": "Searches Google Flights and speaks the best options.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "origin":      {"type": "STRING",  "description": "Departure city or airport code"},
                "destination": {"type": "STRING",  "description": "Arrival city or airport code"},
                "date":        {"type": "STRING",  "description": "Departure date (any format)"},
                "return_date": {"type": "STRING",  "description": "Return date for round trips"},
                "passengers":  {"type": "INTEGER", "description": "Number of passengers (default: 1)"},
                "cabin":       {"type": "STRING",  "description": "economy | premium | business | first"},
                "save":        {"type": "BOOLEAN", "description": "Save results to Notepad"},
            },
            "required": ["origin", "destination", "date"]
        }
    },
    {
        "name": "shutdown_jarvis",
        "description": (
            "Shuts down the assistant completely. "
            "Call this when the user expresses intent to end the conversation, "
            "close the assistant, say goodbye, or stop Viernes. "
            "The user can say this in ANY language."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {},
        }
    },
    {
        "name": "ask_user",
        "description": (
            "Abre un cuadro de texto para que el usuario ESCRIBA un dato y espera su respuesta.\n"
            "USALA solo si el dato se dicta mal por voz y sin él no podés seguir: URLs, correos, "
            "claves, códigos, números de serie, rutas y nombres exactos, textos largos que quiere "
            "redactar él, o cuando dice 'dejame escribirlo' / 'te lo paso'.\n"
            "NO la uses si el dato es corto y se entiende hablando (un nombre, una ciudad): "
            "preguntá por voz. Abrir el cuadro para cualquier cosa resulta molesto.\n"
            "Lo que escriba te llega como resultado; seguí con la acción sin volver a preguntar. "
            "Si canceló, no insistas: decile que quedó pendiente."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "question": {
                    "type": "STRING",
                    "description": (
                        "La pregunta, corta y directa, en español. "
                        "Ej: '¿Qué dirección web querés convertir en QR?'"
                    )
                },
                "hint": {
                    "type": "STRING",
                    "description": (
                        "Aclaración opcional de una línea, debajo de la pregunta. "
                        "Ej: 'Pegala tal cual, con https:// incluido.'"
                    )
                },
                "placeholder": {
                    "type": "STRING",
                    "description": "Ejemplo de lo que se espera, dentro del campo vacío."
                },
                "multiline": {
                    "type": "BOOLEAN",
                    "description": (
                        "true si se espera un texto largo de varias líneas (un mensaje, "
                        "un correo). false para un dato de una línea."
                    )
                }
            },
            "required": ["question"]
        }
    },
    {
        "name": "create_qr_code",
        "description": (
            "Genera un código QR en PNG, con corrección de errores alta. Usala para 'hacé un QR "
            "de...', 'pasame esto a QR'.\n"
            "El contenido puede ser una URL, texto, 'tel:+34...', 'mailto:...', una ubicación o "
            "una red WiFi ('WIFI:S:nombre;T:WPA;P:clave;;'). Un dominio suelto recibe https:// solo.\n"
            "Si el usuario dice dónde guardarlo, pasá file_path ('~/Desktop/nombre.png', "
            "'~/Downloads/nombre.png') con un nombre descriptivo; si no, dejalo vacío (va al "
            "Escritorio). Si te falta el contenido, pedíselo con ask_user."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "url": {
                    "type": "STRING",
                    "description": (
                        "Contenido del QR: la URL, el texto, el teléfono o los datos "
                        "de la red WiFi."
                    )
                },
                "file_path": {
                    "type": "STRING",
                    "description": (
                        "Ruta donde guardar la imagen, p. ej. '~/Desktop/mi_qr.png'. "
                        "Opcional: si se omite, se guarda en el Escritorio."
                    )
                },
                "size": {
                    "type": "INTEGER",
                    "description": "Lado en píxeles (por defecto 900). Para imprimir, 1200 o más."
                },
                "fill_color": {
                    "type": "STRING",
                    "description": (
                        "Color del código: 'negro' (por defecto), 'azul', 'verde' o hex "
                        "'#1A3C6E'. Si no contrasta con el fondo se usa negro, porque si no "
                        "el QR no se puede escanear."
                    )
                },
                "back_color": {
                    "type": "STRING",
                    "description": "Color del fondo: 'blanco' por defecto."
                }
            },
            "required": ["url"]
        }
    },
    {
    "name": "file_processor",
    "description": (
        "Processes any file that the user has uploaded or dropped onto the interface. "
        "Use this when the user refers to an uploaded file and wants an action on it. "
        "Supports: images (describe/ocr/resize/compress/convert), "
        "PDFs (summarize/extract_text/to_word), "
        "Word docs & text files (summarize/fix/reformat/translate), "
        "CSV/Excel (analyze/stats/filter/sort/convert), "
        "JSON/XML (validate/format/analyze), "
        "code files (explain/review/fix/optimize/run/document/test), "
        "audio (transcribe/trim/convert/info), "
        "video (trim/extract_audio/extract_frame/compress/transcribe/info), "
        "archives (list/extract), "
        "presentations (summarize/extract_text). "
        "ALWAYS call this tool when a file has been uploaded and the user gives a command about it. "
        "If the user's command is ambiguous, pick the most logical action for that file type."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "file_path": {
                "type": "STRING",
                "description": "Full path to the uploaded file. Leave empty to use the currently uploaded file."
            },
            "action": {
                "type": "STRING",
                "description": (
                    "What to do with the file. Examples by type:\n"
                    "image: describe | ocr | resize | compress | convert | info\n"
                    "pdf: summarize | extract_text | to_word | info\n"
                    "docx/txt: summarize | fix | reformat | translate_hint | word_count | to_bullet\n"
                    "csv/excel: analyze | stats | filter | sort | convert | info\n"
                    "json: validate | format | analyze | to_csv\n"
                    "code: explain | review | fix | optimize | run | document | test\n"
                    "audio: transcribe | trim | convert | info\n"
                    "video: trim | extract_audio | extract_frame | compress | transcribe | info | convert\n"
                    "archive: list | extract\n"
                    "pptx: summarize | extract_text | analyze"
                )
            },
            "instruction": {
                "type": "STRING",
                "description": "Free-form instruction if action doesn't cover it. E.g. 'translate this to Turkish', 'find all email addresses'"
            },
            "format": {
                "type": "STRING",
                "description": "Target format for conversion. E.g. 'mp3', 'pdf', 'csv', 'png'"
            },
            "width":     {"type": "INTEGER", "description": "Target width for image resize"},
            "height":    {"type": "INTEGER", "description": "Target height for image resize"},
            "scale":     {"type": "NUMBER",  "description": "Scale factor for image resize (e.g. 0.5)"},
            "quality":   {"type": "INTEGER", "description": "Quality 1-100 for image/video compress"},
            "start":     {"type": "STRING",  "description": "Start time for trim: seconds or HH:MM:SS"},
            "end":       {"type": "STRING",  "description": "End time for trim: seconds or HH:MM:SS"},
            "timestamp": {"type": "STRING",  "description": "Timestamp for video frame extraction HH:MM:SS"},
            "column":    {"type": "STRING",  "description": "Column name for CSV filter/sort"},
            "value":     {"type": "STRING",  "description": "Filter value for CSV filter"},
            "condition": {"type": "STRING",  "description": "Filter condition: equals|contains|gt|lt"},
            "ascending": {"type": "BOOLEAN", "description": "Sort order for CSV sort (default: true)"},
            "save":      {"type": "BOOLEAN", "description": "Save result to file (default: true)"},
            "destination": {"type": "STRING", "description": "Output folder for archive extract"},
        },
        "required": []
    }
},
    {
        "name": "google_calendar",
        "description": (
            "Manages the user's Google Calendar: create, list, edit, or delete events. "
            "Use for ANY request about calendar events, appointments, reminders with dates, "
            "scheduling meetings, or checking what's coming up. "
            "ALWAYS call this tool for calendar requests  never simulate. "
            "For 'list': shows upcoming events. "
            "For 'create': needs summary and start (end defaults to +1h). "
            "For 'edit'/'delete': needs event_id (get it from 'list' first)."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING",  "description": "list | create | edit | delete"},
                "summary":     {"type": "STRING",  "description": "Event title/name"},
                "start":       {"type": "STRING",  "description": "Start date/time: ISO, YYYY-MM-DD HH:MM, or DD/MM/YYYY HH:MM"},
                "end":         {"type": "STRING",  "description": "End date/time (optional  defaults to start + 1 hour)"},
                "description": {"type": "STRING",  "description": "Event notes or description"},
                "location":    {"type": "STRING",  "description": "Event location"},
                "event_id":    {"type": "STRING",  "description": "Event ID (first 8 chars from list) for edit/delete"},
                "days_ahead":  {"type": "INTEGER", "description": "Days to look ahead for list (default: 7)"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "spotify_control",
        "description": (
            "Música: reproducir algo concreto, pausar, reanudar, siguiente, anterior y volumen. "
            "SIEMPRE llamar esta herramienta para CUALQUIER pedido de música.\n"
            "Si te dice «poné música» o «poné algo» SIN decir qué, llamala con action='play' y "
            "SIN query: ella reanuda o repite lo último que escuchó. NO preguntes qué quiere "
            "escuchar si no hace falta.\n"
            "Recuerda lo último que se reprodujo, así que 'lo de siempre' o 'lo de anoche' se "
            "resuelven con action='play' sin query.\n"
            "No puede leer qué suena ahora mismo ni manejar playlists, aleatorio o favoritos: "
            "eso necesita la cuenta de Spotify conectada."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "play | pause | resume | toggle | next | previous | volume | current | search"},
                "query":  {"type": "STRING", "description": "Búsqueda para play/search: canción, artista, álbum o playlist"},
                "type":   {"type": "STRING", "description": "track | album | playlist | artist (default: track)"},
                "value":  {"type": "STRING", "description": "Valor para volume (0-100), shuffle (true/false), repeat (off/track/context)"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "rgb_control",
        "description": (
            "Controla las luces RGB de periféricos y componentes de la PC (teclado, mouse, GPU, RAM, etc.). "
            "Requiere OpenRGB corriendo con servidor SDK activado. "
            "Usar para: cambiar color, apagar, brillo, efectos, arco iris."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":     {"type": "STRING", "description": "set_color | off | brightness | effect | rainbow | list"},
                "color":      {"type": "STRING", "description": "Color: nombre (rojo, azul, verde, blanco…) o hex #RRGGBB"},
                "brightness": {"type": "INTEGER", "description": "Brillo 0-100 (default: 100)"},
                "device":     {"type": "STRING", "description": "Filtro por nombre de dispositivo (opcional, aplica a todos si se omite)"},
                "effect":     {"type": "STRING", "description": "Nombre del efecto para la acción effect"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "scheduler",
        "description": (
            "Crea, lista, elimina o ejecuta automatizaciones programadas (tareas recurrentes). "
            "Ejemplos: backup diario, notificaciones, scripts automáticos. "
            "Usar para CUALQUIER pedido de 'todos los días a las X', 'cada semana', 'automatizar'."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":           {"type": "STRING",  "description": "list | create | delete | enable | disable | run_now"},
                "name":             {"type": "STRING",  "description": "Nombre descriptivo de la tarea"},
                "frequency":        {"type": "STRING",  "description": "daily | weekly | interval | once"},
                "hour":             {"type": "INTEGER", "description": "Hora de ejecución (0-23)"},
                "minute":           {"type": "INTEGER", "description": "Minuto de ejecución (0-59)"},
                "weekday":          {"type": "STRING",  "description": "Día de la semana para frequency=weekly"},
                "interval_minutes": {"type": "INTEGER", "description": "Intervalo en minutos para frequency=interval"},
                "task_action":      {"type": "STRING",  "description": "backup | file_controller | notify | custom_script | browser_control"},
                "task_parameters":  {"type": "OBJECT",  "description": "Parámetros de la tarea (source, destination para backup, etc.)"},
                "task_id":          {"type": "STRING",  "description": "ID de la tarea (primeros 6 chars) para delete/enable/disable/run_now"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "google_drive",
        "description": (
            "Gestiona Google Drive. Usar para cualquier pedido sobre Google Drive. "
            "Para 'abre Google Drive' o 'muéstrame mi Drive' usa action='open' (abre Drive en el "
            "navegador). Para buscar dentro de Drive usa action='search' con 'query'."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "open (abrir Drive en el navegador) | search | upload | download | create_folder | delete | share | info"},
                "folder_id":   {"type": "STRING", "description": "ID de la carpeta (default: root)"},
                "file_id":     {"type": "STRING", "description": "ID del archivo para download/delete/share/info"},
                "path":        {"type": "STRING", "description": "Ruta local para upload"},
                "name":        {"type": "STRING", "description": "Nombre de la nueva carpeta"},
                "query":       {"type": "STRING", "description": "Término de búsqueda"},
                "destination": {"type": "STRING", "description": "Carpeta local de destino para download"},
                "email":       {"type": "STRING", "description": "Email para compartir"},
                "role":        {"type": "STRING", "description": "reader | writer | commenter"},
                "confirm":     {"type": "BOOLEAN", "description": "true para confirmar eliminación"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "gmail_control",
        "description": (
            "Gestiona Gmail: abrir en navegador, leer bandeja, leer correo, enviar, responder, buscar, archivar, eliminar. "
            "SIEMPRE usar para cualquier pedido sobre correo electrónico o Gmail. "
            "Si el usuario dice 'ABRE/ABRIR mi correo', 'muéstrame Gmail' o 'abre Gmail', usa action='open' "
            "(abre Gmail en el navegador). Si dice 'léeme/revisa/qué correos tengo', usa action='inbox'. "
            "ENVIAR A UNA PERSONA POR NOMBRE ('envíale a Jorge Andrés que...'): usa action='send' con "
            "to='Jorge Andrés' directamente; el sistema busca su dirección en la libreta y el historial. "
            "NO uses search ni inbox para averiguar direcciones. Si la respuesta pide confirmar o dar el "
            "correo, pregúntale al usuario UNA vez y luego llama a send con esa dirección. Si el usuario "
            "dicta una dirección para alguien, guárdala con save_contact."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":     {"type": "STRING",  "description": "open (abrir Gmail en el navegador) | inbox | unread | read | send | reply | search | contacts (buscar la dirección de alguien por nombre) | save_contact (guardar nombre + dirección que dio el usuario: name + to) | mark_read | archive | delete"},
                "name":       {"type": "STRING",  "description": "Solo save_contact: nombre del contacto (ej. 'Jorge Andrés')"},
                "count":      {"type": "INTEGER", "description": "Cantidad de correos a listar/buscar (default: 5)"},
                "message_id": {"type": "STRING",  "description": "Número del correo en la última lista mostrada ('1', '2'...) o 'último', para read/reply/archive/delete/mark_read"},
                "to":         {"type": "STRING",  "description": "Destinatario(s) para send: dirección de correo o NOMBRE del contacto; varios separados por coma"},
                "cc":         {"type": "STRING",  "description": "Copia (opcional): direcciones o nombres separados por coma"},
                "subject":    {"type": "STRING",  "description": "Asunto para send"},
                "body":       {"type": "STRING",  "description": "Cuerpo del correo para send/reply"},
                "attachment": {"type": "STRING",  "description": "Ruta completa de un archivo a adjuntar (opcional, solo send)"},
                "query":      {"type": "STRING",  "description": "search: sintaxis de Gmail ('from:juan', 'subject:factura', 'reunión'). contacts: nombre de la persona"},
                "confirm":    {"type": "BOOLEAN", "description": "true para confirmar eliminación"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "google_maps",
        "description": (
            "Muestra rutas, busca lugares cercanos y marca ubicaciones en Google Maps. "
            "La ubicación del usuario ya está guardada en el sistema, SIEMPRE se usa como origen/referencia. "
            "NO necesitas preguntar la ubicación del usuario. "
            "ACCIONES:\n"
            "• directions: ruta a un lugar ESPECÍFICO (dirección exacta, nombre con ubicación conocida)\n"
            "• directions_nearest: ruta al MÁS CERCANO de un tipo (ej: 'al D1 más cercano', 'a la farmacia más cerca'). "
            "SIEMPRE usar esta acción cuando el usuario diga 'más cercano', 'que me quede más cerca', 'el que esté más cerca'\n"
            "• search/nearby/explore: mostrar TODOS los de un tipo marcados en el mapa con pins\n"
            "• place: mostrar un lugar específico con marcador\n"
            "FLUJO TÍPICO: usuario pide buscar -> se muestran todos -> usuario pide ruta al más cercano -> usar directions_nearest"
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "directions (ruta a lugar específico) | directions_nearest (ruta al MÁS CERCANO de un tipo) | search (buscar todos cerca) | nearby (lo más cercano con pins) | explore (explorar zona) | place (mostrar lugar)"},
                "origin":      {"type": "STRING", "description": "Punto de partida (opcional, usa ubicación guardada por defecto)"},
                "destination": {"type": "STRING", "description": "Destino específico para directions (dirección exacta o nombre del lugar)"},
                "mode":        {"type": "STRING", "description": "car | walk | bike | transit. Default: car"},
                "query":       {"type": "STRING", "description": "Qué buscar o a qué tipo ir: nombre (D1, Éxito), categoría (farmacias, bancos, restaurantes)"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "rules_engine",
        "description": (
            "Motor de automatizaciones y alertas inteligentes. "
            "USAR SIEMPRE cuando el usuario pida: 'cuando diga X hacé Y', 'cada vez que diga X', "
            "'si digo X abrí/poné/hacé Y', 'quiero que cuando diga X...'. "
            "Soporta: phrase triggers (frase -> acción), time triggers (hora -> acción), alertas. "
            "Listar, crear, eliminar, habilitar/deshabilitar automaciones. "
            "CONDITION types: phrase (frase del usuario), time (hora del día), file_exists, always. "
            "ACTION types: open_app, spotify_play, browser, smart_home, composite (múltiples), notify, speak, run_script."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":     {"type": "STRING", "description": "list | list_phrases | create | delete | enable | disable | trigger | alert"},
                "name":       {"type": "STRING", "description": "Nombre de la automatización"},
                "rule_id":    {"type": "STRING", "description": "ID de la regla para delete/enable/disable/trigger"},
                "condition":  {
                    "type": "OBJECT",
                    "description": (
                        "Condición. phrase: {type:phrase, trigger:'texto exacto', match:contains|exact|startswith}. "
                        "time: {type:time, hour:8, minute:0, days:[monday,...]}. "
                        "file_exists: {type:file_exists, path:'...'}. always: {type:always}"
                    )
                },
                "action_def": {
                    "type": "OBJECT",
                    "description": (
                        "Acción a ejecutar. "
                        "open_app: {type:open_app, app_name:'Spotify'}. "
                        "spotify_play: {type:spotify_play, query:'Back in Black AC/DC'}. "
                        "browser: {type:browser, url:'https://...'}. "
                        "smart_home: {type:smart_home, device:'living', action:'on'}. "
                        "composite: {type:composite, actions:[{...},{...}]}. "
                        "notify: {type:notify, message:'...'}. speak: {type:speak, message:'...'}. "
                        "run_script: {type:run_script, command:'...'}."
                    )
                },
                "message":    {"type": "STRING", "description": "Mensaje para action=alert"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "user_profile",
        "description": (
            "Perfil dinámico del usuario  hábitos, preferencias, historial de uso. "
            "Ver perfil, configurar preferencias, ver hábitos aprendidos, guardar notas personales. "
            "VIERNES aprende automáticamente los patrones del usuario."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "view | set_preference | set_name | add_note | notes | habits | reset"},
                "key":    {"type": "STRING", "description": "Clave de preferencia (ej: idioma, tema, ciudad)"},
                "value":  {"type": "STRING", "description": "Valor de la preferencia"},
                "name":   {"type": "STRING", "description": "Nombre del usuario"},
                "note":   {"type": "STRING", "description": "Nota personal a guardar"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "goals",
        "description": (
            "Sistema de objetivos persistentes a largo plazo. "
            "Crear metas, trackear progreso, marcar pasos completados. "
            "Usar para: metas personales, proyectos, hábitos, objetivos con deadline. "
            "SIEMPRE usar para pedidos de 'quiero lograr X', 'mi objetivo es', 'meta de'."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING",  "description": "list | create | update_progress | complete | complete_step | add_step | delete | detail"},
                "goal_id":     {"type": "STRING",  "description": "ID del objetivo para update/complete/delete/detail"},
                "title":       {"type": "STRING",  "description": "Título del objetivo"},
                "description": {"type": "STRING",  "description": "Descripción detallada"},
                "deadline":    {"type": "STRING",  "description": "Fecha límite ISO (YYYY-MM-DD)"},
                "progress":    {"type": "INTEGER", "description": "Progreso 0-100"},
                "steps":       {"type": "ARRAY",   "items": {"type": "STRING"}, "description": "Lista de pasos del objetivo"},
                "step":        {"type": "STRING",  "description": "Texto del nuevo paso (add_step)"},
                "step_index":  {"type": "INTEGER", "description": "Índice del paso a completar (0-based)"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "tareas",
        "description": (
            "Gestor de tareas (to-do): crear, listar, editar, completar o eliminar pendientes. "
            "Al listar vienen de la más próxima a la más lejana.\n"
            "NO calcules la fecha: pasá 'date' TAL CUAL lo dijo el usuario ('hoy', 'mañana', "
            "'lunes', 'en 3 dias'). La FECHA es OBLIGATORIA para add: si no la mencionó, "
            "preguntale para qué día. La hora es opcional."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":          {"type": "STRING", "description": "list | add | edit | complete | delete"},
                "description":      {"type": "STRING", "description": "Descripción de la tarea (obligatorio para add). Para edit/complete/delete sirve para identificar la tarea."},
                "new_description":  {"type": "STRING", "description": "Solo para edit: nueva descripción de la tarea."},
                "date":            {"type": "STRING", "description": "Fecha en lenguaje natural tal cual la dijo el usuario: 'hoy', 'mañana', 'lunes', 'en 3 dias', etc. OBLIGATORIA para add. No calcular la fecha."},
                "time":            {"type": "STRING", "description": "OPCIONAL. Hora en formato HH:MM 24h."},
                "task_id":         {"type": "STRING", "description": "ID de la tarea para edit/complete/delete (opcional)."},
            },
            "required": ["action"]
        }
    },
    {
        "name": "recordatorios",
        "description": (
            "Recordatorios y alarmas que VIERNES dispara solo en el momento indicado. Usar para "
            "'recuérdame...', 'avísame mañana a las 10', 'pon una alarma', 'qué recordatorios "
            "tengo', 'cancela el de X'.\n"
            "kind=reminder: al sonar avisa el mensaje. kind=alarm ('alarma'): tono más largo. "
            "En ambos, 'action_prompt' es OPCIONAL e indica qué hacer al dispararse (decir la hora, "
            "leer noticias, abrir apps, poner YouTube); vacío si solo quiere el aviso. "
            "Ej: 'alarma a las 7 y decime la hora y las noticias de deportes' → kind=alarm, "
            "action_prompt='decime la hora y leeme las noticias de deportes'.\n"
            "DIFERENCIA con 'tareas': esto se DISPARA a una hora exacta; las tareas son un to-do.\n"
            "NO calcules la fecha/hora: pasá 'when' TAL CUAL lo dijo el usuario ('en 5 minutos', "
            "'mañana a las 10', 'el lunes a las 8'). El sistema lo convierte."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":        {"type": "STRING", "description": "list | add | edit | delete"},
                "message":       {"type": "STRING", "description": "Descripción corta (obligatorio para add). Para reminder es lo que se avisa; para alarm es un título corto. En edit/delete identifica el elemento."},
                "new_message":   {"type": "STRING", "description": "Solo para edit: nuevo texto."},
                "when":          {"type": "STRING", "description": "Momento en lenguaje natural tal cual lo dijo el usuario: 'en 5 minutos', 'mañana a las 10', 'hoy a las 9 de la noche', 'el lunes a las 8'. Obligatorio para add. No calcular."},
                "time":          {"type": "STRING", "description": "OPCIONAL. Hora suelta en formato HH:MM 24h si el usuario la dio aparte."},
                "kind":          {"type": "STRING", "description": "reminder (por defecto) | alarm. Usa 'alarm' si el usuario dice 'alarma'."},
                "action_prompt": {"type": "STRING", "description": "OPCIONAL (alarmas y recordatorios): instrucción de qué debe hacer VIERNES al dispararse (decir la hora, leer noticias de un tema, abrir apps, reproducir YouTube, etc.). Redáctala como una orden clara. Vacío si el usuario solo quiere el aviso."},
                "recurrence":    {"type": "STRING", "description": "none (por defecto) | daily | weekly | weekdays. Usa 'daily' si dice 'cada día'; 'weekdays' si dice días concretos ('lunes y miércoles', 'entre semana', 'fines de semana')."},
                "weekdays":      {"type": "STRING", "description": "Solo si recurrence=weekdays: días a repetir separados por coma ('lunes,miercoles,viernes') o expresiones como 'entre semana' / 'fin de semana' / 'todos los días'."},
                "id":            {"type": "STRING", "description": "ID para edit/delete (opcional)."},
            },
            "required": ["action"]
        }
    },
    {
        "name": "sismos",
        "description": (
            "Sismos y terremotos en tiempo real (USGS) según la ubicación del usuario. Usar para "
            "'¿tembló?', '¿qué sismos hubo cerca?', 'terremotos en el mundo', 'avisame si tiembla "
            "de magnitud 5 en adelante', 'desactivá las alertas', 'probá la alerta de sismos'.\n"
            "El panel registra todos los sismos, pero VIERNES solo AVISA en voz alta los que pasan "
            "el umbral configurado. Acciones: check (cerca, por defecto) | world | config (umbrales) "
            "| test (con 'level') | on | off | status.\n"
            "Si el usuario dice 'avisame cuando haya un sismo de magnitud 5 o más' → action=config "
            "con min_magnitude=5 y enabled=true. Al detectar uno sobre el umbral, VIERNES avisa solo."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":           {"type": "STRING",  "description": "check | world | config | test | on | off | status"},
                "min_magnitude":    {"type": "NUMBER",  "description": "Magnitud mínima (para config: umbral desde el que VIERNES avisa en voz alta; para check/world: filtro de la consulta)."},
                "radius_km":        {"type": "INTEGER", "description": "Radio de vigilancia en km alrededor del usuario (por defecto 500)."},
                "global_magnitude": {"type": "NUMBER",  "description": "Solo para config: magnitud mínima para avisar de terremotos en cualquier parte del mundo. 0 desactiva estos avisos."},
                "enabled":          {"type": "BOOLEAN", "description": "Solo para config: true activa los avisos por voz, false los desactiva."},
                "level":            {"type": "STRING",  "description": "Solo para test: leve | moderado | fuerte | severo. Por defecto moderado."},
                "days":             {"type": "INTEGER", "description": "Días hacia atrás a consultar (por defecto 7 para check, 3 para world)."},
            },
            "required": ["action"]
        }
    },
    {
        "name": "git_control",
        "description": (
            "Control TOTAL de Git y GitHub. Usar para CUALQUIER pedido de repositorios, "
            "commits, branches, pull requests, clonar, crear repos, eliminar repos, etc.\n"
            "ACCIONES LOCALES: clone, init, status, add, commit, push, pull, log, diff, "
            "branches, checkout, create_branch, merge, stash, remote.\n"
            "ACCIONES GITHUB API: list_repos, create_repo, delete_repo, create_pr, "
            "list_prs, repo_info, list_issues, create_issue, list_files, read_file, "
            "edit_file, delete_file."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING",  "description": "clone|init|status|add|commit|push|pull|log|diff|branches|checkout|create_branch|merge|stash|remote|list_repos|create_repo|delete_repo|create_pr|list_prs|repo_info|list_issues|create_issue|list_files|read_file|edit_file|delete_file"},
                "path":        {"type": "STRING",  "description": "Ruta al repositorio Git local (carpeta)"},
                "repo":        {"type": "STRING",  "description": "Repo en formato 'user/repo' o URL para clone/GitHub API"},
                "message":     {"type": "STRING",  "description": "Mensaje del commit o body del issue/PR"},
                "branch":      {"type": "STRING",  "description": "Nombre de la rama"},
                "files":       {"type": "STRING",  "description": "Archivos para add (default: '.' = todos)"},
                "title":       {"type": "STRING",  "description": "Titulo para PR o Issue"},
                "head":        {"type": "STRING",  "description": "Branch origen del PR"},
                "base":        {"type": "STRING",  "description": "Branch destino del PR (default: main)"},
                "name":        {"type": "STRING",  "description": "Nombre del repo a crear"},
                "private":     {"type": "BOOLEAN", "description": "Si el repo es privado (default: true)"},
                "description": {"type": "STRING",  "description": "Descripcion del repo/issue"},
                "count":       {"type": "INTEGER", "description": "Cantidad de items para log/list"},
                "sub_action":  {"type": "STRING",  "description": "Subcomando para stash: save|pop|list"},
                "url":         {"type": "STRING",  "description": "URL para remote add"},
                "file_path":   {"type": "STRING",  "description": "Ruta del archivo dentro del repo para list_files/read_file/edit_file/delete_file"},
                "content":     {"type": "STRING",  "description": "Contenido del archivo para edit_file (crear o actualizar)"},
                "confirm":     {"type": "BOOLEAN", "description": "true para confirmar eliminacion de repo"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "codebase",
        "description": (
            "Indexación y búsqueda inteligente de proyectos de código. "
            "Indexar proyectos, buscar en archivos, encontrar símbolos (funciones/clases), "
            "generar documentación automática, búsqueda avanzada de código. "
            "Usar para: 'buscar en mi proyecto', 'dónde está la función X', 'generar docs', 'indexar mi código'."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":    {"type": "STRING", "description": "index | list | info | search | find_symbol | generate_docs | remove"},
                "path":      {"type": "STRING", "description": "Ruta del proyecto a indexar"},
                "name":      {"type": "STRING", "description": "Nombre del proyecto (default: nombre de carpeta)"},
                "project":   {"type": "STRING", "description": "Nombre del proyecto para info/search/find_symbol"},
                "query":     {"type": "STRING", "description": "Texto a buscar en el código"},
                "symbol":    {"type": "STRING", "description": "Nombre de función/clase a buscar"},
                "file_path": {"type": "STRING", "description": "Ruta del archivo para generate_docs"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "knowledge_base",
        "description": (
            "Segundo cerebro / base de conocimiento personal. "
            "Guardar notas, ideas, snippets de código, referencias, hechos, preguntas. "
            "Buscar en el conocimiento guardado, exportar. "
            "Usar para: 'recordá que...', 'guardá esta idea', 'anotá este código', 'buscar en mis notas'."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":   {"type": "STRING", "description": "add/save/store | search/find | list | get/read/view | update | delete | stats | export"},
                "title":    {"type": "STRING", "description": "Título de la entrada"},
                "content":  {"type": "STRING", "description": "Contenido o texto a guardar"},
                "type":     {"type": "STRING", "description": "note | idea | snippet | reference | fact | task | question"},
                "tags":     {"type": "STRING", "description": "Tags separados por coma (ej: python, jarvis, idea)"},
                "query":    {"type": "STRING", "description": "Búsqueda en la base de conocimiento"},
                "entry_id": {"type": "STRING", "description": "ID de la entrada para get/update/delete"},
                "path":     {"type": "STRING", "description": "Ruta para exportar (action=export)"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "social_media",
        "description": (
            "Controla redes sociales: Twitter/X, Instagram, TikTok y LinkedIn. "
            "Twitter: publicar tweets, ver timeline, buscar, like, retweet, ver perfil. "
            "Instagram: publicar fotos, subir historias, enviar DMs, ver feed, like, comentar. "
            "TikTok: subir videos, ver perfil/stats, tendencias. "
            "LinkedIn: publicar posts, ver perfil, ver feed, enviar mensajes. "
            "SIEMPRE usar para cualquier pedido de redes sociales. "
            "Para WhatsApp usar la herramienta 'whatsapp'. "
            "Usá action=setup para ver cómo configurar las credenciales."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "platform": {"type": "STRING", "description": "twitter | instagram | tiktok | linkedin | setup"},
                "action":   {"type": "STRING", "description": (
                    "Twitter: tweet, delete_tweet, like, retweet, timeline, search_tweets, my_tweets, profile | "
                    "Instagram: post/upload_photo, story, send_dm, feed, profile, like, comment | "
                    "TikTok: upload/publicar, profile/perfil, trending | "
                    "LinkedIn: post/publicar, profile/perfil, send_message/mensaje, feed"
                )},
                "text":       {"type": "STRING", "description": "Texto del tweet/post/comentario/mensaje"},
                "content":    {"type": "STRING", "description": "Contenido del post (LinkedIn/TikTok)"},
                "tweet_id":   {"type": "STRING", "description": "ID del tweet para like/retweet/delete"},
                "media_id":   {"type": "STRING", "description": "ID del post de Instagram para like/comment"},
                "username":   {"type": "STRING", "description": "Usuario para DM/perfil (Instagram, TikTok, LinkedIn)"},
                "receiver":   {"type": "STRING", "description": "Destinatario del DM de Instagram"},
                "image_path": {"type": "STRING", "description": "Ruta imagen para Instagram/LinkedIn"},
                "video_path": {"type": "STRING", "description": "Ruta del video para TikTok"},
                "caption":    {"type": "STRING", "description": "Descripción/caption de la foto o video"},
                "query":      {"type": "STRING", "description": "Búsqueda de tweets"},
                "count":      {"type": "INTEGER", "description": "Cantidad de resultados (default: 5)"},
            },
            "required": ["platform", "action"]
        }
    },
    {
        "name": "windows_settings",
        "description": (
            "Control TOTAL de la configuración de Windows: pantalla y brillo, audio y dispositivos, "
            "red/WiFi/Bluetooth/DNS/proxy, energía y batería, info del sistema y fecha/hora, "
            "personalización (fondo, tema, barra de tareas), apps y desinstalación, seguridad "
            "(Defender, firewall, UAC, usuarios), mouse y teclado, discos, temporales y papelera, "
            "servicios y procesos, privacidad, registro, accesibilidad y abrir paneles de "
            "Configuración. Llamala SIEMPRE para cualquier pedido de ajuste o control del sistema; "
            "las acciones concretas están en el parámetro 'action'."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": (
                        "Acción, por categoría (cualquier categoría acepta además 'open' para abrir su panel):\n"
                        "display: get/set_brightness, get/set_resolution, set_refresh_rate, get/set_scaling,"
                        " night_light_on/off, hdr_on/off, set_orientation, list_monitors\n"
                        "audio: get/set_volume, mute, unmute, toggle_mute, list_devices, set_device,"
                        " get/set_mic_volume\n"
                        "network: list_wifi, connect_wifi, disconnect_wifi, wifi_on/off, get_ip, set_dns,"
                        " flush_dns, airplane_on/off, bluetooth_on/off, set_proxy, disable_proxy\n"
                        "power: get/set_plan, list_plans, sleep, hibernate, battery_status,"
                        " set_sleep_timeout, set_screen_timeout, fast_startup_on/off\n"
                        "system: info, get/set_hostname, get/set_datetime, set_timezone, restart, shutdown,"
                        " lock, get/set/delete_env\n"
                        "personalization: get/set_wallpaper, dark_mode, light_mode, transparency_on/off,"
                        " taskbar_position, screensaver\n"
                        "apps: list, uninstall, startup_apps, set_default\n"
                        "security: defender_scan, defender_status, firewall_on/off, firewall_status,"
                        " uac_level, bitlocker_status, list_users, add_user\n"
                        "input: get/set_mouse_speed, swap_buttons, get/set_keyboard_speed, list_languages,"
                        " add_language\n"
                        "storage: list_drives, disk_usage, cleanup, empty_trash, clean_temp, defrag, chkdsk\n"
                        "services: list, start, stop, restart, status, list_processes, kill_process\n"
                        "privacy: camera_on/off, mic_on/off, location_on/off, telemetry_level,"
                        " notifications_on/off, clipboard_history_on/off\n"
                        "registry: read, write, delete, export\n"
                        "accessibility: magnifier_on/off, narrator_on/off, high_contrast_on/off, osk_on\n"
                        "open_settings: nombre del panel (display, sound, wifi, bluetooth, apps…)"
                    )
                },
                "value":    {"type": "STRING",  "description": "Valor para la acción (ej: 80 para brillo, 'Dark' para tema, SSID para wifi, etc.)"},
                "value2":   {"type": "STRING",  "description": "Segundo valor cuando se necesitan dos parámetros (ej: contraseña de WiFi, valor de registro)"},
                "name":     {"type": "STRING",  "description": "Nombre del servicio, proceso, usuario, app, o variable de entorno"},
                "hive":     {"type": "STRING",  "description": "Para registry: HKLM | HKCU | HKCR | HKU | HKCC"},
                "key":      {"type": "STRING",  "description": "Para registry: ruta de la clave del registro"},
                "reg_name": {"type": "STRING",  "description": "Para registry: nombre del valor del registro"},
                "reg_type": {"type": "STRING",  "description": "Para registry: REG_SZ | REG_DWORD | REG_BINARY | REG_EXPAND_SZ"},
                "path":     {"type": "STRING",  "description": "Ruta de archivo (para wallpaper, export registry, etc.)"},
                "monitor":  {"type": "INTEGER", "description": "Índice del monitor (0, 1, 2…)"},
                "width":    {"type": "INTEGER", "description": "Ancho de resolución"},
                "height":   {"type": "INTEGER", "description": "Alto de resolución"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "save_memory",
        "description": (
            "Save an important personal fact about the user to long-term memory. "
            "Call this silently whenever the user reveals something worth remembering: "
            "name, age, city, job, preferences, hobbies, relationships, projects, or future plans. "
            "Do NOT call for: weather, reminders, searches, or one-time commands. "
            "Do NOT announce that you are saving  just call it silently. "
            "Values must be in English regardless of the conversation language."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "category": {
                    "type": "STRING",
                    "description": (
                        "identity  name, age, birthday, city, job, language, nationality | "
                        "preferences  favorite food/color/music/film/game/sport, hobbies | "
                        "projects  active projects, goals, things being built | "
                        "relationships  friends, family, partner, colleagues | "
                        "wishes  future plans, things to buy, travel dreams | "
                        "notes  habits, schedule, anything else worth remembering"
                    )
                },
                "key":   {"type": "STRING", "description": "Short snake_case key (e.g. name, favorite_food, sister_name)"},
                "value": {"type": "STRING", "description": "Concise value in English (e.g. Fatih, pizza, older sister)"},
            },
            "required": ["category", "key", "value"]
        }
    },
    {
        "name": "image_generation",
        "description": (
            "Genera imágenes con inteligencia artificial a partir de una descripción en texto. "
            "Usa Pollinations.ai (gratis, open-source, sin API key) o Gemini. "
            "SIEMPRE llamar cuando el usuario pide 'generame una imagen', 'crea una foto de', "
            "'dibujame', 'haceme una imagen', 'quiero una foto de', o 'mostrame', etc. "
            "Después de generar, la imagen se muestra automáticamente en el widget de VIERNES."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "prompt":       {"type": "STRING",  "description": "Descripción detallada de la imagen a generar"},
                "count":        {"type": "INTEGER", "description": "Cantidad de imágenes (1-4, default: 1)"},
                "aspect_ratio": {"type": "STRING",  "description": "Relación de aspecto: 1:1 | 4:3 | 3:4 | 16:9 | 9:16 (default: 1:1)"},
                "save_path":    {"type": "STRING",  "description": "Carpeta de guardado (default: ~/Pictures/JARVIS_Generadas)"},
            },
            "required": ["prompt"]
        }
    },
    {
        "name": "smart_home",
        "description": (
            "Controla las luces y dispositivos inteligentes del hogar a través de Home Assistant "
            "(Tuya, Hue, LIFX, Yeelight, etc. deben estar integrados en Home Assistant). "
            "SIEMPRE llamar para: encender/apagar luces, cambiar color, brillo, temperatura de color, "
            "activar escenas, consultar estado. "
            "Si no hay dispositivos configurados, usar action=setup para ver instrucciones."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING",  "description": "on | off | toggle | color | brightness | temperature | scene | status | list | setup"},
                "device":      {"type": "STRING",  "description": "Nombre o sala del dispositivo (ej: 'sala', 'cuarto', 'lampara principal'). Omitir = todos."},
                "color":       {"type": "STRING",  "description": "Color: nombre (rojo, azul, blanco, cálido…) o hex #RRGGBB"},
                "value":       {"type": "INTEGER", "description": "Valor numérico para brightness (1-100) o temperatura Kelvin (1700-9000)"},
                "brightness":  {"type": "INTEGER", "description": "Brillo 1-100 (alternativa a value)"},
                "scene":       {"type": "STRING",  "description": "Nombre de la escena: relajar, leer, trabajar, noche, fiesta"},
                "protocol":    {"type": "STRING",  "description": "tuya | hue | lifx | yeelight. Omitir = usa el configurado por defecto."},
                "group":       {"type": "STRING",  "description": "Nombre del grupo/sala en Philips Hue"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "system_monitor",
        "description": (
            "Monitorea el rendimiento del sistema en tiempo real: CPU, RAM, GPU, discos, "
            "red, temperatura, batería, procesos activos, uptime. "
            "Usar para: '¿cómo está la PC?', 'qué proceso consume más', 'temperatura del CPU', "
            "'cuánta RAM libre tengo', 'matar proceso X', 'resumen de rendimiento'."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":   {"type": "STRING",  "description": "cpu | ram | disk | network | gpu | temperature | battery | uptime | processes | kill | report"},
                "sort_by":  {"type": "STRING",  "description": "Para processes: cpu (default) | ram"},
                "count":    {"type": "INTEGER", "description": "Para processes: cantidad a mostrar (default: 10)"},
                "name":     {"type": "STRING",  "description": "Para kill: nombre o PID del proceso"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "document_creator",
        "description": (
            "Crea el ARCHIVO real (pdf/word/excel/presentation/text) con diseño profesional "
            "automático (portada, títulos azules, tablas con bandas, cajas, numeración) y lo abre "
            "desde el Escritorio. Usala SIEMPRE que pidan crear/generar/guardar un documento, "
            "informe, carta, ensayo, guía, manual, planilla o lista. "
            "Redactás vos el 'content' completo; nunca uses openrouter_agent ni la terminal para esto. "
            "No repitas el 'title' dentro de 'content': el cuerpo empieza en la primera sección real.\n"
            "EXTENSIÓN OBLIGATORIA: mínimo 900 palabras; 1800-2800 y ≥6 secciones '#' para un informe "
            "(resumen ejecutivo, contexto, descripción técnica, análisis, hallazgos, recomendaciones, "
            "conclusión), párrafos de 4-7 oraciones, 1-2 TABLAS con datos, viñetas y una caja '>'. "
            "Ampliá cada dato del usuario (causas, estado, implicancias, próximos pasos). Nunca entregues "
            "media página; ante la duda, más largo.\n"
            "MARKDOWN en 'content': '# ' sección, '## ' subsección, '### ' subtítulo, '- ' viñeta, "
            "'1. ' lista, '> ' caja destacada, '---' separador, tablas markdown, **negrita**, *cursiva*, "
            "`código`. Línea en blanco entre párrafos. Código SIEMPRE en ```lenguaje ... ``` (nunca como "
            "párrafo suelto ni una línea 'bash' huérfana).\n"
            "EXCEL: 'sheets' es un JSON con datos REALES, p.ej. "
            "[{\"name\":\"Hoja1\",\"headers\":[\"A\",\"B\"],\"rows\":[[\"v1\",\"v2\"]]}]. Nunca vacío ni "
            "la palabra literal \"sheets\".\n"
            "PRESENTATION: deck 16:9 guardado como PDF. Cada '# ' abre una diapositiva NUEVA; mínimo 7 "
            "diapositivas, título claro y 3-5 viñetas cortas cada una. Sin emojis. Dentro de ```lang``` "
            "va SOLO código, nunca explicaciones ni '##'.\n"
            "Preferí action='pdf' para algo profesional o imprimible."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "pdf | word | excel (necesita 'sheets') | presentation (deck 16:9 en PDF, un '# ' por diapositiva) | text"
                },
                "title": {
                    "type": "STRING",
                    "description": "Título del documento, también usado como nombre de archivo."
                },
                "subtitle": {
                    "type": "STRING",
                    "description": "Opcional: subtítulo bajo el título en la portada (autor, propósito, período). Para pdf/word/text."
                },
                "content": {
                    "type": "STRING",
                    "description": "Cuerpo completo en markdown, con el formato descrito en la herramienta."
                },
                "sheets": {
                    "type": "STRING",
                    "description": (
                        "Solo para excel. JSON en forma de STRING: array de hojas con 'name', "
                        "'headers' y 'rows'. Ej: [{\"name\":\"Compras\",\"headers\":[\"Producto\","
                        "\"Cantidad\"],\"rows\":[[\"Leche\",\"2\"],[\"Pan\",\"1\"]]}]. "
                        "Nunca pidas los datos al usuario: si no dio detalles, inventá 8-15 filas "
                        "realistas. Nunca vacío, ni '[]', ni la palabra literal 'sheets'."
                    )
                },
                "save_path": {
                    "type": "STRING",
                    "description": "Opcional: ruta de guardado. Por defecto, el Escritorio."
                }
            },
            "required": ["action", "title"]
        }
    },
    {
        "name": "tiktok_analyzer",
        "description": (
            "Analiza un perfil público de TikTok dado su URL. "
            "Extrae el nombre, bio, seguidores, y para cada video reciente: "
            "vistas, likes, comentarios y guardados. "
            "Siempre usar cuando el usuario pida analizar un perfil de TikTok "
            "o consultar estadísticas de videos de TikTok."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "profile_url": {"type": "STRING", "description": "URL completa del perfil de TikTok (ej: https://www.tiktok.com/@usuario)"},
                "max_videos":  {"type": "INTEGER", "description": "Cantidad máxima de videos a analizar (default: 8)"},
            },
            "required": ["profile_url"]
        }
    },
    {
        "name": "arca_invoice",
        "description": (
            "Genera comprobantes digitales electrónicos válidos ante ARCA (ex AFIP). "
            "Para Argentina. Soporta Factura A, B, C, Nota de Crédito, Nota de Débito. "
            "Puede operar offline (comprobante local) o conectarse con ARCA si hay certificado. "
            "SIEMPRE usar cuando el usuario pida: 'generame una factura', 'haceme un comprobante', "
            "'necesito una factura A/B/C', 'emití una nota de crédito', o similar. "
            "Usar action='listar' para mostrar los tipos disponibles."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":         {"type": "STRING", "description": "generar | listar | historial"},
                "tipo":           {"type": "INTEGER", "description": "1=Factura A, 5=Factura C (default), 6=Factura B, 3=NC A, 8=NC B, etc. Usá action=listar para ver todos."},
                "razon_social":   {"type": "STRING", "description": "Razón social del receptor (obligatorio para Factura A/B)"},
                "cuit_receptor":  {"type": "STRING", "description": "CUIT del receptor (obligatorio para Factura A/B)"},
                "domicilio":      {"type": "STRING", "description": "Domicilio del receptor (opcional)"},
                "detalle":        {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {"descripcion": {"type": "STRING"}, "precio": {"type": "NUMBER"}, "cantidad": {"type": "INTEGER"}}}, "description": "Lista de productos/servicios: [{'descripcion':'...', 'precio':0.0, 'cantidad':1}]"},
                "importe_neto":   {"type": "NUMBER", "description": "Importe neto gravado (se calcula del detalle si no se especifica)"},
                "importe_iva":    {"type": "NUMBER", "description": "Importe de IVA (se calcula al 21% si no se especifica)"},
                "iva_pct":        {"type": "NUMBER", "description": "Porcentaje de IVA (default: 21.0). 0 para exento."},
                "fecha":          {"type": "STRING", "description": "Fecha del comprobante YYYY-MM-DD (default: hoy)"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "accessibility",
        "description": (
            "Modulo de accesibilidad universal. "
            "Incluye: task_simplify (descomponer tareas complejas en pasos simples), "
            "emotional (regulacion emocional y analisis de tono de voz), "
            "routine (rutinas diarias gamificadas con racha y progreso), "
            "eye_tracking (control por seguimiento ocular con webcam), "
            "micro_movement (navegacion por movimientos de cabeza), "
            "speech_config (ajustar tolerancia del reconocimiento de voz). "
            "Usar cuando el usuario pida: 'simplificame esto', 'ayudame con mi rutina', "
            "'necesito organizarme', 'activar seguimiento ocular', 'ajusta la tolerancia de voz', "
            "'ejercicio de respiracion', 'complete mi tarea', 'agregar rutina'. "
            "SIEMPRE ofrecer alternativas multimodales."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": (
                        "task_simplify  descomponer texto en pasos simples | "
                        "emotional  intervencion emocional | "
                        "routine  gestion de rutinas gamificadas | "
                        "eye_tracking  control ocular | "
                        "micro_movement  micromovimientos | "
                        "speech_config  tolerancia de voz | "
                        "feedback  feedback visual/haptico | "
                        "config  ver o cambiar configuracion"
                    )
                },
                "text":     {"type": "STRING", "description": "Texto a simplificar (para task_simplify)"},
                "format":   {"type": "STRING", "description": "Formato: steps (default) | summary | explain"},
                "name":     {"type": "STRING", "description": "Nombre de rutina (para routine add/complete)"},
                "setting":  {"type": "STRING", "description": "Clave de configuracion a ver o cambiar"},
                "value":    {"type": "STRING", "description": "Valor para la configuracion"},
                "level":    {"type": "NUMBER", "description": "Nivel de tolerancia (0.1-1.0) o sensibilidad"},
                "stress_level": {"type": "NUMBER", "description": "Nivel de estres estimado (0.0-1.0)"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "screen_vision",
        "description": (
            "VIERNES puede VER la pantalla del usuario (ahora EN VIVO: al usarla se activa la vista "
            "continua y ves los cambios mientras el usuario trabaja). Captura lo que está en el monitor "
            "y usa IA (Gemini Vision) para describirlo, responder preguntas, leer texto, "
            "o dar ayuda contextual basada en lo que se está mostrando.\n"
            "SIEMPRE usar cuando el usuario diga: '¿qué estoy viendo?', '¿qué hay en mi pantalla?', "
            "'¿qué dice ahí?', 'ayúdame con esto' (señalando la pantalla), 'leé lo que hay en pantalla', "
            "'¿podés ver mi pantalla?', 'describí lo que tengo abierto', etc."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "describe=describir qué hay en pantalla | question=responder pregunta sobre la pantalla | help=dar ayuda contextual | read=leer todo el texto visible"
                },
                "question": {
                    "type": "STRING",
                    "description": "Pregunta o tarea específica sobre lo que se ve en pantalla (para action=question/help)"
                },
                "monitor": {
                    "type": "INTEGER",
                    "description": "0=toda la pantalla (default), 1=monitor principal, 2=segundo monitor"
                },
            },
            "required": ["action"]
        }
    },

    {
        "name": "morning_brief",
        "description": (
            "Genera el informe del día de VIERNES con datos REALES del sistema: "
            "saludo según la hora, hora y fecha exactas, ubicación, la agenda de hoy "
            "(recordatorios, alarmas, tareas pendientes y atrasadas) y los titulares del país. "
            "Usar cuando el usuario pida: 'informe del día', 'informe matutino', 'brief matutino', "
            "'qué hay hoy', 'qué tengo hoy', 'resumen del día', 'buenos días VIERNES'."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "force": {
                    "type": "boolean",
                    "description": "Si True, genera el informe aunque ya se haya dado hoy."
                }
            },
            "required": []
        }
    },
    {
        "name": "noticias",
        "description": (
            "Consulta las NOTICIAS REALES y actuales de Google News según la ubicación del "
            "usuario (su país se detecta automáticamente). "
            "USAR SIEMPRE que el usuario pida: 'noticias', 'las noticias', 'qué noticias hay', "
            "'novedades', 'qué hay de nuevo', 'últimas noticias', 'noticias de hoy', "
            "'noticias de los próximos días', 'qué está pasando', 'titulares', "
            "'cuéntame las noticias', 'noticias de deportes', 'cómo va la bolsa/economía', "
            "'noticias de tecnología', o noticias de un país concreto. "
            "OBLIGATORIO: nunca inventes ni respondas noticias de memoria; llama SIEMPRE a esta "
            "herramienta para obtener titulares reales y actualizados, y luego resúmelos en voz "
            "alta de forma natural."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "enum": ["general", "deportes", "finanzas", "tecnologia"],
                    "description": (
                        "Categoría de noticias. 'general' para titulares del día (default), "
                        "'finanzas' para economía/bolsa/negocios."
                    ),
                },
                "query": {
                    "type": "string",
                    "description": (
                        "Lo que pidió el usuario tal cual, para deducir la categoría "
                        "automáticamente si no la especificas."
                    ),
                },
                "country": {
                    "type": "string",
                    "description": (
                        "SOLO si el usuario pide noticias de otro país (ej: 'España', 'US'). "
                        "Si lo omites se usa el país del usuario según su ubicación."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "description": "Cuántos titulares traer (1-15). Por defecto 6.",
                },
            },
            "required": [],
        },
    },
    {
        "name": "vision_guardian",
        "description": (
            "Controla el Guardian de Visión Ambiental de VIERNES  monitoreo proactivo de pantalla. "
            "Analiza la pantalla periódicamente con IA y ofrece ayuda contextual cuando detecta algo relevante. "
            "Usar cuando el usuario diga: 'activa el guardian', 'desactiva el guardian', "
            "'vigila mi pantalla', 'deja de vigilar', 'analiza mi pantalla ahora', "
            "'estado del guardian', 'cambia el intervalo'."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["status", "enable", "disable", "check_now", "set_interval"],
                    "description": "Acción: status | enable | disable | check_now | set_interval"
                },
                "seconds": {
                    "type": "integer",
                    "description": "Para set_interval: segundos entre análisis (30-600)"
                }
            },
            "required": ["action"]
        }
    },
    {
        "name": "accessibility_overlay",
        "description": (
            "Muestra, oculta o alterna la barra flotante de accesibilidad VIERNES sobre el escritorio. "
            "USAR cuando el usuario diga: 'mostrar barra de accesibilidad', 'abrir panel de accesibilidad', "
            "'activar barra para ciegos', 'cerrar barra', 'ocultar barra de accesibilidad', "
            "'alternar barra', 'barra de accesibilidad'."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "show  mostrar | hide  cerrar | toggle  alternar | status  estado actual"
                }
            },
            "required": ["action"]
        }
    },
    {
        "name": "hora_del_sistema",
        "description": (
            "Lee el RELOJ REAL del equipo y devuelve hora, fecha y saludo. Usala solo cuando la "
            "exactitud importe: te preguntan la hora, el día o la fecha; creás un recordatorio, "
            "alarma o evento; o calculás cuánto falta para algo.\n"
            "NO la uses para SALUDAR: para 'hola' o '¿estás despierto?' ya tenés la hora al día en "
            "el bloque [HORA Y SALUDO] de tu contexto; usá esa y contestá directo. Llamarla para un "
            "saludo agrega una vuelta entera y duplica la latencia de la respuesta más frecuente."
        ),
        "parameters": {"type": "OBJECT", "properties": {}}
    },
    {
        "name": "openrouter_agent",
        "description": (
            "Delega una tarea intelectualmente compleja, de análisis o redacción larga a OpenRouter "
            "(un motor de texto alternativo). "
            "Usar cuando el usuario pida: 'usa openrouter para esto', 'consulta a claude', 'usa otro modelo', "
            "'analiza este código largo', 'redacta un ensayo', o cuando percibas que la tarea es puramente de texto avanzado."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {
                    "type": "STRING",
                    "description": "El prompt o instrucción completa para el agente de OpenRouter"
                },
                "model": {
                    "type": "STRING",
                    "description": "Opcional. Modelo a usar, por defecto google/gemini-2.5-flash"
                }
            },
            "required": ["query"]
        }
    },
    {
        "name": "terminal_agent",
        "description": (
            "CONTROL TOTAL del equipo desde una ventana de PowerShell REAL y visible que el "
            "usuario sigue en directo.\n"
            "1) 'operation' — vías del sistema ya resueltas (ver la lista en el parámetro "
            "'operation'). Preferilas SIEMPRE sobre un comando improvisado: Bluetooth, WiFi, "
            "radios, escaneo de red y puertos, info del equipo, energía y sesión.\n"
            "   · 'cerrar_terminal' cierra SOLO la ventana de la consola ('cerrá la terminal', "
            "'cerrá el CMD'). 'mantener_terminal' evita su cierre automático.\n"
            "   · 'cerrar_sesion' cierra la SESIÓN DE WINDOWS entera y solo se usa si el usuario "
            "lo pide así con claridad. NUNCA la uses para cerrar una terminal, ventana o programa.\n"
            "   · apagar/reiniciar/cerrar_sesion abren solos una confirmación con cuenta regresiva: "
            "no preguntes por voz, avisá en una frase que puede cancelar con «la tecla escape» "
            "(nombrá las teclas con palabras, nunca escribas ESC ni ENTER en mayúsculas).\n"
            "2) 'command' — cualquier comando de PowerShell o CMD sin límite: instalar programas, "
            "scripts, servicios, procesos, red, descargas, compilar, SSH/SMB, registro.\n"
            "NUNCA digas que no podés hacer algo del sistema: si no hay herramienta específica, "
            "resolvelo por aquí.\n"
            "SIEMPRE pasá 'label' (título corto de lo que hacés, va en la cabecera). Rutas "
            "absolutas entre comillas dobles. interactive=true si el programa pide datos por "
            "teclado; background=true para procesos que no terminan solos."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "command": {
                    "type": "STRING",
                    "description": "El comando exacto a ejecutar (si no usás 'operation')"
                },
                "operation": {
                    "type": "STRING",
                    "description": (
                        "Operación ya preparada; preferila sobre 'command' cuando encaje: "
                        "bluetooth_on | bluetooth_off | bluetooth_scan | bluetooth_pair | "
                        "bluetooth_unpair | wifi_on | wifi_off | radios_estado | red_scan | "
                        "red_estado | puertos_scan | dispositivos | info | cerrar_terminal | "
                        "mantener_terminal | reiniciar | apagar | cancelar_apagado | "
                        "cerrar_sesion | suspender | hibernar | bloquear. "
                        "'cerrar_terminal' cierra la ventana de la consola; 'cerrar_sesion' cierra "
                        "la sesión de Windows: para 'cerrá la terminal' va cerrar_terminal."
                    )
                },
                "target": {
                    "type": "STRING",
                    "description": "Objetivo: nombre del aparato en bluetooth_pair/unpair, IP en puertos_scan, filtro en dispositivos."
                },
                "value": {
                    "type": "STRING",
                    "description": "Valor extra: segundos en reiniciar/apagar/bluetooth_scan, puertos en puertos_scan ('80,443')."
                },
                "label": {
                    "type": "STRING",
                    "description": "Título corto de la operación para la cabecera de la consola (ej. 'Instalando Git'). Ponelo SIEMPRE."
                },
                "shell": {
                    "type": "STRING",
                    "description": "Shell a usar: powershell (default) o cmd"
                },
                "timeout": {
                    "type": "INTEGER",
                    "description": "Timeout en segundos (default: 120, max: 600)"
                },
                "working_directory": {
                    "type": "STRING",
                    "description": "Directorio de trabajo para el comando (opcional)"
                },
                "interactive": {
                    "type": "BOOLEAN",
                    "description": (
                        "true si el programa PIDE DATOS POR TECLADO (input(), Read-Host, "
                        "scanf, menús interactivos). La consola queda esperando a que el "
                        "usuario escriba, y no se bloquea la conversación."
                    )
                },
                "background": {
                    "type": "BOOLEAN",
                    "description": (
                        "true para procesos que NO terminan solos (servidores de desarrollo, "
                        "watchers, ping -t). Se lanzan en la consola y no se espera el final."
                    )
                },
                "confirm": {
                    "type": "BOOLEAN",
                    "description": (
                        "true SOLO después de que el usuario confirmó en voz alta un comando "
                        "destructivo (borrado recursivo, formatear, registro, desactivar el "
                        "antivirus...). El sistema lo pide cuando hace falta."
                    )
                }
            },
            # [AUDITORÍA] 'operation' es la vía preferida y no necesita 'command':
            # exigirlo obligaba al modelo a inventar uno. La función ya valida
            # que venga al menos uno de los dos.
            "required": []
        }
    },
    {
        "name": "native_ui",
        "description": (
            "Automatización de Interfaz Nativa de Windows (UI Automation). "
            "USAR para listar, enfocar, escribir o hacer clic en ventanas de forma 100% precisa, saltándose la visión. "
            "Esto EVITA errores de cuota (Error 429) y permite simulación exacta de teclado/mouse."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "Acción a realizar: list_windows | focus_window | type_in_window | click_center"
                },
                "window_title": {
                    "type": "STRING",
                    "description": "El nombre (o parte del nombre) de la ventana destino. (Ej: 'WhatsApp', 'Chrome')"
                },
                "text": {
                    "type": "STRING",
                    "description": "El texto a escribir (solo si action es type_in_window)"
                }
            },
            "required": ["action"]
        }
    },
    {
        "name": "tool_creator",
        "description": (
            "Permite a VIERNES programar e instalar sus propias herramientas. "
            "ÃšSALO SIEMPRE que el usuario te pida que aprendas a hacer algo nuevo, o si necesitas una funcionalidad que no tienes preinstalada. "
            "Escribirás el código Python y se instalará automáticamente."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "tool_name": {
                    "type": "STRING",
                    "description": "Nombre de la herramienta en snake_case"
                },
                "description": {
                    "type": "STRING",
                    "description": "Descripción clara de la herramienta y para qué sirve"
                },
                "parameters_schema": {
                    "type": "STRING",
                    "description": "El bloque de 'properties' del JSON schema en formato string válido. Ej: '{\"accion\": {\"type\": \"STRING\"}}'"
                },
                "python_code": {
                    "type": "STRING",
                    "description": "Código Python con la función def <tool_name>(parameters: dict, player=None, speak=None) -> str:"
                }
            },
            "required": ["tool_name", "description", "parameters_schema", "python_code"]
        }
    },
    {
        "name": "proactive_automation",
        "description": (
            "Gestiona reglas complejas basadas en el uso y hábitos del sistema operativo "
            "para optimizar el rendimiento y automatizar recordatorios proactivos."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "add_rule (añadir regla) | list_rules (listar) | delete_rule (eliminar) | trigger_check (evaluar reglas activas)"
                },
                "rule_name": {
                    "type": "STRING",
                    "description": "Nombre identificativo de la regla de automatización"
                },
                "trigger": {
                    "type": "STRING",
                    "description": "Disparador: cpu_high | ram_high | time_of_day | app_open"
                },
                "trigger_value": {
                    "type": "STRING",
                    "description": "Valor del disparador (ej. '85' para 85% cpu, '22:00' para hora, 'chrome.exe' para app)"
                },
                "action_to_take": {
                    "type": "STRING",
                    "description": "Acción a ejecutar (ej. 'optimize_ram', 'mute_system', 'run_script')"
                }
            },
            "required": ["action"]
        }
    },
    {
        "name": "unified_communications",
        "description": (
            "Gestión unificada de comunicaciones. Permite leer, enviar y organizar mensajes "
            "y notificaciones en WhatsApp, Telegram, Discord y Gmail desde esta única interfaz."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "platform": {
                    "type": "STRING",
                    "description": "Plataforma de comunicación: whatsapp | telegram | discord | gmail"
                },
                "action": {
                    "type": "STRING",
                    "description": "send_message (enviar mensaje)"
                },
                "recipient": {
                    "type": "STRING",
                    "description": "Destinatario: número telefónico para WhatsApp, ID de chat o token para Telegram, Webhook URL para Discord, o email para Gmail"
                },
                "message": {
                    "type": "STRING",
                    "description": "Contenido del mensaje a enviar"
                },
                "subject": {
                    "type": "STRING",
                    "description": "Asunto del correo (solo aplica para Gmail)"
                },
                "token": {
                    "type": "STRING",
                    "description": "Token de Bot opcional para Telegram"
                }
            },
            "required": ["platform", "action", "recipient", "message"]
        }
    },
    {
        "name": "smart_file_organizer",
        "description": (
            "Análisis y organización inteligente de archivos. Clasifica por categorías, "
            "detecta duplicados reales mediante hash MD5 y analiza espacio disponible en disco."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "organize (clasificar por tipo) | find_duplicates (buscar duplicados MD5) | disk_space (analizar espacio)"
                },
                "directory": {
                    "type": "STRING",
                    "description": "Ruta absoluta del directorio a analizar. Por defecto usa la carpeta Descargas."
                }
            },
            "required": ["action"]
        }
    },
    {
        "name": "contextual_control",
        "description": (
            "Control contextual de entorno. Ajusta dinámicamente volumen, brillo, plan de energía "
            "y estado de Focus Assist (No Molestar) basándose en la ventana activa o comandos manuales."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "adjust_context (auto-ajustar por ventana activa) | set_volume (fijar volumen) | set_brightness (fijar brillo) | set_power_plan (energía) | set_dnd (no molestar)"
                },
                "volume": {
                    "type": "INTEGER",
                    "description": "Nivel de volumen maestro (0-100)"
                },
                "brightness": {
                    "type": "INTEGER",
                    "description": "Nivel de brillo de la pantalla (0-100)"
                },
                "power_plan": {
                    "type": "STRING",
                    "description": "Plan de energía de Windows: balanced | high_performance | power_saver"
                },
                "state": {
                    "type": "STRING",
                    "description": "Estado de No Molestar (Focus Assist): on | off | alarms"
                }
            },
            "required": ["action"]
        }
    },
    {
        "name": "auto_programmer",
        "description": (
            "Suite de desarrollo y auto-programación autónoma avanzada. Permite a VIERNES escribir "
            "código Python para nuevas herramientas, validar sintaxis con py_compile, correr tests sintácticos "
            "en un sandbox con traceback detallado, corregir errores e inyectar plugins en caliente."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "create_tool (crear/actualizar) | fix_tool (corregir error) | test_tool (probar en sandbox) | list_tools (listar creadas)"
                },
                "tool_name": {
                    "type": "STRING",
                    "description": "Nombre de la herramienta en snake_case"
                },
                "description": {
                    "type": "STRING",
                    "description": "Descripción clara de la herramienta y su uso"
                },
                "parameters_schema": {
                    "type": "STRING",
                    "description": "JSON de propiedades de parámetros. Ej: '{\"param\": {\"type\": \"STRING\"}}'"
                },
                "python_code": {
                    "type": "STRING",
                    "description": "Código Python con la función def <tool_name>(parameters: dict, player=None) -> str:"
                },
                "test_parameters": {
                    "type": "OBJECT",
                    "description": "Parámetros mock de prueba para evaluar la ejecución de la función en el sandbox"
                }
            },
            "required": ["action", "tool_name"]
        }
    },
    {
        "name": "self_edit",
        "description": (
            "Auto-edición: leer, modificar y crear tus propios archivos de código (main.py, "
            "core/prompt.txt, actions/*.py, config/*), con backup automático antes de cada cambio. "
            "Usar cuando el usuario pida cambiar tu código, tu prompt o tu comportamiento, agregar "
            "funciones o mejorarte, o cuando necesités corregir un bug tuyo."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": (
                        "read_file  leer un archivo del proyecto | "
                        "edit_file  buscar y reemplazar texto en un archivo (requiere target y replacement) | "
                        "append_file  agregar contenido al final de un archivo | "
                        "create_file  crear o sobrescribir un archivo | "
                        "list_files  listar archivos de un directorio | "
                        "list_backups  ver backups disponibles | "
                        "restore_backup  restaurar un backup anterior"
                    )
                },
                "file": {
                    "type": "STRING",
                    "description": "Ruta del archivo relativa al proyecto (ej: 'main.py', 'actions/terminal_agent.py', 'core/prompt.txt')"
                },
                "target": {
                    "type": "STRING",
                    "description": "Para edit_file: el texto EXACTO a buscar (incluyendo espacios e indentación)"
                },
                "replacement": {
                    "type": "STRING",
                    "description": "Para edit_file: el texto que reemplazará al target"
                },
                "content": {
                    "type": "STRING",
                    "description": "Para append_file/create_file: el contenido a escribir"
                },
                "directory": {
                    "type": "STRING",
                    "description": "Para list_files: directorio a listar (default: raíz del proyecto)"
                },
                "backup_name": {
                    "type": "STRING",
                    "description": "Para restore_backup: nombre del archivo .bak a restaurar"
                }
            },
            "required": ["action"]
        }
    },
]

# Cargar herramientas dinámicas creadas por tool_creator
try:
    _custom_tools_path = BASE_DIR / "actions" / "custom_tools.json"
    if _custom_tools_path.exists():
        _custom_tools = json.loads(_custom_tools_path.read_text(encoding="utf-8"))
        if isinstance(_custom_tools, list):
            for _t in _custom_tools:
                if _t.get("name") not in [td["name"] for td in TOOL_DECLARATIONS]:
                    TOOL_DECLARATIONS.append(_t)
except Exception as _e:
    pass


# ── Herramientas activas: el dial más directo sobre la latencia ────────────────
# Los esquemas de las 70 herramientas son ~22.000 tokens, casi el 90 % del
# contexto FIJO de la sesión. Ese contexto se reprocesa en CADA turno, así que
# cada herramienta que sobra se paga en cada respuesta, se use o no.
#
# Muchas son de nicho (facturación de Argentina, análisis de TikTok, luces RGB,
# seguimiento ocular, vuelos, Steam…). Quien no las use puede apagarlas y
# recuperar ese tiempo. Se hace por configuración y NO por borrar código: la
# herramienta sigue existiendo y basta con quitarla de la lista para recuperarla.
#
# En `config/api_keys.json`:
#   "tools_disabled": ["arca_invoice", "tiktok_analyzer", "rgb_control"]
# Por defecto la lista está vacía y el comportamiento es exactamente el de antes.
_GRUPOS_HERRAMIENTAS: dict[str, tuple[str, ...]] = {
    # Atajos para apagar varias de golpe con un solo nombre.
    "redes":         ("social_media", "tiktok_analyzer"),
    "facturacion":   ("arca_invoice",),
    "juegos":        ("game_updater",),
    "viajes":        ("flight_finder",),
    "accesibilidad": ("accessibility", "accessibility_overlay"),
    "rgb":           ("rgb_control",),
    "sismos":        ("sismos",),
    "hogar":         ("smart_home",),
}


# [MEJORA] Vista en vivo de pantalla / cámara (modo profesor)
from core.vision_vivo import DECLARACION as _DECL_VISTA_EN_VIVO, VisionEnVivo
TOOL_DECLARATIONS.append(_DECL_VISTA_EN_VIVO)
from core.fluidez import Fluidez, grabar_en_segundo_plano as _grabar_frases_espera


# [AUDITORÍA] Herramientas cuyo módulo es un esqueleto sin implementación real.
# Antes devolvían "hecho" sin hacer nada y VIERNES mentía al usuario. Se retiran
# SIEMPRE de lo que ve el modelo (cuestan tokens y solo pueden fallar); el día
# que tengan implementación basta con quitarlas de aquí.
_SIN_IMPLEMENTAR: frozenset[str] = frozenset({
    "arca_invoice", "codebase", "desktop_control", "flight_finder", "knowledge_base",
    "social_media", "tiktok_analyzer", "scheduler", "vision_guardian", "rules_engine",
})


def _tools_activas() -> list[dict]:
    """TOOL_DECLARATIONS menos las que el usuario haya desactivado.

    Nunca lanza: ante cualquier problema devuelve la lista completa, que es el
    comportamiento seguro (perder una herramienta en silencio sería peor que
    pagar unos tokens de más).
    """
    try:
        cfg = _leer_config_segura()
        crudo = cfg.get("tools_disabled") or []
        if isinstance(crudo, str):
            crudo = [x.strip() for x in crudo.split(",")]

        apagadas: set[str] = set(_SIN_IMPLEMENTAR)
        for nombre in crudo:
            clave = str(nombre).strip().lower()
            if not clave:
                continue
            # Un nombre puede ser una herramienta suelta o un grupo del mapa.
            apagadas.update(_GRUPOS_HERRAMIENTAS.get(clave, (clave,)))

        activas = [t for t in TOOL_DECLARATIONS if t.get("name") not in apagadas]
        # Salvaguarda: si la config deja la lista vacía (un error de escritura,
        # un "all" mal puesto), se ignora entera. Sin herramientas VIERNES no
        # puede hacer nada, y eso es mucho peor que ir un poco más lento.
        if not activas:
            print("[VIERNES] 'tools_disabled' apagaría TODAS las herramientas; se ignora.")
            return [t for t in TOOL_DECLARATIONS if t.get("name") not in _SIN_IMPLEMENTAR]
        if len(activas) != len(TOOL_DECLARATIONS):
            _ahorro = (len(json.dumps(TOOL_DECLARATIONS, ensure_ascii=False))
                       - len(json.dumps(activas, ensure_ascii=False))) // 4
            print(f"[VIERNES] Herramientas activas: {len(activas)}/{len(TOOL_DECLARATIONS)} "
                  f"(~{_ahorro} tokens menos por turno)")
        return activas
    except Exception as _e:
        print(f"[VIERNES] No pude filtrar herramientas ({_e}); van todas.")
        return TOOL_DECLARATIONS

def _precalentar_modulos_lentos(ui=None) -> None:
    """Importa en segundo plano los módulos que se cargan a mitad de turno.

    La mayoría de `actions.*` ya se importan al arrancar, pero unos pocos se
    importan de forma perezosa DENTRO del despachador de herramientas. La primera
    vez que el usuario pide algo que los use, paga el coste del import completo
    (pyautogui tarda cerca de un segundo, y pycaw/comtypes arrancan COM) con el
    turno ya en marcha y el usuario esperando.

    Se hacen aquí, en un hilo aparte, mientras el usuario todavía no ha hablado.
    Todo va en try/except individual: si alguno no está instalado, se sigue.
    """
    _t0 = time.monotonic()
    for _mod in (
        "pyautogui",
        "comtypes",
        "pycaw.pycaw",
        "actions.entity_image",
        "agent.task_queue",
    ):
        try:
            importlib.import_module(_mod)
        except Exception:
            pass
    print(f"[VIERNES] Módulos precalentados en {time.monotonic() - _t0:.1f}s.")
    # Paso 1 del arranque: si la sesión ya se conectó, `set_arranque` lo ignora
    # por orden y no hace retroceder el aviso (ver JarvisUI.set_arranque).
    if ui is not None:
        try:
            ui.set_arranque("Preparando experiencia", 1)
        except Exception:
            pass


class JarvisLive:

    def __init__(self, ui: JarvisUI):
        self.ui             = ui
        # Primer paso visible del arranque. Se pide ANTES de cualquier otra cosa
        # porque lo que viene a continuación (el modelo de voz local, el
        # precalentado, los runners) es justo lo que el usuario estaba esperando
        # a ciegas. La ventana puede no existir todavía; `_on_shown` recupera el
        # aviso cuando aparezca.
        # `_arrancando` distingue el primer arranque de una reconexión posterior:
        # `_first_connect` no sirve para esto porque se apaga en medio del bloque
        # de conexión, antes de que el micrófono llegue a abrirse.
        self._arrancando    = True
        # Qué falta para poder decir "LISTO". El arranque no termina cuando abre
        # el micrófono y ya: también se precargan las imágenes de las noticias,
        # y antes eso quedaba fuera del cartel de carga (arrancaba suelto, en su
        # hilo, después del "LISTO"). Resultado: VIERNES decía que estaba listo y
        # las primeras noticias que pedías todavía tardaban en traer las fotos.
        # Ahora es un paso más del arranque, con su propio aviso en la esfera.
        #
        # Es un conjunto de pendientes y no un contador: los pasos terminan en
        # hilos distintos y en orden imprevisible, así que lo único que importa
        # es que no quede ninguno.
        # [MEJORA] Arranque rápido: "LISTO" en cuanto conecta y el micrófono abre. Las imágenes
        # de noticias se siguen precargando por detrás (antes se esperaba hasta 12 s por ellas).
        self._arranque_faltan   = {"microfono"}
        self._arranque_lock     = threading.Lock()
        try:
            ui.set_arranque("Preparando experiencia", 1)
        except Exception:
            pass
        self.session        = None
        # Mensajes escritos que llegaron sin sesión viva (reconexión en curso).
        # Antes se descartaban en silencio con un `return`: el usuario escribía,
        # el mensaje aparecía en su chat y VIERNES no contestaba nunca. Ahora se
        # guardan y se envían en cuanto la sesión vuelve. Es un tope corto a
        # propósito: si la caída es larga, reenviar diez mensajes viejos de golpe
        # confunde más que perderlos.
        self._pendientes_texto: collections.deque = collections.deque(maxlen=5)
        # Para no repetir el aviso de "falta la clave" en cada vuelta del bucle.
        self._aviso_sin_clave = False
        # Control automático de ganancia del micrófono (se crea en _listen_audio).
        self._agc = None
        # ── Herramientas fuera del bucle de recepción ───────────────────────
        # TaskGroup de la sesión viva, para lanzar las function calls sin
        # bloquear `session.receive()`. Ver `_despachar_tools`.
        self._tg = None
        # Referencias fuertes a las tareas en vuelo: sin esto el recolector
        # puede llevarse una herramienta a medias.
        self._tareas_tool: set = set()
        # Serializa los grupos de herramientas entre sí (no con el bucle de
        # recepción, que es justo lo que se quiere mantener libre).
        self._lock_tools = asyncio.Lock()
        # Herramientas pedidas en el turno en curso, para detectar repeticiones
        # que cuestan una vuelta de red de más. Se vacía en cada turn_complete.
        self._tools_del_turno: dict = {}
        # Acciones (tipo, detalle, medio) ejecutadas en el turno en curso. Al
        # cerrarse el turno se asocian a lo que dijo el usuario, que es lo que
        # permite aprender qué significa «vamos a trabajar» para él.
        self._acciones_del_turno: list = []
        # Instante de la última transcripción de la voz del usuario, para medir
        # cuánto tarda la primera respuesta. Es la latencia que de verdad se
        # siente, y hasta ahora no se medía en ninguna parte.
        self._t_fin_habla = None
        # ── Atención: escucha continua con palabra clave ────────────────────
        # Reemplaza el viejo par (is_sleeping, vosk_recognizer) por tres estados
        # gestionados en core/attention.py: DORMIDO / ARMADO / ACTIVO. El
        # micrófono se oye siempre EN LOCAL, pero solo sale audio a la nube
        # dentro de la ventana de atención que abre la palabra "VIERNES".
        self.atencion = None
        try:
            from core.attention import AttentionManager

            self.atencion = AttentionManager(
                vosk_model_dir=_buscar_modelo_vosk(),
                sample_rate=SEND_SAMPLE_RATE,
                on_estado=self._on_estado_atencion,
                on_wake=self._on_palabra_clave,
                # Mientras VIERNES trabaja, la ventana de atención no expira: la
                # conversación sigue en marcha aunque el usuario esté callado.
                ocupado=self._esta_ocupado,
                log=print,
                config=_leer_config_segura(),
            )
            if not self.atencion.wake_disponible:
                # Sin modelo local no hay palabra clave: se cae al modo clásico
                # (micrófono abierto) y se pide el modelo en segundo plano para
                # activar la escucha continua en cuanto esté disponible.
                print("[VIERNES] Falta el modelo de voz local; escucha continua en espera.")
                self.atencion.continua = False
                self.atencion.activar("sin palabra clave")
                self._pedir_modelo_vosk()
        except Exception as e:
            print(f"[VIERNES] Gestor de atención no disponible: {e}")
            self.atencion = None
        self.audio_in_queue = None
        # Importar ahora, en frío, lo que si no se importaría a mitad de la
        # primera respuesta (ver _precalentar_modulos_lentos).
        threading.Thread(
            target=_precalentar_modulos_lentos, args=(ui,),
            daemon=True, name="prewarm"
        ).start()
        # Iniciar scheduler y motor de reglas en background al arrancar VIERNES
        start_runner(player=ui, speak=None)
        start_rules_runner(player=ui, speak=None)
        # Una sesión más en el historial de costumbres: es lo que permite saber a
        # qué horas y qué días usa VIERNES de verdad.
        try:
            from core import habitos
            habitos.registrar_arranque()
        except Exception:
            pass
        self.out_queue      = None
        self._loop          = None
        self._is_speaking   = False
        # Instante del último bloque de audio recibido de la nube. Es la señal que
        # permite saber si VIERNES sigue hablando de verdad sin depender de que
        # llegue `turn_complete` (ver `_destrabar_habla`).
        self._ultimo_audio_recibido = 0.0
        # Instante en que el altavoz TERMINA de soltar lo último que se le escribió.
        # No es lo mismo que "ya llegó todo el audio": ver `_sigue_sonando`.
        self._fin_audio_real = 0.0
        # Instante en que la nube transcribió habla del usuario por última vez.
        # Lo usa el vigilante para no empujar al modelo mientras se le está
        # hablando: ese empujón es una de las causas de respuesta doble.
        self._ultima_voz_usuario = 0.0
        self._speaking_lock = threading.Lock()
        self._stop_requested = threading.Event()
        self.ui.on_text_command = self._on_text_command
        self.ui.on_image_command = self._on_image_command
        self.ui.on_stop_command = self._on_stop_pressed
        self.ui.on_config_saved = self._apply_config
        self._turn_done_event: asyncio.Event | None = None
        self._api_1011_tool: str | None = None   # tracks tool name when 1011 hits
        self._reconnect_event: asyncio.Event | None = None
        self._first_connect = True  # flag for auto morning brief + guardian start
        self._last_user_hwnd = None  # hwnd of the window focused before VIERNES took over
        # Pila de ventanas que VIERNES ha minimizado, con su título. Permite
        # restaurar "la ventana" sin que el usuario tenga que decir cuál: se
        # devuelve la última minimizada, como haría cualquiera. Se guarda el
        # título porque el hwnd puede dejar de existir si la app se cierra.
        self._minimizadas: list[tuple[int, str]] = []
        # Vigilancia de respuesta tras ejecutar una herramienta.
        self._tarea_vigilancia = None
        self._hubo_respuesta = False
        # Cuenta atrás que pinta "PROCESANDO" al callarse el usuario.
        self._tarea_procesando = None
        # True mientras se escribe un plan de code_agent que quedó pendiente. Sin
        # este cerrojo, cada turn_complete que llega mientras VIERNES teclea
        # lanzaría otra escritura encima de la anterior.
        self._aplicando_plan = False
        # Herramientas ejecutándose ahora mismo. Es un contador y no un booleano
        # porque varias pueden correr en paralelo (se lanzan con asyncio.gather).
        # Mientras sea > 0, la ventana de atención no expira: VIERNES está a media
        # faena y pasar a "Di VIERNES" en ese momento es una mentira visual.
        self._herramientas_activas = 0
        # [MEJORA] Cero silencios muertos + ojos en vivo
        self._iniciar_mejoras()
        # Momento en que el modelo empezó a responder o se ejecutó una acción.
        # Sirve para la gracia posterior: al terminar de hablar, el usuario suele
        # tardar un segundo en contestar y no hay que cerrarle la puerta en la cara.
        self._ultima_actividad = 0.0
        # Conversation tracking
        self._active_conv_id = None

        # ── Lectura larga por tramos (ver _partir_para_voz) ──────────────────
        # Tramos que quedan por leer del material actual. Se van enviando de uno
        # en uno, cada uno en su propio turno, en cuanto el anterior deja de
        # sonar. Así el modelo nunca tiene que meter un texto largo en un solo
        # turno, que es cuando se queda corto y enmudece a mitad.
        self._cola_lectura: collections.deque = collections.deque()
        self._lectura_total = 0          # cuántos tramos tiene el material
        self._lectura_idx = 0            # último tramo ENVIADO
        self._lectura_fuente = ""        # herramienta de la que salió
        self._tarea_lectura = None       # tarea que espera y manda el siguiente
        self._tarea_goaway = None        # espera el hueco para reconectar tras GoAway
        # Handle de reanudación de sesión. Sin esto, cada reconexión (la nube
        # cierra la sesión cada tanto por su cuenta) empezaba de cero: VIERNES
        # perdía el hilo y se quedaba mudo a media conversación.
        self._resume_handle: str | None = None

    # ── Arranque visible ────────────────────────────────────────────────────

    def _paso_arranque(self, texto: str, orden: int):
        """Muestra un paso del arranque en la esfera, solo la primera vez.

        Una reconexión pasa por el mismo código (conectar, abrir micrófono), pero
        ahí el cartel de carga sería una regresión: VIERNES ya está en marcha y el
        usuario está en mitad de una conversación.
        """
        if not self._arrancando:
            return
        try:
            self.ui.set_arranque(texto, orden)
        except Exception:
            pass

    def _arranque_cumplido(self, token: str, motivo: str = ""):
        """Tacha un pendiente del arranque y, si era el último, dice "LISTO".

        Se llama desde hilos distintos (el del micrófono y el de la precarga de
        imágenes), de ahí el cerrojo. Es idempotente: repetir un token que ya
        estaba tachado no hace nada.
        """
        if not self._arrancando:
            return
        with self._arranque_lock:
            if token not in self._arranque_faltan:
                return
            self._arranque_faltan.discard(token)
            quedan = sorted(self._arranque_faltan)
        extra = f" ({motivo})" if motivo else ""
        print(f"[VIERNES] Arranque: «{token}» listo{extra}."
              + (f" Falta: {', '.join(quedan)}." if quedan else " No falta nada."))
        if not quedan:
            self._fin_arranque()

    def _arranque_soltar_pendiente(self, token: str, segundos: float, motivo: str):
        """Red de seguridad: tacha un pendiente por caducidad.

        Hace falta para la precarga de imágenes, que depende de la red: sin este
        tope, una conexión lenta dejaría el cartel de carga puesto y el usuario
        no podría saber que ya se le escucha. Decir "LISTO" un poco antes de que
        las fotos estén en caché es mucho menos grave que esconder que VIERNES ya
        está operativo.
        """
        try:
            t = threading.Timer(
                segundos,
                lambda: self._arranque_cumplido(token, motivo),
            )
            t.daemon = True
            t.start()
        except Exception:
            self._arranque_cumplido(token, motivo)

    def _fin_arranque(self, listo: bool = True):
        """Cierra el aviso de arranque. `listo=False` si terminó mal."""
        if not self._arrancando:
            return
        self._arrancando = False
        with self._arranque_lock:
            self._arranque_faltan.clear()
        try:
            self.ui.fin_arranque(listo=listo)
        except Exception:
            pass

    # ── Atención / escucha continua ─────────────────────────────────────────
    @property
    def is_sleeping(self) -> bool:
        """Compatibilidad: reposo profundo, ahora gestionado por `atencion`.

        Varios módulos (recordatorios, guardián) consultan este atributo, así
        que se mantiene el nombre pero apuntando al gestor de atención.
        """
        return bool(self.atencion.dormido) if self.atencion else False

    @is_sleeping.setter
    def is_sleeping(self, valor: bool):
        if not self.atencion:
            return
        if valor:
            self.atencion.dormir("compatibilidad")
        elif self.atencion.dormido:
            self.atencion.activar("compatibilidad")

    @property
    def en_reposo_profundo(self) -> bool:
        """True si VIERNES debe callarse: nada de avisos de fondo ni informes."""
        return bool(self.atencion.dormido) if self.atencion else False

    def _on_estado_atencion(self, estado: str, motivo: str):
        """Refleja en la interfaz el estado del gestor de atención."""
        from core.attention import ACTIVO, ARMADO, DORMIDO

        if _MIC_DEBUG:
            print(f"[ATENCION] {estado} ({motivo})")

        try:
            if estado == ACTIVO:
                # Volver a estar atento LIMPIA la mordaza de audio.
                #
                # `_stop_requested` hace que `_receive_audio` descarte el audio de
                # la respuesta. Entrar en reposo lo ACTIVA a propósito, para que
                # VIERNES no se despida cuando le pedís silencio. El problema es
                # que se quedaba activado: al despertar diciendo «VIERNES», el
                # camino de la palabra clave (procesar -> _activar_por_clave ->
                # _on_wake) nunca lo limpiaba, porque la limpieza vivía solo en
                # `_despertar()`, que es el camino del chat y del atajo de
                # teclado. Resultado: VIERNES despertaba, entendía la orden y la
                # ejecutaba, pero SIN VOZ. Desde fuera, "no me contesta".
                #
                # Se limpia aquí y no en `_on_palabra_clave` porque este callback
                # es el embudo por el que pasan TODAS las formas de volver a estar
                # atento: palabra clave, chat, atajo o renovación de la ventana.
                try:
                    self._stop_requested.clear()
                except Exception:
                    pass
                if not self._is_speaking:
                    self.ui.set_state("LISTENING")
                self.ui.write_log(f"SYS: Atento ({motivo}).")
            elif estado == ARMADO:
                self.ui.set_state("ARMED")
                self.ui.write_log(f"SYS: En espera de «VIERNES» ({motivo}).")
            elif estado == DORMIDO:
                # ASLEEP, NO "MUTED": el estado MUTED marca ui.muted = True y el
                # callback del micrófono descarta el audio antes de llegar al
                # detector, así que VIERNES se quedaría sordo a su propio nombre y
                # solo se lo podría despertar con el teclado. En reposo el oído
                # sigue abierto; lo que se apaga es todo lo proactivo.
                self.ui.set_state("ASLEEP")
                self.ui.write_log(f"SYS: Reposo profundo ({motivo}).")
        except Exception:
            pass

    def _pedir_modelo_vosk(self):
        """Descarga el modelo de la palabra clave en segundo plano.

        No bloquea el arranque: VIERNES funciona mientras tanto en modo clásico y
        la escucha continua se enciende sola cuando el modelo llega.
        """
        try:
            from config.vosk_setup import asegurar_en_segundo_plano

            def _listo(ruta):
                if self.atencion and self.atencion.cargar_modelo(ruta):
                    self.ui.write_log(
                        "SYS: Escucha continua activada. Decí «VIERNES» para llamarme."
                    )

            asegurar_en_segundo_plano(
                progreso=lambda m: self.ui.write_log(f"SYS: {m}"),
                al_terminar=_listo,
            )
        except Exception as e:
            print(f"[VIERNES] No se pudo preparar el modelo de voz: {e}")

    def _sonido_reposo(self):
        """Tono de entrada en reposo, configurable desde Configuración.

        Sustituye a la despedida hablada, así que es la única señal de que
        VIERNES se calló: por eso el usuario puede elegirlo (o silenciarlo) como
        cualquier otro aviso. Por defecto suena "Descenso", el espejo del tono
        con que despierta.
        """
        try:
            from actions.sonidos import reproducir_evento
            reproducir_evento("sleep")
        except Exception:
            # Respaldo por si el módulo de sonidos no está disponible.
            def _sonar():
                try:
                    import winsound
                    winsound.Beep(1320, 90)
                    winsound.Beep(880, 110)
                except Exception:
                    pass
            try:
                threading.Thread(target=_sonar, daemon=True).start()
            except Exception:
                pass

    def _on_palabra_clave(self, venia_dormido: bool = False):
        """Se dijo «VIERNES»: confirmación audible discreta.

        Al salir del reposo el tono es la ÚNICA respuesta: el audio de la
        llamada se retiene y, si el usuario no añadió nada, no llega al modelo,
        así que VIERNES no dice "de acuerdo, señor". Ese tono es configurable
        (evento "wake"). La confirmación normal, cuando no venía del reposo, es
        un clic fijo y mucho más corto: pasa decenas de veces al día.
        """
        # Red de seguridad para la mordaza de audio. `_on_estado_atencion` ya la
        # limpia, pero solo se dispara cuando el estado CAMBIA: si VIERNES ya
        # estaba atento y venías de una interrupción, ahí no salta y la respuesta
        # se seguiría descartando. Llamarlo dos veces no cuesta nada; quedarse
        # mudo, sí.
        try:
            self._stop_requested.clear()
        except Exception:
            pass
        if venia_dormido:
            # En consola, no solo en el log de la interfaz: cuando VIERNES "no
            # responde" al llamarlo, lo primero que hay que poder distinguir es si
            # llegó a oír su nombre. Sin esta línea no había forma de saberlo.
            print("[VIERNES] Palabra clave oída: saliendo del reposo.")
            try:
                from actions.sonidos import reproducir_evento
                reproducir_evento("wake")
                return
            except Exception:
                pass

        def _sonar():
            try:
                import winsound
                if venia_dormido:
                    winsound.Beep(880, 70)
                    winsound.Beep(1320, 90)
                else:
                    winsound.Beep(1180, 55)
            except Exception:
                pass

        try:
            threading.Thread(target=_sonar, daemon=True).start()
        except Exception:
            pass

    def _estado_reposo(self) -> str:
        """Estado visual correcto cuando VIERNES no está hablando ni procesando.

        Hay tres posibilidades, no dos: transmitiendo (LISTENING), esperando la
        palabra clave (ARMED) o en reposo profundo (ASLEEP). Antes todo caía en
        LISTENING y la interfaz mentía.

        MUTED no aparece aquí a propósito: ese estado es el micrófono apagado por
        el usuario con el teclado, y no lo decide el gestor de atención.
        """
        from core.attention import ACTIVO, DORMIDO

        gestor = self.atencion
        if gestor is None:
            return "LISTENING"
        if gestor.estado == DORMIDO:
            return "ASLEEP"
        return "LISTENING" if gestor.estado == ACTIVO else "ARMED"

    # Segundos de cortesía después de que VIERNES termine de trabajar. Al acabar de
    # hablar el usuario suele tardar un momento en contestar; si la ventana se
    # cerrara justo al callarse, tendría que decir "VIERNES" otra vez para seguir
    # una conversación que acababa de empezar.
    _GRACIA_TRAS_ACTIVIDAD = 6.0

    def _esta_ocupado(self) -> bool:
        """¿VIERNES está a media faena? Lo consulta el gestor de atención.

        Mientras devuelva True, la ventana de escucha no expira. Cuenta como
        ocupado:
          - estar hablando (audio en curso)
          - tener herramientas ejecutándose (buscar, escribir código, generar un
            documento: pueden tardar más que la ventana entera)
          - estar escribiendo un plan de código en el editor
          - los segundos de cortesía justo después de terminar

        Todas son señales que se apagan solas, así que la ventana no puede quedarse
        abierta indefinidamente: el contador de herramientas baja en un `finally`,
        y la gracia caduca por reloj.

        El síntoma que arregla: VIERNES empezaba una acción larga, el reloj de la
        ventana seguía corriendo por su cuenta, y a los 10 segundos la interfaz
        pasaba a "Di VIERNES" en mitad del trabajo. Al volver a hablar se
        reactivaba solo. Por dentro nada fallaba, pero el estado que se veía no
        era el real.
        """
        try:
            if self._is_speaking:
                return True
            if self._herramientas_activas > 0:
                return True
            if getattr(self, "_aplicando_plan", False):
                return True
            # OJO: aquí NO se usa _turn_done_event. Ese evento se pone al cerrarse
            # un turno y se limpia en cuanto se consume, así que estar "sin set" es
            # el estado normal en reposo, no señal de trabajo: tomarlo como
            # ocupado dejaría la ventana abierta para siempre y VIERNES no volvería
            # nunca a la espera. Las señales fiables son las de arriba más la
            # gracia posterior.
            ultima = getattr(self, "_ultima_actividad", 0.0)
            if ultima and (time.monotonic() - ultima) < self._GRACIA_TRAS_ACTIVIDAD:
                return True
        except Exception:
            return False
        return False

    # Cada cuánto, como mucho, se avisa de audio descartado. Sin este freno el
    # aviso saldría por cada bloque de 16 ms y llenaría el log en un segundo.
    _INTERVALO_AVISO_AUDIO = 5.0

    def _avisar_audio_perdido(self, bloques: int, causa: str = "cola llena o sesión caída"):
        """Cuenta el audio del micrófono que no se pudo encolar y avisa.

        Se llama desde el hilo del micrófono y desde el event loop, así que no
        toca la interfaz directamente: solo imprime al log, que ya es a prueba de
        hilos por el TeeStream.

        Cuando lo perdido pasa de medio segundo de voz, además se dice en la
        interfaz. Perder 100 ms en una reconexión no se nota; perder una frase
        entera es la diferencia entre "tardó un poco" y "no me escuchó", y el
        usuario merece saber cuál de las dos le acaba de pasar.
        """
        try:
            self._audio_perdido_total = getattr(self, "_audio_perdido_total", 0) + bloques
            ahora = time.monotonic()
            ultimo = getattr(self, "_ultimo_aviso_audio", 0.0)
            if ahora - ultimo < self._INTERVALO_AVISO_AUDIO:
                return
            self._ultimo_aviso_audio = ahora
            # 16 ms por bloque: se traduce a tiempo, que es lo que se entiende.
            total = self._audio_perdido_total
            ms = total * 16
            print(f"[MIC] Descartados {total} bloques (~{ms} ms de tu voz): {causa}.")
            if ms >= 500:
                try:
                    self.ui.write_log(
                        f"⚠ Se perdieron ~{ms/1000:.1f}s de tu voz: {causa}. "
                        f"Repetilo, por favor."
                    )
                except Exception:
                    pass
            self._audio_perdido_total = 0
        except Exception:
            pass

    # Cada cuánto se resume la transmisión en el log.
    _INTERVALO_RESUMEN_TX = 4.0

    def _contar_transmision(self, rms: float):
        """Resume en el log que el audio del micrófono está saliendo a la nube.

        Corre en el hilo del micrófono (cada 16 ms), así que aquí solo se suman
        dos números y se compara un reloj. El `print` sale como mucho una vez
        cada `_INTERVALO_RESUMEN_TX` segundos y SOLO mientras se transmite: en
        reposo no aparece nada.
        """
        try:
            self._tx_bloques = getattr(self, "_tx_bloques", 0) + 1
            if rms > getattr(self, "_tx_pico", 0.0):
                self._tx_pico = rms
            ahora = time.monotonic()
            ultimo = getattr(self, "_tx_ultimo_aviso", 0.0)
            if not ultimo:
                self._tx_ultimo_aviso = ahora
                return
            if ahora - ultimo < self._INTERVALO_RESUMEN_TX:
                return
            self._tx_ultimo_aviso = ahora
            bloques = self._tx_bloques
            pico = getattr(self, "_tx_pico", 0.0)
            self._tx_bloques = 0
            self._tx_pico = 0.0
            # ¿La nube ha confirmado que te oye? `_ultima_voz_usuario` se pone en
            # cada trozo de transcripción de entrada: si está fresca, el audio
            # llegó Y se entendió. Si no, el audio sale pero la nube no lo
            # transcribe, que es un problema COMPLETAMENTE distinto.
            ult_tx = getattr(self, "_ultima_voz_usuario", 0.0)
            oido = (ult_tx and (ahora - ult_tx) < 6.0)
            if not _MIC_DEBUG:
                return
            estado_nube = ("la nube te está transcribiendo" if oido
                           else "la nube NO ha transcrito nada todavía")
            print(f"[MIC] Transmitiendo: {bloques} bloques "
                  f"(~{bloques * 16} ms, pico {pico:.4f}) | {estado_nube}")
        except Exception:
            pass

    def _renovar_atencion(self, motivo: str = "interacción"):
        """Alarga la ventana de escucha porque hubo interacción real."""
        if self.atencion:
            try:
                self.atencion.renovar(motivo)
            except Exception:
                pass

    def _despertar(self, motivo: str = "aviso"):
        """Saca a VIERNES del reposo (palabra clave, recordatorios, atajo, texto).

        Además de abrir la ventana de atención, limpia `_stop_requested`. Si venía
        de una interrupción anterior, ese flag hace que se descarte el audio de la
        respuesta y VIERNES se despertaría mudo: ejecutaría la orden pero sin voz.
        """
        if not self.atencion:
            return
        try:
            self._stop_requested.clear()
        except Exception:
            pass
        try:
            self.atencion.activar(motivo)
        except Exception:
            pass

    def _entrar_en_reposo(self) -> str:
        """Reposo profundo de verdad: se silencia todo lo que hace ruido de fondo.

        El modo suspensión anterior solo cortaba el envío de audio; el guardián
        de pantalla seguía analizando, las sugerencias seguían llegando y la
        consola quedaba abierta. Ahora se apaga todo eso y se deja únicamente el
        detector local de la palabra clave, que es lo que permite volver.
        """
        apagado = []

        if self.atencion:
            self.atencion.dormir("orden del usuario")

        # 1) Guardián de visión ambiental: es el que más molesta en reposo.
        try:
            if vision_guardian:
                vision_guardian(parameters={"action": "stop"}, player=self.ui)
                apagado.append("guardián de pantalla")
        except Exception as e:
            print(f"[REPOSO] No se pudo detener el guardián: {e}")

        # 2) Consola de operaciones: si quedó abierta, se cierra.
        try:
            from actions.terminal_agent import cerrar_consola
            cerrar_consola()
            apagado.append("consola de operaciones")
        except Exception:
            pass

        # 3) Cancelar la vigilancia de respuesta: en reposo no hay que empujar al
        #    modelo para que conteste.
        try:
            self._cancelar_vigilancia()
        except Exception:
            pass

        # 3b) Silenciar la respuesta de ESTE turno. Entrar en reposo es mudo: el
        #    usuario pidió silencio, así que anunciarlo hablando ("de acuerdo,
        #    señor, avisame si necesitás algo") es justo lo contrario de lo que
        #    pidió. Las instrucciones del prompt piden callarse, pero el modelo
        #    igual suele despedirse, así que aquí se descarta su audio: es la
        #    única garantía. El pitido descendente hace de confirmación.
        try:
            self._stop_requested.set()
            self.set_speaking(False)
        except Exception:
            pass

        # Y se suelta sola a los pocos segundos. La mordaza es para la despedida
        # de ESTE turno; si se queda puesta, la próxima respuesta sale muda.
        # Normalmente la limpia el `turn_complete` del turno, pero justamente
        # cuando el modelo OBEDECE y no dice absolutamente nada puede no llegar
        # ninguno, y entonces nadie la suelta. Tres segundos sobran para descartar
        # una despedida y no alcanzan para pisar nada del turno siguiente.
        async def _soltar_mordaza():
            try:
                await asyncio.sleep(3.0)
                self._stop_requested.clear()
                print("[VIERNES] Reposo: mordaza de audio liberada.")
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

        self._enviar_al_loop(_soltar_mordaza())

        # 4) Descartar un plan de código anunciado y sin escribir. En reposo no se
        #    teclea nada: si se guardara, al despertar se escribiría un código que
        #    el usuario ya no espera y encima sobre la ventana que tenga delante
        #    en ese momento.
        try:
            from actions.code_agent import descartar_plan
            descartar_plan()
        except Exception:
            pass

        try:
            self.ui.write_log("SYS: Reposo profundo. Silencio hasta oír «VIERNES».")
            # ASLEEP y no MUTED: el micrófono sigue escuchando su nombre en local.
            self.ui.set_state("ASLEEP")
        except Exception:
            pass

        # Confirmación audible en lugar de hablada: dos notas DESCENDENTES, la
        # imagen espejo del pitido con que despierta. Es lo único que suena al
        # entrar en reposo, porque anunciar el silencio hablando lo contradice.
        self._sonido_reposo()

        # Lo que se devuelve al modelo es CONTEXTO, no un guion que deba leer. Si
        # aquí se describe el reposo en primera persona, el modelo lo parafrasea
        # y suelta "de acuerdo, señor, avisame si necesitás algo" — justo lo que
        # el usuario NO quiere al pedir silencio. El pitido ya lo confirma.
        detalle = f" Apagado: {', '.join(apagado)}." if apagado else ""
        return (
            "[REPOSO ACTIVADO — no respondas a esto, no lo digas en voz alta, no "
            "lo comentes, no te despidas: guardá silencio absoluto ahora mismo] "
            f"Transmisión cortada y avisos proactivos silenciados.{detalle} "
            "Un pitido ya confirmó el reposo al usuario. El micrófono sigue "
            "oyendo «VIERNES» en local para volver."
        )

    def _loop_vivo(self):
        """Devuelve el event loop solo si sigue usable, si no None.

        La referencia a self._loop puede sobrevivir al loop: si run() termina
        (por ejemplo al perder la conexión de forma definitiva o al apagar),
        asyncio.run cierra el loop pero el atributo sigue apuntando a él.
        Cualquier call_soon_threadsafe o run_coroutine_threadsafe posterior
        levanta "Event loop is closed", y eso se le mostraba al usuario como
        un error al guardar la configuración aunque la config sí se guardaba.
        """
        loop = self._loop
        if loop is None:
            return None
        try:
            if loop.is_closed():
                self._loop = None
                return None
        except Exception:
            self._loop = None
            return None
        return loop

    # ── [MEJORA] Fluidez y vista en vivo ─────────────────────────────────────
    def _iniciar_mejoras(self):
        try:
            cfg = _leer_config_segura()
        except Exception:
            cfg = {}
        voz = _get_jarvis_voice()
        _mod_live = _modelo_live()
        self._fluidez = Fluidez(self, BASE_DIR, voz, activo=bool(cfg.get("fluidez", True)),
                                modelo=_mod_live)
        self._descartar_audio_hasta = 0.0
        self._vision = VisionEnVivo(self._enviar_imagen_vivo, avisar=lambda m: print(m),
                                    al_cambio_grande=self._vision_cambio_grande,
                                    previa=self._vision_previa,   # [MEJORA] ventanita
                                    ignorar=self._jarvis_en_primer_plano)
        try:
            self.ui.on_vista_cerrar = self._vision_cerrada_por_usuario
        except Exception:
            pass
        self._ultimo_empujon_profesor = 0.0
        try:
            from config.api_pool import get_keys
            _grabar_frases_espera(BASE_DIR, voz, get_keys("gemini"), al_terminar=self._fluidez.cargar,
                                  modelo_live=_mod_live)
        except Exception as e:
            print(f"[FLUIDEZ] No se programó la grabación de frases: {e}")

    def _fijar_modelo(self) -> str:
        """Decide el modelo UNA vez por conexión (no leer la config en cada envío de audio)."""
        self._modelo_actual = _modelo_live()
        print(f"[VIERNES] Modelo de voz: {self._modelo_actual}")
        return self._modelo_actual

    def _vision_previa(self, tipo, modo, profesor, b64):
        """[MEJORA] Lleva la vista en vivo a la ventanita flotante de la interfaz."""
        if tipo == "mostrar":
            # Se puede quitar con "ventanita_vista": false en la configuración.
            self._previa_off = not bool(_leer_config_segura().get("ventanita_vista", True))
            if not self._previa_off:
                self.ui.vista_previa_mostrar(modo, profesor)
        elif tipo == "frame":
            if not getattr(self, "_previa_off", False):
                self.ui.vista_previa_frame(b64, modo, profesor)
        else:
            self.ui.vista_previa_ocultar()

    async def _vista_como_turno(self, pregunta):
        """[FIX CÁMARA] Manda la foto actual como mensaje (imagen + texto) cuando VIERNES está
        libre: sin herramientas en curso y sin estar hablando. Con pregunta, VIERNES la contesta;
        sin pregunta, queda como contexto y no dice nada más."""
        try:
            if not pregunta:
                # [AUDITORÍA] Sin pregunta ya NO se manda un mensaje: llegaba justo
                # cuando el modelo contestaba a la herramienta y el servidor cortaba
                # esa respuesta. La imagen va por el canal en vivo en cuanto hay hueco.
                self._vision.pedir_fresca()
                return
            await asyncio.sleep(0.6)   # que empiece su «Déjeme ver, señor»
            fin = time.monotonic() + 12.0
            foto, libres = None, 0
            while time.monotonic() < fin:
                await asyncio.sleep(0.2)
                if not self._vision.modo:
                    return
                foto = self._vision.foto_actual()
                # Libre DE VERDAD: ni hablando, ni pensando, ni con herramientas.
                libres = libres + 1 if self._libre_para_hablar() else 0
                if foto and libres >= 2:
                    break
            if not foto or not self.session:
                print("[VISION] no llegó imagen a tiempo para el mensaje")
                return
            que = "cámara" if self._vision.modo == "camara" else "pantalla"
            if pregunta:
                texto = (f"(Imagen actual de la {que} del usuario.) Responde ahora, en voz alta y breve, "
                         f"mirándola: {pregunta}")
            else:
                texto = (f"(Imagen actual de la {que} del usuario, para que la tengas presente. "
                         "No la describas ni digas nada ahora.)")
            await self.session.send_client_content(
                turns={"role": "user", "parts": [
                    {"inline_data": {"mime_type": "image/jpeg", "data": foto}},
                    {"text": texto}]},
                turn_complete=bool(pregunta))
            print(f"[VISION] foto enviada como mensaje ({len(foto)//1024} KB, pregunta={'sí' if pregunta else 'no'})")
        except Exception as e:
            print(f"[VISION] no pude mandar la foto como mensaje: {e}")

    def _vision_cerrada_por_usuario(self):
        """[AUDITORÍA] La X de la ventanita: se apaga y se le avisa al modelo para que no
        siga diciendo que ve la pantalla."""
        if not self._vision.modo:
            return
        self._vision.apagar()
        try:
            if self._loop_vivo() and self.session:
                # turn_complete=False: queda como contexto, VIERNES no contesta a la nota
                self._enviar_al_loop(self.session.send_client_content(
                    turns={"parts": [{"text": "(Nota del sistema: el usuario cerró la vista en vivo; "
                                              "ya NO ves su pantalla ni su cámara.)"}]},
                    turn_complete=False))
        except Exception:
            pass

    def _vision_cambio_grande(self):
        """[MEJORA] Modo profesor: la pantalla cambió claramente (hizo el paso, abrió algo, salió
        un error). Si VIERNES está callado y el usuario no está hablando, se le pide que mire y
        comente, como un profesor que está pendiente. Máximo cada 10 s para no ser cansón."""
        ahora = time.monotonic()
        # [AUDITORÍA] Cada 20 s como mucho (antes 10), solo con el modelo totalmente
        # libre y nunca por cambios de la propia ventana de VIERNES: su esfera animada
        # "cambiaba la pantalla" sin parar y esto le metía un turno nuevo cada 10 s,
        # cortando sus propias respuestas en cadena.
        if ahora - self._ultimo_empujon_profesor < 20.0:
            return
        if self.ui.muted or not self._libre_para_hablar() or self._jarvis_en_primer_plano():
            return
        self._ultimo_empujon_profesor = ahora
        self._inject_text(
            "(Nota del sistema: la pantalla del usuario acaba de cambiar. Mírala: si completó el paso, "
            "felicítalo en pocas palabras y dale el siguiente; si ves un error o un aviso, díselo; "
            "si no hay nada útil que decir, responde solo con una palabra breve como «Bien». "
            "No menciones esta nota.)"
        )

    def _modelo_generando(self) -> bool:
        """¿El modelo está pensando, hablando o debe una respuesta?

        [AUDITORÍA] Es LA causa de la lentitud con la vista en vivo: cualquier
        `send_client_content` que llega mientras el modelo compone su respuesta
        hace que el servidor la CANCELE ("El servidor interrumpió el turno") y
        empiece otra. Antes solo se miraba `_is_speaking`, que está en False
        justo en el hueco en que el modelo piensa (tras callar el usuario o tras
        devolver una herramienta), que es cuando más daño hace meterle algo.
        """
        ahora = time.monotonic()
        if self._is_speaking or int(getattr(self, "_herramientas_activas", 0) or 0) > 0:
            return True
        q = getattr(self, "audio_in_queue", None)
        if q is not None and not q.empty():
            return True
        vig = getattr(self, "_tarea_vigilancia", None)
        if vig is not None and not vig.done():
            return True          # tras una herramienta: el modelo está redactando
        tf = getattr(self, "_t_fin_habla", None)
        if tf is not None and 0.0 <= ahora - tf < 12.0:
            return True          # el usuario habló y aún no llega la respuesta
        if ahora - float(getattr(self, "_ultimo_audio_recibido", 0.0) or 0.0) < 0.8:
            return True
        return False

    def _libre_para_hablar(self) -> bool:
        """Se le puede mandar un turno nuevo al modelo sin cortar nada."""
        if self._modelo_generando():
            return False
        return time.monotonic() - float(getattr(self, "_ultima_voz_usuario", 0.0) or 0.0) > 2.5

    def _jarvis_en_primer_plano(self) -> bool:
        """La ventana activa es la propia de VIERNES (su esfera animada)."""
        try:
            return _titulo_ventana(_ct_user32().GetForegroundWindow()).upper().startswith("VIERNES")
        except Exception:
            return False

    def _usar_vista_en_vivo(self) -> bool:
        """True salvo que la config pida la visión clásica ("screen_vision_clasico": true)."""
        try:
            return not bool(_leer_config_segura().get("screen_vision_clasico", False))
        except Exception:
            return True

    def _interrumpir_por_voz(self):
        """[MEJORA] El usuario habló encima de VIERNES: se calla YA y lo escucha."""
        print("[VIERNES] Interrupción por voz: corto la respuesta y escucho.")
        _mv.registrar("barge_local")
        # [AUDITORÍA] La respuesta vieja solo se descarta si el servidor la sigue
        # MANDANDO (turno abierto). Con gemini-3.8 el audio llega mucho más rápido de
        # lo que suena: casi siempre el turno ya está cerrado cuando el usuario
        # interrumpe, y descartar "hasta 8 s" tiraba también la respuesta NUEVA a lo
        # que el usuario acababa de pedir: VIERNES se callaba y no contestaba. Si el
        # turno sigue abierto, interrupted/turn_complete liberan el descarte.
        if getattr(self, "_turno_abierto", False):
            self._descartar_audio_hasta = time.monotonic() + 8.0
        else:
            self._descartar_audio_hasta = 0.0
        # Marca para las frases de espera (no rellenar tras una interrupción).
        self._ultima_interrupcion = time.monotonic()
        # [AUDITORÍA] PAUSA, no borrado. El detector local se equivoca a veces (eco,
        # un ruido): antes cada falsa alarma tiraba la respuesta entera y VIERNES "se
        # cortaba a media conversación". Ahora el reproductor se detiene y se abre el
        # micrófono; la respuesta queda guardada. Si el servidor confirma que el
        # usuario habla (transcripción o `interrupted`), se descarta; si en 1,2 s no
        # confirma nada, era una falsa alarma y VIERNES sigue donde iba.
        self._descartar_audio_hasta = 0.0
        self._barge_pendiente = time.monotonic()
        # 0,3 s = latencia del parlante (0,2 s medidos) + margen. Más tiempo se comía
        # el comienzo de lo que el usuario pedía ("mejor revisa mi correo").
        self._mic_abre_en = time.monotonic() + 0.3
        with self._speaking_lock:
            self._is_speaking = False
        self._fin_habla_t = 0.0
        try:
            self.ui.set_state(self._estado_reposo())
        except Exception:
            pass

    def _confirmar_interrupcion(self):
        """El servidor confirmó que el usuario habla encima: ahora sí se descarta.
        Debe llamarse desde el loop de asyncio."""
        _bp0 = getattr(self, "_barge_pendiente", 0.0)
        if not _bp0:
            return
        self._barge_pendiente = 0.0
        _mv.registrar("barge_confirmado", seg=time.monotonic() - _bp0)
        print("[VIERNES] Interrupción confirmada por el servidor: descarto lo que quedaba.")
        if getattr(self, "_turno_abierto", False):
            self._descartar_audio_hasta = time.monotonic() + 8.0
        self._fin_habla_t = 0.0
        loop = None

        def _en_loop():
            try:
                self._cancelar_lectura("VOZ")
            except Exception:
                pass
            # [AUDITORÍA] Interrumpir es pasar a otra cosa: se cierra la
            # presentación de noticias (antes quedaba abierta, porque el flag de
            # "hablando" ya estaba en False y set_speaking no veía la transición),
            # se cancela el empujón pendiente y cualquier frase de espera.
            try:
                self.ui.noticias_show_fin()
            except Exception:
                pass
            try:
                self._cancelar_vigilancia()
                self._fluidez.cancelar_espera()
                _tf = getattr(self._fluidez, "_tarea", None)
                if _tf is not None and not _tf.done():
                    _tf.cancel()
            except Exception:
                pass
            try:
                self.ui.clear_jarvis_response()
            except Exception:
                pass
            if self.audio_in_queue:
                while not self.audio_in_queue.empty():
                    try:
                        self.audio_in_queue.get_nowait()
                    except Exception:
                        break
            self._fin_audio_real = 0.0
            eco = getattr(self, "_eco", None)
            if eco is not None:
                eco.cortar_cola()
            self.set_speaking(False)
            self._fin_habla_t = 0.0
        try:
            if loop is not None and loop.is_running():
                loop.call_soon_threadsafe(_en_loop)
            else:
                _en_loop()
        except Exception:
            _en_loop()

    def _foto_estado(self) -> dict:
        """[ESTABILIDAD] Banderas internas en este instante, para saber POR QUÉ hubo
        silencio (se guarda en las métricas junto al evento)."""
        ahora = time.monotonic()
        def _edad(v):
            v = float(v or 0.0)
            return round(ahora - v, 1) if v else None
        try:
            return {
                "hablando": bool(self._is_speaking),
                "turno_abierto": bool(getattr(self, "_turno_abierto", False)),
                "hubo_respuesta": bool(self._hubo_respuesta),
                "herramientas": int(getattr(self, "_herramientas_activas", 0) or 0),
                "cola_audio": (self.audio_in_queue.qsize() if self.audio_in_queue is not None else None),
                "barge_pendiente": bool(getattr(self, "_barge_pendiente", 0.0)),
                "parar_activo": bool(self._stop_requested.is_set()),
                "descartando": bool(time.monotonic() < getattr(self, "_descartar_audio_hasta", 0.0)),
                "s_desde_audio": _edad(getattr(self, "_ultimo_audio_recibido", 0.0)),
                "s_desde_voz_usuario": _edad(getattr(self, "_ultima_voz_usuario", 0.0)),
                "vigilando": bool(getattr(self, "_tarea_vigilancia", None) is not None
                                  and not self._tarea_vigilancia.done()),
                "mic_mudo": bool(getattr(self.ui, "muted", False)),
            }
        except Exception as e:
            return {"error": str(e)}

    async def _vigia_estancado(self):
        """[ESTABILIDAD] Detecta el turno que se corta A MEDIAS: el modelo dijo
        «Entendido, jefe. Lamento…» y no volvió a emitir nada (medido: ~40 s hasta que
        el usuario volvía a hablar). Los demás vigilantes no lo ven porque ya hubo
        respuesta. Primero un empujón a los 6 s; si sigue igual a los 14 s, se reconecta."""
        ref_audio, paso = None, 0
        try:
            while True:
                await asyncio.sleep(1.0)
                ultimo = float(getattr(self, "_ultimo_audio_recibido", 0.0) or 0.0)
                if ultimo != ref_audio:
                    ref_audio, paso = ultimo, 0
                if not (getattr(self, "_turno_abierto", False) and self.session and ultimo):
                    paso = 0
                    continue
                ahora = time.monotonic()
                if (self._is_speaking or self._sigue_sonando()
                        or int(getattr(self, "_herramientas_activas", 0) or 0) > 0
                        or self._stop_requested.is_set()
                        or (self.audio_in_queue is not None and not self.audio_in_queue.empty())
                        or getattr(self, "_barge_pendiente", 0.0)
                        # Tras una interrupción del usuario el silencio es el correcto: empujar
                        # aquí hacía que VIERNES volviera a hablar justo después de callarlo.
                        or time.monotonic() < getattr(self, "_descartar_audio_hasta", 0.0)
                        or ahora - float(getattr(self, "_ultima_interrupcion", 0.0) or 0.0) < 25.0
                        or (getattr(self, "_tarea_vigilancia", None) is not None
                            and not self._tarea_vigilancia.done())):
                    continue
                inactivo = ahora - max(ultimo, float(getattr(self, "_ultima_voz_usuario", 0.0) or 0.0))
                if paso == 0 and inactivo >= 10.0:
                    paso = 1
                    print("[VIERNES] ⚠ Turno cortado a medias: empujo al modelo.")
                    _mv.registrar("estancado", paso="empujon", **self._foto_estado())
                    try:
                        await self.session.send_client_content(
                            turns={"parts": [{"text": (
                                "[SISTEMA] Te quedaste a mitad de la respuesta. Termina la idea en "
                                "una frase corta, sin repetir lo que ya dijiste y sin mencionar este aviso.")}]},
                            turn_complete=True)
                    except Exception as _e:
                        print(f"[VIERNES] No pude empujar el turno cortado: {_e}")
                elif paso == 1 and inactivo >= 18.0:
                    paso = 2
                    print("[VIERNES] ⚠ Sigue sin hablar tras el empujón: reconecto.")
                    _mv.registrar("estancado", paso="reconexion", **self._foto_estado())
                    self._reconectar_por_mudez()
        except asyncio.CancelledError:
            pass

    def _reconectar_por_mudez(self, pregunta: str | None = None):
        """[ESTABILIDAD] La sesión dejó de contestar: se reconecta en caliente.

        La primera vez se conserva el handle de reanudación (sigue la conversación). Si
        vuelve a pasar en 5 minutos, el propio estado de la sesión es el problema y se
        arranca limpia. Además se pausan las imágenes de la vista en vivo 30 s."""
        ahora = time.monotonic()
        if ahora - getattr(self, "_t_ult_reconex_mudez", 0.0) < 300.0:
            self._resume_handle = None
            # Segunda mudez en 5 min: puede ser la cuota o la demanda de ESTA llave.
            # Se pasa a la siguiente del pool (si solo hay una, no cambia nada).
            try:
                _rotate_api_key("mudez repetida")
                _mv.registrar("rotacion_llave", motivo="mudez_repetida")
                print("[VIERNES] Cambio a la siguiente llave de Gemini del pool.")
            except Exception:
                pass
        self._t_ult_reconex_mudez = ahora
        self._mudos_seguidos = 0
        self._pregunta_pendiente = pregunta
        self._vision_pausada_hasta = ahora + 30.0
        _mv.registrar("reconexion_mudez", handle=bool(self._resume_handle))
        print("[VIERNES] ⚠ La sesión dejó de contestar: reconecto.")
        if self._reconnect_event:
            self._reconnect_event.set()

    def _enviar_imagen_vivo(self, datos: bytes, mime: str):
        """Llamado desde el hilo de la cámara/pantalla: mete la imagen en la cola de envío."""
        if time.monotonic() < float(getattr(self, "_vision_pausada_hasta", 0.0) or 0.0):
            return
        loop, cola = getattr(self, "_loop", None), getattr(self, "out_queue", None)
        if loop is None or cola is None or getattr(self, "session", None) is None:
            return
        # [FIX CÁMARA] Imágenes en medio de una herramienta o mientras VIERNES habla lo dejaban
        # mudo o lo cortaban. En esos momentos se saltan (la siguiente llega al quedar libre).
        # [AUDITORÍA] Tampoco mientras PIENSA la respuesta: además de poder cortarla, cada
        # imagen son cientos de tokens que el modelo tiene que procesar antes de contestar.
        # Mientras el usuario habla sí pasan (es cuando la imagen de "ahora" sirve).
        usuario_hablando = time.monotonic() - float(getattr(self, "_ultima_voz_usuario", 0.0) or 0.0) < 1.5
        if self._is_speaking or int(getattr(self, "_herramientas_activas", 0) or 0) > 0:
            return
        if not usuario_hablando and self._modelo_generando():
            return

        def _meter():
            try:
                if cola.full():
                    print("[VISION] cola llena: salto una imagen")
                    return  # la voz tiene prioridad: si la cola está llena, se salta esta imagen
                cola.put_nowait({"data": datos, "mime_type": mime})
                self._imgs_enviadas = getattr(self, "_imgs_enviadas", 0) + 1
                if self._imgs_enviadas <= 3 or self._imgs_enviadas % 20 == 0:
                    print(f"[VISION] imagen #{self._imgs_enviadas} enviada a VIERNES ({len(datos)//1024} KB)")
            except Exception:
                pass
        try:
            loop.call_soon_threadsafe(_meter)
        except Exception:
            pass

    def _inject_text(self, text: str):
        """Thread-safe injection of a text message into the current live session."""
        if self._loop_vivo() and self.session and not self._is_speaking:
            self._enviar_al_loop(
                self.session.send_client_content(
                    turns={"parts": [{"text": text}]},
                    turn_complete=True
                )
            )

    def _inject_priority(self, text: str):
        """Inyección PRIORITARIA para recordatorios/alarmas.

        Corta lo que VIERNES esté haciendo (habla en curso), lo despierta si está
        en suspensión y fuerza el mensaje aunque esté hablando. Así la alarma o
        recordatorio siempre tiene prioridad sobre cualquier otra respuesta.
        """
        if not (self._loop_vivo() and self.session):
            return
        try:
            # Una alarma o recordatorio con hora fijada SÍ rompe el reposo: el
            # usuario los pidió expresamente. Lo que se calla en reposo son los
            # avisos que VIERNES decide por su cuenta (guardián, sugerencias).
            self._despertar("aviso prioritario")
        except Exception:
            pass

        async def _do():
            try:
                # 0) Un aviso prioritario (alarma, recordatorio) manda sobre la
                #    lectura larga: si no, al acabar el aviso VIERNES retomaba el
                #    tramo siguiente de algo que ya nadie estaba escuchando.
                self._cancelar_lectura("aviso prioritario")
                # 1) Si está hablando, cortar la respuesta/audio en curso.
                if self._is_speaking:
                    self._stop_requested.set()
                    await self._drain_audio_queue()
                    await asyncio.sleep(0.15)  # breve respiro tras el corte
                # 2) Resetear estado para que la nueva respuesta se reciba y suene.
                #    Si _stop_requested quedó activado (mute/stop anterior),
                #    _receive_audio descartaría el audio -> acción SIN voz.
                self._stop_requested.clear()
                self.set_speaking(False)
                if self._turn_done_event:
                    self._turn_done_event.clear()
                # 3) Enviar el aviso y pedir respuesta inmediata.
                print("[VIERNES] _inject_priority: enviando aviso a la sesión...")
                await self.session.send_client_content(
                    turns={"parts": [{"text": text}]},
                    turn_complete=True,
                )
                print("[VIERNES] _inject_priority: aviso enviado.")
            except Exception as _e:
                print(f"[VIERNES] _inject_priority error: {_e}")
                import traceback as _tb
                _tb.print_exc()

        self._enviar_al_loop(_do())

    def _enviar_al_loop(self, coro):
        """Programa una coroutine en el loop de VIERNES de forma segura.

        Devuelve el Future o None si el loop ya no está disponible. Cierra la
        coroutine cuando no se puede programar, para no dejar un warning de
        "coroutine was never awaited".
        """
        loop = self._loop_vivo()
        if loop is None:
            try:
                coro.close()
            except Exception:
                pass
            return None
        try:
            return asyncio.run_coroutine_threadsafe(coro, loop)
        except RuntimeError as e:
            print(f"[VIERNES] Loop no disponible: {e}")
            try:
                coro.close()
            except Exception:
                pass
            return None

    async def _refresh_time_context(self):
        """Mantiene actualizada la hora/saludo de VIERNES en sesiones largas.

        El contexto de tiempo se fija al conectar; si la sesión dura horas (p.ej.
        desde la noche hasta la tarde), el saludo quedaría obsoleto. Cada 2
        minutos se comprueba y, solo si cambió la hora, la franja del saludo o la
        fecha, se inyecta un aviso silencioso para que VIERNES siga saludando bien
        sin interrumpir la conversación.

        El aviso lleva un marcador entre corchetes para que el modelo lo reconozca
        como interno, pero ese nombre NO se menciona en el prompt: cuando se le
        explicaba, empezaba a recitarlo en voz alta.
        """
        from datetime import datetime as _dt

        ultimo = _saludo_por_hora(_dt.now().hour)
        ultima_hora = _dt.now().hour
        ultima_fecha = _dt.now().date()
        while True:
            # Cada 2 minutos y no cada 5. El prompt ahora le dice al modelo que
            # se fíe de esta hora para saludar en vez de llamar a
            # `hora_del_sistema`, así que el dato tiene que estar realmente
            # fresco: con 5 minutos se podía cruzar el cambio de franja (18:59 ->
            # 19:00) y seguir saludando "buenas tardes" un rato largo.
            await asyncio.sleep(120)
            try:
                if self._is_speaking or not self.session:
                    continue
                now = _dt.now().astimezone()
                actual = _saludo_por_hora(now.hour)
                # Se avisa al cambiar de franja (para el saludo) y también al
                # cambiar de hora: así el dato de la sesión no queda viejo si
                # la conversación dura mucho.
                # También al cambiar la FECHA: una sesión que cruza la medianoche
                # se quedaba con el día de ayer, y ahora que el modelo se fía de
                # este dato para saludar, eso sí importa.
                if (actual != ultimo or now.hour != ultima_hora
                        or now.date() != ultima_fecha):
                    ultimo = actual
                    ultima_hora = now.hour
                    ultima_fecha = now.date()
                    hora_txt = now.strftime("%I:%M %p").lstrip("0")
                    fecha_txt = (f"{_DIAS_ES[now.weekday()]} {now.day} de "
                                 f"{_MESES_ES[now.month - 1]} de {now.year}")
                    # El saludo va como dato de franja, no como texto a repetir:
                    # si VIERNES habla en otro idioma, copiarlo literal lo hacía
                    # volver al español a mitad de conversación.
                    _es = _get_idioma() == IDIOMA_DEFAULT
                    _nota = ("" if _es else
                             " El saludo está en español porque es un dato "
                             "interno: usá su equivalente en tu idioma de "
                             "respuesta, no lo copies literal.")
                    await self.session.send_client_content(
                        turns={"parts": [{"text": (
                            f"[TIME UPDATE] Ahora son las {hora_txt} de HOY, {fecha_txt}, y el "
                            f"saludo correcto pasa a ser '{actual}'. Este es el dato bueno: "
                            f"usalo para saludar sin llamar a ninguna herramienta. Decí siempre "
                            f"la hora en formato 12 horas con am/pm, nunca en 24 horas.{_nota} "
                            f"No comentes esto; solo tenlo en cuenta para tus próximas respuestas."
                        )}]},
                        turn_complete=False,
                    )
            except Exception:
                pass

    def _apply_config(self, cfg: dict):
        """Called from UI thread when user saves settings. Triggers session reconnect."""
        global _cached_api_key
        _cached_api_key = None  # Invalidate cached key so new one is loaded on reconnect
        print("[VIERNES] Config actualizada - reconectando sesión...")
        self.ui.write_log("SYS: Aplicando nueva configuración...")
        # Los ajustes de escucha continua se aplican en caliente: no hace falta
        # esperar a la reconexión para cambiar la duración de la ventana.
        if self.atencion:
            try:
                self.atencion.aplicar_config(cfg or _leer_config_segura())
            except Exception as e:
                print(f"[VIERNES] No se pudo recargar la atención: {e}")
        # Despertar el bucle de reconexión. Si el loop ya murió, no es un
        # error del guardado: la config quedó escrita igual. Solo lo avisamos
        # por consola en vez de propagar la excepción a la UI.
        loop = self._loop_vivo()
        if self._reconnect_event and loop:
            try:
                loop.call_soon_threadsafe(self._reconnect_event.set)
            except RuntimeError as e:
                print(f"[VIERNES] No se pudo disparar la reconexión: {e}")

    async def _latido_cuelgue(self):
        """[ESTABILIDAD] Late cada segundo desde el bucle de voz. Si el bucle se
        bloquea más de 10 s, se escribe la pila de todos los hilos (ver metricas_voz.latido)."""
        try:
            while True:
                _mv.latido(10.0)
                await asyncio.sleep(1.0)
        except asyncio.CancelledError:
            pass

    async def _watch_reconnect(self):
        """Task that triggers a graceful reconnect when config changes."""
        if self._reconnect_event:
            await self._reconnect_event.wait()
            raise RuntimeError("Config changed  reconnect requested")

    def _programar_reconexion_ordenada(self, espera_max: float = 6.0):
        """Reconecta en el primer hueco de silencio, no en medio de una frase.

        Lo usa el aviso `GoAway`: la nube dice que va a cerrar la sesión, así que
        conviene adelantarse y reconectar nosotros. Pero hacerlo al instante
        cortaría la voz a media palabra, que es el síntoma que se quiere evitar;
        se espera a que termine de hablar, con un tope por si la sesión se cierra
        antes.
        """
        loop = self._loop_vivo()
        if loop is None or self._reconnect_event is None:
            return
        if getattr(self, "_tarea_goaway", None) is not None:
            t = self._tarea_goaway
            if t is not None and not t.done():
                return

        async def _esperar_hueco():
            try:
                limite = time.monotonic() + espera_max
                while time.monotonic() < limite:
                    sin_audio = (self.audio_in_queue is None
                                 or self.audio_in_queue.empty())
                    if not self._is_speaking and sin_audio:
                        break
                    await asyncio.sleep(0.1)
                # El handle de reanudación se conserva a propósito: es lo que hace
                # que la sesión nueva siga esta conversación.
                if self._reconnect_event:
                    self._reconnect_event.set()
            except asyncio.CancelledError:
                pass
            except Exception as e:
                print(f"[VIERNES] reconexión ordenada falló: {e}")

        try:
            self._tarea_goaway = loop.create_task(_esperar_hueco())
        except Exception as e:
            print(f"[VIERNES] no pude programar la reconexión ordenada: {e}")
            self._tarea_goaway = None

    def _on_text_command(self, text: str):
        # Si todavía no hay API key de Gemini, no hay sesión activa. En vez de
        # ignorar el mensaje en silencio, avisamos al usuario en el chat.
        if not self._loop_vivo() or not self.session:
            if not _get_api_key():
                # Aviso accionable: en vez de explicarle al usuario dónde buscar
                # la opción, se le da el botón que abre el gestor de keys.
                try:
                    self.ui.add_api_key_notice("gemini")
                except Exception:
                    pass
                return
            # Hay clave, pero la sesión está caída o reconectando. El mensaje NO
            # se tira: se guarda y sale en cuanto vuelva la conexión. Este camino
            # es el que hacía que el chat pareciera ir "a veces muy mal": se
            # escribía y no pasaba absolutamente nada, sin ningún aviso.
            if text and not text.startswith("[AUDIO_FILE]"):
                self._pendientes_texto.append(text)
                try:
                    self.ui.set_chat_phase("Reconectando, lo envío enseguida")
                except Exception:
                    pass
            return

        # Audio file: process with Gemini Vision (not the realtime audio session)
        if text.startswith("[AUDIO_FILE]"):
            m = re.search(r'path=([^\s|]+)', text)
            if m:
                self._enviar_al_loop(self._process_audio_file(m.group(1)))
            return

        # Escribir en el chat es interacción directa: despierta a VIERNES del
        # reposo y abre la ventana de atención, igual que llamarlo por su nombre.
        self._despertar("mensaje escrito")
        # Lo escrito también enseña. Por el chat no llega `input_transcription`,
        # así que sin guardarlo aquí todo lo que se teclea no aprendería nada.
        self._ultima_frase_escrita = text
        # Una orden nueva manda sobre la lectura en curso.
        self._cancelar_lectura("mensaje escrito")

        # Check phrase triggers  if one fires, don't also send to Gemini
        if self._fire_phrase_triggers(text):
            return

        # Save user text message to conversation
        if not self._active_conv_id:
            conv = create_conversation(mode="chat")
            self._active_conv_id = conv["id"]
        # En segundo plano: guardar en disco antes de enviar retrasaba el envío
        # del mensaje al modelo sin ninguna necesidad.
        add_message_bg(self._active_conv_id, "user", text)

        self._enviar_al_loop(
            self.session.send_client_content(
                turns={"parts": [{"text": text}]},
                turn_complete=True
            )
        )
        # Mensaje enviado: a partir de aquí VIERNES está procesando. Por escrito no
        # hay transcripción de entrada que dispare la cuenta atrás, así que se
        # marca directo: el propio envío ya es la señal de "terminé". Se apaga en
        # cuanto llega la respuesta (_cancelar_procesando).
        self._hubo_respuesta = False
        self.ui.set_state("THINKING")

    async def _process_audio_file(self, path: str):
        """Transcribe and analyze an audio file via Gemini (separate from realtime session)."""
        try:
            p = Path(path)
            if not p.exists():
                self.ui.write_log(f"Archivo no encontrado: {path}")
                return

            self.ui.set_state("THINKING")
            self.ui.write_log(f"Procesando audio: {p.name}")

            data = p.read_bytes()
            ext  = p.suffix.lower().lstrip(".")
            mime_map = {
                "mp3": "audio/mpeg", "wav": "audio/wav", "m4a": "audio/mp4",
                "ogg": "audio/ogg",  "flac": "audio/flac", "aac": "audio/aac",
                "wma": "audio/x-ms-wma", "opus": "audio/opus", "webm": "audio/webm",
            }
            mime = mime_map.get(ext, "audio/mpeg")

            loop = asyncio.get_event_loop()

            def _analyze():
                # Por core.gemini_client: aquí estaba fijo "gemini-2.0-flash",
                # que con la clave del usuario da 404, así que adjuntar un audio
                # al chat no funcionaba. Ahora se prueba la cadena de modelos
                # disponibles y se rota de clave si hace falta.
                from core.gemini_client import generar
                return generar(
                    f"El usuario adjuntó un archivo de audio: '{p.name}'.\n"
                    "1. Transcribí el contenido del audio.\n"
                    "2. Si es música, identificá la canción/artista si podés.\n"
                    "3. Describí brevemente qué contiene.\n"
                    "Respondé en español.",
                    imagen=data, mime=mime, para_vision=True,
                )

            result = await loop.run_in_executor(_TOOL_EXECUTOR, _analyze)
            self.ui.write_log(f"VIERNES: {result}")

            # Feed result back into the realtime session so VIERNES can speak it
            if self.session:
                await self.session.send_client_content(
                    turns={"parts": [{"text": f"[RESULTADO AUDIO '{p.name}']\n{result}"}]},
                    turn_complete=True
                )

        except Exception as e:
            traceback.print_exc()
            self.ui.write_log(f" Error procesando audio: {e}")
        finally:
            if not self.ui.muted:
                self.ui.set_state(self._estado_reposo())

    def _on_image_command(self, path: str, caption: str = ""):
        """Recibe la ruta de una imagen adjuntada en el chat y la manda a
        analizar con Gemini Vision (fuera de la sesión de audio en tiempo real)."""
        self._enviar_al_loop(self._process_image_file(path, caption))

    async def _process_image_file(self, path: str, caption: str = ""):
        """Analiza una imagen adjuntada en el chat con Gemini Vision y devuelve
        la respuesta al chat (y a la sesión para que VIERNES la pueda comentar)."""
        try:
            p = Path(path)
            if not p.exists():
                self.ui.write_log(f"Imagen no encontrada: {path}")
                return

            if not self.session:
                return

            self.ui.set_state("THINKING")
            self.ui.write_log(f"Analizando imagen: {p.name}")

            data = p.read_bytes()
            ext  = p.suffix.lower().lstrip(".")
            mime_map = {
                "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
                "webp": "image/webp", "gif": "image/gif", "bmp": "image/bmp",
            }
            mime = mime_map.get(ext, "image/png")

            # Guardar el mensaje del usuario en la conversación.
            if not self._active_conv_id:
                conv = create_conversation(mode="chat")
                self._active_conv_id = conv["id"]
            add_message(
                self._active_conv_id, "user",
                (caption.strip() or "[Imagen adjunta]")
            )

            pregunta = caption.strip() or (
                "Describí detalladamente esta imagen. Si contiene texto, transcribilo. "
                "Si es un diagrama, código o captura de pantalla, explicá qué muestra."
            )

            # La ruta va en el prompt a propósito: si la foto es un ejercicio,
            # VIERNES tiene que poder pasársela a `resolver_ejercicio`, que la
            # resuelve y escribe el desarrollo con las fórmulas renderizadas en
            # el chat. Dictar una resolución por voz dejaba en el chat la
            # transcripción del audio, ilegible.
            guia_imagen = (
                f"\n\n[RUTA DE LA IMAGEN EN DISCO: {p}]\n"
                "REGLA: si la imagen contiene un EJERCICIO, un problema, una ecuación, una "
                "tarea o un enunciado de matemáticas, física, química o estadística (aunque "
                "sean varios ejercicios), NO lo resuelvas hablando: llamá AHORA a la "
                "herramienta `resolver_ejercicio` pasando imagen=\"" + str(p) + "\" y, si "
                "podés leerlo, también el enunciado en `enunciado`. Esa herramienta escribe "
                "la resolución paso a paso en el chat con las fórmulas bien formateadas; vos "
                "después decís UNA frase con el resultado. "
                "Si NO es un ejercicio, respondé normalmente sobre la imagen."
            )

            # Enviar la imagen + la pregunta DIRECTAMENTE por la sesión en vivo
            # (mismo modelo que ya funciona para voz/texto). Así VIERNES responde
            # por su canal normal (voz + texto en el chat) y no dependemos de un
            # modelo aparte que puede tener la cuota agotada.
            await self.session.send_client_content(
                turns={"parts": [
                    {"text": (
                        "El usuario adjuntó una imagen en el chat. "
                        f"Instrucción: {pregunta}{guia_imagen}"
                    )},
                    {"inline_data": {"mime_type": mime, "data": data}},
                ]},
                turn_complete=True,
            )

        except Exception as e:
            traceback.print_exc()
            self.ui.write_log(f" Error procesando imagen: {e}")
            try:
                self.ui.add_chat_message(
                    f"Lo siento, {_tratamiento_principal()}. No pude procesar la imagen.",
                    role="asistente"
                )
            except Exception:
                pass
        finally:
            if not self.ui.muted:
                self.ui.set_state(self._estado_reposo())

    def _fire_phrase_triggers(self, user_text: str) -> bool:
        """Atajos locales por frase. True = ya se atendió y NO hay que mandarlo a Gemini.

        [AUDITORÍA] Antes cada rama registraba `result` SOLO cuando el módulo
        faltaba (o sea, con la variable sin definir): como `actions.accessibility`
        no existe, cualquier frase con «simplifica», «nueva rutina»… lanzaba
        NameError y el mensaje del usuario se perdía. Y las reglas por frase
        "se tragaban" el texto aunque su acción solo hiciera un print.
        Ahora: si el módulo no está, se devuelve False y el modelo lo atiende.
        """
        text_lower = (user_text or "").lower()

        def _ejecutar(fn, *args) -> bool:
            if not fn:
                return False
            try:
                r = fn(*args)
                if r:
                    self.ui.write_log(f" {str(r)[:300]}")
            except Exception as e:
                print(f"[VIERNES] Atajo de accesibilidad falló: {e}")
                return False
            return True

        def _resto(frases) -> str:
            for f in frases:
                i = text_lower.find(f)
                if i >= 0:
                    return user_text[i + len(f):].strip()
            return ""

        atajos = (
            (("activar seguimiento ocular", "iniciar eye tracking", "activar control ocular",
              "encender seguimiento de ojos"), eye_tracking, {"action": "start"}),
            (("detener seguimiento ocular", "apagar eye tracking", "desactivar control ocular"),
             eye_tracking, {"action": "stop"}),
            (("activar detector de movimientos", "iniciar movimiento", "activar micromovimientos",
              "encender control por cabeza"), micro_movement, {"action": "start"}),
            (("detener detector de movimientos", "apagar micromovimientos"),
             micro_movement, {"action": "stop"}),
            (("mis rutinas", "ver rutinas", "listar rutinas"), routine_gamify, {"action": "list"}),
        )
        for frases, fn, params in atajos:
            if fn and any(p in text_lower for p in frases):
                if _ejecutar(fn, params):
                    return True

        if task_simplify:
            tarea = _resto(("simplifica ", "simplificar ", "dividir en pasos "))
            if tarea and _ejecutar(task_simplify, tarea):
                return True
        if routine_gamify:
            nombre = _resto(("agregar rutina ", "nueva rutina "))
            if nombre and _ejecutar(routine_gamify, {"action": "add", "name": nombre}):
                return True
            nombre = _resto(("completar rutina ", "terminar rutina "))
            if nombre and _ejecutar(routine_gamify, {"action": "complete", "name": nombre}):
                return True

        # Automatizaciones por frase definidas por el usuario. Se registran, pero
        # el texto SIGUE yendo al modelo: el motor de reglas aún no ejecuta
        # acciones reales, y tragarse la frase dejaba al usuario sin respuesta.
        try:
            if check_phrase_triggers:
                for rule in check_phrase_triggers(user_text) or []:
                    self.ui.write_log(f" Automatización: {rule.get('name', '?')}")
                    if _rules_run_action:
                        threading.Thread(
                            target=_rules_run_action, args=(rule.get("action", {}),), daemon=True
                        ).start()
        except Exception as e:
            print(f"[VIERNES] phrase trigger error: {e}")

        return False

    def _buscar_imagen_widget(self, pregunta: str, completa: bool = False):
        """Busca la imagen de la entidad preguntada y la muestra.

        `completa` indica que la frase ya está entera (viene de los argumentos de
        una herramienta o del final del turno), así que no hay que esperar más
        texto antes de buscar.

        Va tanto al widget flotante como al chat de la ventana principal: antes
        se exigía que el widget estuviera visible, así que preguntando desde la
        ventana normal la imagen nunca aparecía.

        Se llama con la transcripción parcial (para que la foto llegue mientras
        VIERNES habla) y otra vez con la frase completa. La entidad ya resuelta no
        se vuelve a buscar en el mismo turno.
        """
        try:
            from actions.entity_image import (
                buscar_imagen, parece_pregunta_de_entidad, normalizar,
            )
            if not parece_pregunta_de_entidad(pregunta):
                return
            termino = normalizar(pregunta)
            if len(termino) < 3:
                return
            # Una transcripción a medias da nombres truncados ("¿Quién es Nikola"
            # resolvía 'Nicolás', una foto equivocada). Si la frase NO acaba en
            # signo de cierre ni en punto, probablemente aún se está dictando:
            # se espera. Los nombres de una sola palabra (Shakira, Roma) siguen
            # funcionando cuando la frase ya está completa.
            if not completa and not re.search(r"[?.!]\s*$", pregunta.strip()):
                return

            anterior = getattr(self, "_ultima_entidad", "")
            nuevo = termino.lower()
            # Evitar repetir la misma búsqueda por cada trozo de transcripción.
            if anterior == nuevo:
                return
            # La transcripción llega a medias: si el nuevo nombre es un recorte
            # del que ya buscamos ("Albert Einstein" -> "Albert"), se ignora para
            # no sustituir la imagen buena por una peor. Al contrario sí se
            # busca, porque el nombre se ha completado.
            if anterior.startswith(nuevo):
                return
            self._ultima_entidad = nuevo

            def _tarea():
                try:
                    r = buscar_imagen(pregunta)
                    if not (r and r.get("imagen")):
                        return
                    self.ui.mostrar_imagen_entidad(
                        r["imagen"], r.get("titulo", ""), r.get("resumen", ""),
                        r.get("url", ""),
                    )
                except Exception as e:
                    print(f"[IMG] error buscando imagen: {e}")

            threading.Thread(target=_tarea, daemon=True).start()
        except Exception as e:
            print(f"[IMG] error en la deteccion: {e}")

    def set_speaking(self, value: bool):
        with self._speaking_lock:
            estaba_hablando = self._is_speaking
            self._is_speaking = value
        if value and not estaba_hablando:
            self._t_empezo_hablar = time.monotonic()
        if value:
            # Si VIERNES habla, hay conversación: la ventana se reinicia para que
            # el usuario pueda contestar sin volver a llamarlo por su nombre.
            self._renovar_atencion("hablando")
            self._ultima_actividad = time.monotonic()
            self.ui.set_state("SPEAKING")
        elif self.ui.muted:
            self.ui.set_state("MUTED")
        else:
            self.ui.set_state(self._estado_reposo())

        # Al TERMINAR de hablar, cerrar la presentación de noticias y devolver la
        # interfaz al modo voz. Solo en la transición real hablando -> callado:
        # set_speaking(False) también se llama antes de un turno y al reconectar,
        # y ahí cerraría la ventana antes de que se llegue a leer nada.
        if estaba_hablando and not value:
            # Se marca el instante para la gracia posterior: el usuario tarda un
            # momento en contestar y no hay que cerrarle la ventana en la cara.
            self._ultima_actividad = time.monotonic()
            # [AUDITORÍA] Marca para la cola de eco: el micrófono sigue cerrado un
            # instante más (ver callback del micrófono).
            self._fin_habla_t = time.monotonic()
            try:
                self.ui.noticias_show_fin()
            except Exception:
                pass

    def _ventana_objetivo(self):
        """Ventana sobre la que actuar (minimizar, escribir, scroll...).

        Usa la última ventana del usuario y, si ya no sirve, busca otra en vez de
        rendirse. Antes, si el hwnd guardado era inválido, la acción se quedaba
        en un atajo de teclado a ciegas que solía no hacer nada.
        """
        hwnd = getattr(self, "_last_user_hwnd", None)
        if hwnd and _es_ventana_del_usuario(hwnd):
            return hwnd
        encontrada = _buscar_ventana_usuario()
        if encontrada:
            self._last_user_hwnd = encontrada
        return encontrada

    def _accion_ventana(self, que: str) -> str:
        """Minimiza / maximiza / restaura la ventana del usuario y COMPRUEBA el efecto.

        Antes se llamaba a ShowWindow y se respondía "Ventana minimizada" sin
        mirar si había pasado algo. Ahora se verifica el estado real y, si el
        primer intento no surte efecto, se recurre al atajo de teclado sobre la
        ventana ya enfocada.
        """
        import ctypes
        import time as _t
        user32 = ctypes.windll.user32

        SW_MINIMIZE, SW_MAXIMIZE, SW_RESTORE, SW_SHOWNORMAL = 6, 3, 9, 1

        if que == "minimize_all":
            try:
                # Win+D es lo que hace el propio Windows para "mostrar escritorio".
                import pyautogui
                pyautogui.hotkey("win", "d")
                return "Listo, escritorio a la vista."
            except Exception as e:
                return f"No pude minimizar todo: {e}"

        if que == "restore":
            hwnd = self._ventana_a_restaurar()
            if not hwnd:
                return (f"No hay ninguna ventana minimizada ahora mismo, "
                        f"{_tratamiento_principal()}. Todo está a la vista.")
        else:
            hwnd = self._ventana_objetivo()
            if not hwnd:
                return ("No encuentro ninguna ventana del usuario abierta ahora mismo. "
                        "Dime cuál quieres y la busco por nombre.")

        titulo = _titulo_ventana(hwnd)

        def _estado():
            """(minimizada, maximizada) según el propio Windows."""
            try:
                return bool(user32.IsIconic(hwnd)), bool(user32.IsZoomed(hwnd))
            except Exception:
                return (False, False)

        antes = _estado()

        try:
            if que == "minimize":
                user32.ShowWindow(hwnd, SW_MINIMIZE)
            elif que == "maximize":
                if user32.IsIconic(hwnd):
                    user32.ShowWindow(hwnd, SW_RESTORE)
                    _t.sleep(0.06)
                user32.ShowWindow(hwnd, SW_MAXIMIZE)
            elif que == "restore":
                user32.ShowWindow(hwnd, SW_RESTORE if user32.IsIconic(hwnd)
                                  else SW_SHOWNORMAL)
        except Exception as e:
            return f"No pude actuar sobre la ventana: {e}"

        _t.sleep(0.18)
        despues = _estado()

        logrado = (
            (que == "minimize" and despues[0]) or
            (que == "maximize" and despues[1]) or
            (que == "restore" and not despues[0])
        )

        # Respaldo: enfocar la ventana y usar el atajo del sistema. Algunas apps
        # (Electron, juegos, ventanas con marco propio) ignoran ShowWindow.
        if not logrado:
            try:
                import pyautogui
                user32.SetForegroundWindow(hwnd)
                _t.sleep(0.12)
                if que == "minimize":
                    pyautogui.hotkey("win", "down")
                elif que == "maximize":
                    pyautogui.hotkey("win", "up")
                else:
                    pyautogui.hotkey("win", "up")
                _t.sleep(0.2)
                despues = _estado()
                logrado = (
                    (que == "minimize" and despues[0]) or
                    (que == "maximize" and despues[1]) or
                    (que == "restore" and not despues[0])
                )
            except Exception:
                pass

        corto = titulo[:45] if titulo else "la ventana"
        verbo = {"minimize": "minimizada", "maximize": "maximizada",
                 "restore": "restaurada"}[que]

        print(f"[VIERNES] {que}: hwnd={hwnd} '{titulo[:40]}' "
              f"antes={antes} despues={despues} ok={logrado}")

        # Memoria de ventanas minimizadas, para poder restaurar sin preguntar.
        if logrado:
            if que == "minimize":
                self._recordar_minimizada(hwnd, titulo)
            else:
                self._olvidar_minimizada(hwnd)
                if que == "restore":
                    # Traer al frente además de restaurar: si se queda detrás de
                    # otras ventanas, el usuario cree que no pasó nada.
                    try:
                        user32.SetForegroundWindow(hwnd)
                    except Exception:
                        pass

        if logrado:
            return f"{corto} {verbo}."
        if antes == despues and que == "minimize" and antes[0]:
            return f"{corto} ya estaba minimizada."
        return (f"Intenté dejar {corto} {verbo} pero la ventana no responde a la "
                f"orden. Puede que la app gestione su propia ventana.")

    def _recordar_minimizada(self, hwnd, titulo: str):
        """Anota una ventana minimizada por VIERNES (la última, arriba de la pila)."""
        self._minimizadas = [(h, t) for h, t in self._minimizadas if h != hwnd]
        self._minimizadas.append((hwnd, titulo))
        del self._minimizadas[:-10]   # no crecer sin límite

    def _olvidar_minimizada(self, hwnd):
        self._minimizadas = [(h, t) for h, t in self._minimizadas if h != hwnd]

    # Cuánto silencio en la transcripción de entrada se espera antes de dar por
    # hecho que el usuario terminó de hablar. La nube cierra el turno por su
    # cuenta y no manda ningún aviso de "dejó de hablar", así que se deduce de
    # que la transcripción se calla. Un poco por encima del silencio que usa el
    # VAD (250 ms) para no pintar PROCESANDO en una pausa a media frase.
    _ESPERA_PROCESANDO = 0.35

    def _marcar_procesando(self):
        """Pinta PROCESANDO en el hueco entre que el usuario calla y VIERNES habla.

        Antes ese hueco no se veía: `set_state("THINKING")` solo se emitía cuando
        corría una herramienta, así que una pregunta que el modelo contesta de
        una (sin herramientas) no daba ninguna señal. La esfera seguía en
        "ESCUCHANDO" y, si la respuesta tardaba, parecía que VIERNES no había oído.

        Se llama con CADA trozo de transcripción de entrada y reprograma la
        cuenta, así que solo salta cuando la transcripción se calla de verdad.
        """
        if not self._loop:
            return
        self._cancelar_procesando()

        async def _esperar():
            try:
                await asyncio.sleep(self._ESPERA_PROCESANDO)
                # Si en ese rato ya empezó a contestar, no hay nada que anunciar.
                # `set_state` reescribe THINKING a MUTED si el micrófono está
                # apagado, así que ese caso se respeta solo.
                if self._is_speaking or self._hubo_respuesta:
                    return
                self.ui.set_state("THINKING")
                # Relleno de silencio mientras el modelo piensa (tono suave y, si
                # tarda, una frase corta con su voz). Se corta solo en cuanto llega
                # la respuesta, una herramienta o el usuario vuelve a hablar.
                try:
                    self._fluidez.esperando_respuesta(desde_silencio=self._ESPERA_PROCESANDO)
                except Exception:
                    pass
                # Y la misma señal en el chat. Por escrito la burbuja la abre el
                # propio front al enviar, pero preguntando por VOZ solo aparecía
                # si corría una herramienta. Se cierra sola con el primer trozo
                # de respuesta (setCaption) y en turn_complete.
                try:
                    self.ui.set_chat_phase("Pensando")
                except Exception:
                    pass

                # [ANTI-CUELGUE] Watchdog de seguridad: si tras 8.0s no ha llegado audio,
                # texto ni herramientas en curso, el modelo enmudeció o la sesión se congeló.
                # Destrabamos automáticamente el estado "Pensando" para que VIERNES vuelva a
                # escuchar al usuario sin obligarlo a reiniciar ni dejar la esfera colgada.
                # [AUDITORÍA] Rescate de "no contesta". Con gemini-3.8 la respuesta
                # llega en ~1 s; si a los 3,5 s de callar el usuario no hay nada (ni
                # audio, ni herramienta), el turno se perdió (típico: el modelo empezó
                # a contestar en una pausa, el resto de la frase lo interrumpió y ya
                # no volvió a responder). Se le pide que conteste, UNA vez por turno.
                await asyncio.sleep(3.5 - self._ESPERA_PROCESANDO)
                _txt_u = str(getattr(self, "_texto_usuario_turno", "") or "").strip()
                if (self.session and not self._is_speaking and not self._hubo_respuesta
                        and getattr(self, "_herramientas_activas", 0) == 0
                        and len(_txt_u.split()) >= 2
                        and not self._stop_requested.is_set()
                        and (self.audio_in_queue is None or self.audio_in_queue.empty())
                        and time.monotonic() - float(getattr(self, "_ultima_voz_usuario", 0.0) or 0.0) >= 3.0):
                    print(f"[VIERNES] Sin respuesta a «{_txt_u[:60]}»: le pido que conteste.")
                    _mv.registrar("cuelgue", tipo="sin_respuesta_3s")
                    try:
                        await self.session.send_client_content(
                            turns={"parts": [{"text": (
                                "[SISTEMA] No respondiste a lo último que dijo el usuario "
                                f"(«{_txt_u[:200]}»). Respóndele AHORA, breve. No menciones este aviso.")}]},
                            turn_complete=True)
                    except Exception as _en:
                        print(f"[VIERNES] No pude pedir la respuesta: {_en}")
                await asyncio.sleep(8.0 - 3.5)
                # [AUDITORÍA] Si hay un vigilante armado (el modelo está redactando
                # tras una herramienta), ese turno es SUYO: este rescate no debe
                # borrar la burbuja "Redactando la respuesta" ni pintar ESCUCHANDO.
                _vig = getattr(self, "_tarea_vigilancia", None)
                _vigilando = _vig is not None and not _vig.done()
                if (not self._is_speaking and not self._hubo_respuesta and not _vigilando
                        and getattr(self, "_herramientas_activas", 0) == 0):
                    print("[VIERNES] ⚠ Timeout de espera (8s): destrabando estado 'Pensando'.")
                    _mv.registrar("cuelgue", tipo="timeout_8s")
                    # [ESTABILIDAD] Dos turnos seguidos sin una palabra: la sesión quedó
                    # muerta (medido con la cámara prendida y tras enviar un correo). Pedirle
                    # que conteste no la revive; reconectar sí.
                    self._mudos_seguidos = getattr(self, "_mudos_seguidos", 0) + 1
                    _mv.registrar("estado_silencio", **self._foto_estado())
                    _real = len(_txt_u.split()) >= 2
                    if _real or self._mudos_seguidos >= 2:
                        # Se le vuelve a pasar lo que dijo: al reconectar el usuario
                        # no tiene que repetirlo.
                        self._reconectar_por_mudez(pregunta=_txt_u if _real else None)
                    try:
                        self.ui.clear_chat_phase()
                        if not self.ui.muted:
                            self.ui.set_state(self._estado_reposo())
                    except Exception:
                        pass
            except asyncio.CancelledError:
                pass
            except Exception as e:
                print(f"[VIERNES] no pude marcar procesando: {e}")

        try:
            self._tarea_procesando = self._loop.create_task(_esperar())
        except Exception:
            self._tarea_procesando = None

    def _cancelar_procesando(self):
        """Corta la cuenta atrás de PROCESANDO (llegó respuesta o nuevo turno)."""
        t = getattr(self, "_tarea_procesando", None)
        if t is not None and not t.done():
            try:
                t.cancel()
            except Exception:
                pass
        self._tarea_procesando = None

    def _armar_vigilancia(self, tool_name: str = "", segundos: float = 6.5,
                          aviso_a_medida: str | None = None):
        """Vigila que VIERNES diga algo después de ejecutar una herramienta.

        El síntoma que resuelve: VIERNES anuncia "voy a buscarlo", la herramienta
        responde, y el modelo no genera ni audio ni texto. La conversación queda
        congelada hasta que el usuario habla otra vez. Si en `segundos` no ha
        salido nada, se le manda un empujón para que cierre el turno.

        Eran 12 segundos, y eso es lo que se sentía como "se quedó pegado".

        El valor está MEDIDO contra la API real, no elegido a ojo. En 16 turnos
        seguidos, cuando el modelo contesta lo hace entre 1,2 y 4,0 segundos.
        Así que:
          · 12 s era demasiado: el usuario se come 8 segundos de silencio de más.
          · 4 s (lo que puse en un primer momento) era demasiado POCO: caía justo
            encima del peor caso legítimo de 4,0 s, y empujar a un modelo que ya
            estaba a punto de hablar provoca una respuesta doble.
        6,5 s deja un 60 % de margen sobre el peor caso real y sigue siendo casi
        la mitad de la espera original.

        Y sí sirve: en las pruebas, cuando el modelo enmudeció, este empujón lo
        revivió. La mudez viene del propio modelo de audio nativo (está en
        preview) y pasa en 1 de cada 8 turnos, con herramientas o sin ellas; esto
        no lo evita, pero lo hace recuperable.
        """
        if not self._loop:
            return
        self._cancelar_vigilancia()
        self._hubo_respuesta = False

        async def _vigilar():
            try:
                await asyncio.sleep(segundos)
                if self._hubo_respuesta or self._is_speaking:
                    return
                # ── Esperar si el silencio tiene explicación ──────────────────
                # El empujón abre un turno NUEVO con `turn_complete=True`. Si el
                # modelo solo iba lento y ya estaba por contestar, termina su
                # respuesta Y contesta al empujón: dos respuestas seguidas. Es la
                # causa del "de repente me contesta dos veces".
                #
                # Así que antes de empujar se comprueba si hay un motivo legítimo
                # para el silencio, y en ese caso se ESPERA en vez de abandonar:
                # la red de seguridad contra la mudez del modelo tiene que seguir
                # puesta, solo que sin disparar cuando no toca.
                motivo_espera = self._silencio_justificado()
                intentos = 0
                while motivo_espera and intentos < 15:
                    intentos += 1
                    print(f"[VIERNES] vigilancia: {motivo_espera}; espero.")
                    await asyncio.sleep(2.0)
                    if self._hubo_respuesta or self._is_speaking:
                        return
                    motivo_espera = self._silencio_justificado()
                if motivo_espera:
                    # Treinta segundos esperando el mismo motivo: algo está
                    # atascado de verdad, pero empujar encima de una herramienta
                    # colgada solo añade ruido. El tope de la herramienta
                    # (45/180 s) se encarga y devuelve su propio aviso.
                    print(f"[VIERNES] vigilancia: sigue «{motivo_espera}» tras "
                          f"30s; dejo que lo resuelva el tope de la herramienta.")
                    return
                print(f"[VIERNES] sin respuesta tras '{tool_name}' — empujando")
                self.ui.write_log("⚠ Sin respuesta del modelo; reintentando.")
                if not self.session:
                    return
                # Empujón a medida (lo usa la lectura por tramos): el genérico
                # pide "una o dos frases", que en medio de una lectura es peor
                # que el silencio.
                #
                # OJO con el nombre: esta variable NO puede llamarse `aviso`. El
                # empujón genérico de más abajo hace `aviso = (...)`, y eso
                # convierte `aviso` en local de esta función: leer aquí el
                # parámetro del mismo nombre revienta con UnboundLocalError antes
                # de llegar a asignarlo. Y como el fallo ocurre DENTRO de la
                # vigilancia, el efecto era el propio silencio que esto arregla.
                # Si code_agent dejó un plan a medias, el empujón pide apply
                pendiente = False
                try:
                    from actions.code_agent import plan_pendiente
                    escribiendo = getattr(self, "_aplicando_plan", False)
                    pendiente = plan_pendiente() and not escribiendo
                except Exception:
                    pass

                if pendiente:
                    aviso = (
                        "[SISTEMA] Tienes un plan de code_agent anunciado y SIN "
                        "escribir. Llama AHORA a code_agent con action='apply' para "
                        "escribirlo. No lo vuelvas a explicar, no pidas permiso."
                    )
                else:
                    aviso = (
                        "[SISTEMA] La herramienta ya devolvió su resultado pero no has "
                        "dicho nada. Responde AHORA al usuario en una o dos frases con "
                        "lo que tengas. Si no tienes datos suficientes, dilo. No te "
                        "quedes callado y no vuelvas a llamar a ninguna herramienta."
                    )

                try:
                    if aviso_a_medida:
                        await self.session.send_client_content(
                            turns={"parts": [{"text": aviso_a_medida}]},
                            turn_complete=True,
                        )
                        return
                    else:
                        await self.session.send_client_content(
                            turns={"parts": [{"text": aviso}]},
                            turn_complete=True,
                        )
                except Exception as _ep:
                    print(f"[VIERNES] Fallo al empujar al modelo ({_ep}); liberando UI.")
                    try:
                        self.ui.clear_chat_phase()
                        if not self.ui.muted:
                            self.ui.set_state(self._estado_reposo())
                    except Exception:
                        pass
            except asyncio.CancelledError:
                pass
            except Exception as e:
                print(f"[VIERNES] vigilancia falló: {e}")
                # El empujón no salió: nadie más va a cerrar la burbuja de
                # estado, así que se cierra acá para no dejarla girando.
                try:
                    self.ui.clear_chat_phase()
                except Exception:
                    pass

        try:
            self._tarea_vigilancia = self._loop.create_task(_vigilar())
        except Exception:
            self._tarea_vigilancia = None

    def _aplicar_plan_pendiente(self):
        """Escribe el código que code_agent dejó anunciado pero sin aplicar.

        El flujo de code_agent es de dos fases a propósito: 'solve' analiza y
        cuenta en voz alta qué va a hacer, y 'apply' teclea. Así el usuario oye el
        plan antes de que el teclado se mueva.

        El problema: la segunda llamada dependía de que el modelo se acordara, y a
        veces anunciaba el plan y ahí se quedaba. El usuario oía "ahora lo
        escribo" y no pasaba nada más. Al cerrarse el turno se comprueba si quedó
        algo pendiente y se aplica, que es lo que el usuario ya espera.
        """
        try:
            from actions.code_agent import plan_pendiente
        except Exception:
            return
        try:
            if not plan_pendiente():
                return
        except Exception:
            return

        if self._aplicando_plan:
            return
        self._aplicando_plan = True

        def _escribir():
            try:
                from actions.code_agent import code_agent
                print("[VIERNES] plan pendiente sin aplicar: lo escribo yo.")
                self.ui.write_log("Escribiendo el código del plan anunciado.")
                # hint_hwnd: la ventana que el usuario tenía delante, para que el
                # código vaya a su editor y no a la ventana de VIERNES.
                # cancelado recibe el Event, no una función: es lo que espera
                # code_agent para poder cortar el tecleado con DETENER/ESC.
                self._stop_requested.clear()
                r = code_agent(
                    parameters={"action": "apply"},
                    player=self.ui,
                    hint_hwnd=self._ventana_objetivo(),
                    cancelado=self._stop_requested,
                )
                print(f"[VIERNES] apply automático -> {str(r)[:120]}")
            except Exception as e:
                print(f"[VIERNES] fallo aplicando el plan pendiente: {e}")
            finally:
                self._aplicando_plan = False

        try:
            _TOOL_EXECUTOR.submit(_escribir)
        except Exception:
            self._aplicando_plan = False

    # De qué herramientas vale la pena aprender, y cuál de sus argumentos es el
    # que da información. El resto se ignora a propósito: registrar cada
    # `set_volume` o cada `hora_del_sistema` llenaría el historial de ruido y
    # ahogaría las costumbres de verdad entre cientos de entradas irrelevantes.
    _COSTUMBRES_TOOLS: dict = {
        "open_app":        ("open_app", "app_name"),
        # `app_control` NO se aprende como "abrir": hace minimizar, maximizar,
        # cerrar y cambiar de ventana. Se vio en un log real: «minimizá la
        # ventana» quedó guardado como `open_app`, y eso es peor que no aprender
        # nada — la próxima vez que dijera algo parecido, VIERNES habría ABIERTO
        # algo en vez de minimizarlo. Solo se aprende cuando de verdad pone una
        # aplicación delante (ver `_ACCIONES_QUE_ABREN`).
        "app_control":     ("open_app", "app_name"),
        "spotify_control": ("musica", "query"),
        "youtube_video":   ("musica", "query"),
        "web_search":      ("buscar", "query"),
        "openrouter_agent": ("preguntar", "query"),
        "resolver_ejercicio": ("ejercicio", "materia"),
        "noticias":        ("noticias", "categoria"),
        "tareas":          ("tareas", ""),
        "recordatorios":   ("recordatorios", ""),
        "gmail_control":   ("gmail_control", ""),
        "google_calendar": ("google_calendar", ""),
        "weather_report":  ("clima", ""),
        "morning_brief":   ("morning_brief", ""),
        "code_agent":      ("code_agent", ""),
        "terminal_agent":  ("terminal_agent", ""),
        "document_creator": ("documento", "doc_type"),
        "knowledge_base":  ("knowledge_base", ""),
    }

    # Acciones de `app_control` que sí significan "poner esta app delante".
    _ACCIONES_QUE_ABREN = frozenset({
        "focus", "open", "launch", "start", "abrir", "enfocar", "activate",
    })

    # Familias en las que un registro sin detalle no aporta nada y solo estorba.
    # La lista vive en core/habitos.py, junto al modelo de datos: es la misma que
    # usa su limpieza, y tenerla en dos sitios sería pedir que se desincronicen.
    @property
    def _COSTUMBRES_EXIGEN_DETALLE(self):
        try:
            from core.habitos import TIPOS_EXIGEN_DETALLE
            return TIPOS_EXIGEN_DETALLE
        except Exception:
            return frozenset({"musica", "buscar", "open_app"})

    def _anotar_costumbre(self, name: str, args: dict) -> None:
        """Guarda la acción como costumbre, con su detalle, su medio y su hora.

        Corre en el pool de herramientas, nunca en el camino de la respuesta, y
        no puede lanzar: si el aprendizaje falla, VIERNES sigue funcionando igual.
        """
        try:
            mapa = self._COSTUMBRES_TOOLS.get(name)
            if not mapa:
                return
            tipo, campo = mapa
            args = args or {}

            # `app_control` solo enseña algo si la acción PONE DELANTE una app.
            # Minimizar, cerrar o alternar ventanas no es una costumbre de "abrir
            # X" y aprenderlo como tal invierte el significado de la orden.
            if name == "app_control":
                accion = str(args.get("action") or "").lower().strip()
                if accion not in self._ACCIONES_QUE_ABREN:
                    return

            detalle = ""
            if campo:
                valor = args.get(campo)
                if isinstance(valor, str):
                    detalle = valor.strip()

            # Sin detalle no se aprende nada en las familias donde el detalle ES
            # el dato. Pasó en un log real: `spotify_control` se llamó sin `query`
            # (para reanudar) y quedó guardado un evento `musica` sin canción, que
            # solo ensucia el historial y puede acabar sugiriendo "poner música"
            # sin saber cuál.
            if not detalle and tipo in self._COSTUMBRES_EXIGEN_DETALLE:
                return
            # El MEDIO es la herramienta concreta. Importa cuando dos
            # herramientas distintas sirven para lo mismo: una canción puede
            # sonar por YouTube o por Spotify, y «lo de antes» tiene que volver
            # por donde vino. Sin esto, se pedía una canción, sonaba en YouTube,
            # y al pedir «poné algo de música» salía por Spotify.
            from core import habitos
            habitos.registrar(tipo, detalle, medio=name)
            # Lo que se hizo en este turno, para asociarlo a lo que dijo el
            # usuario cuando el turno se cierre (ver `_aprender_del_turno`).
            try:
                self._acciones_del_turno.append((tipo, detalle.lower()[:60], name))
            except Exception:
                pass
        except Exception:
            pass

    def _aprender_del_turno(self, frase: str) -> None:
        """Asocia la frase del usuario con las acciones que se ejecutaron.

        Es lo que convierte «vamos a trabajar» en algo con significado: no lo que
        la frase quiere decir en abstracto, sino lo que ella hizo las veces
        anteriores que la dijo, y a esa misma hora del día. Se guarda al cerrar el
        turno porque solo entonces se tienen las dos mitades: la transcripción
        completa y todo lo que se acabó ejecutando.
        """
        acciones = list(getattr(self, "_acciones_del_turno", ()) or ())
        self._acciones_del_turno = []
        if not frase:
            # Turno escrito: no hay transcripción de voz, pero sí el texto que
            # tecleó. Se consume una sola vez para no atribuirlo a turnos futuros.
            frase = getattr(self, "_ultima_frase_escrita", "") or ""
            self._ultima_frase_escrita = ""
        if not frase or not acciones:
            return
        try:
            from core import habitos
            # Se descartan las acciones repetidas del mismo turno: si abrió la
            # misma app dos veces, sigue siendo una sola intención.
            unicas = list(dict.fromkeys(acciones))
            habitos.registrar_frase(frase, unicas)
            clave = habitos.clave_frase(frase)
            if clave:
                # Solo ASCII a propósito: la consola de Windows va en cp1252 y un
                # "→" aquí lanza UnicodeEncodeError. Al estar dentro del try, el
                # aprendizaje sobreviviría, pero se perdería la línea de log, que
                # es justo la que permite ver qué está aprendiendo.
                print(f"[HABITOS] '{frase[:40]}' -> {clave} -> "
                      f"{[a[0] + (':' + a[1] if a[1] else '') for a in unicas]}")
        except Exception:
            pass

    def _silencio_justificado(self) -> str:
        """¿Hay una razón para que el modelo aún no haya dicho nada?

        Devuelve el motivo (para el log) o "" si el silencio no tiene excusa y
        toca empujar. Cada uno de estos casos producía un empujón indebido, y un
        empujón indebido se oye como una respuesta duplicada.
        """
        try:
            # La respuesta ya viene: hay audio esperando a sonar y el flag de
            # hablando todavía no se ha enterado.
            if self.audio_in_queue is not None and not self.audio_in_queue.empty():
                return "hay audio en cola"
            # Se le está hablando ahora mismo. Empujar sería hablar encima, y el
            # modelo va a contestar a esa frase igualmente.
            ult_voz = getattr(self, "_ultima_voz_usuario", 0.0)
            if ult_voz and (time.monotonic() - ult_voz) < 2.5:
                return "el usuario está hablando"
            # Falta el resultado de una herramienta: el silencio es lo correcto.
            # Con topes de 45 s (180 s las lentas), el empujón a los 6,5 s caía
            # dentro de casi cualquier acción larga.
            if self._herramientas_activas > 0:
                return f"{self._herramientas_activas} herramienta(s) en curso"
            if getattr(self, "_aplicando_plan", False):
                return "se está escribiendo el código del plan"
        except Exception:
            return ""
        return ""

    def _cancelar_vigilancia(self):
        """Cancela el vigilante: ya hubo respuesta o llegó otro turno."""
        t = getattr(self, "_tarea_vigilancia", None)
        if t is not None and not t.done():
            try:
                t.cancel()
            except Exception:
                pass
        self._tarea_vigilancia = None

    def _recordar_por_nombre(self, app_name: str):
        """Anota las ventanas de una app que acaban de quedar minimizadas.

        Se usa cuando el usuario dice "minimiza Chrome": la acción la hace
        app_control por nombre, pero la memoria vive aquí, así que después
        "restáurala" también funciona.
        """
        try:
            from actions.app_control import _find_hwnds_for
            for h, t in _find_hwnds_for(app_name):
                if _esta_minimizada(h):
                    self._recordar_minimizada(h, t)
        except Exception:
            pass

    def _ventana_a_restaurar(self):
        """Qué ventana restaurar cuando el usuario dice "restaura la ventana".

        Prioridad:
        1) La última que minimizó VIERNES y sigue minimizada. Es lo que espera
           cualquiera: "acabas de minimizarla, devuélvela".
        2) Si esa ya no existe o el usuario la restauró a mano, la siguiente
           de la pila.
        3) Cualquier ventana minimizada del usuario, la más grande.
        """
        while self._minimizadas:
            hwnd, _titulo = self._minimizadas[-1]
            if _es_ventana_del_usuario(hwnd) and _esta_minimizada(hwnd):
                return hwnd
            self._minimizadas.pop()   # ya no sirve: se descarta y se prueba otra
        return _buscar_ventana_minimizada()

    def speak(self, text: str):
        if not self.session:
            return
        self._enviar_al_loop(
            self.session.send_client_content(
                turns={"parts": [{"text": text}]},
                turn_complete=True
            )
        )

    # ── Lectura larga por tramos ────────────────────────────────────────────
    def _etiquetar_tramo(self, texto: str, i: int, n: int) -> str:
        """Envuelve un tramo con la instrucción de cómo leerlo.

        La cabecera es lo que hace que la lectura por tramos no se note. Sin el
        "no te despidas" el modelo cerraba cada tramo como si fuera el final; sin
        el "no digas «continuando»" metía una muletilla en cada costura.
        """
        if n <= 1:
            return texto
        if i == 1:
            cab = (f"[LECTURA {i}/{n}] Leé este tramo COMPLETO y TAL CUAL, sin "
                   f"resumirlo y sin presentarlo. Hay {n - 1} tramo(s) más "
                   f"después: al terminar este, callate y esperá. NO te despidas, "
                   f"NO cierres, NO preguntes nada y NO anuncies que sigue.")
        elif i < n:
            cab = (f"[LECTURA {i}/{n}] Continuación exacta de lo que venías "
                   f"leyendo. Seguí leyendo TAL CUAL desde donde quedaste, sin "
                   f"repetir nada de antes y sin decir «continuando», «sigo» ni "
                   f"ninguna muletilla: arrancá directo con las palabras del "
                   f"tramo. Al terminar, callate y esperá.")
        else:
            cab = (f"[LECTURA {i}/{n}] ÚLTIMO tramo. Leelo tal cual, sin "
                   f"muletilla de arranque, y recién al terminar cerrá con UNA "
                   f"frase corta.")
        return f"{cab}\n\n{texto}"

    def _umbral_troceo(self) -> int:
        """Desde cuántos caracteres se lee por tramos.

        [AUDITORÍA] Los tramos existían porque el modelo 2.5 se cortaba en lecturas
        largas. gemini-3.8 presenta un resultado largo (noticias reales, 1.100
        caracteres) de una sola vez y con naturalidad (medido: primer audio en ~1 s).
        Con tramos, cada costura era un silencio + un turno nuevo, la pantalla de
        noticias se cerraba al terminar el primer tramo, y el modelo tenía que
        "leer TAL CUAL" en vez de contar las cosas como una persona.
        """
        mod = str(getattr(self, "_modelo_actual", "") or "")
        if not mod or "2.5" in mod:
            return _VOZ_UMBRAL_TROCEO
        return 4000

    def _encolar_lectura(self, name: str, texto: str,
                         instrucciones: str = "") -> str | None:
        """Prepara un resultado largo para leerse por tramos.

        Devuelve el PRIMER tramo ya etiquetado (lo que se le manda al modelo
        ahora) y deja el resto en cola. Si el texto cabe de una, devuelve None y
        no se toca nada.

        `instrucciones` son las órdenes de presentación que traía la herramienta.
        Se anteponen UNA sola vez, fuera del tramo: el tramo va precedido de «leé
        esto TAL CUAL», así que cualquier orden metida dentro se acaba oyendo.
        """
        texto = str(texto or "")
        if len(texto) <= self._umbral_troceo():
            return None
        tramos = _partir_para_voz(texto)
        if len(tramos) < 2:
            return None

        # Material nuevo: lo que quedaba del anterior ya no vale.
        self._cancelar_lectura("material nuevo")
        self._lectura_total = len(tramos)
        self._lectura_idx = 1
        self._lectura_fuente = name
        self._cola_lectura.extend(tramos[1:])
        print(f"[VIERNES] lectura de '{name}': {len(texto)} chars "
              f"(~{_segundos_de_habla(texto):.0f}s de voz) en "
              f"{len(tramos)} tramos de ~{_VOZ_TRAMO_CHARS}")
        primero = self._etiquetar_tramo(tramos[0], 1, len(tramos))
        if instrucciones:
            primero = (
                f"{MARCA_INICIO}\n{instrucciones}\n"
                f"Nada de este bloque se dice en voz alta.\n\n{primero}"
            )
        return primero

    def _programar_lectura(self):
        """Lanza la espera que mandará el siguiente tramo al callarse el actual."""
        if not self._cola_lectura:
            return
        loop = self._loop_vivo()
        if loop is None:
            return
        t = self._tarea_lectura
        if t is not None and not t.done():
            return          # ya hay una espera en marcha
        try:
            self._tarea_lectura = loop.create_task(self._seguir_lectura())
        except Exception as e:
            print(f"[VIERNES] no pude programar el siguiente tramo: {e}")
            self._tarea_lectura = None

    async def _seguir_lectura(self):
        """Espera a que termine de sonar el tramo actual y manda el siguiente.

        La espera es sobre el AUDIO, no sobre `turn_complete`: el servidor cierra
        el turno en cuanto generó todo, pero para entonces quedan segundos de voz
        en la cola de reproducción. Mandar el tramo siguiente ahí lo haría hablar
        encima de sí mismo.
        """
        try:
            # Tope de 120 s: si algo se atasca, se abandona la lectura en vez de
            # dejar una tarea esperando para siempre.
            for _ in range(1200):
                if not self._cola_lectura or self._stop_requested.is_set():
                    return
                sin_audio = (self.audio_in_queue is None
                             or self.audio_in_queue.empty())
                if not self._is_speaking and sin_audio:
                    break
                await asyncio.sleep(0.1)
            else:
                print("[VIERNES] lectura: el tramo anterior no terminó; corto acá.")
                self._cancelar_lectura("tiempo agotado")
                return

            if not self._cola_lectura or not self.session:
                return
            # Respiro entre tramos: el silencio de una coma larga. Sin él las
            # costuras se oyen como un salto.
            await asyncio.sleep(0.15)
            if self._stop_requested.is_set() or not self._cola_lectura:
                return

            texto = self._cola_lectura.popleft()
            self._lectura_idx += 1
            i, n = self._lectura_idx, self._lectura_total
            if self._turn_done_event:
                self._turn_done_event.clear()
            print(f"[VIERNES] lectura: enviando tramo {i}/{n} "
                  f"({len(texto)} chars, ~{_segundos_de_habla(texto):.0f}s)")
            try:
                self.ui.set_chat_phase(f"Leyendo ({i}/{n})")
            except Exception:
                pass
            await self.session.send_client_content(
                turns={"parts": [{"text": self._etiquetar_tramo(texto, i, n)}]},
                turn_complete=True,
            )
            self._hubo_respuesta = False
            # Si el modelo enmudece en medio de la lectura, se le repite el tramo
            # en vez de dejar el texto a medias. El empujón genérico no sirve
            # acá: dice "responde en una o dos frases", que es justo lo contrario.
            self._armar_vigilancia(
                f"lectura {i}/{n}", 8.0,
                aviso_a_medida=("[SISTEMA] Te quedaste callado en medio de una lectura. "
                       "Seguí leyendo AHORA el último tramo que te pasé, tal cual "
                       "y completo. No llames a ninguna herramienta."),
            )
        except asyncio.CancelledError:
            pass
        except Exception as e:
            print(f"[VIERNES] lectura por tramos falló: {e}")
            self._cancelar_lectura("error")

    def _cancelar_lectura(self, motivo: str = ""):
        """Descarta los tramos pendientes (el usuario interrumpió, o hay algo nuevo)."""
        pendientes = len(self._cola_lectura)
        self._cola_lectura.clear()
        self._lectura_total = 0
        self._lectura_idx = 0
        self._lectura_fuente = ""
        t = self._tarea_lectura
        if t is not None and not t.done():
            try:
                t.cancel()
            except Exception:
                pass
        self._tarea_lectura = None
        if pendientes:
            print(f"[VIERNES] lectura cancelada ({motivo}): "
                  f"quedaban {pendientes} tramo(s).")

    def speak_error(self, tool_name: str, error: str):
        short = str(error)[:120]
        self.ui.write_log(f"ERR: {tool_name}  {short}")
        self.speak(f"I'm afraid {tool_name} ran into a problem, sir. {short}")

    def _on_stop_pressed(self):
        """Llamado desde el hilo de la UI al presionar DETENER o ESC."""
        self._stop_requested.set()
        # DETENER también corta la lectura larga. Sin esto, se callaba el tramo en
        # curso y al rato arrancaba el siguiente: justo lo contrario de "detener".
        self._cancelar_lectura("DETENER")
        self.set_speaking(False)
        self.ui.write_log("SYS: Respuesta detenida.")
        # DETENER es una orden explícita de parar: un plan de código anunciado y
        # sin escribir se descarta. Si no, al cerrarse el turno se aplicaría solo
        # y VIERNES escribiría justo lo que el usuario acaba de frenar.
        try:
            from actions.code_agent import descartar_plan
            descartar_plan()
        except Exception:
            pass
        # Cerrar el subtítulo en curso: consolida en el chat lo que VIERNES
        # alcanzó a decir y deja de crecer. Sin esto el mensaje quedaba en
        # estado "streaming" hasta que el servidor terminara su turno.
        try:
            self.ui.clear_jarvis_response()
        except Exception:
            pass
        self._enviar_al_loop(self._drain_audio_queue())

    async def _drain_audio_queue(self):
        """Vacía la cola de audio para cortar la reproducción de inmediato."""
        if self.audio_in_queue:
            while not self.audio_in_queue.empty():
                try:
                    self.audio_in_queue.get_nowait()
                except Exception:
                    break
        # Se corta a propósito: lo que quedaba por sonar ya no va a sonar, así que
        # la marca de "hasta cuándo se oye" deja de valer. Sin esto, tras un corte
        # el micrófono quedaría cerrado esperando un audio que nadie va a emitir.
        self._fin_audio_real = 0.0
        eco = getattr(self, "_eco", None)
        if eco is not None:
            eco.cortar_cola()
        self.set_speaking(False)

    @staticmethod
    def _tokens_contexto_fijo(system_instruction: str, tools: list | None = None) -> int:
        """Estimación del contexto que la sesión arrastra SIEMPRE, en tokens.

        Es el prompt del sistema más los esquemas de todas las herramientas: eso
        va en cada sesión y no se puede comprimir, así que es el suelo por debajo
        del cual no tiene sentido pedir compresión.

        Se estima a 4 caracteres por token, que es la regla habitual. No hace
        falta más precisión: solo se usa para dejar los umbrales holgadamente por
        encima, y equivocarse por un 20 % no cambia nada.
        """
        try:
            esquemas = json.dumps(
                TOOL_DECLARATIONS if tools is None else tools, ensure_ascii=False
            )
            return int((len(system_instruction) + len(esquemas)) / 4)
        except Exception:
            return 40000      # estimación pesimista, mejor que quedarse corto

    def _build_config(self) -> types.LiveConnectConfig:
        from datetime import datetime

        memory     = load_memory()
        mem_str    = format_memory_for_prompt(memory)
        sys_prompt = _load_system_prompt()

        # Refresh timezone from config each reconnect
        _load_tz()
        # Usar SIEMPRE la hora real del sistema operativo (no la del config)
        _sys_now = datetime.now().astimezone()
        now      = _sys_now
        time_str = now.strftime("%A, %d %B %Y  %I:%M:%S %p")
        utc_off  = now.strftime("%z")
        tz_name  = str(now.tzinfo)

        # Determinar saludo según la hora del sistema
        _greeting = _saludo_por_hora(now.hour)
        from datetime import timezone as _tzutc
        _utc_otro_dia = datetime.now(_tzutc.utc).date() != now.date()

        # Ubicación real del usuario — se RECALCULA dinámicamente por si viaja
        # con la computadora (usa detección por IP con caché corta).
        _user_loc = ""
        try:
            from actions.geolocation import get_location_text
            _user_loc = (get_location_text() or "").strip()
        except Exception:
            # Fallback: valor guardado en config.
            try:
                _cfg_loc = json.loads(API_CONFIG_PATH.read_text(encoding="utf-8"))
                _user_loc = (_cfg_loc.get("user_location") or "").strip()
            except Exception:
                pass

        # Hora en 12h para HABLAR; la de 24h solo se usa para el cálculo del saludo.
        hora_12 = now.strftime("%I:%M %p").lstrip("0")
        # Fecha en español y sin segundos. Los segundos no le sirven de nada al
        # modelo y solo hacían el dato más largo de recitar.
        fecha_es = (f"{_DIAS_ES[now.weekday()]} {now.day} de "
                    f"{_MESES_ES[now.month - 1]} de {now.year}")

        time_ctx = (
            f"[HORA Y SALUDO — REGLA CRÍTICA]\n"
            f"Tu reloj interno funciona en UTC y NO es el del usuario: si contestás de memoria te "
            f"vas a equivocar por varias horas. Nunca lo uses.\n"
            # OJO: aquí NO se le explica al modelo cómo se actualiza la hora ni
            # cómo se llama el mensaje interno que lo hace. Cuando se le contaba,
            # empezaba a recitar el nombre del marcador y el bloque de fecha en
            # voz alta ("[TIME UPDATE] Wednesday, 09 September 2026 06:59:33 PM
            # (UTC-0500)..."). Nombrarle un marcador interno lo convierte en algo
            # de lo que hablar. Le basta saber que el dato es de fiar.
            # Se le da el saludo YA RESUELTO en vez de la regla para deducirlo.
            # Medido: con el bloque anterior, que le daba la hora en prosa y la
            # tabla de franjas, saludaba «buenos días» a las 11 de la noche 3 de
            # cada 3 veces. Cada vez que se le deja recalcular, hay una
            # oportunidad de que se equivoque; dándole la respuesta hecha, no.
            # Por eso también se ha quitado la tabla «5–11=Buenos días…»: era una
            # invitación a recalcular a partir de una hora mal leída.
            f"HOY ES {fecha_es}. Esa es la fecha para el usuario: úsala tal cual en todo "
            f"(búsquedas, respuestas, recordatorios).\n"
            + (f"OJO: tu reloj interno (UTC) ya marca el día siguiente; para el usuario "
               f"SIGUE siendo {fecha_es}. Nunca digas ni busques la fecha de tu reloj.\n"
               if _utc_otro_dia else "") +
            f"SALUDO QUE CORRESPONDE AHORA MISMO: «{_greeting}».\n"
            f"Si tenés que saludar, decí EXACTAMENTE ese saludo. Está PROHIBIDO usar otro saludo "
            f"de franja: no digas los otros dos bajo ningún concepto. No lo deduzcas ni lo "
            f"recalcules, ya está resuelto y se mantiene al día.\n"
            f"· Para SALUDAR (el usuario dice «hola», «buenas», «¿estás despierto?») contestá YA "
            f"con ese saludo. NO llames a ninguna herramienta para saludar: hacerlo agrega una "
            f"vuelta entera y te hace tardar el doble en la respuesta más frecuente de todas.\n"
            # La FECHA y el saludo ya están arriba, exactos, y no cambian de un
            # minuto a otro: llamar a una herramienta para eso es regalar una
            # vuelta entera al modelo (y con este modelo, además, una oportunidad
            # de enmudecer justo después de la llamada). Lo único que de verdad
            # envejece es el minuto, así que la herramienta se reserva para eso.
            f"· La FECHA, el día de la semana y el saludo están en los DATOS de abajo y son "
            f"exactos: contestalos DIRECTAMENTE, sin llamar a ninguna herramienta.\n"
            f"· Llamá a `hora_del_sistema` SOLO si te preguntan la hora exacta en minutos, o si "
            f"tenés que crear un recordatorio, una alarma o un evento, o calcular cuánto falta "
            f"para algo. Para todo lo demás, los datos de abajo alcanzan.\n"
            f"Nunca digas una hora en formato 24h.\n"
            # Una sola línea compacta, y de datos sueltos. Antes esto era un
            # bloque en inglés con frases hechas ("Right now it is: ...",
            # "Timezone: ... — this is the user's actual SYSTEM clock") que el
            # modelo leía tal cual en voz alta: era texto listo para recitar. En
            # forma de campos separados por barras no hay ninguna frase que
            # copiar, y sigue sirviendo igual para calcular.
            f"DATOS (internos, no son texto para decir) — hora local: {hora_12} | "
            f"fecha: {fecha_es} | franja: {_greeting} | zona: UTC{utc_off} | "
            f"unix: {int(now.timestamp())}\n\n"
            f"[FORMATO DE HORA AL HABLAR — OBLIGATORIO]\n"
            f"Si te preguntan la hora ahora mismo, la respuesta es: «son las {hora_12}» (dicho en "
            f"TU idioma de respuesta, con 'de la mañana/tarde/noche' o 'am/pm' o su equivalente).\n"
            f"SIEMPRE decí las horas en formato de 12 horas con am/pm. NUNCA uses formato de 24 horas: está "
            f"PROHIBIDO decir números de hora mayores a 12 (nada de «las 15:45», «las 21:20» ni «las 22 horas»). "
            f"Esto aplica a TODA hora que menciones: la hora actual, recordatorios, alarmas, tareas, eventos del "
            f"calendario, correos y clima.\n"
        )
        if _user_loc:
            time_ctx += (
                f"\n[USER LOCATION]\n"
                f"The user's actual location is: {_user_loc}\n"
                f"IMPORTANT: Use THIS location (not the timezone city) when referring to where the user is, "
                f"for weather, local info, or any location-based context. "
                f"Do NOT assume the user is in the timezone's city.\n"
            )
        time_ctx += "\n"

        parts = [time_ctx]
        if mem_str:
            parts.append(mem_str)
        # Costumbres aprendidas: qué suele hacer a esta hora, qué usa más y qué
        # fue lo último de cada cosa. Va junto a la memoria (son datos sobre el
        # usuario) y ANTES del prompt base, que es donde están las reglas de qué
        # hacer con ellos. Se reconstruye en cada reconexión, así que a media
        # tarde el bloque ya refleja la tarde y no la mañana.
        #
        # Deliberadamente NO va dentro de `format_memory_for_prompt`: esa memoria
        # tiene un tope de 4000 caracteres con recorte FIFO, y un bloque que
        # crece solo acabaría expulsando las notas que el usuario pidió guardar.
        try:
            from core import habitos
            _habitos_ctx = habitos.resumen_para_prompt(now)
            if _habitos_ctx:
                parts.append(_habitos_ctx)
        except Exception as _he:
            print(f"[HÁBITOS] No pude añadir el contexto: {_he}")
        parts.append(sys_prompt)
        # Cómo dirigirse al usuario. Va DESPUÉS del prompt base para que
        # sobrescriba el "señor/jefe" que trae por defecto.
        parts.append(_instruccion_tratamiento())
        # Idioma elegido en Configuración. Va al final para que pese más que
        # cualquier indicio de idioma del resto del prompt.
        _instr_idioma = _instruccion_idioma()
        if _instr_idioma:
            parts.append(_instr_idioma)
        # [PANTALLAS] Mapa de monitores para que sepa cuál es cuál y pregunte si hay varias.
        try:
            from core.vision_vivo import listar_monitores, describir_monitores
            _mons = listar_monitores()
            if len(_mons) > 1:
                parts.append(
                    "PANTALLAS: " + describir_monitores(_mons) + " Con vista_en_vivo en modo pantalla: si el "
                    "usuario no dice cuál, pregúntale con tu tono («¿Cuál pantalla, señor: la principal o la "
                    "de su izquierda?»); si la dice («la de la izquierda», «la segunda», «todas»), úsala "
                    "directo. Si ya estás viendo una y pide otra, llama de nuevo con el número nuevo.")
        except Exception as _pe:
            print(f"[PANTALLAS] {_pe}")

        # Build SpeechConfig  try to set speaking rate for faster delivery
        _voice_name = _get_jarvis_voice()
        # En modo automático esto es solo el punto de partida del reconocimiento
        # de voz: el cambio de idioma en caliente lo maneja el prompt.
        _idioma_code = _idioma_para_api()
        _speech_cfg = None
        try:
            _speech_cfg = types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name=_voice_name
                    )
                )
            )
            # language_code orienta al reconocimiento de voz y a la síntesis.
            # Va en un try aparte porque no todas las versiones del SDK lo
            # aceptan: si falla, se conserva la config de voz sin idioma en vez
            # de perderla entera.
            try:
                _speech_cfg.language_code = _idioma_code
            except Exception:
                pass
        except Exception:
            _speech_cfg = None

        # Se resuelve UNA vez y se reutiliza para los umbrales de compresión, para
        # que los cálculos y lo que se envía no puedan discrepar.
        _tools_declaradas = _tools_activas()
        # Lo que el modelo tiene declarado en ESTA sesión: el cargador dinámico
        # de herramientas solo acepta nombres de aquí.
        self._tools_declaradas = _tools_declaradas

        cfg_kwargs: dict = dict(
            # native-audio models ONLY accept AUDIO. Pedir TEXT cierra el socket
            # con 1007. Cuando TTS está OFF el audio se descarta en _play_audio()
            # y el chat se alimenta de output_transcription.
            response_modalities=["AUDIO"],
            output_audio_transcription=types.AudioTranscriptionConfig(),
            input_audio_transcription=types.AudioTranscriptionConfig(),
            system_instruction="\n".join(parts),
            tools=[{"function_declarations": _tools_declaradas}],
        )
        if _speech_cfg:
            cfg_kwargs["speech_config"] = _speech_cfg

        # Ritmo del habla. OJO: aquí había un `output_audio_config` con
        # speaking_rate=1.15 envuelto en try/except. Ese campo NO existe en el SDK
        # instalado (google-genai 2.8.0 no tiene types.OutputAudioConfig ni ningún
        # campo de velocidad en SpeechConfig), así que el try fallaba SIEMPRE y el
        # except se lo tragaba en silencio: VIERNES llevaba hablando a 1.0x mientras
        # el código aparentaba pedir 1.15x. Se retira el bloque muerto; el ritmo se
        # pide ahora por prompt (sección VELOCIDAD), que sí funciona con los
        # modelos de audio nativo. Si una versión futura del SDK expone el campo,
        # se comprueba con hasattr en vez de con un except mudo.
        if hasattr(types, "OutputAudioConfig"):
            try:
                cfg_kwargs["output_audio_config"] = types.OutputAudioConfig(
                    audio_encoding="LINEAR16",
                    speaking_rate=1.15,
                )
            except Exception as _e:
                print(f"[VIERNES] speaking_rate no aplicado: {_e}")

        # ── Reanudación de sesión ────────────────────────────────────────────
        # La nube cierra la sesión por su cuenta cada tanto (manda un GoAway antes)
        # y también se cae por red. Sin handle de reanudación, cada reconexión
        # arrancaba una sesión VIRGEN: se perdía la conversación entera y, si la
        # caída pillaba a VIERNES hablando, la frase moría ahí y no volvía.
        # Con el handle, la sesión nueva continúa la anterior.
        if hasattr(types, "SessionResumptionConfig"):
            try:
                cfg_kwargs["session_resumption"] = types.SessionResumptionConfig(
                    handle=self._resume_handle or None
                )
                if self._resume_handle:
                    print("[VIERNES] Reanudando la sesión anterior (handle guardado).")
            except Exception as _e:
                print(f"[VIERNES] session_resumption no aplicado: {_e}")

        # Temperature directly on LiveConnectConfig (not via deprecated generation_config)
        # Low value = consistent voice tone across reconnects
        try:
            cfg_kwargs["temperature"] = 0.2
        except Exception:
            pass

        # â”€â”€ VAD: faster end-of-speech detection -> lower perceived latency â”€â”€â”€â”€
        # Try typed objects first; fall back to raw dict (SDK version resilience)
        # Ajustes del VAD de la nube. Los valores por defecto son los rápidos de
        # siempre; se pueden aflojar desde config sin tocar código:
        #
        #   "vad_silence_ms": 500        -> espera más silencio antes de cerrar tu
        #                                   turno. Súbelo si VIERNES te corta a
        #                                   media frase cuando hablás despacio o
        #                                   hacés pausas para pensar.
        #   "vad_end_sensitivity": "LOW" -> tarda más en dar por acabada tu frase.
        #                                   Mismo efecto, por otra vía.
        #
        # Cada ms de `vad_silence_ms` es un ms de espera en CADA turno, así que
        # esto es un intercambio directo entre "no me cortes" y "contestá ya".
        _cfg_vad = _leer_config_segura()
        try:
            # [AUDITORÍA] 500 ms (antes 250). Medido con gemini-3.8-live: con 250 ms
            # la pausa natural a media frase ("Hola Viernes, buenos días… ¿cómo
            # estás?") cerraba el turno, el modelo empezaba a contestar, el resto de
            # la frase lo interrumpía y tenía que empezar otra vez: 5-12 s por turno
            # y "El servidor interrumpió el turno" en cadena. Con 500 ms: 1,3-1,9 s.
            _vad_silencio = int(_cfg_vad.get("vad_silence_ms") or 500)
        except Exception:
            _vad_silencio = 500
        _vad_silencio = max(100, min(2000, _vad_silencio))
        _vad_fin = str(_cfg_vad.get("vad_end_sensitivity") or "HIGH").upper()
        if _vad_fin not in ("HIGH", "LOW"):
            _vad_fin = "HIGH"
        _vad_fin = f"END_SENSITIVITY_{_vad_fin}"
        # [AUDITORÍA] Inicio de voz en LOW por defecto (antes HIGH fijo). Con parlantes
        # de portátil y la ganancia automática (hasta 3x), en HIGH el eco y el ruido de
        # la habitación contaban como "el usuario empezó a hablar" y el servidor
        # CANCELABA la respuesta en curso: en los registros, "El servidor interrumpió
        # el turno" varias veces seguidas y respuestas que tardaban 5-13 s. La voz real
        # sigue detectándose; para volver al anterior: "vad_start_sensitivity": "HIGH".
        # [Revisado] HIGH por defecto: con LOW la nube tardaba en notar que el usuario
        # hablaba encima y no soltaba la respuesta vieja (interrumpir costaba). El eco
        # ya se controla con la cola de eco del micrófono; LOW queda como opción.
        _vad_ini = str(_cfg_vad.get("vad_start_sensitivity") or "HIGH").upper()
        if _vad_ini not in ("HIGH", "LOW"):
            _vad_ini = "HIGH"
        _vad_ini = f"START_SENSITIVITY_{_vad_ini}"
        # Con inicio LOW la nube detecta la voz un poco más tarde: más relleno previo
        # para que no se pierda la primera sílaba (no añade espera al final del turno).
        _vad_prefijo = 40 if _vad_ini == "START_SENSITIVITY_HIGH" else 200
        print(f"[VIERNES] VAD: silencio={_vad_silencio}ms inicio={_vad_ini} fin={_vad_fin}")

        _vad_applied = False
        try:
            cfg_kwargs["realtime_input_config"] = types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(
                    # Inicio configurable (LOW por defecto, ver arriba).
                    start_of_speech_sensitivity=_vad_ini,
                    end_of_speech_sensitivity=_vad_fin,
                    prefix_padding_ms=_vad_prefijo,
                    # Este es el número que MÁS se nota en la latencia percibida:
                    # es el silencio que la nube espera antes de dar por cerrada
                    # la frase del usuario. Cada ms de aquí es un ms de espera en
                    # CADA turno, antes de que el modelo empiece a pensar.
                    # 250 ms es el suelo cómodo: por debajo empieza a cortar al
                    # usuario cuando hace una pausa para pensar a media frase.
                    silence_duration_ms=_vad_silencio,
                )
            )
            _vad_applied = True
            print("[VIERNES] VAD config aplicado (typed)")
        except Exception:
            pass

        if not _vad_applied:
            try:
                cfg_kwargs["realtime_input_config"] = {
                    "automatic_activity_detection": {
                        "start_of_speech_sensitivity": _vad_ini,
                        # Mismos valores que la rama typed, incluidos los ajustes
                        # de config: antes esta rama de respaldo era 150 ms MÁS
                        # LENTA por turno, así que en los SDK que no aceptan los
                        # objetos typed VIERNES contestaba peor sin motivo.
                        "end_of_speech_sensitivity": _vad_fin,
                        "prefix_padding_ms": _vad_prefijo,
                        "silence_duration_ms": _vad_silencio,
                    }
                }
                print("[VIERNES] VAD config aplicado (dict)")
            except Exception:
                print("[VIERNES] VAD config no aplicado")

        # â”€â”€ Context compression: prevent session degradation over time â”€â”€â”€â”€â”€â”€â”€â”€
        try:
            # Estos números estaban MAL y era la causa de que VIERNES se quedara
            # pegado justo después de una herramienta que devuelve mucho texto
            # (mirar la pantalla, buscar en internet).
            #
            # El contexto FIJO de la sesión ronda los ~25.000 tokens: el prompt del
            # sistema (~3.000) más los esquemas de las ~70 herramientas (~22.000).
            # Eran ~33.600 antes de compactar prompt y esquemas, y baja más si el
            # usuario apaga herramientas con "tools_disabled" (ver _tools_activas).
            # Con el disparador en 12.000, la sesión nacía muy por encima
            # del umbral sin una sola palabra de conversación, así que la
            # compresión se disparaba de entrada y en cada turno. Y el objetivo
            # (6.000) era MENOR que el contexto fijo, o sea inalcanzable: se
            # pedía comprimir hasta un tamaño por debajo de lo que no se puede
            # tirar. Cada intento es trabajo del servidor antes de poder
            # contestar, y ahí se iba el tiempo.
            #
            # Los valores se calculan a partir del tamaño real medido, pero PEGADOS
            # a él, no lejos. Es un equilibrio con dos formas de equivocarse:
            #
            #  · Umbral por DEBAJO del contexto fijo (lo que había: 12.000): la
            #    compresión se dispara siempre y el objetivo es inalcanzable.
            #  · Umbral muy por ENCIMA (el 80.000 que puse antes): la sesión deja
            #    crecer el contexto hasta ahí, y como CADA turno reprocesa todo el
            #    contexto, la conversación se va volviendo más lenta cuanto más
            #    dura. Cabía en la ventana de 128k del modelo, sí, pero el precio
            #    era latencia creciente.
            #
            # Así que el objetivo se pone justo encima del contexto fijo (para que
            # la compresión pueda completarse recortando solo historial) y el
            # disparador un poco más arriba (para que no salte a cada turno).
            _fijo = self._tokens_contexto_fijo(
                cfg_kwargs["system_instruction"], _tools_declaradas
            )
            _objetivo = _fijo + 10000     # el fijo + buen margen de conversación reciente
            _disparo = _fijo + 32000      # ~32k tokens de margen para evitar disparos frecuentes de compresión
            print(f"[VIERNES] Contexto fijo ~{_fijo} tokens; "
                  f"compresión: disparo={_disparo} objetivo={_objetivo}")
            cfg_kwargs["context_window_compression"] = types.ContextWindowCompressionConfig(
                trigger_tokens=_disparo,
                sliding_window=types.SlidingWindow(target_tokens=_objetivo),
            )
        except Exception as _e:
            print(f"[VIERNES] No pude configurar la compresión de contexto: {_e}")

        # [MEJORA] Modo compatible para el modelo nuevo: sin los ajustes opcionales que
        # puede no aceptar (el resto de VIERNES funciona igual).
        if _ESTADO_MODELO.get("compat") and not _ESTADO_MODELO.get("respaldo"):
            for _k in ("output_audio_config", "context_window_compression"):
                cfg_kwargs.pop(_k, None)
            try:
                if cfg_kwargs.get("speech_config") is not None:
                    cfg_kwargs["speech_config"].language_code = None
            except Exception:
                pass

        # â”€â”€ Thinking budget: disable model reasoning for lowest latency â”€â”€â”€â”€â”€â”€â”€â”€â”€
        # Set directly on LiveConnectConfig (generation_config field is deprecated)
        try:
            cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=0)
        except Exception:
            pass

        return types.LiveConnectConfig(**cfg_kwargs)

    # Tiempo máximo por herramienta. Pasado esto se devuelve una respuesta de
    # todos modos: si el modelo no recibe FunctionResponse se queda esperando
    # para siempre y VIERNES enmudece hasta que el usuario vuelve a hablar.
    _TIMEOUT_TOOL = 45.0
    _TIMEOUT_TOOL_LARGO = 180.0     # herramientas que legítimamente tardan
    _TOOLS_LENTAS = {
        "code_agent", "auto_programmer", "dev_agent", "image_generation",
        "document_creator", "morning_brief", "flight_finder", "noticias",
        "agent_task", "codebase", "screen_process", "screen_vision",
    }

    def _despachar_tools(self, fcs: list):
        """Lanza un grupo de function calls sin bloquear el bucle de recepción.

        Devuelve de inmediato. La ejecución y el envío de la respuesta ocurren en
        una tarea del TaskGroup de la sesión, así que `session.receive()` sigue
        drenándose mientras la herramienta trabaja. Ver el comentario largo en
        `_receive_audio`: esto es lo que evita que las respuestas se acumulen y
        salgan todas de golpe.
        """
        if not fcs:
            return
        crear = self._tg.create_task if self._tg is not None else asyncio.create_task
        try:
            tarea = crear(self._atender_tools(fcs))
        except Exception as e:
            print(f"[VIERNES] No pude lanzar las herramientas: {e}")
            return
        # Referencia fuerte: sin esto el recolector puede llevarse una tarea a
        # medias y la herramienta no llegaría a responder nunca.
        self._tareas_tool.add(tarea)
        tarea.add_done_callback(self._tareas_tool.discard)

    async def _atender_tools(self, fcs: list):
        """Ejecuta el grupo de herramientas y devuelve sus respuestas al modelo.

        Los grupos se serializan con un lock: el modelo espera una respuesta por
        cada llamada que hizo, y encadenar herramientas es lo normal. Serializar
        NO reintroduce el problema anterior, porque lo que importaba era que el
        bucle de recepción quedara libre, y ahora lo está.
        """
        async with self._lock_tools:
            if len(fcs) > 1:
                tareas = [asyncio.create_task(self._execute_tool(fc)) for fc in fcs]
                fn_responses = list(
                    await asyncio.gather(*tareas, return_exceptions=True)
                )
                # Una herramienta que revienta no puede dejar sin respuesta a las
                # demás: el modelo espera una por cada llamada y sin todas se
                # queda bloqueado.
                fn_responses = [
                    r if not isinstance(r, BaseException) else
                    types.FunctionResponse(
                        id=fcs[i].id, name=fcs[i].name,
                        response={"result": f"[ERROR] {fcs[i].name} falló: {r}"},
                    )
                    for i, r in enumerate(fn_responses)
                ]
            else:
                fn_responses = [await self._execute_tool(fcs[0])]

            sesion = self.session
            if sesion is None:
                # La sesión se cayó mientras la herramienta trabajaba. Mandar la
                # respuesta a una sesión muerta solo produce una excepción que
                # tiraría el TaskGroup por segunda vez.
                print("[VIERNES] Sesión cerrada antes de devolver la herramienta; "
                      "se descarta la respuesta.")
                return
            try:
                await sesion.send_tool_response(function_responses=fn_responses)
            except Exception as tool_err:
                # Se propaga a propósito: al correr dentro del TaskGroup de la
                # sesión, esto la tumba y `run()` reconecta, que es exactamente
                # lo que hacía el `raise` de antes.
                print(f"[VIERNES] send_tool_response failed: {tool_err}")
                self._api_1011_tool = getattr(fcs[0], "name", "") if fcs else None
                raise
            # [REPOSO] sleep_mode es mudo POR DISEÑO: no hay respuesta que esperar. Antes se
            # pintaba PROCESANDO y se armaba el vigilante, que a los 6,5 s "empujaba" al modelo
            # para que hablara (justo lo contrario de lo pedido) y la esfera se quedaba en
            # amarillo con VIERNES ya dormido.
            if fcs and all(getattr(fc, "name", "") == "sleep_mode" for fc in fcs):
                try:
                    self.ui.clear_chat_phase()
                    self._hubo_respuesta = True
                    self._cancelar_vigilancia()
                    self._cancelar_procesando()
                    self.ui.set_state(self._estado_reposo())
                except Exception:
                    pass
                return
            # La herramienta terminó: ahora el modelo redacta.
            try:
                self.ui.set_chat_phase("Redactando la respuesta")
                # Sigue procesando, así que la esfera sigue en amarillo.
                # `_execute_tool_inner` la devuelve a reposo al acabar la
                # herramienta, y sin esto el rato que el modelo tarda en redactar
                # se veía como si ya hubiera terminado.
                self._hubo_respuesta = False
                self.ui.set_state("THINKING")
            except Exception:
                pass
            # Vigilar que el modelo conteste algo tras la herramienta. Si se
            # queda mudo, se le da un empujón (ver _armar_vigilancia).
            #
            # La espera se ajusta a lo que tardó la herramienta. Tras una
            # instantánea (`hora_del_sistema` tarda 0,00 s) el modelo debería
            # hablar enseguida, así que quedarse 6,5 s esperando es regalar
            # segundos: en un caso medido, la herramienta acabó al instante, el
            # modelo enmudeció y la respuesta llegó a los 24,6 s. Tras una
            # herramienta lenta se mantiene la espera larga, porque ahí el modelo
            # sí puede estar legítimamente redactando algo con mucho material.
            #
            # Esto solo es seguro desde que el empujón comprueba antes si el
            # silencio tiene explicación (ver `_silencio_justificado`); sin esas
            # guardas, adelantarlo provocaba respuestas dobles.
            # [AUDITORÍA] Siempre 6,5 s. Con 4,5 s tras herramientas rápidas el
            # margen sobre el peor caso medido (4,0 s) era de solo un 12 %: en el
            # log real, tras gmail_control (1,45 s) se empujó al modelo cuando
            # estaba a punto de hablar, el servidor canceló su respuesta
            # ("interrumpió el turno") y luego contestó dos veces.
            self._armar_vigilancia(
                getattr(fcs[0], "name", "") if fcs else "",
                segundos=6.5,
            )

    async def _execute_tool(self, fc) -> types.FunctionResponse:
        """Ejecuta una herramienta con tope de tiempo y respuesta garantizada.

        Sea cual sea el resultado (éxito, error, cuelgue), SIEMPRE se devuelve un
        FunctionResponse. Antes, si una herramienta se quedaba colgada, nunca se
        enviaba respuesta al modelo y la conversación se congelaba: VIERNES decía
        "voy a buscarlo" y no volvía a hablar.
        """
        nombre = getattr(fc, "name", "?")
        tope = (self._TIMEOUT_TOOL_LARGO if nombre in self._TOOLS_LENTAS
                else self._TIMEOUT_TOOL)
        # Se cuenta como trabajo en curso para que la ventana de escucha no expire
        # a media acción. El try/finally garantiza que el contador baja aunque la
        # herramienta falle o agote el tiempo: si se quedara arriba, VIERNES no
        # volvería a pasar a espera nunca.
        self._herramientas_activas += 1
        self._ultima_actividad = time.monotonic()
        # Cuántas veces se ha pedido ESTA herramienta en el turno actual. Una
        # repetición no es un fallo por sí sola (se puede preguntar la hora dos
        # veces), pero dentro del MISMO turno significa una vuelta de red entera
        # regalada, y es la diferencia entre "tardó un momento" y "tardó el
        # doble". Sin dejarlo por escrito no hay forma de saber si el retraso lo
        # pone el modelo o la herramienta.
        veces = self._tools_del_turno.get(nombre, 0) + 1
        self._tools_del_turno[nombre] = veces
        if veces > 1:
            print(f"[VIERNES] ⚠ '{nombre}' se pide por {veces}ª vez en el mismo "
                  f"turno: es una vuelta de red extra.")
        t0 = time.monotonic()
        try:
            return await self._ejecutar_con_tope(fc, nombre, tope)
        finally:
            _dur = time.monotonic() - t0
            # Se guarda para ajustar la espera del vigilante: si la herramienta
            # fue instantánea y el modelo no dice nada, no tiene sentido esperar
            # lo mismo que tras una búsqueda web de cinco segundos.
            self._ultima_duracion_tool = _dur
            print(f"[VIERNES] {nombre} tardó {_dur:.2f}s")
            _mv.registrar("herramienta", nombre=nombre, seg=_dur)
            self._herramientas_activas = max(0, self._herramientas_activas - 1)
            self._ultima_actividad = time.monotonic()

    async def _ejecutar_con_tope(self, fc, nombre: str, tope: float) -> types.FunctionResponse:
        """Cuerpo de _execute_tool, ya contabilizado como trabajo en curso."""
        try:
            return await asyncio.wait_for(self._execute_tool_inner(fc), timeout=tope)
        except asyncio.TimeoutError:
            print(f"[VIERNES] TIMEOUT en '{nombre}' tras {tope:.0f}s")
            self.ui.write_log(f"⏱ '{nombre}' tardó demasiado; sigo adelante.")
            if not self.ui.muted:
                self.ui.set_state(self._estado_reposo())
            return types.FunctionResponse(
                id=fc.id, name=nombre,
                response={"result": (
                    f"[TIMEOUT] '{nombre}' tardó más de {tope:.0f} segundos y se "
                    "canceló. Dile al usuario en UNA frase que esa acción no "
                    "respondió a tiempo y ofrécele reintentar. No te quedes callado."
                )},
            )
        except Exception as e:
            print(f"[VIERNES] fallo inesperado en '{nombre}': {e}")
            traceback.print_exc()
            if not self.ui.muted:
                self.ui.set_state(self._estado_reposo())
            return types.FunctionResponse(
                id=fc.id, name=nombre,
                response={"result": (
                    f"[ERROR] '{nombre}' falló: {e}. Dile al usuario brevemente que "
                    "no pudiste completar esa acción. No te quedes callado."
                )},
            )

    async def _execute_tool_inner(self, fc) -> types.FunctionResponse:
        name = fc.name
        args = dict(fc.args or {})

        print(f"[VIERNES] {name}  {args}")
        self.ui.set_state("THINKING")
        # Contarle al chat qué herramienta se está usando ("Buscando en
        # internet", "Mirando tu pantalla"...). Es lo que más tarda, y sin aviso
        # parecía que VIERNES se había quedado colgado.
        # hora_del_sistema es una lectura instantánea del reloj y se llama en
        # casi cada saludo: anunciarla sería ruido puro.
        if name not in _TOOLS_SILENCIOSAS:
            try:
                self.ui.set_chat_phase_tool(name)
            except Exception:
                pass

        # Los argumentos de la herramienta traen la pregunta ya limpia (p. ej.
        # openrouter_agent {'query': '¿Quién es Albert Einstein?'}), mucho más
        # fiable que la transcripción del micrófono, que llega troceada y con
        # muletillas. Se aprovecha para buscar la imagen de la entidad.
        try:
            for _campo in ("query", "prompt", "text", "question", "q"):
                _valor = args.get(_campo)
                if isinstance(_valor, str) and len(_valor) > 3:
                    self._buscar_imagen_widget(_valor, completa=True)
                    break
        except Exception:
            pass

        # ── Control de acceso por plan ──
        # Bloquea la ejecución de herramientas que el plan del usuario no
        # incluye, sin importar si se piden por voz o por chat. Así un usuario
        # Free no puede crear recordatorios, revisar GitHub, enviar correos ni
        # cambiar la personalización, aunque lo pida hablando.
        try:
            from config.plans import tool_allowed, upgrade_message
            _plan = _plan_actual()
            if not tool_allowed(_plan, name):
                _msg = upgrade_message(name)
                print(f"[PLAN] Bloqueada '{name}' para plan {_plan}.")
                if not self.ui.muted:
                    self.ui.set_state(self._estado_reposo())
                return types.FunctionResponse(
                    id=fc.id, name=name, response={"result": _msg}
                )
        except Exception as e:
            print(f"[PLAN] No se pudo verificar el acceso por plan: {e}")

        if name == "shutdown_jarvis":
            self.ui.write_log("SYS: Apagando VIERNES...")
            # Must quit from Qt main thread  signals are thread-safe
            self.ui._win._shutdown_sig.emit()
            return types.FunctionResponse(
                id=fc.id, name=name,
                response={"result": f"Apagando VIERNES. ¡Hasta luego, {_tratamiento_principal()}!"}
            )

        if name == "ask_user":
            # Cuadro emergente para que el usuario ESCRIBA un dato. Va en un hilo
            # aparte porque bloquea esperando la respuesta: en el bucle de asyncio
            # dejaría la sesión sin atender el audio.
            pregunta = (args.get("question") or "").strip() or "¿Qué necesitás?"
            escrito = await asyncio.get_event_loop().run_in_executor(
                _TOOL_EXECUTOR,
                lambda: self.ui.pedir_dato(
                    pregunta,
                    ayuda=(args.get("hint") or "").strip(),
                    placeholder=(args.get("placeholder") or "").strip(),
                    multilinea=bool(args.get("multiline")),
                ),
            )
            if not self.ui.muted:
                self.ui.set_state(self._estado_reposo())
            if escrito is None:
                salida = (
                    "El usuario cerró el cuadro sin escribir nada. Decile en una "
                    "frase corta que quedó pendiente y esperá a que te lo diga."
                )
            else:
                # Se devuelve marcado para que el modelo no lo confunda con una
                # instrucción nueva: es un DATO que había pedido él.
                salida = (
                    f"El usuario escribió esto: {escrito}\n"
                    "Usalo tal cual para la acción que estabas haciendo y seguí. "
                    "No lo repitas entero en voz alta ni vuelvas a preguntar."
                )
            return types.FunctionResponse(
                id=fc.id, name=name, response={"result": salida}
            )

        if name == "save_memory":
            category = args.get("category", "notes")
            key      = args.get("key", "")
            value    = args.get("value", "")
            if key and value:
                update_memory({category: {key: {"value": value}}})
                print(f"[Memory] ðŸ’¾ save_memory: {category}/{key} = {value}")
            if not self.ui.muted:
                self.ui.set_state(self._estado_reposo())
            return types.FunctionResponse(
                id=fc.id, name=name,
                response={"result": "Memory saved."}
            )

        loop   = asyncio.get_event_loop()
        result = "Done."

        try:
            if name == "hora_del_sistema":
                # Lectura directa del reloj del sistema. Es la única fuente
                # confiable: el reloj interno del modelo está en UTC y se
                # desfasaba varias horas (decía "buenas noches" a las 5 PM).
                result = _contexto_hora_actual()

            elif name == "open_app":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: open_app(parameters=args, response=None, player=self.ui))
                result = r or f"Opened {args.get('app_name')}."

            elif name == "app_control":
                if app_control is None:
                    result = "App control module not available, sir."
                else:
                    _acc = (args.get("action") or "").lower().strip()
                    _app = (args.get("app_name") or "").strip()
                    _VENTANA = {
                        "minimize": "minimize", "minimizar": "minimize",
                        "maximize": "maximize", "maximizar": "maximize",
                        "restore": "restore", "restaurar": "restore",
                        "minimize_all": "minimize_all", "minimizar_todo": "minimize_all",
                        "show_desktop": "minimize_all", "mostrar_escritorio": "minimize_all",
                    }
                    # Sin nombre de app, las acciones de ventana van a
                    # _accion_ventana: es la única que lleva memoria de lo que
                    # minimizó y que verifica el resultado. app_control no
                    # recuerda nada entre llamadas, así que "restáurala" allí
                    # solo podía adivinar.
                    if not _app and _acc in _VENTANA:
                        result = await loop.run_in_executor(
                            _TOOL_EXECUTOR,
                            lambda: self._accion_ventana(_VENTANA[_acc]),
                        )
                    else:
                        _hint_hwnd = self._ventana_objetivo()
                        r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: app_control(parameters=args, response=None, player=self.ui, hint_hwnd=_hint_hwnd))
                        result = r or "Done."
                        # Si cerró o minimizó una app por nombre, actualizar la
                        # memoria para que "restáurala" siga funcionando.
                        if _app and _acc in ("minimize", "minimizar"):
                            self._recordar_por_nombre(_app)

            elif name == "sleep_mode":
                # Reposo PROFUNDO: no basta con dejar de mandar audio. También
                # se callan los avisos de fondo (guardián de pantalla, informes,
                # sugerencias) y se cierra la consola de operaciones, para que el
                # equipo quede de verdad tranquilo. Solo la palabra clave o un
                # recordatorio con hora fijada lo despiertan.
                r = await loop.run_in_executor(_TOOL_EXECUTOR, self._entrar_en_reposo)
                result = r

            elif name == "weather_report":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: weather_action(parameters=args, player=self.ui))
                result = r or "Weather delivered."

            elif name == "browser_control":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: browser_control(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "visual_click":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: visual_click(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "code_agent":
                # hint_hwnd: la ventana que el usuario tenía delante, para que el
                # código se escriba en su editor y no en la ventana de VIERNES.
                # cancelado: permite que DETENER/ESC corte el tecleado a medias.
                # NO se pasa self.speak: speak() inyecta un turno de usuario en la
                # sesión y el modelo lo interpretaría como una orden nueva,
                # encadenando llamadas. El aviso previo se hace con action='solve',
                # que devuelve el plan para anunciarlo, y luego action='apply'.
                _hint = self._ventana_objetivo()
                _cancel = self._stop_requested
                _cancel.clear()
                r = await loop.run_in_executor(
                    _TOOL_EXECUTOR,
                    lambda: code_agent(parameters=args, player=self.ui,
                                       hint_hwnd=_hint, cancelado=_cancel),
                )
                result = r or "Done."



            elif name == "file_controller":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: file_controller(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "send_message":
                # [AUDITORÍA] actions/send_message.py NO existe: esta rama siempre
                # fallaba con "'NoneType' object is not callable". Se reparte según
                # la plataforma a los módulos que sí envían.
                _plat = str(args.get("platform") or "").lower().strip()
                _dest = str(args.get("receiver") or args.get("recipient") or "").strip()
                _txt = str(args.get("message_text") or args.get("message") or "").strip()
                if "whats" in _plat:
                    r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: whatsapp(
                        parameters={"action": "send", "receiver": _dest, "message": _txt}, player=self.ui))
                else:
                    from actions.unified_communications import unified_communications as _uc
                    r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: _uc(
                        parameters={"platform": _plat, "recipient": _dest, "message": _txt,
                                    "subject": args.get("subject", "")}, player=self.ui))
                result = r or f"No pude confirmar el envío a {_dest}."

            elif name == "reminder":
                # [AUDITORÍA] actions/reminder.py leía `time` como un retraso
                # ("5m"): "14:30" no encajaba y el aviso sonaba A LOS 60 s, ignoraba
                # la fecha y se perdía al reiniciar. Se redirige al sistema
                # persistente de `recordatorios`, que entiende fecha + hora.
                _when = " ".join(str(args.get(k) or "").strip() for k in ("date", "time")).strip()
                _rp = {"action": "add", "message": args.get("message", ""),
                       "when": _when or str(args.get("when") or "")}
                if recordatorios is None:
                    result = f"El módulo de recordatorios no está disponible, {_tratamiento_principal()}."
                else:
                    r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: recordatorios(parameters=_rp, player=self.ui))
                    result = r or "No pude programar el recordatorio."

            elif name == "youtube_video":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: youtube_video(parameters=args, response=None, player=self.ui))
                result = r or "Done."

            elif name == "vista_en_vivo":
                # [MEJORA] Pantalla / cámara en vivo hacia la misma conversación
                _modo = str(args.get("modo", "")).lower().strip()
                if _modo == "estado":
                    result = self._vision.estado()
                else:
                    _guiar = str(args.get("guiar", "")).lower() in ("true", "1", "si", "sí", "yes")
                    result = await loop.run_in_executor(
                        _TOOL_EXECUTOR,
                        lambda: self._vision.activar(_modo, args.get("monitor"), _guiar, str(args.get("donde") or "")))
                    # [FIX CÁMARA] NO se espera aquí ni se mandan imágenes mientras la herramienta
                    # está en curso (eso dejaba a VIERNES mudo 9-23 s). La primera foto llega
                    # justo DESPUÉS, como contexto.
                    _preg_v = str(args.get("pregunta") or "").strip()
                    _pregunta_pantalla = str(result).startswith("PREGUNTA_PANTALLA")
                    if not _pregunta_pantalla and ("ACTIVADA" in str(result) or "Cambié:" in str(result)
                                                   or (_preg_v and self._vision.modo)):
                        self._enviar_al_loop(self._vista_como_turno(_preg_v or None))
                    if _preg_v and self._vision.modo and not _pregunta_pantalla:
                        # [AUDITORÍA] Antes el modelo contestaba "a ciegas" (la primera
                        # imagen aún no había llegado) o se quedaba esperando. Ahora dice
                        # una frase corta y la imagen le llega enseguida CON la pregunta.
                        result = (f"{result}\nLa primera imagen te llega en un instante junto con "
                                  "la pregunta del usuario. Por ahora di SOLO una frase muy corta "
                                  "como «Déjeme ver, señor.» y nada más.")

            elif name in ("screen_vision", "screen_process") and self._usar_vista_en_vivo():
                # [MEJORA] "¿Qué hay en mi pantalla?" / "¿cómo estoy vestido?": en vez de una foto
                # suelta a otro modelo (lenta, y el modelo se quedaba CALLADO esperándola), se usa
                # la vista EN VIVO y el propio VIERNES responde mirando.
                # [AUDITORÍA] screen_process con angle=camera va a la CÁMARA (antes no se redirigía).
                _ang = str(args.get("angle") or "").lower()
                _quiere = "camara" if (name == "screen_process" and _ang.startswith("cam")) else "pantalla"
                if name == "screen_process" and not _ang and self._vision.modo == "camara":
                    _quiere = "camara"
                _ya = self._vision.modo == _quiere
                _r_act = ""
                if not _ya:
                    _r_act = await loop.run_in_executor(
                        _TOOL_EXECUTOR, lambda: self._vision.activar(
                            # En screen_vision el 0 significaba "toda la pantalla" (valor por
                            # defecto), no "todas juntas": se trata como "sin indicar".
                            _quiere, (None if args.get("monitor") in (0, "0", "") else args.get("monitor")),
                            False, str(args.get("donde") or "")))
                # Varias pantallas y el usuario no dijo cuál: se le pregunta (no se enciende nada).
                if str(_r_act).startswith("PREGUNTA_PANTALLA") or "No existe la pantalla" in str(_r_act):
                    result = _r_act
                else:
                    _que = "la cámara" if _quiere == "camara" else "la pantalla"
                    _preg = str(args.get("question") or args.get("text") or "") or \
                        "Describe brevemente lo que ves y ofrece ayuda."
                    # [FIX CÁMARA] Se responde YA y la imagen llega enseguida en un mensaje aparte,
                    # junto con la pregunta; ahí VIERNES contesta mirando.
                    self._enviar_al_loop(self._vista_como_turno(_preg))
                    result = (f"Mirando {_que}: en un instante te llega la imagen con la pregunta. "
                              "Por ahora di SOLO una frase muy corta como «Déjeme ver, señor.» y nada más.")

            elif name == "screen_process" or name == "screen_vision":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: screen_vision(parameters=args, player=self.ui))
                result = r or "No pude analizar la imagen/pantalla."

            elif name == "computer_settings":
                # [AUDITORÍA] Antes el volumen y las ventanas se resolvían AQUÍ, en el
                # hilo de asyncio (pycaw/COM, pyautogui y sleeps de _accion_ventana):
                # congelaba el audio de la conversación. Ahora todo va al executor,
                # y el volumen usa una sola implementación (actions/computer_settings).
                action = str(args.get("action", "")).lower().strip()
                _ventanas = {
                    "window_minimize": "minimize", "minimize": "minimize", "minimizar": "minimize",
                    "window_maximize": "maximize", "maximize": "maximize", "maximizar": "maximize",
                    "restore": "restore", "restaurar": "restore", "window_restore": "restore",
                    "minimize_all": "minimize_all", "minimizar_todo": "minimize_all",
                    "show_desktop": "minimize_all", "mostrar_escritorio": "minimize_all",
                }
                if action in _ventanas:
                    _acc = _ventanas[action]
                    result = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: self._accion_ventana(_acc))
                elif computer_settings is None:
                    result = "El módulo de ajustes del sistema no está disponible."
                else:
                    r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: computer_settings(parameters=args, response=None, player=self.ui))
                    result = r or "No obtuve respuesta del ajuste solicitado."

            elif name == "desktop_control":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: desktop_control(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "code_helper":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: code_helper(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Done."
                # Archivo guardado: mostrar tarjeta con botón "Abrir carpeta" (sin código)
                if r and r.startswith("__FILE_SAVED__"):
                    parts = r.split("|")
                    full_path = parts[1] if len(parts) > 1 else ""
                    fname = parts[2] if len(parts) > 2 else "archivo"
                    flang = parts[3] if len(parts) > 3 else ""
                    # Campo extra opcional "AVISO:<motivo>": el archivo se guardó
                    # pero no compila. Se le dice al modelo para que lo admita en
                    # vez de confirmar un trabajo que quedó roto.
                    aviso = ""
                    for extra in parts[4:]:
                        if extra.startswith("AVISO:"):
                            aviso = extra[6:].strip()
                    self.ui.add_file_card(full_path, fname, flang)
                    # Se informa la ruta REAL: si el usuario pidió el escritorio,
                    # el modelo debe saberlo para poder ejecutar el archivo luego.
                    carpeta = os.path.dirname(full_path) or "(desconocida)"
                    nice = f"Archivo '{fname}' guardado en: {full_path}"
                    if not self._active_conv_id:
                        conv = create_conversation(mode="chat")
                        self._active_conv_id = conv["id"]
                    add_message(self._active_conv_id, "assistant", f"[ARCHIVO] {nice}")
                    # Para el modelo: ruta absoluta explícita + cómo ejecutarlo.
                    result = (
                        f"Archivo guardado correctamente.\n"
                        f"RUTA_ABSOLUTA: {full_path}\n"
                        f"CARPETA: {carpeta}\n"
                        "[Si el usuario pidió ejecutarlo, usa terminal_agent con esta "
                        "RUTA_ABSOLUTA entre comillas dobles. NO uses '~' en el comando.]"
                    )
                    if aviso:
                        result = (
                            f"Archivo guardado en {full_path}, PERO el código NO "
                            f"compila: {aviso}.\n"
                            "[Decíle al usuario en UNA frase que el archivo quedó "
                            "guardado pero tiene ese error, y ofrecele corregirlo. "
                            "NO digas que quedó listo ni lo ejecutes todavía.]"
                        )
                # Solo mostrar código (action=show): inyectar al chat con resaltado
                elif r and "```" in r:
                    self.ui.add_chat_message(r, "asistente")
                    if not self._active_conv_id:
                        conv = create_conversation(mode="chat")
                        self._active_conv_id = conv["id"]
                    add_message(self._active_conv_id, "assistant", r)

            elif name == "dev_agent":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: dev_agent(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Done."

            elif name == "agent_task":
                from agent.task_queue import get_queue, TaskPriority
                priority_map = {"low": TaskPriority.LOW, "normal": TaskPriority.NORMAL, "high": TaskPriority.HIGH}
                priority = priority_map.get(args.get("priority", "normal").lower(), TaskPriority.NORMAL)
                task_id  = get_queue().submit(goal=args.get("goal", ""), priority=priority, speak=self.speak)
                result   = f"Task started (ID: {task_id})."

            elif name == "web_search":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: web_search_action(parameters=args, player=self.ui))
                result = r or "Done."
            elif name == "file_processor":
                if not args.get("file_path") and self.ui.current_file:
                    args["file_path"] = self.ui.current_file
                r = await loop.run_in_executor(
                    _TOOL_EXECUTOR,
                    lambda: file_processor(parameters=args, player=self.ui, speak=self.speak)
                )
                result = r or "Done."

            elif name == "computer_control":
                # Se pasa la ventana que el usuario tenía delante: el scroll y
                # los clics deben ir ahí, no a la ventana de VIERNES.
                _hint = self._ventana_objetivo()
                # [SEGURIDAD] Alt+F4 con la ventana de VIERNES delante la cierra a ELLA: pasó al
                # decirle «cierra la pantalla» con la vista en vivo (el modelo no encontró app
                # que cerrar, probó Alt+F4 y VIERNES se apagó solo). Aquí no se manda: si estaba
                # mirando algo, se apaga la vista; si no, se explica.
                _teclas = str(args.get("keys") or args.get("key") or args.get("hotkey") or "")
                if "alt+f4" in _teclas.lower().replace(" ", "") and self._jarvis_en_primer_plano():
                    if self._vision.modo:
                        _ap = await loop.run_in_executor(_TOOL_EXECUTOR, self._vision.apagar)
                        result = (f"{_ap} No mandé Alt+F4 porque la ventana activa es la de VIERNES. "
                                  "Confírmale al usuario en una frase corta que dejaste de mirar.")
                    else:
                        result = ("No mandé Alt+F4: la ventana activa es la propia de VIERNES y se cerraría "
                                  "él mismo. Pregúntale al usuario qué ventana quiere cerrar.")
                else:
                    r = await loop.run_in_executor(
                        _TOOL_EXECUTOR,
                        lambda: computer_control(parameters=args, player=self.ui, hint_hwnd=_hint),
                    )
                    result = r or "Done."

            elif name == "game_updater":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: game_updater(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Done."

            elif name == "flight_finder":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: flight_finder(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "google_calendar":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: google_calendar(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "spotify_control":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: spotify_control(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "rgb_control":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: rgb_control(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "scheduler":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: scheduler(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Done."

            elif name == "google_drive":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: google_drive(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "google_maps":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: google_maps(parameters=args, player=self.ui))
                result = r or "Done."
                # Si se abrió un mapa, esperar a que cargue y leer la pantalla para datos reales
                if result.startswith("MAP_OPENED|"):
                    parts = result.split("|")
                    map_action = parts[1] if len(parts) > 1 else ""
                    # Esperar a que Google Maps cargue. Eran 3 s fijos; 2 s
                    # alcanza para que el mapa pinte y son 1 s menos de silencio
                    # en cada consulta de mapas. Si aun así llegara en blanco, el
                    # except de abajo cae al mensaje base en vez de romper.
                    await asyncio.sleep(2.0)
                    # Leer pantalla para obtener datos reales
                    try:
                        if screen_vision:
                            if map_action in ("directions", "directions_nearest"):
                                vision_q = (
                                    "Lee los datos de la ruta que muestra Google Maps en pantalla: "
                                    "el nombre/dirección del destino, el tiempo estimado, la distancia, "
                                    "y el nombre de la vía principal. Responde con esos datos de forma concisa."
                                )
                            else:
                                vision_q = (
                                    "Lee los resultados que muestra Google Maps en pantalla: "
                                    "los nombres de los lugares, sus direcciones, calificaciones y distancias. "
                                    "Lista los primeros 3-4 resultados de forma concisa."
                                )
                            sv_result = await loop.run_in_executor(
                                _TOOL_EXECUTOR,
                                lambda: screen_vision(parameters={"action": "question", "question": vision_q}, player=self.ui)
                            )
                            if sv_result:
                                result = sv_result
                    except Exception:
                        # Si falla screen_vision, usar el mensaje base (después del MAP_OPENED|...)
                        result = result.split("|")[-1] if "|" in result else result

            elif name == "gmail_control":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: gmail_control(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "rules_engine":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: rules_engine(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "user_profile":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: user_profile(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "goals":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: goals(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "tareas":
                if tareas is None:
                    result = f"El módulo de tareas no está disponible, {_tratamiento_principal()}."
                else:
                    r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: tareas(parameters=args, player=self.ui))
                    result = r or "Done."
                    # Refrescar la lista en la interfaz si está abierta
                    try:
                        self.ui._eval_js("if (window.recargarTareas) window.recargarTareas();")
                    except Exception:
                        pass

            elif name == "recordatorios":
                if recordatorios is None:
                    result = f"El módulo de recordatorios no está disponible, {_tratamiento_principal()}."
                else:
                    r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: recordatorios(parameters=args, player=self.ui))
                    result = r or "Done."
                    # Refrescar la lista en la interfaz si está abierta
                    try:
                        self.ui._eval_js("if (window.recargarRecordatorios) window.recargarRecordatorios();")
                    except Exception:
                        pass

            elif name == "sismos":
                if sismos is None:
                    result = f"El módulo de sismos no está disponible, {_tratamiento_principal()}."
                else:
                    r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: sismos(parameters=args, player=self.ui))
                    result = r or "Done."

            elif name == "git_control":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: git_control(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "codebase":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: codebase(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "knowledge_base":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: knowledge_base(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "whatsapp":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: whatsapp(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "social_media":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: social_media(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "windows_settings":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: windows_settings(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "document_creator":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: document_creator(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "image_generation":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: image_generation(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "smart_home":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: smart_home(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "system_monitor":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: system_monitor(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "tiktok_analyzer":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: tiktok_analyzer(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "arca_invoice":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: arca_invoice(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "accessibility":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: accessibility(parameters=args, player=self.ui))
                result = r or "Done."



            elif name == "morning_brief":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: morning_brief(parameters=args, player=self.ui))
                result = r or "Aquí está tu informe del día."

            elif name == "noticias":
                if noticias_action:
                    self.ui.write_log(" Consultando noticias...")
                    r = await loop.run_in_executor(
                        _TOOL_EXECUTOR, lambda: noticias_action(parameters=args, player=self.ui)
                    )
                    result = r or "No encontré noticias en este momento."
                else:
                    result = "El módulo de noticias no está disponible."

            elif name == "vision_guardian":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: vision_guardian(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "screen_reader":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: screen_reader(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "accessibility_overlay":
                r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: accessibility_overlay(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "openrouter_agent":
                if openrouter_agent:
                    # Se delega la tarea a OpenRouter
                    self.ui.write_log(" Delegando tarea a OpenRouter...")
                    r = await loop.run_in_executor(
                        _TOOL_EXECUTOR, 
                        lambda: openrouter_agent(
                            query=args.get("query", ""),
                            model=args.get("model", "google/gemini-2.5-flash")
                        )
                    )
                    result = r or "Error al procesar con OpenRouter."
                else:
                    result = "Módulo openrouter_agent no encontrado."

            elif name == "resolver_ejercicio":
                if resolver_ejercicio:
                    self.ui.write_log(" Resolviendo el ejercicio...")
                    self.ui._ultima_solucion = ""
                    r = await loop.run_in_executor(
                        _TOOL_EXECUTOR,
                        lambda: resolver_ejercicio(parameters=args, player=self.ui)
                    )
                    result = r or "Ejercicio resuelto."
                    # La herramienta ya pintó la solución en el chat; acá se
                    # guarda en la conversación para que siga estando al
                    # recargar el historial (add_chat_message solo pinta).
                    _sol = getattr(self.ui, "_ultima_solucion", "")
                    if _sol:
                        if not self._active_conv_id:
                            conv = create_conversation(mode="chat")
                            self._active_conv_id = conv["id"]
                        add_message(self._active_conv_id, "assistant", _sol)
                else:
                    result = "Módulo resolver_ejercicio no encontrado."

            elif name == "terminal_agent":
                if terminal_agent:
                    self.ui.write_log(" Ejecutando en Terminal...")
                    r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: terminal_agent(parameters=args, player=self.ui))
                    result = r or "Comando ejecutado."
                else:
                    result = "Módulo terminal_agent no encontrado."

            elif name == "native_ui":
                if native_ui:
                    self.ui.write_log(" UI Nativa en acción...")
                    r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: native_ui(parameters=args, player=self.ui))
                    result = r or "Acción de UI completada."
                else:
                    result = "Módulo native_ui no encontrado."

            elif name == "jarvis_ui_control":
                action_ui = args.get("action", "").lower()
                widget_name = args.get("widget", "").lower()
                if action_ui == "minimize":
                    try:
                        self.ui.showMinimized()
                        result = "Interfaz de usuario minimizada."
                    except Exception as ui_e:
                        result = f"Error al minimizar: {ui_e}"
                elif action_ui == "restore":
                    try:
                        self.ui.showNormal()
                        result = "Interfaz de usuario restaurada."
                    except Exception as ui_e:
                        result = f"Error al restaurar: {ui_e}"
                elif action_ui == "hide_all":
                    self.ui.write_log("__hide__")
                    result = "Todos los widgets ocultados."
                elif action_ui in ("show", "hide", "toggle"):
                    if widget_name == "main_window" or not widget_name:
                        if action_ui == "show":
                            try:
                                self.ui.showNormal()
                                result = "Interfaz de usuario restaurada."
                            except Exception as ui_e:
                                result = f"Error al restaurar: {ui_e}"
                        else:
                            self.ui.write_log("__hide__")
                            result = "Todos los widgets ocultados."
                    else:
                        cmd = "__widget_show__" if action_ui in ("show", "toggle") else "__widget_close__"
                        self.ui.write_log(f"{cmd}:{widget_name}")
                        result = f"Widget '{widget_name}' {'mostrado' if 'show' in cmd else 'ocultado'}."
                else:
                    result = f"Acción de UI desconocida: {action_ui}"

            else:
                # Herramientas sin rama propia (create_qr_code, tool_creator y las
                # creadas en caliente). [AUDITORÍA] Antes se importaba y ejecutaba
                # CUALQUIER `actions.<name>` que el modelo nombrara, incluidas las
                # desactivadas. Ahora solo las que el modelo tiene declaradas, y el
                # import va al executor (el primero de qrcode/PIL bloqueaba el audio).
                import inspect
                _permitidas = {t.get("name") for t in (getattr(self, "_tools_declaradas", None) or _tools_activas())}
                if name not in _permitidas or not re.fullmatch(r"[a-z][a-z0-9_]{1,60}", name or ""):
                    result = f"La herramienta '{name}' no existe o está desactivada."
                else:
                    try:
                        module = await loop.run_in_executor(
                            _TOOL_EXECUTOR, lambda: importlib.import_module(f"actions.{name}"))
                        func = getattr(module, name)
                    except Exception as dyn_e:
                        func = None
                        result = f"No pude cargar la herramienta '{name}': {dyn_e}"
                    if func is not None:
                        sig = inspect.signature(func)
                        kwargs = {"parameters": args, "player": self.ui}
                        if "speak" in sig.parameters:
                            kwargs["speak"] = self.speak
                        r = await loop.run_in_executor(_TOOL_EXECUTOR, lambda: func(**kwargs))
                        result = r or f"La herramienta {name} no devolvió resultado."

        except Exception as e:
            result = f"Tool '{name}' failed: {e}"
            traceback.print_exc()
            self.speak_error(name, e)

        # Costumbres: se aprende el DETALLE y la hora (ver core/habitos.py).
        #
        # Aquí había DOS registros por cada llamada a herramienta: este y el viejo
        # `record_action`, que leía y reescribía `user_profile.json` COMPLETO cada
        # vez para incrementar un contador que no se usaba en ninguna decisión. Dos
        # ciclos de disco por acción, y el contador ya está cubierto por el
        # historial nuevo, que además guarda cuándo y con qué. Se quitó el
        # duplicado; la función sigue existiendo para la herramienta `user_profile`.
        try:
            _TOOL_EXECUTOR.submit(self._anotar_costumbre, name, args)
        except Exception:
            pass

        if self.ui.muted:
            self.ui.set_state("MUTED")
        else:
            self.ui.set_state(self._estado_reposo())

        print(f"[VIERNES] {name} -> {str(result)[:80]}")

        # ── Datos para el usuario vs órdenes para el modelo ──────────────────
        # Una herramienta puede devolver las dos cosas: el material (titulares,
        # agenda) y las instrucciones de cómo presentarlo. Se parten AQUÍ, antes
        # de repartirlas, porque van a sitios distintos: el cuerpo es lo único
        # que puede ver el usuario y lo único que se puede mandar a leer tal
        # cual; las instrucciones solo viajan al modelo.
        #
        # Esto arregla un fallo concreto: VIERNES daba el informe matutino y acto
        # seguido leía en voz alta las instrucciones de cómo darlo.
        _cuerpo, _instrucciones = separar_instrucciones(str(result or ""))

        # Cuando TTS está OFF, mostrar el resultado completo del tool en el chat
        # (porque Gemini solo resumirá brevemente por audio/texto).
        # Se excluyen las de _TOOLS_SIN_VOLCADO: su resultado es contexto para el
        # modelo o material que va a redactar enseguida, así que volcarlo tal
        # cual filtraba instrucciones internas y duplicaba la respuesta.
        if (name not in _TOOLS_SIN_VOLCADO
                and not self.ui.tts_enabled
                and result and len(str(result)) > 100):
            # Del cuerpo, y encima filtrado: las marcas entre corchetes son
            # instrucciones internas para el modelo, no texto para el usuario.
            _limpio = _sin_instrucciones_internas(_cuerpo)
            if _limpio:
                self.ui.add_chat_message(_limpio, "asistente")

        # ── Presupuesto de voz: material largo, de a tramos ──────────────────
        # Si lo que devolvió la herramienta no cabe en un turno de voz, al modelo
        # se le da SOLO el primer tramo y el resto queda en cola (ver
        # _encolar_lectura). Así nunca intenta meter diez minutos de lectura en un
        # turno, que es cuando corta a media frase y se queda callado.
        #
        # Solo con TTS encendido: sin voz no hay límite que respetar, y el chat ya
        # recibe el texto completo arriba.
        salida = result
        if (self.ui.tts_enabled
                and name in _TOOLS_LECTURA
                and _cuerpo and len(_cuerpo) > self._umbral_troceo()):
            try:
                # Se trocea SOLO el cuerpo. Las instrucciones se le pasan aparte
                # y por delante de la cabecera: dentro del tramo caerían bajo el
                # «leé esto TAL CUAL» y las recitaría.
                primero = self._encolar_lectura(name, _cuerpo, _instrucciones)
                if primero:
                    salida = primero
            except Exception as _le:
                print(f"[VIERNES] no pude trocear la lectura de '{name}': {_le}")

        return types.FunctionResponse(
            id=fc.id, name=name,
            response={"result": salida}
        )

    async def _enviar_medio(self, datos: bytes, mime: str):
        """[MEJORA] Envía audio o imagen por la vía moderna de la API.

        Antes todo iba por `media=` con mime "audio/pcm" a secas: el modelo anterior lo
        aceptaba, pero el nuevo IGNORA ese camino (no transcribía ni contestaba nada).
        Ahora: audio con su frecuencia declarada por `audio=`, imágenes por `video=`.
        """
        if getattr(self, "_modelo_actual", LIVE_MODEL_ANTERIOR) == LIVE_MODEL_ANTERIOR:
            # Con el modelo anterior, EXACTAMENTE la vía de siempre (probada y funcionando)
            await self.session.send_realtime_input(media={"data": datos, "mime_type": mime})
            return
        if mime.startswith("image/"):
            await self.session.send_realtime_input(video=types.Blob(data=datos, mime_type=mime))
        elif mime.startswith("audio/"):
            if "rate=" not in mime:
                mime = f"audio/pcm;rate={SEND_SAMPLE_RATE}"
            await self.session.send_realtime_input(audio=types.Blob(data=datos, mime_type=mime))
        else:
            await self.session.send_realtime_input(media={"data": datos, "mime_type": mime})

    async def _send_realtime(self):
        while True:
            msg = await self.out_queue.get()
            # Se agrupan los bloques de AUDIO pendientes y se envían FUSIONADOS en un solo
            # mensaje. Antes se hacía un `send_realtime_input` por bloque de 16 ms:
            # cada uno es un frame WebSocket con su ida y vuelta, así que al
            # volcar el prebuffer se encolaban decenas de envíos y el arranque de
            # la frase llegaba tarde al modelo.
            # [MEJORA] Las imágenes (vista en vivo) van SIEMPRE solas: pegar dos JPEG
            # en un mismo envío daña la imagen.
            mime = msg.get("mime_type", "audio/pcm")
            if mime.startswith("image/"):
                await self._enviar_medio(msg["data"], mime)
                continue
            trozos = [msg["data"]]
            imagenes = []
            while not self.out_queue.empty() and len(trozos) < 64:
                try:
                    extra = self.out_queue.get_nowait()
                except Exception:
                    break
                m_extra = extra.get("mime_type", mime)
                if m_extra.startswith("image/"):
                    imagenes.append(extra)
                    continue
                if m_extra != mime:
                    # Otro tipo de medio: se envía aparte para no mezclarlo.
                    await self._enviar_medio(b"".join(trozos), mime)
                    trozos = [extra["data"]]
                    mime = m_extra
                    continue
                trozos.append(extra["data"])
            await self._enviar_medio(b"".join(trozos), mime)
            for img in imagenes:
                await self._enviar_medio(img["data"], img["mime_type"])

    async def _track_user_window(self):
        """Continuously track the foreground window.
        Always stores the last non-JARVIS window for minimize/maximize/switch."""
        user32 = _ct_user32()
        while True:
            try:
                hw = user32.GetForegroundWindow()
                if _es_ventana_del_usuario(hw):
                    self._last_user_hwnd = hw
            except Exception:
                pass
            await asyncio.sleep(0.3)

    async def _listen_audio(self):
        print("[VIERNES] Mic iniciado")
        self._paso_arranque("Optimizando experiencia de usuario", 5)
        loop = asyncio.get_event_loop()

        # Control automático de ganancia: normaliza el volumen de entrada para que
        # hablar bajito o lejos del micrófono siga funcionando. Se crea aquí, en
        # cada (re)conexión, para que los ajustes se recarguen sin reiniciar.
        try:
            from core.mic_gain import desde_config
            self._agc = desde_config(_leer_config_segura())
            print(f"[MIC] Normalización de volumen "
                  f"{'activada' if self._agc.activo else 'desactivada'} "
                  f"(objetivo={self._agc.objetivo:.3f}, tope={self._agc.maximo:.0f}x)")
        except Exception as e:
            self._agc = None
            print(f"[MIC] Normalización no disponible: {e}")

        # Vigilante del micrófono: si el flujo está abierto pero NUNCA entra
        # señal (micrófono silenciado en Windows, nivel a cero, dispositivo
        # equivocado o desconectado), VIERNES se quedaba callado para siempre sin
        # decir nada, porque desde dentro no hay ningún error. Ahora lo cuenta.
        vigilante = None
        try:
            from core.mic_check import VigilanteMicrofono

            def _avisar_mic(mensaje: str):
                print(f"[MIC] {mensaje}")
                try:
                    self.ui.write_log(f"⚠ {mensaje}")
                except Exception:
                    pass
                try:
                    self.ui.add_chat_message(mensaje, "asistente")
                except Exception:
                    pass

            vigilante = VigilanteMicrofono(_avisar_mic)
            self._vigilante_mic = vigilante
        except Exception as e:
            print(f"[MIC] Vigilante no disponible: {e}")

        def _encolar(*datos: bytes):
            """Mete audio en la cola de salida desde el hilo del micrófono.

            Acepta varios bloques de una vez: al despertar con la palabra clave
            hay que volcar ~1,5 s de prebuffer (decenas de bloques) y hacer un
            `call_soon_threadsafe` por cada uno bloqueaba el hilo del micrófono
            justo en el momento más sensible, el arranque de la frase.
            """
            if not datos:
                return
            # Sin sesión viva no hay a dónde mandarlo. Encolarlo igual solo
            # llenaría la cola con audio que nadie va a enviar y desplazaría al
            # que llegue cuando la sesión vuelva.
            #
            # Pero SÍ se cuenta. Antes este camino era un `return` mudo, y es el
            # que se recorre durante toda una reconexión: la usuaria hablaba, su
            # voz se tiraba bloque a bloque y no quedaba ni rastro en el log ni un
            # aviso en pantalla. "Le hablo y no me escucha", literalmente, sin
            # forma de saber por qué.
            cola = self.out_queue
            if cola is None or self.session is None:
                self._avisar_audio_perdido(len(datos), "la sesión está reconectando")
                return

            def _run(bloques=datos):
                perdidos = 0
                for d in bloques:
                    try:
                        cola.put_nowait({"data": d, "mime_type": "audio/pcm"})
                    except Exception:
                        perdidos += 1
                if perdidos:
                    # Antes esto era un `except: pass` mudo. Descartar audio del
                    # usuario es exactamente el síntoma de "no me escucha", así
                    # que como mínimo tiene que quedar rastro en el log.
                    self._avisar_audio_perdido(perdidos)

            try:
                loop.call_soon_threadsafe(_run)
            except Exception:
                # El loop puede estar cerrándose por una reconexión. No es
                # recuperable desde el hilo del micrófono; se descarta el bloque,
                # pero se cuenta.
                self._avisar_audio_perdido(len(datos))

        # ¿Está la puerta del micrófono cerrada ahora mismo? En una lista de un
        # elemento porque el callback no puede reasignar variables del closure y
        # `nonlocal` en un callback de tiempo real no aporta nada frente a esto.
        _puerta_cerrada = [False]
        # [MEJORA] Interrumpir con la voz. Mientras VIERNES habla el micrófono NO se envía
        # (se oiría a sí mismo), pero se ESCUCHA localmente: si el usuario habla claramente
        # por encima del eco del parlante durante ~0,3 s, VIERNES se calla y se le manda lo
        # que el usuario acaba de decir. Umbral adaptativo al eco de cada equipo.
        try:
            _cfg_bi = _leer_config_segura()
        except Exception:
            _cfg_bi = {}
        _bi = {
            "activo": bool(_cfg_bi.get("interrumpir_con_voz", True)),
            # Ajustado para evitar auto-interrupciones por eco de altavoces integrados/laptops
            # sin auriculares, manteniendo la capacidad de interrumpir hablándole con voz clara.
            # [AUDITORÍA] Recalibrado con medición real en este equipo (el micrófono
            # Realtek de matriz ya cancela el eco por hardware): con VIERNES sonando el
            # micrófono queda en mediana 0,0015 / p90 0,011 / máx 0,047. Antes se exigía
            # 0,045 sostenido 290 ms sobre el audio YA amplificado hasta 3x: había que
            # gritar. Ahora se mide el nivel crudo, mínimo 0,018 y ~160 ms de voz.
            # factor: cuánto debe superar la voz sostenida al techo del eco (más alto = más difícil)
            # 1.4: con la voz de gemini-3.8 (más aguda y fuerte que la de 2.5) el eco
            # llegaba a 1,3-1,5x el techo aprendido y 1.25 daba falsas alarmas.
            # [AUDITORÍA] Conservador a propósito: en la prueba real el eco de la voz
            # de 3.8 llegó a 1,8x el techo aprendido en pasajes fuertes. Un corte en
            # falso en medio de una respuesta es peor que tener que alzar un poco la
            # voz para interrumpir. Con audífonos: "interrupcion_nativa": true.
            # [INTERRUPCIÓN] Más sensible (antes factor 2.0 y mínimo 0,03). Con el suelo
            # en 0,03 había que gritar: la voz normal en este micrófono ronda 0,005-0,02.
            # Sensibilizar es barato desde que una falsa alarma solo PAUSA la respuesta
            # y se reanuda sola si el servidor no confirma voz (ver _interrumpir_por_voz).
            "factor": float(_cfg_bi.get("sensibilidad_interrupcion", 1.7)),
            "minimo": float(_cfg_bi.get("minimo_interrupcion", 0.014)), "bloques": 1,
            "st_max": 0.0, "rms_max": 0.0, "bl": 0,
            "techo": 0.0, "hist": [], "n": 0,
            "piso": 0.0, "seguidos": 0, "t0": 0.0, "habla": False, "buf": [],
        }
        try:
            # 800 ms (antes 350): medido con gemini-3.8 por parlantes, la reverberación
            # de su voz llegaba al servidor al reabrir el micrófono, la transcribía
            # ("el", "de", "por") y VIERNES contestaba a palabras que nadie dijo.
            _cola_eco = max(0, min(1500, int(_cfg_bi.get("cola_eco_ms", 600)))) / 1000.0
        except Exception:
            _cola_eco = 0.6
        # [AUDITORÍA] Cancelación de eco (core/eco.py). Con ella, "me hablan encima"
        # se decide sobre la voz del micrófono MENOS la voz de VIERNES (que él mismo
        # conoce porque la está reproduciendo), no sobre el volumen crudo. Medido
        # en simulación: ~12-15 dB de eco restado; la interrupción se detecta a los
        # ~0,1 s de empezar a hablar, sin falsos positivos por el eco. El detector
        # viejo por volumen queda de respaldo ("cancelacion_eco": false).
        _eco = getattr(self, "_eco", None)
        # Apagado por defecto: en este equipo el micrófono Realtek de matriz ya procesa
        # el eco por hardware y el filtro no llegó a converger en la prueba real.
        # Probarlo en otros equipos: "cancelacion_eco": true.
        if _eco is None and bool(_cfg_bi.get("cancelacion_eco", False)):
            try:
                from core.eco import CanceladorEco
                _eco = CanceladorEco(factor=float(_cfg_bi.get("sensibilidad_interrupcion_eco", 2.2)))
                self._eco = _eco
            except Exception as _ee:
                print(f"[ECO] No disponible, uso el detector por volumen: {_ee}")
                _eco = None
        _bi_eco = {"buf": [], "decide": False}
        # [AUDITORÍA] Reconocimiento LOCAL de "para / detente / basta / silencio /
        # Viernes" mientras VIERNES habla (core/parar_voz.py). Medido con el eco real
        # de este equipo: 0 falsas alarmas en 69 s de su voz, y esas palabras
        # reconocidas 65 de 65 veces. Es lo que permite cortar una noticia larga
        # con un «para» corto, que el detector de volumen no alcanzaba a confirmar.
        _pv = {"det": getattr(self, "_detector_parar", None), "buf": collections.deque(maxlen=50),
               "n": 0, "ocupado": False}
        if _pv["det"] is None and bool(_cfg_bi.get("parar_por_voz", True)):
            try:
                from core.parar_voz import DetectorParar
                _md = _buscar_modelo_vosk()
                if _md:
                    _pv["det"] = DetectorParar(_md)
                    self._detector_parar = _pv["det"] if _pv["det"].disponible else None
                    _pv["det"] = self._detector_parar
            except Exception as _pe:
                print(f"[PARAR] no disponible: {_pe}")

        def _parar_oido(palabra: str):
            _pv["ocupado"] = False
            if not self._is_speaking and not getattr(self, "_barge_pendiente", 0.0):
                return
            print(f"[VIERNES] Oí «{palabra}» mientras hablaba: me callo y escucho.")
            try:
                self._interrumpir_por_voz()
                loop.call_soon_threadsafe(self._confirmar_interrupcion)
            except Exception as _e:
                print(f"[PARAR] {_e}")
        # Confirmación local de interrupción (voz con el parlante en pausa). Umbral
        # medido: habitación 0,0003-0,003; voz a distancia normal 0,02-0,05.
        _conf = {"hist": [], "umbral": float(_cfg_bi.get("umbral_confirmar_interrupcion", 0.015))}
        _nativo = bool(_cfg_bi.get("interrupcion_nativa", False))
        # En modo nativo el que decide es el servidor: el detector local sobra.
        _bi["activo"] = _bi["activo"] and not _nativo
        if _nativo:
            print("[VIERNES] Interrupción nativa ACTIVA: el micrófono transmite mientras "
                  "hablo (usar con audífonos).")

        def callback(indata, frames, time_info, status):
            # Nivel de audio: sirve tanto para la esfera como para el VAD del
            # gestor de atención, así que se calcula una sola vez.
            # La suma de cuadrados se acumula en int64 explícitamente: en int16
            # (el tipo del micrófono) desbordaría y el nivel saldría absurdo, lo
            # que dejaría el VAD y la palabra clave sin funcionar.
            muestras = None
            try:
                muestras = indata.reshape(-1)
                suma = float(np.einsum("i,i->", muestras, muestras, dtype=np.int64))
                rms = (suma / muestras.size) ** 0.5 / 32768.0
            except Exception:
                rms = 0.0

            # Nivel crudo (sin ganancia automática): es el que usa el detector de
            # interrupción; la ganancia inflaba el eco igual que la voz.
            rms_crudo = rms

            # [AUDITORÍA] Confirmación LOCAL de una interrupción. Con el parlante en
            # pausa ya no hay eco: si el micrófono sigue oyendo voz, es el usuario.
            # Antes se esperaba a la transcripción del servidor, que tarda más de
            # 1,2 s: se tomaba por falsa alarma y VIERNES seguía hablando encima.
            _bp = getattr(self, "_barge_pendiente", 0.0)
            if _bp:
                _dt = time.monotonic() - _bp
                if _dt >= 0.3:                        # parlante y reverberación ya callaron
                    _conf["hist"].append(rms_crudo > _conf["umbral"])
                    _conf["hist"] = _conf["hist"][-10:]
                    if sum(_conf["hist"]) >= 5:
                        _conf["hist"] = []
                        print(f"[VIERNES] Interrupción confirmada en local ({_dt:.2f}s).")
                        _mv.registrar("barge_confirmado", seg=_dt, via="local")
                        try:
                            loop.call_soon_threadsafe(self._confirmar_interrupcion)
                        except Exception:
                            pass
                    elif _dt >= 1.0 and sum(_conf["hist"]) <= 1:
                        # Silencio total con el parlante parado: falsa alarma.
                        _conf["hist"] = []
                        self._barge_pendiente = 0.0
                        print("[VIERNES] Falsa alarma de interrupción (silencio): sigo hablando.")
                        _mv.registrar("barge_falso", via="silencio")
            elif _conf["hist"]:
                _conf["hist"] = []

            # Cancelación de eco ANTES de la ganancia automática: el filtro necesita
            # un camino de eco estable, y la ganancia cambia bloque a bloque.
            _aec = None
            if _eco is not None and muestras is not None and _eco.activo():
                _aec = _eco.procesar(muestras, hablando=_bi_eco["decide"])
                if _aec is not None and _eco.convergido:
                    # Lo que sigue (esfera, Vosk, la nube) recibe el micrófono YA
                    # sin el eco de VIERNES: se acaba el "se oye a sí mismo".
                    muestras = _aec[0]
                    rms = _aec[2]

            # Normalización del volumen. Va ANTES que todo lo demás para que el
            # VAD local, Vosk y el VAD de Gemini vean la misma señal ya corregida.
            # Es lo que permite hablarle bajito: sin esto, un micrófono flojo hace
            # que el servidor no dé por empezado el turno y VIERNES no contesta,
            # aunque el audio le haya llegado. Solo amplifica, nunca atenúa.
            if muestras is not None and self._agc is not None:
                try:
                    muestras, rms = self._agc.procesar(muestras, rms)
                except Exception:
                    pass

            # Se observa ANTES de cualquier retorno anticipado: si se hiciera más
            # abajo, con la palabra clave sin detectar nunca (que es justo lo que
            # pasa con el micrófono muteado) el vigilante no vería ni un bloque y
            # no avisaría jamás.
            if vigilante is not None:
                vigilante.observar(rms)

            with self._speaking_lock:
                jarvis_speaking = self._is_speaking

            # En reposo, VIERNES está callado POR DEFINICIÓN. Si el flag dice que
            # está hablando, el flag miente: quedó colgado (un turno que murió sin
            # `turn_complete`, una reconexión a media frase). Y creerle tiene un
            # precio altísimo, porque este `return` está ANTES del detector de la
            # palabra clave: con el flag pegado en True, VIERNES se queda sordo a su
            # propio nombre y no hay forma de despertarlo salvo reiniciar.
            #
            # Así que en reposo no se le hace caso, y además se corrige, que es la
            # única manera de que un flag colgado no se quede colgado para siempre.
            # Escucha local de "para" mientras habla: cada ~0,3 s se revisan los
            # últimos 0,8 s en un hilo aparte (nunca bloquea el micrófono).
            if jarvis_speaking and _pv["det"] is not None and not self.ui.muted:
                _pv["buf"].append((muestras if muestras is not None else indata).tobytes())
                _pv["n"] += 1
                if _pv["n"] >= 19 and not _pv["ocupado"] and len(_pv["buf"]) >= 30:
                    _pv["n"] = 0
                    _pv["ocupado"] = True
                    _audio = b"".join(list(_pv["buf"])[-50:])

                    def _analizar(_a=_audio):
                        try:
                            w = _pv["det"].palabra(_a)
                            # Qué oye Vosk por encima del eco (primeras 300 veces): sirve
                            # para saber por qué a veces «Viernes» no corta.
                            _tx = getattr(_pv["det"], "ultimo_texto", "")
                            if _tx and _pv.get("log", 0) < 300:
                                _pv["log"] = _pv.get("log", 0) + 1
                                _mv.registrar("vosk_oyo", texto=_tx[:60], corta=bool(w))
                            if w:
                                _parar_oido(w)
                        finally:
                            _pv["ocupado"] = False
                    threading.Thread(target=_analizar, daemon=True, name="parar-voz").start()
            elif _pv["buf"]:
                _pv["buf"].clear()
                _pv["n"] = 0

            if jarvis_speaking and self.atencion is not None and self.atencion.dormido:
                print("[VIERNES] En reposo con el flag de 'hablando' colgado: "
                      "lo corrijo para no quedarme sordo.")
                self.set_speaking(False)
                jarvis_speaking = False

            if (jarvis_speaking and not self.ui.muted and _bi["activo"]
                    and _eco is not None and _aec is not None and _eco.convergido):
                # Detector sobre el residuo del cancelador de eco.
                _bi_eco["buf"].append(_aec[0].tobytes())
                if len(_bi_eco["buf"]) > 25:          # ~0,4 s de lo que dijo el usuario
                    _bi_eco["buf"].pop(0)
                _bi_eco["decide"] = _eco.detector.observar(_aec[1], _aec[2], _aec[3], _eco.rms_eco)
                if _bi_eco["decide"]:
                    _bloques = list(_bi_eco["buf"])
                    _bi_eco["buf"].clear()
                    _bi_eco["decide"] = False
                    _eco.detector.reiniciar_ventana()
                    try:
                        self._interrumpir_por_voz()
                    except Exception as _ie:
                        print(f"[VIERNES] Interrupción por voz falló: {_ie}")
                    _puerta_cerrada[0] = False
                    # [AUDITORÍA] NO se reenvía lo grabado antes: contiene la voz de
                    # VIERNES rebotando y el servidor la tomaba por el usuario.
                    return
            elif jarvis_speaking and not self.ui.muted and _bi["activo"]:
                # Respaldo: detector por volumen (sin cancelación de eco, o mientras
                # el filtro todavía no aprendió el eco de la sala).
                if _eco is not None and _aec is not None:
                    try:
                        _eco.detector.observar(_aec[1], _aec[2], _aec[3], _eco.rms_eco)
                    except Exception:
                        pass
                _ahora = time.monotonic()
                _bi["buf"].append((muestras if muestras is not None else indata).tobytes())
                if len(_bi["buf"]) > 30:
                    _bi["buf"].pop(0)
                # [AUDITORÍA] Detector por voz SOSTENIDA, calibrado con el eco real de
                # este equipo. La voz de VIERNES por el parlante llega al micrófono en
                # ráfagas cortas (sílabas: p99 0,03, picos 0,06); la voz de quien le
                # habla encima es sostenida. Se mira el 5º valor más bajo de los
                # últimos 16 bloques (256 ms): solo sube si 12 de 16 bloques están
                # altos. Se compara con el techo que ese estadístico alcanza con el
                # eco solo (aprendido y recordado entre respuestas).
                # Medido: 27 s de VIERNES sonando -> 0 falsas interrupciones; voz del
                # usuario detectada en ~0,2-0,4 s. (Antes: nivel amplificado 3x contra
                # 0,045 durante 290 ms: había que gritar.)
                _r = rms_crudo
                _bi["rms_max"] = max(_bi["rms_max"], _r)
                _bi["bl"] += 1
                _bi["hist"].append(_r)
                if len(_bi["hist"]) > 16:
                    _bi["hist"].pop(0)
                if not _bi["habla"]:
                    _bi.update(habla=True, t0=_ahora, n=0)
                _bi["n"] += 1
                if len(_bi["hist"]) >= 16:
                    _st = sorted(_bi["hist"])[4]
                    _techo = _bi["techo"]
                    _bi["st_max"] = max(_bi["st_max"], _st)
                    # [CORTES] 60 bloques (~1 s) de solo APRENDER el eco al empezar cada
                    # respuesta. Medido: dos «interrupciones claras» a los 23 y 32 bloques
                    # (0,4 s) con ratio 4-5x: no era el usuario, era el arranque de la voz de
                    # VIERNES, más fuerte que el eco aprendido en un pasaje tranquilo anterior.
                    # Eso cortaba la respuesta nada más empezar. En ese primer segundo
                    # siguen cortando las palabras «Viernes», «para», etc. (reconocimiento local).
                    if _bi["n"] > 60 and _st > max(_bi["minimo"], _techo * _bi["factor"]):
                        _bi["seguidos"] = _bi["bloques"]
                        _bi["ratio"] = _st / max(_techo, 1e-4)
                        print(f"[VIERNES] Voz encima detectada (nivel {_st:.3f}, eco {_techo:.3f}).")
                    else:
                        # techo del eco sostenido: sube al instante, olvida despacio
                        _bi["techo"] = max(_st, _techo * 0.9995)
                if True:
                    if _bi["seguidos"] >= _bi["bloques"]:
                        _bloques = list(_bi["buf"])
                        _ratio = _bi.get("ratio", 0.0)
                        _mv.registrar("nivel_interrupcion", disparo=True, bloques=_bi["bl"],
                                      st_max=round(_bi["st_max"], 4), rms_max=round(_bi["rms_max"], 4),
                                      techo_eco=round(_bi["techo"], 4), ratio=round(_ratio, 2))
                        _bi.update(habla=False, seguidos=0, buf=[], hist=[], ratio=0.0,
                                   st_max=0.0, rms_max=0.0, bl=0)
                        try:
                            self._interrumpir_por_voz()
                            # [AUDITORÍA] Voz sostenida al 2,5x del eco o más (en el
                            # registro real: 0,033 contra 0,011 = 3x): no es eco, es el
                            # usuario. Se corta YA, sin esperar confirmación. Antes un
                            # «para» corto terminaba antes de la verificación, se tomaba
                            # por falsa alarma y VIERNES seguía leyendo la noticia.
                            if _ratio >= 2.5:
                                print(f"[VIERNES] Interrupción clara ({_ratio:.1f}x el eco): corto ya.")
                                loop.call_soon_threadsafe(self._confirmar_interrupcion)
                        except Exception as _ie:
                            print(f"[VIERNES] Interrupción por voz falló: {_ie}")
                        _puerta_cerrada[0] = False
                        # [AUDITORÍA] NO se reenvía lo grabado antes (_bloques): tiene
                        # la voz de VIERNES rebotando en el parlante, el servidor la oía
                        # ("son", "son las"), creía que era el usuario y cortaba cada
                        # respuesta en cadena. Se manda solo el audio de AHORA, con el
                        # parlante ya en pausa (ver _mic_abre_en).
                        return
            if not jarvis_speaking:
                if _bi["habla"]:
                    # [INTERRUPCIÓN] Resumen de niveles de este tramo de habla de VIERNES:
                    # sirve para afinar el umbral con números y no a ojo.
                    if _bi["bl"] >= 60:
                        _mv.registrar("nivel_interrupcion", bloques=_bi["bl"],
                                      st_max=round(_bi["st_max"], 4), rms_max=round(_bi["rms_max"], 4),
                                      techo_eco=round(_bi["techo"], 4), minimo=_bi["minimo"],
                                      factor=_bi["factor"])
                    _bi.update(habla=False, seguidos=0, buf=[], hist=[],
                               st_max=0.0, rms_max=0.0, bl=0)
                if _bi_eco["buf"] or _bi_eco["decide"]:
                    _bi_eco["buf"].clear()
                    _bi_eco["decide"] = False
                    if _eco is not None:
                        _eco.detector.reiniciar_ventana()

            # [AUDITORÍA] Interrupción NATIVA de Gemini ("interrupcion_nativa": true):
            # el micrófono sigue transmitiendo mientras VIERNES habla y es el propio
            # servidor quien corta su respuesta al oír al usuario, escucha lo nuevo y
            # contesta. Es la experiencia más fluida, pero SOLO con audífonos: con
            # parlantes, medido en este equipo, el eco y las voces de la habitación
            # lo interrumpieron 3 veces en 23 s de habla.
            if jarvis_speaking and _nativo and not self.ui.muted:
                jarvis_speaking = False

            if jarvis_speaking or self.ui.muted:
                # La puerta está cerrada antes del gestor de atención: mientras
                # VIERNES habla no se envía nada (si no, se oiría a sí mismo), y
                # con el micrófono silenciado tampoco.
                #
                # Hay que AVISAR al gestor de que se cerró, y esto es nuevo: su
                # prebuffer se quedaba congelado con 1,5 s de audio de antes de la
                # pausa, y al volcarse después llegaba a la nube pegado al audio
                # de ahora, como si fuera una sola frase. El servidor resolvía el
                # turno alrededor de la parte vieja y VIERNES contestaba a la
                # pregunta ANTERIOR. Se avisa una sola vez por episodio para no
                # trabajar en cada bloque de 16 ms.
                if not _puerta_cerrada[0]:
                    _puerta_cerrada[0] = True
                    gestor_p = self.atencion
                    if gestor_p is not None:
                        try:
                            gestor_p.microfono_en_pausa(
                                "hablando" if jarvis_speaking else "silenciado"
                            )
                        except Exception:
                            pass
                if jarvis_speaking:
                    # La esfera sigue reflejando el audio mientras habla.
                    try:
                        self.ui.set_audio_level(min(1.0, rms * 15))
                    except Exception:
                        pass
                return

            # [AUDITORÍA] Cola de eco. Con parlantes de portátil la voz de VIERNES
            # sigue rebotando en la habitación unos cientos de ms después de que
            # el altavoz calla; con la ganancia automática (hasta 3x) ese eco llega
            # a la nube como "el usuario habló" y el servidor cancela el turno
            # ("El servidor interrumpió el turno" en cadena). Se mantiene el
            # micrófono cerrado un instante más tras cada respuesta.
            # Tras pausar por una posible interrupción, el parlante todavía suelta su
            # búfer (~0,2 s): ese instante no se transmite.
            if time.monotonic() < getattr(self, "_mic_abre_en", 0.0):
                return
            _t_fin = getattr(self, "_fin_habla_t", 0.0)
            # Con el eco ya restado, la cola apenas hace falta: 80 ms de margen.
            _cola = 0.08 if (_eco is not None and _eco.convergido) else _cola_eco
            # Voz fuerte en la cola de eco = el usuario contesta enseguida: pasa. La
            # reverberación de la voz de VIERNES cae por debajo de 0,02 casi al
            # instante; sin esto se perdía el principio de una respuesta rápida.
            if _t_fin and time.monotonic() - _t_fin < _cola and rms_crudo < 0.025:
                return

            _puerta_cerrada[0] = False

            # A partir de aquí se usa SIEMPRE el audio ya normalizado, no `indata`.
            pcm = (muestras if muestras is not None else indata).tobytes()

            gestor = self.atencion
            if gestor is None:
                # Sin gestor de atención: comportamiento clásico, todo se envía.
                try:
                    self.ui.set_audio_level(min(1.0, rms * 18))
                except Exception:
                    pass
                _encolar(pcm)
                return

            try:
                transmitir = gestor.procesar(pcm, rms)
            except Exception as e:
                print(f"[VIERNES] Atención: {e}")
                transmitir = True

            if not transmitir:
                # En espera de la palabra clave: la esfera se queda quieta para
                # que se vea de un vistazo que VIERNES no está transmitiendo.
                try:
                    self.ui.set_audio_level(0.0)
                except Exception:
                    pass
                return

            try:
                self.ui.set_audio_level(min(1.0, rms * 18))
            except Exception:
                pass

            # Constancia de que tu voz SÍ está saliendo hacia la nube.
            #
            # Hasta ahora este camino —el normal, el que se recorre cuando todo
            # va bien— no dejaba ni una línea en el log. Así que ante un "le
            # hablo y no me escucha" era imposible saber dónde se cortaba: si el
            # micrófono no captaba, si el gestor de atención no abría, si el
            # audio no se enviaba, o si la nube recibía y no contestaba. Cuatro
            # causas con arreglos distintos y ninguna forma de distinguirlas.
            #
            # Una línea cada pocos segundos mientras se transmite, con cuánto se
            # mandó y si la nube ya transcribió algo, responde eso de un vistazo.
            self._contar_transmision(rms)

            # Audio previo a la palabra clave: sin esto, "Viernes, ¿qué hora es?"
            # llegaría cortado y solo se oiría el final de la frase. Va todo en
            # una sola entrega junto al bloque actual.
            previos = tuple(gestor.tomar_prebuffer())
            if previos:
                if _MIC_DEBUG:
                    print(f"[MIC] Volcando {len(previos)} bloques previos "
                          f"(~{len(previos) * 16} ms) junto al bloque actual.")
                _encolar(*previos, pcm)
            else:
                _encolar(pcm)

        try:
            # Read mic_device from config (None = system default)
            _mic_device = None
            try:
                _cfg = json.loads(API_CONFIG_PATH.read_text(encoding="utf-8"))
                _mic_idx = _cfg.get("mic_device", None)
                if _mic_idx is not None and int(_mic_idx) >= 0:
                    _mic_device = int(_mic_idx)
            except Exception:
                pass

            # Validate that the configured device is actually an input device
            def _find_valid_input_device(preferred):
                """Return (device_index_or_None, max_input_channels) for a valid input device."""
                if preferred is not None:
                    try:
                        info = sd.query_devices(preferred)
                        if int(info.get('max_input_channels', 0)) > 0:
                            return preferred, int(info['max_input_channels'])
                        else:
                            print(f"[VIERNES] Device {preferred} ('{info.get('name','')}') is not an input device, searching for alternative...")
                    except Exception as e:
                        print(f"[VIERNES] Device {preferred} not accessible: {e}")

                # Try system default input device
                try:
                    default_input = sd.default.device[0]
                    if default_input is not None and default_input >= 0:
                        info = sd.query_devices(default_input)
                        if int(info.get('max_input_channels', 0)) > 0:
                            print(f"[VIERNES] Using system default input: {default_input} ('{info.get('name','')}')")
                            return default_input, int(info['max_input_channels'])
                except Exception:
                    pass

                # Scan all devices and pick the first valid input
                try:
                    all_devs = sd.query_devices()
                    for idx, dev in enumerate(all_devs):
                        if int(dev.get('max_input_channels', 0)) > 0:
                            print(f"[VIERNES] Auto-detected input device: {idx} ('{dev.get('name','')}')")
                            return idx, int(dev['max_input_channels'])
                except Exception:
                    pass

                # Last resort: let sounddevice pick (None)
                return None, 1

            _mic_device, _max_ch = _find_valid_input_device(_mic_device)
            _dev_channels = min(_max_ch, 2) if _max_ch > 0 else 1
            print(f"[VIERNES] Usando mic device: {_mic_device} (channels: {_dev_channels})")

            # Wrap callback to downmix to mono if device provides more than 1 channel
            _actual_callback = callback
            if _dev_channels > CHANNELS:
                _orig_callback = callback
                def _actual_callback(indata, frames, time_info, status):
                    # Downmix multi-channel to mono by averaging channels
                    mono = indata.mean(axis=1, keepdims=True).astype("int16")
                    _orig_callback(mono, frames, time_info, status)

            with sd.InputStream(
                samplerate=SEND_SAMPLE_RATE,
                channels=_dev_channels,
                dtype="int16",
                blocksize=CHUNK_SIZE,
                device=_mic_device,
                callback=_actual_callback,
            ):
                print("[VIERNES] Mic stream open")
                # La sesión está abierta y el micrófono está capturando: desde
                # aquí el audio del usuario ya llega a algún sitio (antes de esto
                # `_encolar` volvía sin sesión y se descartaba). Es condición
                # necesaria para decir "ya podés hablar", pero no la única: falta
                # la precarga de imágenes, así que se tacha el pendiente y el
                # "LISTO" lo dice el que termine último.
                self._arranque_cumplido("microfono")
                while True:
                    await asyncio.sleep(0.01)  # 10ms  máxima responsividad del mic
        except Exception as e:
            print(f"[VIERNES] Mic: {e}")
            raise

    async def _receive_audio(self):
        print("[VIERNES] Recv iniciado")
        out_buf, in_buf = [], []
        _first_chunk   = True
        _last_tool     = None   # track which tool was executing when error hit

        try:
            while True:
                async for response in self.session.receive():

                    # ── Handle de reanudación ─────────────────────────────────
                    # El servidor lo renueva cada pocos segundos. Se guarda el
                    # último para que una reconexión continúe esta conversación
                    # en vez de empezar de cero.
                    _sru = getattr(response, "session_resumption_update", None)
                    if _sru is not None:
                        try:
                            if getattr(_sru, "resumable", False) and getattr(_sru, "new_handle", None):
                                self._resume_handle = _sru.new_handle
                        except Exception:
                            pass

                    # ── GoAway: la nube avisa que va a cerrar la sesión ───────
                    # Este era un silencio sin explicación: el socket se cerraba a
                    # mitad de una frase y había que esperar la reconexión. Ahora
                    # se reconecta a propósito, y esperando a que termine de
                    # hablar, así que el corte cae en un hueco.
                    _ga = getattr(response, "go_away", None)
                    if _ga is not None:
                        _resta = getattr(_ga, "time_left", None)
                        print(f"[VIERNES] GoAway del servidor (queda {_resta}); "
                              f"reconectando de forma ordenada.")
                        self._programar_reconexion_ordenada()

                    if response.data:
                        # Latencia percibida del turno de voz: desde el último
                        # trozo de transcripción de lo que dijiste hasta el
                        # primer audio de respuesta. Incluye el silencio que
                        # espera el VAD de la nube, el pensar del modelo y las
                        # vueltas de herramientas, que es justo el conjunto que
                        # se siente como "tarda".
                        if self._t_fin_habla is not None:
                            print(f"[VIERNES] primera respuesta a los "
                                  f"{time.monotonic() - self._t_fin_habla:.2f}s "
                                  f"de tu última palabra transcrita")
                            _mv.registrar("primer_audio", seg=time.monotonic() - self._t_fin_habla)
                            self._t_fin_habla = None
                        # Ya hay respuesta: el vigilante no debe empujar.
                        self._hubo_respuesta = True
                        self._mudos_seguidos = 0
                        # Momento del último audio recibido. Lo usa el vigilante
                        # de `_play_audio` para detectar que el turno murió sin
                        # avisar y soltar el flag de "hablando".
                        self._ultimo_audio_recibido = time.monotonic()
                        self._cancelar_vigilancia()
                        # Empezó a contestar: ya no está "procesando".
                        self._cancelar_procesando()
                        try:
                            self._fluidez.cancelar_espera()
                        except Exception:
                            pass
                        # [AUDITORÍA] Audio nuevo = turno nuevo. Si quedó puesto el
                        # fin de turno de una interrupción o del turno anterior, el
                        # reproductor cortaría el habla en el primer hueco de red
                        # (>50 ms), reabriría el micrófono y el eco provocaría otra
                        # "interrupción" en cascada.
                        # [AUDITORÍA] Tras interrumpir con la voz, el resto de la
                        # respuesta VIEJA se descarta SIN marcar "hablando". Antes
                        # se llamaba a set_speaking(True) igual, eso cerraba el
                        # micrófono y la frase del usuario se cortaba a los pocos
                        # ms: "no se deja interrumpir". El descarte dura hasta que
                        # el servidor cierra ese turno (interrupted/turn_complete).
                        # (Sin `continue`: el mismo mensaje puede traer también
                        # server_content, que se procesa abajo igualmente.)
                        self._turno_abierto = True
                        if time.monotonic() >= getattr(self, "_descartar_audio_hasta", 0.0):
                            if self._turn_done_event and self._turn_done_event.is_set():
                                self._turn_done_event.clear()
                            # Cerrar de inmediato la compuerta del micrófono para que
                            # el audio del altavoz no pueda rebotar al WebSocket de Gemini
                            # Con la mordaza puesta (DETENER, "para", reposo) el audio se
                            # descarta y NO se marca "hablando": antes el flag alternaba
                            # SPEAKING/ASLEEP decenas de veces por segundo en reposo.
                            if not self._stop_requested.is_set():
                                if not self._is_speaking and not getattr(self, "_barge_pendiente", 0.0):
                                    self.set_speaking(True)
                                self.audio_in_queue.put_nowait(response.data)

                    if response.server_content:
                        sc = response.server_content

                        # ── Interrupción avisada por el servidor ─────────────
                        # La nube manda `interrupted` cuando descarta lo que
                        # estaba generando. Hasta ahora NO se miraba, y eso deja
                        # un rastro muy concreto: el audio que ya estaba en la
                        # cola de reproducción se seguía oyendo, así que VIERNES
                        # contestaba algo que el servidor había cancelado —la
                        # respuesta de la pregunta ANTERIOR—. Y mientras ese
                        # audio sonaba, `_is_speaking` seguía en True y el
                        # micrófono estaba cerrado, de modo que lo que la usuaria
                        # dijera encima se perdía entero.
                        if getattr(sc, "interrupted", False):
                            print("[VIERNES] El servidor interrumpió el turno: "
                                  "descarto el audio que quedaba por sonar.")
                            _mv.registrar("interrumpido_servidor")
                            self._barge_pendiente = 0.0
                            # El turno viejo murió: lo que llegue ahora es la
                            # respuesta a lo que el usuario acaba de decir.
                            self._descartar_audio_hasta = 0.0
                            self._turno_abierto = False
                            await self._drain_audio_queue()
                            self._cancelar_lectura("turno interrumpido")
                            self._cancelar_vigilancia()
                            self._cancelar_procesando()
                            if self._turn_done_event:
                                self._turn_done_event.set()
                            try:
                                self.ui.clear_chat_phase()
                            except Exception:
                                pass

                        # Manejar respuestas TEXT (cuando TTS está OFF)
                        # El texto se descarta igual que el audio cuando hay una
                        # interrupción: el modelo sigue generando del lado del
                        # servidor, así que sin esta guarda VIERNES callaba pero
                        # el subtítulo seguía creciendo solo.
                        if hasattr(sc, 'model_turn') and sc.model_turn and hasattr(sc.model_turn, 'parts'):
                            for part in sc.model_turn.parts:
                                if hasattr(part, 'text') and part.text:
                                    txt = _clean_transcript(part.text)
                                    if txt and not self._stop_requested.is_set():
                                        out_buf.append(txt)
                                        if _first_chunk:
                                            self.ui.clear_jarvis_response()
                                            _first_chunk = False
                                        self.ui.stream_jarvis_chunk(txt)

                        if sc.output_transcription and sc.output_transcription.text:
                            txt = _clean_transcript(sc.output_transcription.text)
                            if txt and not self._stop_requested.is_set():
                                # Con TTS apagado no llega audio, solo esto: aquí
                                # también cuenta como que ya hubo respuesta.
                                self._hubo_respuesta = True
                                self._cancelar_vigilancia()
                                # Con TTS apagado no hay audio que dispare
                                # SPEAKING, así que el amarillo se apaga aquí.
                                self._cancelar_procesando()
                                out_buf.append(txt)
                                if _first_chunk:
                                    self.ui.clear_jarvis_response()
                                    _first_chunk = False
                                self.ui.stream_jarvis_chunk(txt)

                        if sc.input_transcription and sc.input_transcription.text:
                            txt = _clean_transcript(sc.input_transcription.text)
                            if txt:
                                # El servidor oyó palabras: si había una interrupción
                                # local pendiente, es real.
                                self._confirmar_interrupcion()
                                # El usuario está hablando: ya no hace falta
                                # empujar al modelo, sería interrumpirle.
                                self._cancelar_vigilancia()
                                # Y si estaba leyendo algo largo, se abandona: el
                                # usuario pidió otra cosa, seguir con el tramo 7
                                # de 9 encima de su pregunta es lo peor posible.
                                if self._cola_lectura:
                                    self._cancelar_lectura("el usuario habló")
                                # La nube confirma que hay habla dirigida a
                                # VIERNES: se alarga la ventana de atención.
                                self._renovar_atencion("usuario hablando")
                                # [AUDITORÍA] Una frase nueva del usuario es un
                                # turno nuevo: si quedó puesta la mordaza de un
                                # DETENER anterior (sin turn_complete después), la
                                # respuesta a ESTA pregunta se descartaba entera
                                # y VIERNES "contestaba" sin voz.
                                if self._stop_requested.is_set():
                                    self._stop_requested.clear()
                                # El usuario sigue hablando: se reprograma la
                                # cuenta atrás, así que PROCESANDO solo aparece
                                # cuando de verdad se calla.
                                self._hubo_respuesta = False
                                self._marcar_procesando()
                                # [AUDITORÍA] Con la vista en vivo prendida, una imagen de ESTE
                                # momento para que conteste sobre lo que se ve ahora.
                                try:
                                    if self._vision.modo:
                                        _t = time.monotonic()
                                        if _t - getattr(self, "_ult_fresca", 0.0) > 2.0:
                                            self._ult_fresca = _t
                                            self._vision.pedir_fresca()
                                except Exception:
                                    pass
                                # Se reprograma con cada trozo, así que al final
                                # queda el instante en que dejaste de hablar.
                                self._t_fin_habla = time.monotonic()
                                self._ultima_voz_usuario = self._t_fin_habla
                                in_buf.append(txt)
                                self._texto_usuario_turno = " ".join(in_buf)
                                # [AUDITORÍA] "Para", "detente", "cállate"… dicho por
                                # voz: antes el modelo lo recibía como una pregunta más
                                # y CONTESTABA ("de acuerdo, señor, me detengo…") en vez
                                # de callarse. Ahora es igual que el botón DETENER: se
                                # corta ya y la respuesta a esa orden se descarta.
                                if _es_orden_de_parar(self._texto_usuario_turno):
                                    print("[VIERNES] Orden de voz «parar»: me callo.")
                                    self._on_stop_pressed()
                                # Buscar la imagen EN CUANTO se entiende la
                                # pregunta, no al final del turno: en
                                # turn_complete VIERNES ya terminó de hablar y el
                                # panel se estaba cerrando, así que la imagen
                                # llegaba tarde y no se veía.
                                self._buscar_imagen_widget(" ".join(in_buf))

                        if sc.turn_complete:
                            # Si había un descarte por interrupción de voz, el turno
                            # viejo ya terminó: la próxima respuesta debe sonar.
                            self._descartar_audio_hasta = 0.0
                            self._turno_abierto = False
                            # Turno cerrado: un vigilante pendiente ya no aplica.
                            self._cancelar_vigilancia()
                            self._cancelar_procesando()
                            # Contador de herramientas por turno a cero: lo que
                            # se pida a partir de aquí es de un turno nuevo.
                            self._tools_del_turno.clear()
                            # [AUDITORÍA] Un 1011 posterior ya no ocurre "durante"
                            # esta herramienta: sin esto, la reconexión decía al
                            # modelo que confirmara una acción de hace minutos.
                            if self._herramientas_activas == 0:
                                _last_tool = None
                            # Hubo un turno completo: la sesión funciona.
                            self._cierres_rapidos = 0
                            self._turnos_en_sesion = getattr(self, "_turnos_en_sesion", 0) + 1
                            _mv.registrar("turno_completo")
                            self._t_fin_habla = None
                            # Red de seguridad: si el turno acabó sin texto en el
                            # chat, la burbuja de estado se cierra aquí y no se
                            # queda girando para siempre.
                            try:
                                self.ui.clear_chat_phase()
                            except Exception:
                                pass
                            # code_agent trabaja en dos fases: 'solve' analiza y
                            # anuncia el plan, 'apply' lo escribe. Si el modelo
                            # anuncia y se le olvida la segunda llamada, VIERNES
                            # decía "ahora lo escribo" y no escribía nada. Aquí se
                            # dispara la escritura sin depender de que se acuerde.
                            self._aplicar_plan_pendiente()
                            # Hubo conversación de verdad: la ventana de escucha
                            # se reinicia entera para que el usuario pueda seguir
                            # hablando sin repetir "VIERNES" en cada frase.
                            self._renovar_atencion("respuesta dada")
                            # Snapshot the user's window RIGHT before VIERNES starts processing
                            try:
                                _hw2 = _ct_user32().GetForegroundWindow()
                                if _es_ventana_del_usuario(_hw2):
                                    self._last_user_hwnd = _hw2
                            except Exception:
                                pass
                            self._stop_requested.clear()
                            if self._turn_done_event:
                                self._turn_done_event.set()
                            full_in = " ".join(in_buf).strip()
                            full_out = " ".join(out_buf).strip()
                            # Reintento con la frase COMPLETA: la transcripción
                            # llega por trozos y el nombre puede haber quedado
                            # partido en el primer intento.
                            if full_in:
                                self._buscar_imagen_widget(full_in, completa=True)
                            # Save conversation messages
                            if full_in or full_out:
                                if not self._active_conv_id:
                                    conv = create_conversation(mode="chat")
                                    self._active_conv_id = conv["id"]
                                # En segundo plano: escribir el historial son dos
                                # ciclos completos de disco y aquí el usuario está
                                # esperando oír la respuesta. Es un registro, nada
                                # del turno siguiente depende de que ya esté.
                                if full_in:
                                    add_message_bg(self._active_conv_id, "user", full_in)
                                if full_out:
                                    add_message_bg(self._active_conv_id, "assistant", full_out)
                            if full_in:
                                self.ui.write_log(f"Tú: {full_in}")
                                self._fire_phrase_triggers(full_in)
                            # Aprender la asociación frase -> acciones de ESTE
                            # turno. Va aquí porque es el único punto donde están
                            # las dos mitades juntas: lo que dijo y lo que se
                            # acabó haciendo.
                            self._aprender_del_turno(full_in)
                            in_buf = []
                            out_buf = []
                            self._texto_usuario_turno = ""
                            # Nuevo turno: se permite volver a buscar imagen.
                            self._ultima_entidad = ""
                            try:
                                self.ui.reiniciar_imagen_turno()
                            except Exception:
                                pass
                            _first_chunk = True
                            # ¿Queda material por leer? Se abre un turno nuevo con
                            # el tramo siguiente en cuanto deje de sonar este. Es
                            # el corazón de la lectura por tramos: cada tramo es
                            # un turno limpio, así que el presupuesto de voz se
                            # renueva y VIERNES no se queda a mitad.
                            if self._cola_lectura:
                                self._programar_lectura()
                            # Clear the caption text after VIERNES finishes speaking (3s delay)
                            asyncio.get_event_loop().call_later(3.0, self.ui.clear_jarvis_response)

                    if response.tool_call:
                        # [AUDITORÍA] El modelo ya respondió (con una herramienta):
                        # la cuenta atrás de "Pensando" iniciada al callar el
                        # usuario deja de aplicar. Antes seguía viva y a los 8 s
                        # destrababa la esfera en plena redacción.
                        self._cancelar_procesando()
                        self.ui.clear_jarvis_response()
                        _first_chunk = True
                        fcs = response.tool_call.function_calls
                        for fc in fcs:
                            print(f"[VIERNES] {fc.name}")
                            _last_tool = fc.name
                        # Las herramientas se ejecutan en una tarea APARTE, no
                        # aquí dentro.
                        #
                        # Este era el fallo que hacía que hablarle fuera mucho
                        # peor que escribirle. Antes se hacía
                        # `await self._execute_tool(...)` en medio del
                        # `async for ... session.receive()`, y mientras esa
                        # espera estaba pendiente ESTE BUCLE NO ITERABA: no se
                        # leía el audio de la respuesta, ni las transcripciones,
                        # ni los `turn_complete` que el servidor iba mandando.
                        # Todo se quedaba en el buffer del socket y se procesaba
                        # de golpe al terminar la herramienta.
                        #
                        # De ahí el síntoma exacto: preguntabas dos cosas, no
                        # contestaba ninguna, y al rato soltaba las dos seguidas
                        # y en orden. Y el tope de una herramienta es de 45 s
                        # (180 s las lentas), que es la escala de los 10-20 s
                        # que se notaban.
                        #
                        # Por escrito no se veía porque una charla normal no
                        # llama a ninguna herramienta; en voz, en cambio, casi
                        # cualquier pregunta útil ("¿qué hora es?") llama a una.
                        # `_last_tool` se deja puesto: si el socket se cae con un
                        # 1011 mientras la herramienta trabaja, el manejador de
                        # abajo necesita saber cuál era para poder reconectar
                        # informando de ella.
                        # [MEJORA] Si la herramienta tarda y VIERNES no ha dicho nada,
                        # confirma con su voz ("Enseguida, señor.") y va dando avances.
                        try:
                            self._fluidez.herramienta_llamada([fc.name for fc in fcs])
                        except Exception as _fe:
                            print(f"[FLUIDEZ] {_fe}")
                        self._despachar_tools(list(fcs))
        except Exception as e:
            msg  = str(e)
            code = getattr(e, "status_code", 0) or getattr(e, "code", 0) or 0
            # Detect 1011 (internal server error) regardless of exception type
            if code == 1011 or "1011" in msg or "Internal error" in msg:
                tool_info = f" durante '{_last_tool}'" if _last_tool else ""
                print(f"[VIERNES] API 1011{tool_info} - reconectando...")
                self._api_1011_tool = _last_tool
            else:
                print(f"[VIERNES] Recv: {e}")
                traceback.print_exc()
            raise

    # Silencio tras el cual se da por terminado el habla aunque no haya llegado
    # `turn_complete`. Tiene que ser mayor que cualquier hueco normal DENTRO de un
    # turno: la voz nativa llega en bloques de 20 ms sin pausas apreciables, así
    # que un segundo y medio sin un solo bloque y con la cola vacía significa que
    # ese turno ya no está sonando. Y equivocarse aquí es baratísimo comparado con
    # el otro lado: de más, reabre el micrófono un poco antes de tiempo; de menos,
    # VIERNES se queda sordo hasta que lo reinicies.
    # Esto es una RED DE SEGURIDAD para un flag colgado, no un mecanismo de
    # funcionamiento normal, y esa distinción importa. A 1,5 s se disparaba en
    # medio de turnos perfectamente normales: reabría el micrófono mientras el
    # modelo aún trabajaba, y entonces el silencio de la habitación entraba en la
    # sesión y la nube podía leerlo como una interrupción. A 8 s no se cruza con
    # ningún turno real y sigue rescatando de la sordera sin reiniciar.
    _SILENCIO_FIN_HABLA = 8.0
    # Lo máximo que se acepta esperar a que el altavoz termine. Es el búfer del
    # dispositivo, no la respuesta entera: 0,2 s medidos, y un segundo de margen
    # cubre auriculares Bluetooth, que tienen mucha más latencia.
    _TOPE_ESPERA_ALTAVOZ = 1.0

    def _sigue_sonando(self) -> bool:
        """¿Queda audio saliendo por el altavoz ahora mismo?

        Es una pregunta distinta de «¿queda audio por recibir?», y confundirlas
        era un error con consecuencias. El modelo ENVÍA mucho más rápido de lo que
        se reproduce: una respuesta de diez segundos puede llegar entera por red
        en dos. Así que cuando la cola se vacía, todavía faltan segundos de voz
        por sonar, y `_ultimo_audio_recibido` —que mide cuándo llegó el último
        paquete— ya está muy atrasado respecto a la realidad.
        
        Efecto de tomar uno por el otro: se daba el habla por terminada hasta un
        segundo antes de que el altavoz callara, se reabría el micrófono, el
        micrófono oía a VIERNES, y el VAD de la nube lo interpretaba como que el
        usuario interrumpía y CANCELABA el turno. En un log real aparecieron ocho
        «el servidor interrumpió el turno» seguidos: respuestas cortadas a medias,
        que es exactamente la sensación de «va lento y no es fluido».

        `_fin_audio_real` lo resuelve: cada vez que se escribe un lote al
        dispositivo se anota cuándo va a terminar de oírse (duración del lote más
        la latencia del propio dispositivo).
        """
        fin = getattr(self, "_fin_audio_real", 0.0)
        if not fin:
            return False
        ahora = time.monotonic()
        if ahora >= fin:
            return False
        # Tope duro. Esta marca solo debería adelantarse el búfer del dispositivo
        # (~0,2 s); si por cualquier motivo apunta mucho más lejos, es un error de
        # cálculo y no una realidad del altavoz. Y creerle sale carísimo: mientras
        # esto diga que sí, el micrófono está cerrado. Ante la duda se reabre, que
        # como mucho cuesta que VIERNES se oiga un instante a sí mismo; lo otro es
        # quedarse sordo sin que nada lo denuncie.
        if fin - ahora > self._TOPE_ESPERA_ALTAVOZ:
            print(f"[VIERNES] La marca de fin de audio apuntaba {fin - ahora:.1f}s "
                  f"al futuro; la descarto y reabro el micrófono.")
            self._fin_audio_real = 0.0
            return False
        return True

    def _destrabar_habla(self, jitter: list) -> None:
        """Suelta el flag de 'hablando' si de hecho ya no suena nada.

        Se llama desde el bucle de reproducción cuando NO llegó `turn_complete`.
        Es el contrapeso del único camino que había para bajar ese flag, que
        dependía por completo de un mensaje del servidor que a veces no llega.
        """
        if not self._is_speaking:
            return
        if jitter or not self.audio_in_queue.empty():
            return          # todavía hay audio pendiente de sonar
        if self._sigue_sonando():
            return          # el altavoz aún está terminando el último lote
        # [AUDITORÍA] Se mide contra lo último que SONÓ, no solo contra lo último que
        # llegó del servidor. Las frases de espera y el tono entran por la cola sin
        # tocar `_ultimo_audio_recibido`; tras el primer rescate esa marca queda en 0
        # y la función salía sin hacer nada: el flag "hablando" quedaba pegado y el
        # micrófono cerrado (77,7 s sordo en el registro, tras leer el correo).
        ultimo = max(float(getattr(self, "_ultimo_audio_recibido", 0.0) or 0.0),
                     float(getattr(self, "_ultimo_audio_sonado", 0.0) or 0.0))
        if not ultimo:
            ultimo = float(getattr(self, "_t_empezo_hablar", 0.0) or 0.0)
        if not ultimo:
            return
        callado = time.monotonic() - ultimo
        if callado < self._SILENCIO_FIN_HABLA:
            return
        print(f"[VIERNES] {callado:.1f}s sin audio y sin turn_complete: doy el "
              f"habla por terminada y reabro el micrófono.")
        self.set_speaking(False)
        # El turno sigue abierto del lado del servidor (puede estar corriendo una
        # herramienta), así que NO se toca `_turn_done_event`: si después llega
        # más audio, `_play_audio` vuelve a poner SPEAKING solo.
        self._ultimo_audio_recibido = 0.0

    async def _play_audio(self):
        print("[VIERNES] Play iniciado")

        # Read output_device from config, validando que sea un dispositivo de SALIDA.
        _output_device = None
        try:
            _cfg = json.loads(API_CONFIG_PATH.read_text(encoding="utf-8"))
            _out_idx = _cfg.get("output_device", None)
            if _out_idx is not None and int(_out_idx) >= 0:
                _cand = int(_out_idx)
                _out_info = sd.query_devices(_cand)
                # Solo es válido si tiene canales de salida (no es un micrófono).
                if int(_out_info.get("max_output_channels", 0)) >= 1:
                    _output_device = _cand
                    print(f"[VIERNES] Usando output device: {_output_device} ('{_out_info.get('name','')}')")
                else:
                    print(f"[VIERNES] Output device {_cand} ('{_out_info.get('name','')}') "
                          f"no tiene canales de salida; usando el predeterminado del sistema.")
        except Exception as _e:
            print(f"[VIERNES] No se pudo leer output device del config ({_e}); usando predeterminado.")

        def _abrir_stream(device):
            """Abre el stream de salida ajustando los canales al dispositivo."""
            ch = CHANNELS
            try:
                info = sd.query_devices(device if device is not None else sd.default.device[1])
                max_out = int(info.get("max_output_channels", 0))
                if max_out >= 1:
                    ch = min(CHANNELS, max_out)
            except Exception:
                pass
            return sd.RawOutputStream(
                samplerate=RECEIVE_SAMPLE_RATE,
                channels=ch,
                dtype="int16",
                blocksize=PLAY_CHUNK_SIZE,
                device=device,
            )

        # Intentar con el dispositivo configurado; si falla, caer al predeterminado.
        try:
            stream = _abrir_stream(_output_device)
        except Exception as _e:
            print(f"[VIERNES] Fallo al abrir output device {_output_device} ({_e}); "
                  f"reintentando con el predeterminado del sistema.")
            try:
                self.ui.write_log(
                    "SYS: El dispositivo de salida configurado no es válido. "
                    "Usando el predeterminado. Revisa Configuración > Salida de audio."
                )
            except Exception:
                pass
            _output_device = None
            stream = _abrir_stream(None)
        stream.start()

        # Jitter buffer: accumulate a few chunks before playback to prevent underruns
        _jitter_buf: list[bytes] = []
        _JITTER_TARGET = 1  # ~20ms  start playback ASAP for low latency

        # Latencia del propio dispositivo: lo que tarda en oírse algo ya aceptado.
        # Medido en este equipo: 0,200 s. Se lee del dispositivo en vez de fijarla
        # a ojo porque cambia mucho entre tarjetas y con Bluetooth es muy superior.
        try:
            _lat_salida = float(stream.latency or 0.0)
        except Exception:
            _lat_salida = 0.2

        def _ref_eco(datos: bytes) -> None:
            """Le cuenta al cancelador de eco qué va a sonar y cuándo."""
            eco = getattr(self, "_eco", None)
            if eco is not None:
                try:
                    eco.referencia_encolada(datos, time.monotonic(), _lat_salida)
                except Exception:
                    pass
        def _marcar_fin_audio() -> None:
            """Anota cuándo va a terminar de OÍRSE lo que ya se escribió.

            Se llama DESPUÉS de `stream.write`, y por eso NO se suma la duración
            del lote: `write` es bloqueante y solo vuelve cuando el dispositivo ha
            aceptado todas las muestras, o sea que ya se ha esperado esa duración.
            Lo único que queda por oírse es el búfer del propio dispositivo, que es
            exactamente `stream.latency` (0,2 s medidos aquí).

            La primera versión sumaba además la duración del lote, y eso contaba el
            mismo tiempo dos veces: con lotes de varios segundos, VIERNES se quedaba
            marcado como "hablando" hasta seis segundos después de haber callado. Y
            como el micrófono está cerrado mientras habla, el efecto era el peor
            posible: le hablabas y se quedaba «procesando» sin responder. Encima
            dejaba fuera de juego a la propia red de seguridad, que consulta esta
            misma marca. Sumar de más aquí no es un detalle de precisión: es
            sordera.
            """
            try:
                self._fin_audio_real = time.monotonic() + _lat_salida
                self._ultimo_audio_sonado = self._fin_audio_real
            except Exception:
                pass

        try:
            while True:
                # [AUDITORÍA] Interrupción local sin confirmar: el audio queda en
                # PAUSA (en la cola), el micrófono abierto. Si el servidor no
                # confirma voz del usuario en 1,2 s, era una falsa alarma: se
                # reanuda exactamente donde iba.
                _bp = getattr(self, "_barge_pendiente", 0.0)
                if _bp:
                    # La confirmación la da el micrófono (callback) en ~0,3-0,9 s;
                    # esto es solo el tope por si nadie decide.
                    if time.monotonic() - _bp < 1.4:
                        await asyncio.sleep(0.03)
                        continue
                    self._barge_pendiente = 0.0
                    print("[VIERNES] Falsa alarma de interrupción: sigo hablando.")
                    _mv.registrar("barge_falso", via="tope_2s")
                    if not self.audio_in_queue.empty() or _jitter_buf:
                        self.set_speaking(True)
                try:
                    chunk = await asyncio.wait_for(
                        self.audio_in_queue.get(),
                        timeout=0.05   # 50ms  faster turn-complete detection
                    )
                except asyncio.TimeoutError:
                    # Must check turn_done + empty BEFORE jitter guard,
                    # otherwise 1-2 stuck chunks in jitter_buf prevent
                    # ever reaching the turn_done check -> infinite SPEAKING loop.
                    if (
                        self._turn_done_event
                        and self._turn_done_event.is_set()
                        and self.audio_in_queue.empty()
                    ):
                        # Drain remaining jitter buffer before stopping
                        if _jitter_buf:
                            datos = b"".join(_jitter_buf)
                            _jitter_buf.clear()
                            _ref_eco(datos)
                            await asyncio.to_thread(stream.write, datos)
                            _marcar_fin_audio()
                        # `stream.write` vuelve cuando el DISPOSITIVO acepta los
                        # datos, no cuando se han oído. Declarar aquí el fin del
                        # habla reabre el micrófono mientras el altavoz todavía
                        # está soltando el último lote, y entonces VIERNES se oye a
                        # sí mismo: la nube lo toma como que el usuario interrumpe
                        # y cancela el turno a media respuesta.
                        if self._sigue_sonando():
                            continue
                        self.set_speaking(False)
                        self._turn_done_event.clear()
                    else:
                        # ── Red de seguridad: el flag de "hablando" no puede
                        # quedarse pegado ─────────────────────────────────────
                        # Arriba se suelta SOLO si llegó `turn_complete`. Cuando
                        # no llega —el modelo enmudece a media frase, el socket
                        # se cae, o el turno se queda abierto mientras corre una
                        # herramienta de hasta 180 s— `_is_speaking` se queda en
                        # True indefinidamente. Y ese flag cierra el micrófono en
                        # el callback, así que VIERNES se queda SORDO sin una sola
                        # línea en el log: le hablás y no pasa nada, le hablás
                        # otra vez y tampoco, y cuando por fin se destraba
                        # contesta todo junto y con retraso. Es exactamente el
                        # fallo reportado.
                        #
                        # Aquí se mira lo único que de verdad importa: si no está
                        # sonando nada ni llega audio nuevo, VIERNES NO está
                        # hablando, diga lo que diga el flag. Se suelta y el
                        # micrófono vuelve a oír, sin esperar a un
                        # `turn_complete` que puede no llegar nunca.
                        self._destrabar_habla(_jitter_buf)
                    continue

                # Solo en el arranque real del habla. Antes se llamaba por CADA
                # bloque (uno cada 20 ms) y cada llamada renovaba la ventana de
                # atención y repintaba la esfera: trabajo repetido que competía
                # con la escritura al dispositivo de audio y hacía que la voz
                # sonara entrecortada.
                if not self._is_speaking:
                    self.set_speaking(True)

                # Si TTS está desactivado, descartar el audio (no reproducir)
                if not self.ui.tts_enabled:
                    _jitter_buf.clear()
                    # Aún debemos detectar turn_complete para limpiar estado
                    if (
                        self._turn_done_event
                        and self._turn_done_event.is_set()
                        and self.audio_in_queue.empty()
                    ):
                        self.set_speaking(False)
                        self._turn_done_event.clear()
                    continue

                _jitter_buf.append(chunk)

                # Vaciar lo que haya llegado ya, sin esperar otra vuelta del bucle:
                # así el reproductor va siempre por delante y no se queda sin datos.
                # [AUDITORÍA] Lotes de hasta 6 bloques (120 ms), antes 32 (640 ms). Un
                # lote ya entregado al dispositivo no se puede frenar: con 640 ms, al
                # interrumpirlo VIERNES seguía hablando más de medio segundo.
                while not self.audio_in_queue.empty() and len(_jitter_buf) < 6:
                    try:
                        _jitter_buf.append(self.audio_in_queue.get_nowait())
                    except Exception:
                        break

                # Un solo salto de hilo para todo el lote. Cada `to_thread` cuesta
                # una planificación en el executor; hacerlo por bloque de 20 ms era
                # la mayor parte del trabajo del bucle.
                if len(_jitter_buf) >= _JITTER_TARGET:
                    datos = b"".join(_jitter_buf)
                    _jitter_buf.clear()
                    _ref_eco(datos)
                    await asyncio.to_thread(stream.write, datos)
                    _marcar_fin_audio()
        except Exception as e:
            print(f"[VIERNES] Play: {e}")
            raise
        finally:
            self.set_speaking(False)
            stream.stop()
            stream.close()

    async def run(self):
        reconnect_delay   = 1.0
        consecutive_fails = 0

        # Inicializar loop + evento de reconexión ANTES de conectar, para que
        # guardar la config en caliente pueda despertar el bucle aunque todavía
        # no haya habido ninguna conexión exitosa (arranque sin API key).
        self._loop = asyncio.get_event_loop()
        if self._reconnect_event is None:
            self._reconnect_event = asyncio.Event()

        while True:
            try:
                # Recrear el cliente en CADA intento con la key vigente.
                # Así, si el usuario guarda/cambia la API key en caliente, la
                # reconexión toma la clave nueva sin reiniciar la app.
                api_key = _get_api_key()
                if not api_key:
                    # Sin clave no se puede conectar. Antes esto esperaba EN
                    # SILENCIO: ni una línea en el log, ni un aviso en el chat,
                    # solo la esfera pensando para siempre. Desde fuera VIERNES
                    # "se quedaba pegado" al arrancar y no había forma de saber
                    # por qué. Ahora se dice, y una sola vez para no repetirse en
                    # cada vuelta del bucle.
                    if not self._aviso_sin_clave:
                        self._aviso_sin_clave = True
                        print("[VIERNES] NO HAY CLAVE DE GEMINI configurada. "
                              "No puedo conectar; esperando a que se guarde una "
                              "en Configuración.")
                        try:
                            self.ui.write_log(
                                "SYS: ⚠ Falta la clave de Gemini. VIERNES no puede "
                                "conectarse hasta que agregues una."
                            )
                        except Exception:
                            pass
                        try:
                            self.ui.add_api_key_notice("gemini")
                        except Exception:
                            pass
                    # El arranque no va a completarse: sin clave no hay sesión y
                    # el micrófono nunca se abre. Se suelta el cartel de carga SIN
                    # decir "listo", para que se vea el estado real en vez de
                    # dejar la esfera clavada en "Conectando con la nube".
                    self._fin_arranque(listo=False)
                    self.ui.set_state("THINKING")
                    if self._reconnect_event and self._loop:
                        self._reconnect_event.clear()
                        await self._reconnect_event.wait()
                    else:
                        await asyncio.sleep(2.0)
                    continue
                self._aviso_sin_clave = False

                client = genai.Client(
                    api_key=api_key,
                    http_options={"api_version": "v1beta"}
                )

                print("[VIERNES] Conectando...")
                self._paso_arranque("Estableciendo conexión", 2)
                self.ui.set_state("THINKING")
                config = self._build_config()

                async with (
                    client.aio.live.connect(model=self._fijar_modelo(), config=config) as session,
                    asyncio.TaskGroup() as tg,
                ):
                    self.session          = session
                    self._turnos_en_sesion = 0
                    # [MEJORA] El modelo nuevo exige que cada mensaje escrito diga quién lo
                    # dice (role "user"); VIERNES los mandaba sin rol y la sesión se caía con
                    # 1007. Se corrige aquí una sola vez para los ~12 sitios que mandan texto.
                    _poner_rol_a_mensajes(session)
                    self._loop            = asyncio.get_event_loop()
                    # El TaskGroup se guarda para poder lanzar las herramientas
                    # FUERA del bucle de recepción (ver `_receive_audio`) sin
                    # perder su semántica de errores: si una tarea revienta, el
                    # grupo se cae y `run()` reconecta, igual que antes.
                    self._tg              = tg
                    self.audio_in_queue   = asyncio.Queue()
                    # 256 y no 20. Al despertar con la palabra clave se vuelca el
                    # prebuffer de golpe: 1,5 s de audio = 93 bloques de 16 ms, y
                    # `_encolar` los mete todos en la misma vuelta del loop, sin
                    # ceder el control. Con capacidad 20 entraban los primeros 20
                    # y los otros ~73 se perdían en el `except: pass` del
                    # put_nowait, o sea 1,2 s del ARRANQUE de la frase. El modelo
                    # recibía "…qué hora es" sin el principio y por eso a veces
                    # parecía no escuchar. Son 512 bytes por bloque: 256 de cupo
                    # es 128 KB, nada.
                    self.out_queue        = asyncio.Queue(maxsize=256)
                    self._turn_done_event = asyncio.Event()
                    self._reconnect_event = asyncio.Event()

                    print("[VIERNES] Conectado.")
                    self._paso_arranque("Optimizando", 3)
                    if self.ui.muted:
                        self.ui.set_state("MUTED")
                        self.ui.write_log("SYS: VIERNES en línea. Presiona Ctrl+Espacio para activar el micrófono.")
                    else:
                        self.ui.set_state(self._estado_reposo())
                        if self.atencion and self.atencion.continua:
                            self.ui.write_log(
                                "SYS: VIERNES en línea. Escucha continua activa: "
                                "decí «VIERNES» cuando lo necesites."
                            )
                        else:
                            self.ui.write_log("SYS: VIERNES en línea.")
                    # Si la caída pilló a VIERNES a mitad de una lectura larga, se
                    # retoma por donde iba. Antes, una reconexión en medio de leer
                    # correos o noticias dejaba la lectura colgada para siempre.
                    self._tarea_goaway = None
                    if self._cola_lectura:
                        print(f"[VIERNES] Retomando la lectura: quedan "
                              f"{len(self._cola_lectura)} tramo(s).")
                        self._programar_lectura()

                    reconnect_delay   = 1.0   # reset backoff on successful connection
                    _recovered_tool = self._api_1011_tool
                    consecutive_fails = 0
                    self._timeouts_seguidos = 0
                    self._rotaciones_seguidas = 0
                    self._api_1011_tool = None   # clear 1011 tool tracker

                    # Mensajes escritos mientras no había sesión: ahora sí salen.
                    # Se envían como un único turno para que VIERNES los conteste
                    # de una vez en vez de encadenar varias respuestas sueltas.
                    if self._pendientes_texto:
                        _atrasados = list(self._pendientes_texto)
                        self._pendientes_texto.clear()
                        print(f"[VIERNES] Enviando {len(_atrasados)} mensaje(s) "
                              f"que quedaron pendientes en la reconexión.")
                        try:
                            self.ui.clear_chat_phase()
                        except Exception:
                            pass
                        try:
                            await session.send_client_content(
                                turns={"parts": [
                                    {"text": t} for t in _atrasados
                                ]},
                                turn_complete=True,
                            )
                            self._hubo_respuesta = False
                            self.ui.set_state("THINKING")
                        except Exception as _pe:
                            print(f"[VIERNES] No pude reenviar lo pendiente: {_pe}")

                    # â”€â”€ First-connect extras â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
                    if self._first_connect:
                        self._first_connect = False
                        # Start Vision Guardian if enabled
                        try:
                            _start_vision_guardian(
                                inject_fn=self._inject_text,
                                speaking_fn=lambda: self._is_speaking,
                            )
                        except Exception as _vge:
                            print(f"[VIERNES] VisionGuardian init error: {_vge}")
                        # Start reminders/alarms runner (fires proactively by voice + sound)
                        try:
                            if start_recordatorios_runner:
                                start_recordatorios_runner(
                                    inject_fn=self._inject_priority,
                                    speaking_fn=lambda: self._is_speaking,
                                    player=self.ui,
                                    jarvis=self,
                                )
                        except Exception as _rre:
                            print(f"[VIERNES] Recordatorios runner init error: {_rre}")
                        # Start seismic monitor (alerts by voice + sound when a
                        # quake passes the user's configured magnitude threshold)
                        try:
                            if start_sismos_runner:
                                start_sismos_runner(
                                    inject_fn=self._inject_priority,
                                    player=self.ui,
                                    jarvis=self,
                                )
                        except Exception as _sre:
                            print(f"[VIERNES] Sismos runner init error: {_sre}")
                        # Precalentar la caché de imágenes de noticias: así, cuando
                        # el usuario pida noticias, las imágenes ya están listas y
                        # aparecen al instante.
                        #
                        # Es un PASO DEL ARRANQUE, no una tarea suelta de fondo. Se
                        # anuncia en la esfera y el "LISTO" espera a que termine
                           # (con tope de tiempo, ver `_arranque_soltar_pendiente`):
                        # antes decía "LISTO" y las fotos seguían descargándose,
                        # así que las primeras noticias salían sin imagen.
                        try:
                            # Solo una vez por ejecución: hay reconexiones y no
                            # tiene sentido repetir el trabajo en cada una.
                            if noticias_action and not getattr(self, "_noticias_precargadas", False):
                                self._noticias_precargadas = True
                                # A propósito NO se anuncia como paso propio. El
                                # cartel de carga no es un registro técnico: al
                                # usuario no le dice nada "precargando imágenes de
                                # noticias", y mientras esto corre el rótulo ya
                                # está en "Optimizando" / "Ultimando detalles",
                                # que es exactamente lo que está pasando. Lo que
                                # sí sigue en pie es la ESPERA: el "LISTO" no sale
                                # hasta que esto termina (o caduca).
                                # Tope: la precarga depende de la red y no puede
                                # secuestrar el arranque. Se cuenta desde aquí.
                                # [AUDITORÍA] Ya NO se espera a las fotos: el "LISTO"
                                # sale apenas hay sesión y micrófono. Esperarlas (hasta
                                # 12 s) retrasaba el saludo inicial sin ganar nada: la
                                # precarga sigue igual por detrás.
                                self._arranque_cumplido("imagenes", "precarga en segundo plano")

                                def _precargar_noticias():
                                    try:
                                        from actions.noticias import precargar_imagenes
                                        n = precargar_imagenes(
                                            categorias=["general", "deportes",
                                                        "finanzas", "tecnologia"],
                                            limit=8,
                                        )
                                        print(f"[VIERNES] Noticias: {n} imágenes precargadas.")
                                    except Exception as _pe:
                                        print(f"[VIERNES] Precarga de noticias falló: {_pe}")
                                    finally:
                                        # Pase lo que pase se tacha el pendiente:
                                        # un fallo de red no puede dejar el cartel
                                        # de carga puesto para siempre.
                                        self._arranque_cumplido("imagenes")
                                threading.Thread(
                                    target=_precargar_noticias, daemon=True
                                ).start()
                            else:
                                # Sin precarga que esperar (no hay módulo de
                                # noticias, o ya se hizo en una conexión anterior).
                                self._arranque_cumplido("imagenes", "no hay nada que precargar")
                        except Exception as _pne:
                            print(f"[VIERNES] Precarga de noticias init error: {_pne}")
                            self._arranque_cumplido("imagenes", "no se pudo lanzar")
                        # ── Informe matutino automático ──────────────────
                        # APAGADO por defecto: el informe se da cuando el usuario
                        # lo pide. Si lo activa (morning_brief_auto), solo salta
                        # temprano y una vez al día; toda esa decisión vive en
                        # actions/morning_brief.py, que es donde se puede razonar
                        # sobre ella, y no repartida en condiciones aquí.
                        #
                        # Se sigue exigiendo micrófono activo: con el micrófono
                        # apagado el usuario no puede ni interrumpirlo.
                        try:
                            if toca_informe_automatico and not self.ui.muted:
                                _toca, _motivo = toca_informe_automatico()
                                if _toca:
                                    print(f"[VIERNES] Informe matutino automático: {_motivo}.")

                                    async def _auto_brief():
                                        await asyncio.sleep(1)  # dejar asentar la sesión
                                        await self.session.send_client_content(
                                            turns={"parts": [{"text": "[AUTO] Dame el informe matutino del día."}]},
                                            turn_complete=True
                                        )
                                    tg.create_task(_auto_brief())
                                    # Se marca al LANZARLO, no al terminar: si se
                                    # marcara después, una desconexión a media
                                    # respuesta lo repetiría en la reconexión.
                                    if mark_briefed:
                                        mark_briefed()
                                else:
                                    print(f"[VIERNES] Sin informe automático: {_motivo}.")
                        except Exception as _mbe:
                            print(f"[VIERNES] Informe matutino automático: {_mbe}")

                    # [AUDITORÍA] _seed_time_context eliminado: enviar client_content al
                    # arrancar la sesión con turn_complete=False provocaba que Gemini Live
                    # emitiera un saludo espontáneo («Buenos días, jefe.») sin turn_complete
                    # cerrado, consumiendo cuota y desfasando el estado del turno antes de que
                    # el usuario hablara. La hora, fecha, zona y franja horaria ya se inyectan
                    # de forma autorizada y precisa en system_instruction en cada conexión.

                    # Recuperación de un 1011 en medio de una herramienta: se le
                    # pide que confirme, pero con la boca cerrada sobre todo lo
                    # demás. Sin el "no cuentes nada más", el modelo llegaba con la
                    # sesión recién abierta, veía el contexto de la hora que se
                    # acababa de inyectar y se ponía a soltar la hora y saludos que
                    # el usuario no había pedido.
                    if _recovered_tool and not self.ui.muted:
                        async def _notify_recovery():
                            await asyncio.sleep(0.5)
                            await self.session.send_client_content(
                                turns={"parts": [{"text": (
                                    f"[SISTEMA] La sesión se reconectó tras un error del "
                                    f"servidor mientras se ejecutaba '{_recovered_tool}'. "
                                    "La acción SÍ se completó. Confirmáselo al usuario en UNA "
                                    "frase corta y nada más: no lo saludes otra vez, no digas "
                                    "la hora, no cuentes qué día es, no resumas la "
                                    "conversación anterior y no llames a ninguna herramienta. "
                                    "Una frase y callate."
                                )}]},
                                turn_complete=True
                            )
                        tg.create_task(_notify_recovery())

                    tg.create_task(self._send_realtime())
                    tg.create_task(self._listen_audio())
                    tg.create_task(self._receive_audio())
                    tg.create_task(self._track_user_window())
                    tg.create_task(self._play_audio())
                    tg.create_task(self._watch_reconnect())
                    tg.create_task(self._refresh_time_context())
                    tg.create_task(self._latido_cuelgue())
                    tg.create_task(self._vigia_estancado())
                    # [ESTABILIDAD] Si se reconectó por mudez, se le devuelve lo último que
                    # dijo el usuario para que no tenga que repetirlo.
                    _pp = getattr(self, "_pregunta_pendiente", None)
                    self._pregunta_pendiente = None
                    if _pp and not self.ui.muted:
                        async def _reenviar_pregunta(_t=_pp):
                            await asyncio.sleep(0.6)
                            await self.session.send_client_content(
                                turns={"parts": [{"text": (
                                    f"[SISTEMA] La conexión se reinició. El usuario acababa de decir: "
                                    f"«{_t[:300]}». Respóndele ahora, breve, sin saludar y sin "
                                    f"mencionar el reinicio.")}]},
                                turn_complete=True)
                        tg.create_task(_reenviar_pregunta())

                # Salió del `async with`: el socket ya está cerrado. Hay que
                # soltar la referencia, porque `self.session` solo se asignaba y
                # nunca se limpiaba: durante una reconexión quedaba apuntando a
                # una sesión MUERTA. El micrófono seguía encolando audio y
                # `_send_realtime` seguía intentando enviarlo por un socket
                # cerrado, así que todo lo que el usuario dijera en ese hueco se
                # perdía sin un solo aviso. Desde fuera: "le hablé y no me oyó".
                self.session = None
                # El TaskGroup ya no existe fuera del `async with`: dejarlo
                # apuntado haría que `_despachar_tools` intentara crear tareas en
                # un grupo cerrado.
                self._tg = None

            except Exception as e:
                self.session = None
                self._tg = None
                # [AUDITORÍA] Los temporizadores del turno viven en el loop, fuera
                # del TaskGroup: si no se cancelan aquí, el vigilante despierta ya
                # con la sesión NUEVA y le manda "la herramienta ya devolvió su
                # resultado…", una respuesta fantasma tras cada reconexión.
                self._turno_abierto = False
                self._descartar_audio_hasta = 0.0
                try:
                    self._cancelar_vigilancia()
                    self._cancelar_procesando()
                    _tf = getattr(getattr(self, "_fluidez", None), "_tarea", None)
                    if _tf is not None and not _tf.done():
                        _tf.cancel()
                except Exception:
                    pass
                exceptions = e.exceptions if isinstance(e, ExceptionGroup) else [e]

                is_handshake_timeout = False
                is_config_reconnect  = False
                # Cierre NORMAL de la sesión (expira cada ~15 min). No es un
                # fallo, y hasta ahora pagaba el mismo segundo largo de espera que
                # un error: un segundo entero de sordera, varias veces por hora,
                # justo cuando la usuaria puede estar hablando. Se reconecta
                # enseguida, igual que un cambio de configuración.
                is_cierre_normal     = False
                for exc in exceptions:
                    msg = str(exc)
                    if "Config changed" in msg:
                        # Intentional reconnect triggered by config change  fast, no backoff
                        is_config_reconnect = True
                        consecutive_fails = 0
                    elif "timed out during opening handshake" in msg or (
                        isinstance(exc, TimeoutError) and "handshake" in msg
                    ):
                        # Timeout de WebSocket al conectar  error de red transitorio.
                        # NO incrementar consecutive_fails: sólo reintento rápido.
                        is_handshake_timeout = True
                        print(f"[VIERNES] Timeout al conectar - reintentando en 1s...")
                    elif "Unsupported language code" in msg:
                        # El modelo rechazó el idioma. Reintentar con el mismo
                        # código sería un bucle infinito (es lo que pasaba con
                        # es-ES): se vuelve al idioma por defecto y se avisa.
                        import re as _re
                        _m = _re.search(r"language code '([^']+)'", msg)
                        _malo = _m.group(1) if _m else "?"
                        print(f"[VIERNES] Idioma '{_malo}' no soportado por el modelo. "
                              f"Volviendo a {IDIOMA_DEFAULT}.")
                        try:
                            from config.paths import update_config
                            update_config({"jarvis_language": IDIOMA_DEFAULT})
                        except Exception as _e:
                            print(f"[VIERNES] No pude corregir el idioma en config: {_e}")
                        self.ui.write_log(
                            f"SYS: El idioma '{_malo}' no está disponible para el modelo de "
                            f"voz. Se volvió al idioma por defecto."
                        )
                        try:
                            self.ui.add_chat_message(
                                f"El idioma «{_malo}» no está disponible para mi modelo de voz, "
                                f"así que volví al de siempre. Podés elegir otro en "
                                f"Configuración › Apariencia y trato.",
                                role="asistente",
                            )
                        except Exception:
                            pass
                        consecutive_fails = 0   # ya está corregido: reintento limpio

                    elif "1011" in msg or "Internal error" in msg:
                        tool_hint = self._api_1011_tool or ""
                        print(f"[VIERNES] API 1011{tool_hint and ' durante '+tool_hint} - reconectando...")
                        consecutive_fails += 1
                        if consecutive_fails >= 4:
                            self.ui.write_log(
                                "SYS: âš  Error 1011 repetido. Esperando para no saturar la API...\n"
                                "SYS: Si persiste más de 2 min, reiniciá VIERNES."
                            )
                        elif tool_hint:
                            self.ui.write_log(f"SYS: Error de servidor al ejecutar '{tool_hint}'. Reconectando...")
                        else:
                            self.ui.write_log("SYS: Error de servidor 1011. Reconectando...")
                    elif any(k in msg for k in ("1007", "1008", "not found", "NOT_FOUND", "not supported",
                                                "Unsupported model", "INVALID_ARGUMENT")) \
                            and not getattr(self, "_turnos_en_sesion", 0) \
                            and _pasar_a_modelo_anterior(msg):
                        # [AUDITORÍA] Solo si la sesión cayó ANTES de completar un turno
                        # (el modelo rechaza la configuración). Un error suelto a mitad
                        # de una conversación que ya funcionaba degradaba al modelo viejo
                        # para el resto de la ejecución.
                        # [MEJORA] El modelo nuevo no aceptó: reintento compatible y, si no, el anterior
                        self.ui.write_log("SYS: Ajustando el modelo de voz nuevo…")
                        self._resume_handle = None   # el handle de otra sesión/modelo no sirve
                        consecutive_fails = 0
                    elif "1008" in msg or "policy violation" in msg.lower() or "not found for API version" in msg:
                        # Model not available / wrong API version  log clearly, retry with same model
                        print(f"[VIERNES] Modelo no disponible en esta versión de API: {msg[:120]}")
                        self.ui.write_log("SYS: Modelo no disponible. Reintentando...")
                        consecutive_fails += 1
                    elif re.search(r"\b1000\b", msg) or "going away" in msg.lower():
                        # Cierre normal de la sesión (expiró ~15 min)  silencioso.
                        # [AUDITORÍA] Antes bastaba con que "1000" apareciera en
                        # cualquier parte ("10000 tokens", "1000ms"): un error
                        # persistente entraba en un bucle de reconexión cada 0,3 s.
                        self._cierres_rapidos = getattr(self, "_cierres_rapidos", 0) + 1
                        if self._cierres_rapidos <= 3:
                            print(f"[VIERNES] Sesión expirada - reconectando ya...")
                            consecutive_fails = 0   # reset: no es un fallo
                            is_cierre_normal = True
                        else:
                            print(f"[VIERNES] Cierres seguidos sin llegar a conversar; "
                                  f"aplico espera: {msg[:120]}")
                            consecutive_fails += 1
                    else:
                        print(f"[VIERNES] {exc}")
                        traceback.print_exc()
                        consecutive_fails += 1
                        # Si el error es de la clave (inválida / cuota agotada) y
                        # hay más de una configurada, rotamos a la siguiente.
                        try:
                            from config.api_pool import should_rotate, key_count
                            if should_rotate(msg) and key_count("gemini") > 1:
                                _rotate_api_key(msg[:60])
                                self._rotaciones_seguidas = getattr(self, "_rotaciones_seguidas", 0) + 1
                                self.ui.write_log(
                                    "SYS: Clave de Gemini agotada o inválida. "
                                    "Probando con la siguiente..."
                                )
                                # [AUDITORÍA] Solo reintento inmediato mientras
                                # queden claves sin probar. Con TODAS agotadas se
                                # reintentaba cada ~1 s para siempre; ahora se
                                # aplica el backoff normal (hasta 90 s).
                                if self._rotaciones_seguidas < key_count("gemini"):
                                    consecutive_fails = 0
                        except Exception:
                            pass

                # Handle de reanudación: se conserva en los cortes normales (es
                # justo para eso), pero si el servidor lo rechaza o los fallos se
                # repiten, arrastrarlo impediría conectar nunca. En ese caso se
                # tira y se arranca limpio.
                _msgs = " ".join(str(x) for x in exceptions).lower()
                if ("handle" in _msgs and ("invalid" in _msgs or "expired" in _msgs)) \
                        or consecutive_fails >= 2:
                    if self._resume_handle:
                        print("[VIERNES] Descartando el handle de reanudación; "
                              "la próxima sesión arranca limpia.")
                    self._resume_handle = None

                # La lectura larga no sobrevive a una caída con contexto perdido:
                # los tramos pendientes se descartan salvo que la sesión se vaya a
                # reanudar (con handle, el hilo de la conversación sigue vivo).
                if self._cola_lectura and not self._resume_handle:
                    self._cancelar_lectura("sesión caída")

                # La sesión se cayó: el turno murió sin llegar a turn_complete,
                # que es donde normalmente se cierra la burbuja de estado. Sin
                # esto quedaba un "Buscando en internet..." girando para siempre
                # aunque la búsqueda ya hubiera terminado.
                try:
                    self.ui.clear_chat_phase()
                except Exception:
                    pass

                if is_config_reconnect:
                    self.set_speaking(False)
                    self.ui.set_state("THINKING")
                    await asyncio.sleep(0.5)
                    continue

                if is_handshake_timeout:
                    # Timeout en handshake: reintento rápido, pero con tope. Sin
                    # red, antes reintentaba cada segundo para siempre.
                    self._timeouts_seguidos = getattr(self, "_timeouts_seguidos", 0) + 1
                    self.set_speaking(False)
                    self.ui.set_state("THINKING")
                    await asyncio.sleep(min(1.0 * (2 ** (self._timeouts_seguidos - 1)), 15.0))
                    continue

                if is_cierre_normal:
                    # La sesión caducó sola: no hay nada que dejar reposar. Cada
                    # décima de más aquí es tiempo con el micrófono sordo, porque
                    # sin sesión el audio de la usuaria se descarta.
                    self.set_speaking(False)
                    self.ui.set_state("THINKING")
                    await asyncio.sleep(0.3)
                    continue

            self.set_speaking(False)
            self.ui.set_state("THINKING")
            try:
                self.ui.clear_chat_phase()
            except Exception:
                pass

            # Exponential backoff con jitter para evitar thundering herd
            # After 5+ fails: wait up to 90s to let API rate limits recover
            if consecutive_fails > 1:
                max_delay = 90.0 if consecutive_fails >= 5 else 12.0
                reconnect_delay = min(reconnect_delay * 2, max_delay)
            elif consecutive_fails == 0:
                reconnect_delay = 1.0

            import random as _rnd
            jitter = _rnd.uniform(0, reconnect_delay * 0.25)
            total  = reconnect_delay + jitter
            print(f"[VIERNES] Reconectando en {total:.1f}s...")
            await asyncio.sleep(total)

def main():
    if sys.platform == "win32":
        try:
            import ctypes
            user32 = ctypes.windll.user32
            h_desk = user32.OpenDesktopW("Default", 0, False, 0x01FF)
            if h_desk:
                user32.SetThreadDesktop(h_desk)
        except Exception:
            pass

    import ctypes
    global _single_instance_mutex
    _single_instance_mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "JARVIS_AI_SINGLE_INSTANCE_MUTEX")
    if ctypes.windll.kernel32.GetLastError() == 183: # ERROR_ALREADY_EXISTS
        print("[VIERNES] Ya hay una instancia en ejecución. Cerrando.")
        sys.exit(0)

    # â”€â”€ License check â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
    # â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    # Load timezone from config
    _load_tz()

    # Iniciar el bot de Telegram en segundo plano (si hay token configurado)
    if start_telegram_bot is not None:
        try:
            start_telegram_bot()
        except Exception as _e:
            print(f"[Telegram] No se pudo iniciar el bot: {_e}")

    # La configuración de las API keys se hace desde el panel de ajustes dentro
    # de la app, así que ya no se muestra la ventana de "Configuración Inicial".

    ui = JarvisUI("face.png")

    # --- Global Hotkeys (Win32 Low-Level Keyboard Hook) ---
    def _play_feedback(activate: bool):
        try:
            import winsound
            if activate:
                winsound.Beep(800, 80)
                winsound.Beep(1200, 80)
            else:
                winsound.Beep(1200, 80)
                winsound.Beep(600, 80)
        except Exception:
            pass

    def _combo_de(accion: str) -> str:
        """Combo configurado para esa acción, para nombrarlo en el log."""
        try:
            from config.hotkeys import load_config
            return load_config().get(accion, "")
        except Exception:
            return ""

    def on_toggle_mic():
        combo = _combo_de("hotkey_toggle_mic") or "atajo"
        was_muted = ui.muted
        ui._toggle_mute()
        if was_muted:
            if hasattr(ui, "_jarvis_instance") and ui._jarvis_instance:
                ui._jarvis_instance._stop_requested.clear()
                # El atajo es una orden directa: abre la ventana de atención sin
                # necesidad de decir "VIERNES", y saca del reposo profundo.
                try:
                    ui._jarvis_instance._despertar("atajo de teclado")
                except Exception:
                    pass
            ui.write_log(f"SYS: Micrófono ACTIVADO vía {combo}.")
            threading.Thread(target=_play_feedback, args=(True,), daemon=True).start()
        else:
            ui.write_log(f"SYS: Micrófono DESACTIVADO vía {combo}.")
            threading.Thread(target=_play_feedback, args=(False,), daemon=True).start()

    def on_interrupt_speech():
        if ui.on_stop_command:
            combo = _combo_de("hotkey_interrupt") or "atajo"
            ui.on_stop_command()
            ui.write_log(f"SYS: VIERNES interrumpido vía {combo}.")
            try:
                import winsound
                threading.Thread(target=lambda: winsound.Beep(400, 100), daemon=True).start()
            except Exception:
                pass

    # Los atajos globales viven en config/hotkeys.py: se leen de la config del
    # usuario y se pueden activar/desactivar o cambiar sin reiniciar la app.
    try:
        from config import hotkeys as _hotkeys
        _hotkeys.init({
            "hotkey_toggle_mic": on_toggle_mic,
            "hotkey_interrupt": on_interrupt_speech,
        })
    except Exception as e:
        print(f"[HOTKEY] Setup failed: {e}")

    def runner():
        ui.wait_for_api_key()
        jarvis = JarvisLive(ui)
        ui._jarvis_instance = jarvis
        try:
            asyncio.run(jarvis.run())
        except KeyboardInterrupt:
            print("\nApagando...")
        finally:
            # asyncio.run cierra el loop al salir. Si no soltamos la referencia,
            # cualquier acción posterior de la UI (guardar la config, por
            # ejemplo) intentaría usar un loop cerrado y fallaría con
            # "Event loop is closed".
            jarvis._loop = None
            jarvis.session = None

    threading.Thread(target=runner, daemon=True).start()

    # Watchdog: monitor window handle — if it disappears, force-kill immediately.
    # This bypasses pywebview's slow shutdown that causes deadlocks.
    def _salir(codigo: int = 0):
        """Cierra lo que no se limpia solo y mata el proceso.

        os._exit no ejecuta atexit ni destructores, así que la consola de
        operaciones se quedaría abierta como una ventana huérfana después de
        cerrar VIERNES. Aquí se cierra a mano antes de salir.
        """
        try:
            from actions.terminal_agent import cerrar_consola
            cerrar_consola()
        except Exception:
            pass
        os._exit(codigo)

    def _window_watchdog():
        import time
        import ctypes
        time.sleep(2)  # Wait for window to be created
        user32 = ctypes.windll.user32
        while True:
            time.sleep(0.3)
            if ui._window is None:
                _salir(0)
            # Check if the native window handle is still valid
            try:
                hwnd = ui._window._hwnd if hasattr(ui._window, '_hwnd') else None
                if hwnd is None:
                    hwnd = getattr(ui._window, 'hwnd', None)
                if hwnd and not user32.IsWindow(hwnd):
                    _salir(0)
            except Exception:
                pass
            # Also check the _shutting_down flag from ui.py
            try:
                from ui.ui import _shutting_down
                if _shutting_down:
                    time.sleep(0.2)
                    _salir(0)
            except Exception:
                pass

    threading.Thread(target=_window_watchdog, daemon=True).start()
    ui.root.mainloop()

if __name__ == "__main__":
    main()
