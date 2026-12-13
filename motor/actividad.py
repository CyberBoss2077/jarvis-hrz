"""Tarjetas de actividad del chat: qué herramienta está usando VIERNES, contado como lo vería una persona.

El chat antes solo mostraba una burbuja genérica («Trabajando en eso») y nunca avisaba cuándo terminaba una herramienta.
Aquí se traduce cada llamada (nombre + argumentos) a una tarjeta: marca (icono), título y un detalle corto.
Puro y sin efectos: lo llama el núcleo y el resultado viaja a la interfaz como JSON.
"""
from __future__ import annotations

import json
import re
from typing import Any

# Herramientas que no merecen tarjeta (instantáneas o internas).
OCULTAS = frozenset({
    "buscar_herramienta", "hora_del_sistema", "sleep_mode", "jarvis_ui_control", "ask_user",
    "shutdown_jarvis", "modo_privado", "vista_en_vivo",
})

# nombre -> (marca/icono, título por defecto)
_BASE: dict[str, tuple[str, str]] = {
    "gmail_control": ("gmail", "Revisando el correo"),
    "whatsapp": ("whatsapp", "Revisando WhatsApp"),
    "send_message": ("mensaje", "Enviando el mensaje"),
    "unified_communications": ("mensaje", "Enviando el mensaje"),
    "social_media": ("mensaje", "Usando redes sociales"),
    "web_search": ("web", "Buscando en internet"),
    "noticias": ("noticias", "Consultando noticias"),
    "weather_report": ("clima", "Consultando el clima"),
    "spotify_control": ("spotify", "Controlando Spotify"),
    "youtube_video": ("youtube", "Buscando en YouTube"),
    "google_calendar": ("calendar", "Consultando el calendario"),
    "google_maps": ("maps", "Consultando Google Maps"),
    "google_drive": ("drive", "Buscando en Google Drive"),
    "openrouter_agent": ("investigar", "Investigando"),
    "deep_research": ("investigar", "Investigando a fondo"),
    "resolver_ejercicio": ("investigar", "Resolviendo el ejercicio"),
    "open_app": ("app", "Abriendo la aplicación"),
    "app_control": ("app", "Controlando la aplicación"),
    "recordatorios": ("recordatorio", "Gestionando recordatorios"),
    "tareas": ("recordatorio", "Revisando tus tareas"),
    "screen_vision": ("pantalla", "Mirando tu pantalla"),
    "screen_process": ("pantalla", "Mirando tu pantalla"),
    "visual_click": ("pantalla", "Interactuando con la pantalla"),
    "pestanas": ("web", "Revisando las pestañas"),
    "mostrar_pantalla_en_telefono": ("pantalla", "Enviando tu pantalla al teléfono"),
    "code_agent": ("codigo", "Escribiendo código"),
    "code_helper": ("codigo", "Revisando el código"),
    "codebase": ("codigo", "Leyendo el proyecto"),
    "git_control": ("github", "Trabajando con Git"),
    "document_creator": ("documento", "Creando el documento"),
    "file_controller": ("archivo", "Trabajando con tus archivos"),
    "image_generation": ("imagen", "Generando la imagen"),
    "flight_finder": ("vuelo", "Buscando vuelos"),
    "browser_control": ("web", "Usando el navegador"),
    "computer_control": ("sistema", "Controlando el equipo"),
    "desktop_control": ("sistema", "Controlando el escritorio"),
    "system_monitor": ("sistema", "Revisando el sistema"),
    "domotica": ("sistema", "Controlando la casa"),
    "windows_settings": ("sistema", "Ajustando Windows"),
    "computer_settings": ("sistema", "Ajustando el equipo"),
    "terminal_agent": ("terminal", "Ejecutando en la terminal"),
    "sismos": ("noticias", "Revisando actividad sísmica"),
    "knowledge_base": ("memoria", "Consultando tu base de conocimiento"),
    "perfil_persona": ("investigar", "Investigando quién es"),
    "telegram": ("telegram", "Usando Telegram"),
}

_GMAIL = {
    "inbox": "Revisando la bandeja de entrada", "bandeja": "Revisando la bandeja de entrada",
    "list": "Revisando la bandeja de entrada", "listar": "Revisando la bandeja de entrada",
    "unread": "Buscando correos sin leer", "no_leidos": "Buscando correos sin leer", "noleidos": "Buscando correos sin leer",
    "read": "Leyendo el correo", "leer": "Leyendo el correo", "ver": "Leyendo el correo", "detalle": "Leyendo el correo",
    "search": "Buscando en el correo", "buscar": "Buscando en el correo",
    "send": "Redactando el correo", "enviar": "Redactando el correo", "redactar": "Redactando el correo",
    "reply": "Respondiendo el correo", "responder": "Respondiendo el correo",
    "contacts": "Buscando el contacto", "contactos": "Buscando el contacto", "find_contact": "Buscando el contacto",
    "mark_read": "Marcando como leído", "marcar_leido": "Marcando como leído",
    "archive": "Archivando el correo", "archivar": "Archivando el correo",
    "delete": "Eliminando el correo", "eliminar": "Eliminando el correo", "borrar": "Eliminando el correo",
    "status": "Comprobando la conexión con Gmail", "estado": "Comprobando la conexión con Gmail",
    "open": "Abriendo Gmail", "abrir": "Abriendo Gmail",
}

_WHATSAPP = {
    "estado": "Comprobando WhatsApp", "no_leidos": "Revisando mensajes sin leer",
    "leer": "Leyendo el chat", "reproducir": "Reproduciendo la nota de voz", "estados": "Revisando estados",
    "enviar": "Preparando el mensaje", "enviar_audio": "Grabando la nota de voz",
}

_CALENDAR = {
    "list": "Revisando tu agenda", "listar": "Revisando tu agenda", "upcoming": "Revisando tu agenda",
    "create": "Creando el evento", "crear": "Creando el evento", "add": "Creando el evento",
    "delete": "Eliminando el evento", "update": "Actualizando el evento",
}


def _corto(v: Any, n: int = 70) -> str:
    s = " ".join(str(v or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _detalle(nombre: str, a: dict) -> str:
    """Una línea con lo esencial de la llamada. Nunca el cuerpo de un mensaje o correo completo."""
    if nombre == "gmail_control":
        acc = str(a.get("action") or "").lower()
        if a.get("to") and acc in ("send", "enviar", "redactar", "reply", "responder"):
            asunto = f" · {_corto(a.get('subject'), 40)}" if a.get("subject") else ""
            return f"Para: {_corto(a.get('to'), 40)}{asunto}"
        if a.get("query"):
            return f"«{_corto(a.get('query'))}»"
        if a.get("name"):
            return _corto(a.get("name"))
        if a.get("count"):
            return f"Últimos {a.get('count')} correos"
        return ""
    if nombre == "whatsapp":
        chat = a.get("chat")
        return f"Chat: {_corto(chat, 50)}" if chat else ""
    if nombre == "send_message":
        dest = a.get("receiver") or a.get("recipient")
        plat = a.get("platform") or ""
        return _corto(f"{dest} · {plat}" if plat else dest)
    if nombre == "weather_report":
        return _corto(a.get("city"))
    if nombre == "google_maps":
        if a.get("origin") and a.get("destination"):
            return f"{_corto(a['origin'], 30)} → {_corto(a['destination'], 30)}"
        return _corto(a.get("query") or a.get("destination"))
    if nombre == "google_calendar":
        return _corto(a.get("summary"))
    if nombre in ("open_app", "app_control"):
        return _corto(a.get("app_name"))
    if nombre == "recordatorios":
        return _corto(a.get("message") or a.get("when") or a.get("time"))
    if nombre == "noticias":
        return _corto(a.get("query") or a.get("category") or a.get("country"))
    for k in ("query", "consulta", "pregunta", "url", "path", "name", "prompt"):
        if a.get(k):
            return f"«{_corto(a[k])}»" if k in ("query", "consulta", "pregunta") else _corto(a[k])
    return ""


_ENVIAR = ("send", "enviar", "redactar", "reply", "responder", "post", "publicar", "tweet", "dm", "message")
_LISTAR = ("inbox", "bandeja", "list", "listar", "unread", "no_leidos", "noleidos", "search", "buscar", "upcoming",
           "estados", "contacts", "contactos", "find_contact", "read_messages", "get_messages", "timeline")


def _marca_plataforma(plat: str, defecto: str) -> str:
    p = (plat or "").lower()
    for clave, marca in (("whats", "whatsapp"), ("telegram", "telegram"), ("gmail", "gmail"), ("mail", "gmail"),
                         ("correo", "gmail")):
        if clave in p:
            return marca
    return defecto


def _escena(nombre: str, a: dict) -> tuple[str, dict]:
    """Qué mini-animación muestra la tarjeta y con qué datos.

    redactar  ventanita de mensaje que se va escribiendo (y «Enviando» si ya está confirmado)
    bandeja   lista que se va revisando fila a fila
    leer      documento que se lee de arriba abajo
    chat      burbujas de una conversación apareciendo
    buscar    caja de búsqueda escribiendo la consulta + resultados
    audio     onda de sonido
    terminal  líneas de consola
    pasos     sin ventanita (solo la barra)
    """
    acc = str(a.get("action") or a.get("accion") or "").lower()

    def redactar(canal: str, filas: list, texto: Any, confirmado: Any) -> tuple[str, dict]:
        return "redactar", {"canal": canal, "filas": [[k, _corto(v, 60)] for k, v in filas if v],
                            "texto": _corto(texto, 180), "confirmado": bool(confirmado)}

    if nombre == "gmail_control":
        if acc in ("send", "enviar", "redactar", "reply", "responder"):
            # Gmail envía directamente (solo se detiene si la dirección es dudosa, y eso lo dice su resultado).
            return redactar("correo", [("Para", a.get("to")), ("Cc", a.get("cc")), ("Asunto", a.get("subject"))],
                            a.get("body"), True)
        if acc in ("read", "leer", "ver", "detalle"):
            return "leer", {}
        if acc in _LISTAR:
            return "bandeja", {"titulo": "Bandeja de entrada" if acc not in ("search", "buscar") else "Resultados",
                               "consulta": _corto(a.get("query"), 50)}
        return "pasos", {}
    if nombre == "whatsapp":
        if acc == "enviar":
            return redactar("whatsapp", [("Para", a.get("chat"))], a.get("texto"), a.get("confirmado"))
        if acc in ("enviar_audio", "reproducir"):
            return "audio", {"texto": _corto(a.get("chat"), 40)}
        if acc == "leer":
            return "chat", {"titulo": _corto(a.get("chat"), 40)}
        if acc in ("no_leidos", "estados"):
            return "bandeja", {"titulo": "Chats sin leer" if acc == "no_leidos" else "Estados"}
        return "pasos", {}
    if nombre in ("send_message", "unified_communications", "social_media"):
        if acc in _LISTAR:
            return "bandeja", {"titulo": "Mensajes"}
        return redactar("mensaje", [("Para", a.get("receiver") or a.get("recipient") or a.get("username")),
                                    ("Asunto", a.get("subject"))],
                        a.get("message_text") or a.get("message") or a.get("text") or a.get("content"),
                        a.get("confirmado") or a.get("confirm") or nombre == "send_message")
    if nombre == "google_calendar":
        if acc in ("create", "crear", "add", "update"):
            return redactar("evento", [("Evento", a.get("summary")), ("Cuándo", a.get("start")),
                                       ("Lugar", a.get("location"))], a.get("description"), True)
        return "bandeja", {"titulo": "Agenda"}
    if nombre in ("recordatorios", "tareas"):
        if acc in ("create", "crear", "add", "nuevo", "set"):
            return redactar("recordatorio", [("Cuándo", a.get("when") or a.get("time") or a.get("date"))],
                            a.get("message") or a.get("description"), True)
        return "bandeja", {"titulo": "Recordatorios" if nombre == "recordatorios" else "Tareas"}
    if nombre == "document_creator":
        return redactar("documento", [("Título", a.get("title"))], a.get("content") or a.get("subtitle"), True)
    if nombre in ("spotify_control", "youtube_video") and acc in ("play", "reproducir", "pause", "next", "previous",
                                                                   "resume", "volume"):
        return "audio", {"texto": _corto(a.get("query"), 40)}
    if nombre in ("web_search", "openrouter_agent", "deep_research", "noticias", "youtube_video", "spotify_control",
                  "google_drive", "google_maps", "weather_report", "flight_finder", "browser_control", "codebase",
                  "knowledge_base", "recordar", "que_sabes_de_mi", "image_generation", "perfil_persona"):
        if nombre == "google_maps" and a.get("origin") and a.get("destination"):
            q = f"{a['origin']} → {a['destination']}"
        elif nombre == "flight_finder":
            q = f"{a.get('origin') or ''} → {a.get('destination') or ''}".strip(" →")
        else:
            q = (a.get("query") or a.get("consulta") or a.get("nombre") or a.get("city") or a.get("prompt") or a.get("category")
                 or a.get("url") or "")
        return "buscar", {"consulta": _corto(q, 60)}
    if nombre in ("terminal_agent", "code_agent", "code_helper", "git_control", "system_monitor"):
        linea = a.get("command") or a.get("instruction") or a.get("description") or a.get("message") or acc or nombre
        return "terminal", {"linea": _corto(linea, 70)}
    return "pasos", {}


def describir(nombre: str, args: dict | None) -> dict:
    """{'marca', 'titulo', 'detalle', 'escena', 'campos'} para la tarjeta de una herramienta."""
    info = _describir_base(nombre, args)
    a = dict(args or {})
    escena, campos = _escena(nombre, a)
    if nombre in ("send_message", "unified_communications", "social_media"):
        info["marca"] = _marca_plataforma(str(a.get("platform") or ""), info["marca"])
    if escena == "redactar":
        # El título dice lo que de verdad pasa: sin confirmar es un borrador; confirmado, se envía.
        envia = campos.get("confirmado")
        canal = campos.get("canal")
        if canal == "correo":
            info["titulo"] = "Enviando el correo" if envia else "Redactando el correo"
        elif canal in ("whatsapp", "mensaje"):
            info["titulo"] = "Enviando el mensaje" if envia else "Redactando el mensaje"
    info["escena"], info["campos"] = escena, campos
    return info


def _describir_base(nombre: str, args: dict | None) -> dict:
    a = dict(args or {})
    marca, titulo = _BASE.get(nombre, ("generico", "Trabajando en eso"))
    if nombre == "gmail_control":
        titulo = _GMAIL.get(str(a.get("action") or "").lower(), titulo)
    elif nombre == "whatsapp":
        titulo = _WHATSAPP.get(str(a.get("accion") or "").lower(), titulo)
    elif nombre == "google_calendar":
        titulo = _CALENDAR.get(str(a.get("action") or "").lower(), titulo)
    elif nombre == "spotify_control" and a.get("query"):
        titulo = "Buscando en Spotify"
    elif nombre in ("recordar", "que_sabes_de_mi"):
        marca, titulo = "memoria", "Consultando la memoria"
    elif nombre in ("guardar_dato", "olvidar", "deshacer_memoria"):
        marca, titulo = "memoria", "Actualizando la memoria"
    return {"marca": marca, "titulo": titulo, "detalle": _detalle(nombre, a)}


def leer_argumentos_json(crudo: Any) -> dict:
    """Los `argumentos_json` de `usar_herramienta` como dict. Lanza ValueError si no se pueden leer.

    Tolerante con lo que manda de verdad el modelo de voz:
      · saltos de línea y tabuladores REALES dentro de los textos (un `content` en markdown los trae a montones; el
        `json.loads` estricto los rechazaba con «Invalid control character» y el documento nunca se creaba);
      · cercos ```json … ```, texto antes o después del objeto;
      · un objeto ya decodificado (dict) en vez de un string."""
    if isinstance(crudo, dict):
        return dict(crudo)
    s = str(crudo or "").strip()
    if not s:
        return {}
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    try:
        v = json.loads(s, strict=False)
    except json.JSONDecodeError as e:
        i, j = s.find("{"), s.rfind("}")
        if i == -1 or j <= i:
            raise ValueError(str(e)) from None
        try:
            v = json.loads(s[i:j + 1], strict=False)
        except json.JSONDecodeError:
            raise ValueError(str(e)) from None
    if not isinstance(v, dict):
        raise ValueError("debe ser un objeto JSON")
    return v


def real(fc) -> tuple[str, dict]:
    """Nombre y argumentos de la herramienta REAL (desenvuelve la puerta del catálogo `usar_herramienta`)."""
    nombre = str(getattr(fc, "name", "") or "")
    args = dict(getattr(fc, "args", None) or {})
    if nombre == "usar_herramienta":
        nombre = str(args.get("nombre") or nombre)
        try:
            args = leer_argumentos_json(args.get("argumentos_json") or args.get("argumentos") or {})
        except ValueError:
            args = {}
    return nombre, args


def fue_error(resultado: Any) -> bool:
    return resultado_estado(resultado) == "error"


def resultado_estado(resultado: Any) -> str:
    """'ok' | 'error' | 'pendiente', según lo que DEVOLVIÓ la herramienta (no según los argumentos).

    'pendiente' = la herramienta no hizo la acción y pide confirmar al usuario (Gmail con una dirección dudosa,
    WhatsApp antes del «sí»). Es la única fuente fiable: Gmail, por ejemplo, envía sin pedir confirmación."""
    s = str(resultado or "").lstrip()
    if s.startswith("[ERROR]"):
        return "error"
    if s.startswith("[CONFIRMAR]") or "aún no se envió nada" in s.lower():
        return "pendiente"
    if "no envié nada" in s.lower():
        return "error"
    return "ok"
