"""motor/puente_v3.py — enchufa las herramientas de V3 (`nucleo_jarvis/actions`) al motor V4 SIN cargar todo al modelo.

Problema que resuelve: V3 declaraba 70 herramientas (~25.000 tokens) en cada conexión, y eso, más el `if/elif` de 9.600 líneas
que las ejecutaba, era parte de su lentitud. Aquí:
  · TABLA: qué función de V3 ejecuta cada herramienta (explícita y auditable, no magia).
  · Unas pocas «directas» (las más usadas, medido en V3) se declaran completas al modelo → una sola llamada.
  · Todas las demás están en un CATÁLOGO compacto dentro de `usar_herramienta` y se consultan con `buscar_herramienta`
    (que devuelve el esquema completo solo de lo que hace falta). Ninguna se pierde; el contexto fijo se mantiene bajo.
Constitución 13: el tope de tokens se mide en cada arranque (`medir()`), y nada entra si lo rompe.
"""
from __future__ import annotations

import ast
import importlib
import importlib.util
import inspect
import json
import re
import threading
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from . import actividad, glue_v3, legado, metricas
from .herramientas import Herramienta, Registro

_DECL_JSON = legado.CARPETA / "declaraciones_v3.json"
_MAIN_V3 = legado.CARPETA / "referencia" / "main_v3.py"

# nombre de la herramienta -> (módulo, función, argumentos fijos extra). Todas se llaman `fn(parameters=args, player=...)`.
# Verificado contra el `_execute_tool_inner` de V3 (docs/integracion_v3.md). Las que necesitan pegamento van en la etapa 3.
TABLA: dict[str, tuple[str, str, dict]] = {
    "open_app":           ("actions.open_app", "open_app", {"response": None}),
    "weather_report":     ("actions.weather_report", "weather_action", {}),
    "browser_control":    ("actions.browser_control", "browser_control", {}),
    "visual_click":       ("actions.visual_click", "visual_click", {}),
    "file_controller":    ("actions.file_controller", "file_controller", {}),
    "youtube_video":      ("actions.youtube_video", "youtube_video", {"response": None}),
    "desktop_control":    ("actions.desktop", "desktop_control", {}),
    "web_search":         ("actions.web_search", "web_search", {}),
    "flight_finder":      ("actions.flight_finder", "flight_finder", {}),
    "google_calendar":    ("actions.google_calendar", "google_calendar", {}),
    "spotify_control":    ("actions.spotify_control", "spotify_control", {}),
    "google_drive":       ("actions.google_drive", "google_drive", {}),
    "gmail_control":      ("actions.gmail_control", "gmail_control", {}),
    "rules_engine":       ("actions.rules_engine", "rules_engine", {}),
    "user_profile":       ("actions.user_profile", "user_profile", {}),
    "goals":              ("actions.goals", "goals", {}),
    "sismos":             ("actions.sismos_panel", "sismos", {}),
    "git_control":        ("actions.git_control", "git_control", {}),
    "codebase":           ("actions.codebase", "codebase", {}),
    "knowledge_base":     ("actions.knowledge_base", "knowledge_base", {}),
    "whatsapp":           ("actions.whatsapp", "whatsapp", {}),
    "social_media":       ("actions.social_media", "social_media", {}),
    "windows_settings":   ("actions.windows_settings", "windows_settings", {}),
    "document_creator":   ("actions.document_creator", "document_creator", {}),
    "image_generation":   ("actions.image_generation", "image_generation", {}),
    "smart_home":         ("actions.smart_home", "smart_home", {}),
    "system_monitor":     ("actions.system_monitor", "system_monitor", {}),
    "tiktok_analyzer":    ("actions.tiktok_analyzer", "tiktok_analyzer", {}),
    "arca_invoice":       ("actions.arca_invoice", "arca_invoice", {}),
    "morning_brief":      ("actions.morning_brief", "morning_brief", {}),
    "noticias":           ("actions.noticias", "noticias_action", {}),
    "vision_guardian":    ("actions.vision_guardian", "vision_guardian", {}),
    "terminal_agent":     ("actions.terminal_agent", "terminal_agent", {}),
    "native_ui":          ("actions.native_ui", "native_ui", {}),
    "recordatorios":      ("actions.recordatorios", "recordatorios", {}),
    "tareas":             ("actions.tareas", "tareas", {}),
    # V3 las ejecutaba por su rama genérica final: `importlib.import_module("actions.<nombre>")` + función del mismo nombre.
    "create_qr_code":     ("actions.create_qr_code", "create_qr_code", {}),
    "tool_creator":       ("actions.tool_creator", "tool_creator", {}),
    "proactive_automation": ("actions.proactive_automation", "proactive_automation", {}),
    "unified_communications": ("actions.unified_communications", "unified_communications", {}),
    "smart_file_organizer": ("actions.smart_file_organizer", "smart_file_organizer", {}),
    "contextual_control": ("actions.contextual_control", "contextual_control", {}),
    "auto_programmer":    ("actions.auto_programmer", "auto_programmer", {}),
    "self_edit":          ("actions.self_edit", "self_edit", {}),
    "scheduler":          ("actions.scheduler", "scheduler", {}),
    "file_processor":     ("actions.file_processor", "file_processor", {}),
    "dev_agent":          ("actions.dev_agent", "dev_agent", {}),
    "game_updater":       ("actions.game_updater", "game_updater", {}),
}

# Palabras en español para el buscador de herramientas cuya descripción de V3 está en inglés (el usuario habla español).
PALABRAS_ES: dict[str, str] = {
    "open_app": "abrir abre aplicacion programa app iniciar lanzar",
    "weather_report": "clima tiempo temperatura lluvia pronostico",
    "youtube_video": "youtube video videos reproducir resumen",
    "desktop_control": "escritorio fondo pantalla wallpaper organizar limpiar archivos",
    "flight_finder": "vuelos vuelo pasajes boletos aviones aereos viajar",
    "google_calendar": "calendario agenda evento eventos cita reunion",
    "gmail_control": "correo correos email gmail inbox bandeja mensaje mensajeria redactar responder",
}

# MUERTAS desde V3 (declaradas al modelo pero su archivo nunca existió; en V3 respondían «módulo no disponible»):
#   rgb_control, accessibility, screen_reader, accessibility_overlay. No se enchufan; si se quieren, hay que escribirlas.

# Herramientas lentas por naturaleza (mismo criterio que V3: 45 s normal, 180 s estas).
LENTAS = {"image_generation", "document_creator", "morning_brief", "flight_finder", "noticias", "codebase", "terminal_agent",
          "auto_programmer", "dev_agent", "screen_process"} | glue_v3.LENTAS_ESPECIALES
# De V3 que NO se declaran: las sustituye la V4 (hora, visión, memoria).
EXCLUIDAS = {"hora_del_sistema", "vista_en_vivo", "save_memory",
             "smart_home",      # domótica apagada por decisión del dueño (10/10/2026)
             "whatsapp"}        # la sustituye `whatsapp` de la V4 (WhatsApp Web vinculado por QR, motor/whatsapp.py)
# Declaraciones de V3 corregidas para la V4 (se aplican encima de declaraciones_v3.json, sin tocar la referencia).
AJUSTES_DECL: dict[str, dict] = {
    # En V3 `city` era OBLIGATORIO: el modelo inventaba una ciudad y nunca se usaba la ubicación de Configuración.
    "weather_report": {
        "name": "weather_report",
        "description": "Clima actual y pronóstico de hoy y mañana. SIN `city` usa la ubicación que el usuario guardó en "
                       "Configuración (lo normal: «¿qué temperatura hace?», «¿va a llover?»). Úsala siempre para el clima; "
                       "no busques el clima en la web.",
        "parameters": {"type": "OBJECT", "properties": {
            "city": {"type": "STRING", "description": "SOLO si el usuario nombra OTRA ciudad. Si no, omítelo."}}},
    },
    # En V3 «silencio» solo hacía callar; el dueño quiere que «silencio» ponga a VIERNES en reposo (14/10/2026).
    "sleep_mode": {
        "name": "sleep_mode",
        "description": "Entra en REPOSO. Úsala cuando el usuario diga «silencio», «modo reposo», «entra en reposo», "
                       "«duérmete», «no me escuches» o «no me molestes por un rato». NO la uses para «para», «detente», "
                       "«basta», «cállate» o «espera»: eso solo significa dejar de hablar. Corta la transmisión a la nube "
                       "y silencia lo proactivo; diciendo «VIERNES» vuelve. ENTRAR EN REPOSO ES MUDO: después de llamarla "
                       "no digas absolutamente nada. Un pitido lo confirma.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
}


def _decl_documentos(d: dict) -> dict:
    """`document_creator` de V3 con dos correcciones para la V4 (sin tocar declaraciones_v3.json):
      · `content` pasa a OBLIGATORIO: el modelo a veces lo omitía y el documento no se creaba («No hay contenido»).
        Para excel se acepta vacío (lleva `sheets`): el generador lo valida.
      · nueva acción `powerpoint` → .pptx editable de verdad (`presentation` sigue siendo el deck 16:9 en PDF)."""
    d = json.loads(json.dumps(d))                       # copia profunda: la referencia queda intacta
    d["description"] = (d.get("description", "").replace(
        "(pdf/word/excel/presentation/text)", "(pdf/word/excel/presentation/powerpoint/text)")
        + "\nPOWERPOINT: si piden PowerPoint, .pptx, «diapositivas editables» o «presentación de PowerPoint», usa "
          "action='powerpoint' (archivo .pptx editable); mismo markdown que presentation (un '# ' por diapositiva). "
          "Si solo dicen «presentación», usa presentation (PDF: se abre en cualquier equipo; el .pptx necesita "
          "PowerPoint instalado).\n'content' es OBLIGATORIO (salvo excel): escribe ahí TODO el "
          "texto, nunca lo dejes vacío ni le pidas el texto al usuario.")
    props = (d.get("parameters") or {}).get("properties") or {}
    if "action" in props:
        props["action"]["description"] = ("pdf | word | excel (necesita 'sheets') | presentation (deck 16:9 en PDF) | "
                                          "powerpoint (.pptx editable, un '# ' por diapositiva) | text")
    req = list((d.get("parameters") or {}).get("required") or [])
    if "content" not in req:
        d.setdefault("parameters", {})["required"] = req + ["content"]
    return d


def _decl_archivos(d: dict) -> dict:
    """`file_controller` con la limpieza de lo que creó VIERNES y borrar siempre con permiso (sin tocar declaraciones_v3.json)."""
    d = json.loads(json.dumps(d))
    d["description"] = d.get("description", "") + (
        "\nLIMPIAR LO QUE CREÓ VIERNES («borra los documentos que hiciste», «libera espacio»): action='viernes_files' "
        "los lista con su tamaño; si el usuario dice que sí, action='limpiar_viernes' con confirm=true los manda a la "
        "papelera. Para ver qué ocupa espacio: largest y disk_usage.\nBORRAR (delete, delete_many, limpiar_viernes) "
        "SIEMPRE pide permiso: pregúntale al usuario qué se va a la papelera y llama con confirm=true solo si dijo que sí.")
    props = (d.get("parameters") or {}).get("properties") or {}
    if "action" in props:
        props["action"]["description"] = props["action"].get("description", "") + " | viernes_files | limpiar_viernes"
    if "confirm" in props:
        props["confirm"]["description"] = "true solo después de que el usuario autorizó por voz borrar."
    return d


def _decl_recordatorios(d: dict) -> dict:
    """`recordatorios` de V3 explicando CÓMO nombrar lo que se borra o edita (sin tocar declaraciones_v3.json). Con la
    declaración de V3 el modelo solo sabía pasar el texto exacto; la herramienta ahora entiende parte del texto, la hora,
    el número de la lista y «todos» (actions/recordatorios.py, `_buscar`)."""
    d = json.loads(json.dumps(d))
    d["description"] = d.get("description", "") + (
        "\nBORRAR/EDITAR: en 'message' pon cómo lo nombró el usuario: parte del texto, su hora («la de las 6»), su "
        "número («el 2») o varios a la vez («todos», «los de mañana», «los que ya sonaron», «el de la luz y el de "
        "mamá», «todos menos el de mamá»). Si responde que hay varios, pregunta cuál y vuelve a llamar con su id.")
    props = (d.get("parameters") or {}).get("properties") or {}
    if "id" in props:
        props["id"]["description"] = "Para edit/delete: el id entre corchetes de la lista, o su número en ella (1, 2…)."
    return d


_PARAM_CUENTA = {"type": "STRING", "description": (
    "Cuenta de Google a usar cuando el usuario tiene varias: su correo o su nombre en Ajustes ('trabajo', "
    "'personal'), o 'todas'. Omítelo si el usuario no nombra una cuenta.")}


def _decl_gmail(d: dict) -> dict:
    """`gmail_control` con VARIAS cuentas (actions/cuentas_google.py), sin tocar declaraciones_v3.json."""
    d = json.loads(json.dumps(d))
    d["description"] = d.get("description", "") + (
        "\nVARIAS CUENTAS: inbox/unread/search sin 'account' revisan TODAS las cuentas (la lista se numera seguida "
        "y read/reply/archive/delete usan solos la cuenta de ese correo). send sin 'account' envía desde la principal; "
        "si el usuario dice «desde mi correo del trabajo», pon account='trabajo'. action='accounts' lista las cuentas.")
    props = d.setdefault("parameters", {}).setdefault("properties", {})
    if "action" in props:
        props["action"]["description"] = props["action"].get("description", "") + " | accounts (listar cuentas)"
    props["account"] = dict(_PARAM_CUENTA)
    return d


def _decl_calendario(d: dict) -> dict:
    """`google_calendar` con varias cuentas y números de la lista (CalDAV con la contraseña de aplicación)."""
    d = json.loads(json.dumps(d))
    d["description"] = (
        "Google Calendar del usuario (una o varias cuentas): list (próximos eventos), create, edit, delete. Úsala SIEMPRE "
        "para agenda, citas, reuniones, eventos con fecha o «qué tengo mañana»; nunca lo simules. create necesita summary "
        "y start (end por defecto +1 h; solo fecha = todo el día). edit/delete: event_id = el número del evento en la "
        "última lista ('1', '2') o su id; si no hay lista, llama primero a list. list sin 'account' muestra TODAS las "
        "cuentas; create sin 'account' usa la principal.")
    props = d.setdefault("parameters", {}).setdefault("properties", {})
    if "event_id" in props:
        props["event_id"]["description"] = "Número del evento en la última lista ('1', '2'…) o su id, para edit/delete."
    if "start" in props:
        props["start"]["description"] += ". En list: desde qué día mirar (p. ej. mañana) junto con days_ahead."
    props["confirm"] = {"type": "BOOLEAN", "description": "delete de un evento que se repite: true tras preguntar al usuario."}
    props["series"] = {"type": "BOOLEAN", "description": "delete con confirm: true = borrar toda la serie; omitido = solo ese día."}
    props["account"] = dict(_PARAM_CUENTA)
    return d


# Las sustituye `vista_en_vivo` de la V4 (en V3 también se redirigían allí).
SUPERADAS = {"screen_vision", "screen_process"}
# (Ya no quedan pendientes: sleep_mode, shutdown_jarvis, ask_user y jarvis_ui_control tienen manejador en glue_v3.)
PENDIENTES_UI: set = set()


# ------------------------------------------------------------------------------------------------ declaraciones
def generar_declaraciones() -> dict[str, dict]:
    """Extrae `TOOL_DECLARATIONS` del main.py de V3 (copia de referencia) y lo guarda como JSON para arrancar rápido."""
    arbol = ast.parse(_MAIN_V3.read_text(encoding="utf-8"))
    nodo = next(n for n in arbol.body if isinstance(n, ast.Assign)
                and any(getattr(t, "id", "") == "TOOL_DECLARATIONS" for t in n.targets))
    decl = {d["name"]: d for d in ast.literal_eval(nodo.value)}
    _DECL_JSON.write_text(json.dumps(decl, ensure_ascii=False, indent=1), encoding="utf-8")
    return decl


_cache: Optional[dict] = None


def declaraciones() -> dict[str, dict]:
    global _cache
    if _cache is None:
        _cache = (json.loads(_DECL_JSON.read_text(encoding="utf-8")) if _DECL_JSON.exists() else generar_declaraciones())
    return _cache


def _tok(obj) -> int:
    return int(len(str(obj)) / 3.6)


def _sin_acentos(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s.lower()) if unicodedata.category(c) != "Mn")


def _una_linea(d: dict, max_car: int = 55) -> str:
    desc = re.sub(r"\s+", " ", d.get("description", "")).strip()
    primera = re.split(r"(?<=[.!?:])\s", desc, maxsplit=1)[0]
    props = list((d.get("parameters") or {}).get("properties", {}))
    corta = primera if len(primera) <= max_car else primera[: max_car - 1].rstrip() + "…"
    return f"{d['name']}: {corta}" + (f" [{', '.join(props[:3])}]" if props else "")


# ------------------------------------------------------------------------------------------------ ejecución
@dataclass
class Contexto:
    """Lo que las herramientas de V3 necesitaban de `JarvisLive` (ventanas, hablar, visión, cancelar) en un solo objeto."""
    jugador: Any
    ventanas: Any
    hablar: Callable[[str], None]            # inyecta un turno de texto en la conversación (el `speak` de V3)
    vision: Any = None
    cancelado: threading.Event = field(default_factory=threading.Event)
    reposo: Optional[Callable[[], str]] = None          # entrar en reposo profundo (sleep_mode)
    ui: Any = None                                      # la interfaz gráfica, si hay una (ask_user, shutdown, jarvis_ui_control)
    whatsapp: Any = None                                # WhatsApp de la V4 (motor/whatsapp.py), si está activo


def _existe(modulo: str) -> bool:
    try:
        return importlib.util.find_spec(modulo) is not None
    except Exception:
        return False


class Puente:
    def __init__(self, registro: Registro, cfg: dict, ctx: Contexto, log: Callable[[str], None] = print):
        self.registro, self.ctx, self._log = registro, ctx, log
        self.jugador = ctx.jugador
        self.cfg = cfg.get("herramientas_v3") or {}
        base = declaraciones()
        self.decl = {**base, **{k: v for k, v in AJUSTES_DECL.items() if k in base}}
        if "document_creator" in self.decl:
            self.decl["document_creator"] = _decl_documentos(self.decl["document_creator"])
        if "file_controller" in self.decl:
            self.decl["file_controller"] = _decl_archivos(self.decl["file_controller"])
        if "recordatorios" in self.decl:
            self.decl["recordatorios"] = _decl_recordatorios(self.decl["recordatorios"])
        if "gmail_control" in self.decl:
            self.decl["gmail_control"] = _decl_gmail(self.decl["gmail_control"])
        if "google_calendar" in self.decl:
            self.decl["google_calendar"] = _decl_calendario(self.decl["google_calendar"])
        if "browser_control" in self.decl:
            self.decl["browser_control"] = json.loads(json.dumps(self.decl["browser_control"]))
            self.decl["browser_control"]["parameters"]["properties"]["browser"] = {"type": "STRING", "description": (
                "Navegador que nombró el usuario (brave, chrome, edge, firefox, opera). Pásalo SIEMPRE que lo nombre: "
                "se usa ese y se abre si no está. Sin él se usa el último navegador que el usuario tuvo al frente.")}
        self._fn: dict[str, Callable] = {}
        self._lock = threading.Lock()
        candidatas = [n for n in list(TABLA) + list(glue_v3.ESPECIALES) if n in self.decl]
        # El dueño o quien distribuya puede apagar herramientas (p. ej. las que ejecutan comandos): `herramientas_v3.desactivadas`.
        self.desactivadas = set(self.cfg.get("desactivadas") or [])
        candidatas = [n for n in dict.fromkeys(candidatas) if n not in EXCLUIDAS | SUPERADAS | PENDIENTES_UI | self.desactivadas]
        # Muertas: el archivo de V3 nunca existió (en V3 contestaban «módulo no disponible»). Se detectan, no se esconden.
        self.muertas = [n for n in candidatas if n not in glue_v3.ESPECIALES and not _existe(TABLA[n][0])]
        self.disponibles = [n for n in candidatas if n not in self.muertas]
        self.directas = [n for n in (self.cfg.get("directas") or []) if n in self.disponibles]

    # -- resolver / llamar
    def fn(self, modulo: str, nombre: str) -> Callable:
        """Función de V3 por (módulo, nombre), importada una sola vez."""
        with self._lock:
            clave = f"{modulo}.{nombre}"
            if clave not in self._fn:
                self._fn[clave] = getattr(importlib.import_module(modulo), nombre)
            return self._fn[clave]

    def _resolver(self, nombre: str) -> Callable:
        modulo, f, _ = TABLA[nombre]
        return self.fn(modulo, f)

    def llamar(self, nombre: str, args: dict) -> str:
        if nombre not in ("visual_click", "computer_control", "code_agent"):
            return self._llamar(nombre, args)
        try:                                          # flecha neón mientras VIERNES mueve el mouse
            from ui import puntero
        except Exception:
            return self._llamar(nombre, args)
        puntero.mostrar()
        try:
            return self._llamar(nombre, args)
        finally:
            puntero.ocultar()

    def _llamar(self, nombre: str, args: dict) -> str:
        args = dict(args or {})
        q = args.get("query")
        if isinstance(q, str) and "+" in q and " " not in q.strip():
            args["query"] = q.replace("+", " ")     # el modelo a veces manda "José+José" como si fuera una URL
        if nombre in glue_v3.ESPECIALES:
            r = glue_v3.ESPECIALES[nombre](args, self.ctx, self)
            return r if r else "Hecho."
        f = self._resolver(nombre)
        kw: dict = {"parameters": args, "player": self.jugador}
        firma = inspect.signature(f).parameters
        # Como la rama genérica de V3: se inyecta lo que la función declare en su firma.
        if "speak" in firma:
            kw["speak"] = self.ctx.hablar
        if "response" in firma:
            kw["response"] = None
        if "hint_hwnd" in firma:
            kw["hint_hwnd"] = self.ctx.ventanas.objetivo()
        if "cancelado" in firma:
            kw["cancelado"] = self.ctx.cancelado
        r = f(**kw)
        return r if r else "Hecho."

    def precalentar(self) -> None:
        """Importa en segundo plano las herramientas directas: así la primera llamada no paga el costo de importar."""
        def _t():
            for n in self.directas:
                try:
                    if n in TABLA:
                        self._resolver(n)
                except Exception as e:
                    self._log(f"[V3] no pude precargar {n}: {type(e).__name__}: {str(e)[:90]}")
        threading.Thread(target=_t, name="v3-precarga", daemon=True).start()

    # -- las dos puertas del catálogo
    def buscar(self, necesidad: str, n: int = 3) -> str:
        q = set(re.findall(r"[a-z0-9]{3,}", _sin_acentos(necesidad)))
        if not q:
            return "Dime qué necesitas hacer en pocas palabras."
        # Peso por rareza: «vuelos» (solo una herramienta lo menciona) vale mucho más que «busca» (la mencionan casi todas).
        docs = {}
        for nombre in self.disponibles:
            d = self.decl[nombre]
            texto = _sin_acentos(nombre.replace("_", " ") + " " + d.get("description", "") + " " + PALABRAS_ES.get(nombre, ""))
            docs[nombre] = set(re.findall(r"[a-z0-9]{3,}", texto))
        coincide = {t: [n for n, ps in docs.items() if any(p.startswith(t[:5]) for p in ps)] for t in q}
        puntos = []
        for nombre in self.disponibles:
            score = sum((2.0 if t in nombre else 1.0) / len(ns) for t, ns in coincide.items() if nombre in ns)
            if score:
                puntos.append((score, nombre))
        puntos.sort(key=lambda x: (-x[0], x[1]))
        if not puntos:
            return "No encuentro una herramienta para eso. Díselo al usuario con naturalidad."
        salida = []
        for _, nombre in puntos[:n]:
            d = self.decl[nombre]
            salida.append(json.dumps({"name": nombre, "description": d.get("description", ""),
                                      "parameters": d.get("parameters", {})}, ensure_ascii=False))
        return "Esquemas (llámalos con usar_herramienta):\n" + "\n".join(salida)

    def usar(self, nombre: str, argumentos_json: Any) -> str:
        nombre = (nombre or "").strip()
        if nombre not in self.disponibles:
            cerca = [n for n in self.disponibles if nombre and (nombre in n or n in nombre)][:4]
            return f"[ERROR] No existe la herramienta «{nombre}»." + (f" ¿Quisiste decir {', '.join(cerca)}?" if cerca else "")
        try:
            args = actividad.leer_argumentos_json(argumentos_json)
        except ValueError as e:
            return (f"[ERROR] argumentos_json inválido ({e}). No se ejecutó nada. Esquema: "
                    f"{json.dumps(self.decl[nombre].get('parameters', {}), ensure_ascii=False)}")
        faltan = [r for r in ((self.decl[nombre].get("parameters") or {}).get("required") or []) if r not in args]
        if faltan:
            return f"[ERROR] Faltan argumentos: {', '.join(faltan)}. Esquema: {json.dumps(self.decl[nombre].get('parameters', {}), ensure_ascii=False)}"
        return self.llamar(nombre, args)

    # -- registro
    def _catalogo(self) -> str:
        resto = [n for n in self.disponibles if n not in self.directas]
        return "\n".join(_una_linea(self.decl[n]) for n in resto)

    def instalar(self) -> None:
        for n in self.directas:
            d = self.decl[n]
            self.registro.registrar(Herramienta(n, d, (lambda a, _n=n: self.llamar(_n, a)),
                                                timeout_s=180.0 if n in LENTAS else 45.0))
        txt = {"type": "STRING"}
        self.registro.registrar(Herramienta(
            "buscar_herramienta",
            {"name": "buscar_herramienta",
             "description": "Devuelve el esquema completo de las herramientas extra que sirven para lo que necesitas hacer. "
                            "Úsala solo si no estás seguro de los argumentos de una herramienta del catálogo de usar_herramienta.",
             "parameters": {"type": "OBJECT", "properties": {"necesidad": {**txt, "description": "qué quieres hacer, en pocas palabras"}},
                            "required": ["necesidad"]}},
            lambda a: self.buscar(str(a.get("necesidad", ""))), timeout_s=5.0, silenciosa=True))
        self.registro.registrar(Herramienta(
            "usar_herramienta",
            {"name": "usar_herramienta",
             "description": "Ejecuta una herramienta extra del catálogo (nombre: qué hace [argumentos]):\n" + self._catalogo(),
             "parameters": {"type": "OBJECT", "properties": {
                 "nombre": {**txt, "description": "nombre exacto de la herramienta"},
                 "argumentos_json": {**txt, "description": "argumentos como objeto JSON, p. ej. {\"action\":\"list\"}"}},
                 "required": ["nombre"]}},
            lambda a: self.usar(str(a.get("nombre", "")), a.get("argumentos_json", "")), timeout_s=180.0))

    def medir(self) -> dict:
        """Tokens que cuesta esto en CADA conexión (estimación len/3,6) y cuántas herramientas hay disponibles."""
        propias = [d for d in self.registro.declaraciones() if d["name"] in self.directas or d["name"] in ("buscar_herramienta", "usar_herramienta")]
        r = {"disponibles": len(self.disponibles), "directas": len(self.directas), "tokens": _tok(propias),
             "v3_original_tokens": _tok(list(self.decl.values()))}
        metricas.registrar("puente_v3", **r)
        return r


def instalar(registro: Registro, cfg: dict, ctx: Contexto, log: Callable[[str], None] = print) -> Puente:
    legado.preparar(cfg)
    p = Puente(registro, cfg, ctx, log)
    p.instalar()
    if (cfg.get("herramientas_v3") or {}).get("precalentar", True):
        p.precalentar()
    m = p.medir()
    log(f"[V3] {m['disponibles']} herramientas de V3 disponibles ({m['directas']} directas); "
        f"coste fijo ~{m['tokens']} tokens (V3 original: ~{m['v3_original_tokens']}).")
    if p.muertas:
        log(f"[V3] Sin código desde V3 (no se enchufan): {', '.join(p.muertas)}.")
    return p
