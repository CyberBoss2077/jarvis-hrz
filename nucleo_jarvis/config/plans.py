"""plans.py — Definición de los planes de VIERNES y qué desbloquea cada uno.

Esta build es de código abierto: NO hay planes de pago ni verificación contra
ningún servidor. `normalize_plan()` devuelve siempre el plan completo, así que
todas las funciones están habilitadas.

Los nombres de plan y los mapas de abajo se conservan porque la interfaz los usa
para saber qué botones y secciones existen, no para esconderlos.
"""
from __future__ import annotations

# ---------------------------------------------------------------------------
# Features disponibles en la app. Cada botón / capacidad se identifica por una
# clave estable. El frontend usa FEATURE_TO_SIDEBAR y FEATURE_TO_CONFIG para
# saber qué botones y secciones existen (aquí no se oculta ninguno).
# ---------------------------------------------------------------------------
ALL_FEATURES = {
    "chat",            # chat con VIERNES (base, siempre disponible)
    "open_app",        # abrir aplicaciones
    "tasks",           # SOLO tareas (pendientes / listo)
    "reminders",       # recordatorios y alarmas (NO incluido en Free)
    "documents",       # creación de documentos
    "spotify",         # control de Spotify
    "weather",         # panel de clima
    "news",            # noticias en vivo
    "google",          # herramientas de Google (Gmail / Drive / Calendar)
    "telegram",        # bot de Telegram
    "github",          # integración con GitHub
    "vision",          # modo VER PANTALLA (VIERNES mira la pantalla o una ventana)
    "vision_live",     # VISIÓN EN TIEMPO REAL con la cámara
    "smart_home",      # DOMÓTICA inteligente (enchufes CozyLife, motor/domotica.py)
    "whatsapp",        # CONEXIÓN CON WHATSAPP (motor/whatsapp.py)
    "code",            # asistente de programación / dev agent
    "settings",        # ajustes básicos: APIs, cuenta, ubicación, voz, atajos
    "customization",   # personalización: apariencia y trato (idioma, alias, tema)
    "background",      # modo segundo plano / widget flotante
}

# Identificadores internos de los planes.
PLAN_FREE = "Free"
PLAN_PREMIUM = "Premium"
PLAN_PREMIUM_PLUS = "PremiumPlus"
PLAN_LIFETIME = "Lifetime"

# De menor a mayor: sirve para decir «disponible desde el plan …».
ORDEN_PLANES = [PLAN_FREE, PLAN_PREMIUM, PLAN_PREMIUM_PLUS, PLAN_LIFETIME]

# Lo que la tabla de precios no nombra conserva la regla de antes: Free no lo tiene y TODO plan de pago sí
# (recordatorios, clima, noticias, programación, personalización, segundo plano).
_BASICO = {"chat", "open_app", "tasks", "documents", "spotify", "settings"}
_EXTRAS_DE_PAGO = {"reminders", "weather", "news", "code", "customization", "background"}

# Qué features incluye cada plan.
PLAN_FEATURES: dict[str, set[str]] = {
    # Free: apps, tareas y documentos (+ chat, Spotify y ajustes básicos). NO recordatorios ni personalización.
    PLAN_FREE: set(_BASICO),
    # Premium: lo esencial, + GitHub y Gmail, Telegram y Ver Pantalla.
    PLAN_PREMIUM: _BASICO | _EXTRAS_DE_PAGO | {"google", "github", "telegram", "vision"},
    # Premium Plus: + visión en tiempo real (cámara) y domótica.
    PLAN_PREMIUM_PLUS: _BASICO | _EXTRAS_DE_PAGO | {"google", "github", "telegram", "vision", "vision_live", "smart_home"},
    # De por vida: todo, incluida la conexión con WhatsApp.
    PLAN_LIFETIME: set(ALL_FEATURES),
}

# Nombre "bonito" de cada plan para mostrar en la interfaz. La interfaz le pone
# el prefijo "Plan ", así que aquí van sin él: "Plan Free", "Plan Premium",
# "Plan Premium Plus", "Plan de por vida".
PLAN_DISPLAY = {
    PLAN_FREE: "Free",
    PLAN_PREMIUM: "Premium",
    PLAN_PREMIUM_PLUS: "Premium Plus",
    PLAN_LIFETIME: "Premium",
}

# Mapa de feature -> ids de botones de la barra lateral (assets/interfaz.html).
# El frontend oculta los botones cuyas features no estén en el plan del usuario.
FEATURE_TO_SIDEBAR: dict[str, list[str]] = {
    "tasks":     ["btnTareasSidebar"],
    "reminders": ["btnRecordatoriosSidebar"],      # recordatorios y alarmas: una sola sección
    "news":      [],                               # sin sección propia: las noticias salen como periódico al pedirlas
    "weather":   ["btnClimaSidebar"],
    "google":    ["btnGoogle"],
    "telegram":  ["btnTelegramIconSidebar"],
    "github":    ["btnGithubSidebar"],
    "smart_home": ["btnDomoticaSidebar"],
    "whatsapp":  ["btnWhatsappSidebar"],
}

# Mapa de feature -> secciones del modal de Configuración (data-seccion).
# Las secciones "ia", "voz", "escucha", "ubicacion", "control", "conexiones" y
# "cuenta" NO se listan: son ajustes básicos incluidos en todos los planes.
# De pago: "apariencia" (color de la esfera y diseño del widget) y "trato"
# (cómo te llama VIERNES), que antes iban juntas en «Apariencia y trato».
FEATURE_TO_CONFIG: dict[str, list[str]] = {
    "customization": ["apariencia", "trato"],
}

# Mapa de feature -> ids de elementos suceltos que se ocultan por plan.
# Se usa para gatear cosas que viven DENTRO de una sección que sí está
# disponible: "Control y accesos" queda visible en Free por los atajos de
# teclado, pero la tarjeta del modo segundo plano y su atajo del header no.
FEATURE_TO_ELEMENT: dict[str, list[str]] = {
    "background": ["cfgCardSegundoPlano", "btnSegundoPlanoHeader"],
}


# ---------------------------------------------------------------------------
# Mapa de HERRAMIENTA (tool que ejecuta VIERNES) -> feature requerida.
# Se usa para bloquear en el BACKEND la ejecución de acciones que el plan del
# usuario no incluye, sin importar si las pide por voz o por chat.
#
# Regla: si una tool NO está en este mapa, se considera de acceso libre
# (disponible en todos los planes, incluido Free). Solo listamos aquí las
# tools que deben restringirse por plan.
# ---------------------------------------------------------------------------
TOOL_TO_FEATURE: dict[str, str] = {
    # --- Recordatorios y alarmas (NO en Free; sí tareas por separado) ---
    "recordatorios":     "reminders",
    "reminder":          "reminders",
    "scheduler":         "reminders",
    "google_calendar":   "reminders",

    # --- Herramientas de Google (Gmail / Drive / Calendar) ---
    "gmail_control":     "google",
    "google_drive":      "google",
    "google_maps":       "google",

    # --- GitHub ---
    "git_control":       "github",

    # --- Noticias ---
    "noticias":          "news",

    # --- Clima ---
    "weather_report":    "weather",

    # --- Modo Ver Pantalla (la cámara en vivo va aparte: ver feature_for_call) ---
    "screen_process":    "vision",
    "screen_vision":     "vision",
    "vision_guardian":   "vision",
    "vista_en_vivo":     "vision",      # V4: sustituye a screen_vision / screen_process; con modo=camara -> vision_live

    # --- Domótica y WhatsApp (V4) ---
    "domotica":          "smart_home",
    "whatsapp":          "whatsapp",
    "send_message":      "whatsapp",    # V3: mandaba WhatsApp abriendo la app

    # --- Programación / dev agent ---
    "code_helper":       "code",
    "dev_agent":         "code",
    "codebase":          "code",
    "terminal_agent":    "code",
    "code_agent":        "code",        # V4 (motor/glue_v3.py): el agente que escribe código

    # NOTA: computer_settings (volumen, papelera, disco) es control básico del
    # sistema, no personalización: queda disponible también en Free.
}


def feature_for_tool(tool_name: str | None) -> str | None:
    """Devuelve la feature requerida por una tool, o None si es de acceso libre."""
    if not tool_name:
        return None
    return TOOL_TO_FEATURE.get(tool_name)


_APAGAR_VISTA = {"apagar", "parar", "off", "detener", "ninguno", "estado"}


def feature_for_call(tool_name: str | None, args: dict | None = None) -> str | None:
    """Como feature_for_tool, pero mirando los argumentos: `vista_en_vivo` con la cámara es «visión en tiempo real»
    (Premium Plus) y con la pantalla es «Ver Pantalla» (Premium). Apagarla o preguntar su estado es libre."""
    if tool_name == "vista_en_vivo":
        modo = str((args or {}).get("modo") or "").strip().lower()
        if modo in _APAGAR_VISTA:
            return None
        if modo.startswith("c"):                      # camara / cámara
            return "vision_live"
    return feature_for_tool(tool_name)


def minimum_plan(feature: str | None) -> str | None:
    """El plan más barato que incluye la feature (None si ninguno)."""
    return next((p for p in ORDEN_PLANES if feature in PLAN_FEATURES[p]), None)


def normalize_plan(plan: str | None) -> str:
    """Devuelve siempre el plan completo.

    Esta build es de código abierto: no hay planes de pago ni verificación
    contra ningún servidor, así que toda sesión tiene todas las funciones.
    Los mapas de features de abajo se conservan porque la interfaz los usa
    para saber qué botones existen, no para esconderlos.
    """
    return PLAN_LIFETIME


def features_for_plan(plan: str | None) -> list[str]:
    """Devuelve la lista de features habilitadas para el plan dado."""
    normalized = normalize_plan(plan)
    return sorted(PLAN_FEATURES.get(normalized, PLAN_FEATURES[PLAN_FREE]))


def plan_display_name(plan: str | None) -> str:
    """Devuelve el nombre legible del plan."""
    return PLAN_DISPLAY.get(normalize_plan(plan), PLAN_DISPLAY[PLAN_FREE])


def has_feature(plan: str | None, feature: str) -> bool:
    """Indica si un plan incluye una feature concreta."""
    return feature in PLAN_FEATURES.get(
        normalize_plan(plan), PLAN_FEATURES[PLAN_FREE]
    )


def tool_allowed(plan: str | None, tool_name: str | None, args: dict | None = None) -> bool:
    """Indica si el plan del usuario puede ejecutar la tool dada (con esos argumentos).

    Las tools sin feature asociada (no listadas) están permitidas para todos.
    """
    feature = feature_for_call(tool_name, args)
    if feature is None:
        return True
    return has_feature(plan, feature)


def sidebar_hidden_ids(plan: str | None) -> list[str]:
    """Ids de botones de la barra lateral que deben ocultarse para el plan
    dado (los de features que el plan NO incluye)."""
    enabled = set(features_for_plan(plan))
    hidden: list[str] = []
    for feature, ids in FEATURE_TO_SIDEBAR.items():
        if feature not in enabled:
            hidden.extend(ids)
    return hidden


def all_sidebar_ids() -> list[str]:
    """TODOS los ids de botones que pueden ocultarse por plan.
    El frontend los muestra primero y luego oculta solo los del plan, de modo
    que al subir de plan (Free -> Premium) reaparezcan sin reiniciar."""
    ids: list[str] = []
    for _feature, feature_ids in FEATURE_TO_SIDEBAR.items():
        ids.extend(feature_ids)
    return ids


def config_hidden_sections(plan: str | None) -> list[str]:
    """Secciones del modal de Configuración que el plan NO incluye.
    En Free esconde solo "Apariencia y trato"; el resto de ajustes sigue ahí."""
    enabled = set(features_for_plan(plan))
    hidden: list[str] = []
    for feature, secciones in FEATURE_TO_CONFIG.items():
        if feature not in enabled:
            hidden.extend(secciones)
    return hidden


def all_config_sections() -> list[str]:
    """Todas las secciones de Configuración que pueden ocultarse por plan."""
    secciones: list[str] = []
    for _feature, ids in FEATURE_TO_CONFIG.items():
        secciones.extend(ids)
    return secciones


def hidden_element_ids(plan: str | None) -> list[str]:
    """Ids de elementos concretos que el plan NO incluye (p. ej. la tarjeta
    del modo segundo plano dentro de una sección que sí está disponible)."""
    enabled = set(features_for_plan(plan))
    hidden: list[str] = []
    for feature, ids in FEATURE_TO_ELEMENT.items():
        if feature not in enabled:
            hidden.extend(ids)
    return hidden


def all_element_ids() -> list[str]:
    """Todos los ids de elementos sueltos que pueden ocultarse por plan."""
    ids: list[str] = []
    for _feature, feature_ids in FEATURE_TO_ELEMENT.items():
        ids.extend(feature_ids)
    return ids


# Nombre legible de cada feature, para los mensajes de "función no incluida".
FEATURE_DISPLAY = {
    "reminders":     "recordatorios y alarmas",
    "google":        "el acceso a Gmail y Google (Drive, Calendar)",
    "github":        "la integración con GitHub",
    "telegram":      "el bot de Telegram",
    "news":          "las noticias en vivo",
    "weather":       "el panel del clima",
    "vision":        "el modo Ver Pantalla",
    "vision_live":   "la visión en tiempo real con la cámara",
    "smart_home":    "la domótica inteligente",
    "whatsapp":      "la conexión con WhatsApp",
    "code":          "el asistente de programación",
    "customization": "la personalización de apariencia y trato",
    "background":    "el modo segundo plano (widget flotante)",
}


def upgrade_message(tool_name: str | None, plan: str | None = None, args: dict | None = None) -> str:
    """Mensaje que dice VIERNES cuando el plan no permite ejecutar una tool: su plan y desde qué plan está."""
    feature = feature_for_call(tool_name, args)
    nombre = FEATURE_DISPLAY.get(feature, "esta función") if feature else "esta función"
    actual = plan_display_name(plan)
    desde = minimum_plan(feature)
    if desde == PLAN_LIFETIME:
        donde = "Solo viene con el plan de por vida."
    elif desde:
        donde = f"Viene desde el plan {PLAN_DISPLAY[desde]}."
    else:
        donde = "No viene en ningún plan."
    # Solo la primera letra: .capitalize() bajaba a minúsculas «Gmail», «Drive», «GitHub»…
    return f"Lo siento, señor. {nombre[:1].upper() + nombre[1:]} no entra en su plan {actual}. {donde}"
