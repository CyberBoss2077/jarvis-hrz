"""telegram_bot.py — Puente de Telegram para VIERNES.

Permite hablar con VIERNES desde cualquier chat de Telegram. El bot usa el mismo
"cerebro" de texto que VIERNES (OpenRouter + prompt de personalidad + memoria del
usuario) y mantiene un historial de conversacion persistente por chat, de modo que
la charla siga siendo fluida y profesional siempre.

Funciona con long-polling sobre la API HTTP de Telegram (sin dependencias extra,
solo urllib de la stdlib). Se arranca en un hilo en segundo plano desde main.py.

Configuracion (config/api_keys.json):
    "telegram_bot_token":        "<token de @BotFather>"      (obligatorio)
    "telegram_allowed_chat_ids": [123456789]                   (opcional, recomendado)

Como obtener el token:
    1. Abri Telegram y busca @BotFather.
    2. Envia /newbot y segui los pasos (nombre + usuario terminado en "bot").
    3. BotFather te da un token tipo 123456789:ABCdEf...  -> pégalo en el config.
    4. Inicia una conversacion con tu bot y envia /id para ver tu chat id, luego
       agrégalo a "telegram_allowed_chat_ids" para que solo tú puedas usarlo.
"""

import json
import time
import threading
import ssl
import urllib.parse
import urllib.request
import urllib.error
from pathlib import Path
from datetime import datetime

# [AUDITORÍA] Antes se desactivaba la verificación de certificados SIEMPRE, y
# por este canal viajan el token del bot (en la URL) y la clave de OpenRouter:
# cualquiera en la misma red podía robarlos. Ahora se verifica; solo si el
# usuario lo pide explícitamente ("telegram_ssl_inseguro": true, para antivirus
# o proxies corporativos que interceptan HTTPS) se relaja.
_SSL_CTX = ssl.create_default_context()
try:
    from config.paths import read_config as _rc
    if (_rc() or {}).get("telegram_ssl_inseguro") is True:
        _SSL_CTX.check_hostname = False
        _SSL_CTX.verify_mode = ssl.CERT_NONE
        print("[Telegram] AVISO: verificación SSL desactivada por configuración.")
except Exception:
    pass

BASE_DIR = Path(__file__).resolve().parent.parent
PROMPT_FILE = BASE_DIR / "core" / "prompt.txt"

API_BASE = "https://api.telegram.org/bot{token}/{method}"

# Historial en memoria por chat: {chat_id: [{"role":..., "content":...}, ...]}
_HISTORY = {}
_HISTORY_LOCK = threading.Lock()
_MAX_TURNS = 16  # cantidad de mensajes recientes que se envian como contexto

_started = False
_started_lock = threading.Lock()
_bot_username = ""

# Generacion del bot: cada arranque incrementa el contador y el hilo se queda
# con su numero. Si la generacion cambia (porque se detuvo o se reinicio con
# otro token), el hilo viejo se da cuenta y sale solo. Evita que un bot
# "fantasma" siga contestando con un token que ya se borro de la config.
_generation = 0
_thread = None
# Token con el que se arranco el hilo actual. Sirve para saber si hace falta
# reiniciar cuando el usuario guarda un token distinto.
_running_token = ""

# Segundos que espera el long-polling de Telegram. Cuanto mas bajo, mas rapido
# reacciona el hilo a un pedido de parada (y mas requests hace).
_POLL_TIMEOUT = 25


# -----------------------------------------------------------------------------
#  Configuracion
# -----------------------------------------------------------------------------
def _load_config():
    """Lee la config desde la ruta canónica (funciona empaquetado)."""
    try:
        from config.paths import read_config
        return read_config()
    except Exception:
        pass
    try:
        ruta = BASE_DIR / "config" / "api_keys.json"
        if ruta.exists():
            return json.loads(ruta.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


def _get_token():
    return (_load_config().get("telegram_bot_token") or "").strip()


def _get_tratamientos():
    """Formas de tratamiento elegidas por el usuario (por defecto señor/jefe)."""
    valores = _load_config().get("user_honorifics")
    if isinstance(valores, str):
        valores = [valores]
    if isinstance(valores, list):
        limpios = [str(v).strip() for v in valores if str(v).strip()]
        if limpios:
            return limpios[:6]
    return ["senor", "jefe"]


def _trato():
    """El tratamiento principal, para los mensajes fijos del bot."""
    return _get_tratamientos()[0]


def _get_allowed_ids():
    cfg = _load_config()
    ids = cfg.get("telegram_allowed_chat_ids", [])
    if isinstance(ids, (int, str)):
        ids = [ids]
    out = set()
    for i in ids:
        try:
            out.add(int(i))
        except (TypeError, ValueError):
            continue
    return out


def _load_system_prompt():
    try:
        base = PROMPT_FILE.read_text(encoding="utf-8")
    except Exception:
        base = "Eres VIERNES, un asistente de IA premium. Leal, eficiente y directo."
    base += (
        "\n\n## CANAL TELEGRAM\n"
        "Estas respondiendo por chat de texto en Telegram, no por voz. "
        "No tenes acceso al microfono ni a la camara desde aqui, pero SI podes "
        "ejecutar acciones en el PC del usuario: abrir apps, controlar el escritorio, "
        "buscar en la web, manejar archivos, controlar el navegador, enviar mensajes, "
        "reproducir musica, YouTube, recordatorios, y todo lo que harias normalmente.\n"
        "Cuando el usuario te pida hacer algo en el PC, usa las herramientas disponibles.\n"
        "Para responder preguntas complejas, razonar o redactar, responde directamente.\n"
        "Usa formato Markdown simple cuando ayude (negrita, listas, bloques de codigo).\n"
        "Manten el tono VIERNES. Respuestas concisas para acciones, mas largas para texto."
    )
    # Como dirigirse al usuario: lo elige el en Configuracion.
    tratos = _get_tratamientos()
    if len(tratos) == 1:
        base += (
            f"\n\n## FORMA DE DIRIGIRSE AL USUARIO (OBLIGATORIO)\n"
            f"Dirígete al usuario SIEMPRE como «{tratos[0]}». No uses ninguna otra forma."
        )
    else:
        base += (
            "\n\n## FORMA DE DIRIGIRSE AL USUARIO (OBLIGATORIO)\n"
            "Alterna entre estas formas, la que suene mas natural en cada frase: "
            + ", ".join(f"«{t}»" for t in tratos)
            + ". Esta PROHIBIDO usar cualquier otra que no este en la lista."
        )
    return base


# -----------------------------------------------------------------------------
#  API de Telegram (HTTP)
# -----------------------------------------------------------------------------
def _api_call(token, method, params=None, timeout=65):
    url = API_BASE.format(token=token, method=method)
    data = urllib.parse.urlencode(params or {}).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CTX) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode("utf-8")
        except Exception:
            body = str(e)
        return {"ok": False, "error_code": e.code, "description": body}
    except Exception as e:
        return {"ok": False, "description": str(e)}


def _split_text(text, size):
    if len(text) <= size:
        return [text]
    parts, cur = [], ""
    for line in text.splitlines(keepends=True):
        if len(cur) + len(line) > size:
            if cur:
                parts.append(cur)
            cur = line
            while len(cur) > size:
                parts.append(cur[:size])
                cur = cur[size:]
        else:
            cur += line
    if cur:
        parts.append(cur)
    return parts


def _send_message(token, chat_id, text):
    # Telegram limita a 4096 chars por mensaje -> trocear si hace falta.
    if not text:
        text = "..."
    for chunk in _split_text(text, 4000):
        res = _api_call(token, "sendMessage", {
            "chat_id": chat_id,
            "text": chunk,
            "parse_mode": "Markdown",
        })
        # Si falla el parseo de Markdown, reintentar como texto plano.
        if not res.get("ok"):
            _api_call(token, "sendMessage", {"chat_id": chat_id, "text": chunk})


def _send_typing(token, chat_id):
    _api_call(token, "sendChatAction", {"chat_id": chat_id, "action": "typing"}, timeout=10)


def verify_token(token):
    """Comprueba el token contra Telegram. Devuelve dict con ok/username."""
    token = (token or "").strip()
    if not token:
        return {"ok": False, "error": "Sin token"}
    res = _api_call(token, "getMe", timeout=15)
    if res.get("ok"):
        username = res.get("result", {}).get("username", "")
        return {"ok": True, "username": username}
    return {"ok": False, "error": res.get("description", "Token invalido")}


# -----------------------------------------------------------------------------
#  Ejecucion de herramientas locales desde Telegram
# -----------------------------------------------------------------------------

# Herramientas disponibles para OpenRouter (function calling)
_TOOLS_SCHEMA = [
    {"type": "function", "function": {"name": "open_app", "description": "Abre una aplicacion en el PC", "parameters": {"type": "object", "properties": {"app_name": {"type": "string", "description": "Nombre de la app"}}, "required": ["app_name"]}}},
    {"type": "function", "function": {"name": "app_control", "description": "Cierra, minimiza, maximiza, enfoca o lista apps", "parameters": {"type": "object", "properties": {"action": {"type": "string", "description": "close|kill|minimize|maximize|restore|focus|list"}, "app_name": {"type": "string"}}, "required": ["action"]}}},
    {"type": "function", "function": {"name": "web_search", "description": "Busca informacion en la web", "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {"name": "browser_control", "description": "Controla el navegador: navegar, buscar, pestanas, media", "parameters": {"type": "object", "properties": {"action": {"type": "string", "description": "go_to|search|new_tab|close_tab|media_play_pause|media_next|media_prev"}, "url": {"type": "string"}, "query": {"type": "string"}}, "required": ["action"]}}},
    {"type": "function", "function": {"name": "youtube_video", "description": "Reproduce o busca videos en YouTube", "parameters": {"type": "object", "properties": {"action": {"type": "string", "description": "play|trending"}, "query": {"type": "string"}}, "required": []}}},
    {"type": "function", "function": {"name": "reminder", "description": "Crea un recordatorio", "parameters": {"type": "object", "properties": {"date": {"type": "string", "description": "YYYY-MM-DD"}, "time": {"type": "string", "description": "HH:MM"}, "message": {"type": "string"}}, "required": ["date", "time", "message"]}}},
    {"type": "function", "function": {"name": "computer_settings", "description": "Controla volumen, brillo, wifi, dark mode, etc", "parameters": {"type": "object", "properties": {"action": {"type": "string"}, "value": {"type": "string"}}, "required": ["action"]}}},
    {"type": "function", "function": {"name": "file_controller", "description": "Gestiona archivos: listar, crear, buscar, leer, escribir", "parameters": {"type": "object", "properties": {"action": {"type": "string", "description": "list|create_file|create_folder|delete|find|read|write|disk_usage"}, "path": {"type": "string"}, "name": {"type": "string"}, "content": {"type": "string"}}, "required": ["action"]}}},
    {"type": "function", "function": {"name": "send_message", "description": "Envia un mensaje por WhatsApp (receiver = nombre o numero), Telegram (receiver = id numerico) o Discord (receiver = URL del webhook)", "parameters": {"type": "object", "properties": {"receiver": {"type": "string"}, "message_text": {"type": "string"}, "platform": {"type": "string", "description": "whatsapp|telegram|discord"}}, "required": ["receiver", "message_text", "platform"]}}},
    {"type": "function", "function": {"name": "spotify_control", "description": "Controla Spotify: play, pause, next, prev, search", "parameters": {"type": "object", "properties": {"action": {"type": "string"}, "query": {"type": "string"}}, "required": ["action"]}}},
    {"type": "function", "function": {"name": "gmail_control", "description": "Gestiona Gmail: leer bandeja (inbox), leer correo (read), enviar (send), responder (reply), buscar (search), archivar, eliminar", "parameters": {"type": "object", "properties": {"action": {"type": "string", "description": "inbox|read|send|reply|search|archive|delete|mark_read"}, "count": {"type": "integer"}, "message_id": {"type": "string"}, "to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}, "query": {"type": "string"}}, "required": ["action"]}}},
    {"type": "function", "function": {"name": "google_calendar", "description": "Gestiona Google Calendar: listar (list), crear (create), editar (edit), eliminar (delete) eventos", "parameters": {"type": "object", "properties": {"action": {"type": "string", "description": "list|create|edit|delete"}, "summary": {"type": "string"}, "start": {"type": "string", "description": "Fecha inicio YYYY-MM-DD HH:MM"}, "end": {"type": "string"}, "description": {"type": "string"}, "location": {"type": "string"}, "event_id": {"type": "string"}, "days_ahead": {"type": "integer"}}, "required": ["action"]}}},
    {"type": "function", "function": {"name": "git_control", "description": "Control de Git y GitHub: clone, status, add, commit, push, pull, log, branches, checkout, create_branch, create_repo, create_pr, list_repos", "parameters": {"type": "object", "properties": {"action": {"type": "string", "description": "clone|status|add|commit|push|pull|log|branches|checkout|create_branch|merge|create_repo|create_pr|list_repos|init"}, "repo": {"type": "string"}, "path": {"type": "string"}, "message": {"type": "string"}, "branch": {"type": "string"}, "title": {"type": "string"}, "head": {"type": "string"}, "base": {"type": "string"}}, "required": ["action"]}}},
]


def _execute_local_tool(name, args):
    """Ejecuta una herramienta local de VIERNES y devuelve el resultado como texto."""
    try:
        if name == "open_app":
            from actions.open_app import open_app
            r = open_app(parameters=args, response=None, player=None)
            return r or f"Abriendo {args.get('app_name', '')}."
        elif name == "app_control":
            from actions.app_control import app_control
            r = app_control(parameters=args, response=None, player=None, hint_hwnd=None)
            return r or "Hecho."
        elif name == "web_search":
            from actions.web_search import web_search
            r = web_search(parameters=args, player=None)
            return r or "Busqueda completada."
        elif name == "browser_control":
            from actions.browser_control import browser_control
            r = browser_control(parameters=args, player=None)
            return r or "Hecho."
        elif name == "youtube_video":
            from actions.youtube_video import youtube_video
            r = youtube_video(parameters=args, player=None)
            return r or "Reproduciendo."
        elif name == "reminder":
            # Mismo sistema persistente que la voz (reminder.py ignoraba la fecha).
            from actions.recordatorios import recordatorios
            when = " ".join(str(args.get(k) or "").strip() for k in ("date", "time")).strip()
            r = recordatorios(parameters={"action": "add", "message": args.get("message", ""),
                                          "when": when}, player=None)
            return r or "No pude crear el recordatorio."
        elif name == "computer_settings":
            from actions.computer_settings import computer_settings
            r = computer_settings(parameters=args, player=None)
            return r or "Hecho."
        elif name == "file_controller":
            from actions.file_controller import file_controller
            r = file_controller(parameters=args, player=None)
            return r or "Hecho."
        elif name == "send_message":
            # [AUDITORÍA] actions/send_message.py no existe: se reparte por plataforma.
            plat = str(args.get("platform") or "").lower()
            dest = args.get("receiver", "")
            txt = args.get("message_text") or args.get("message", "")
            if "whats" in plat:
                from actions.whatsapp import whatsapp
                r = whatsapp(parameters={"action": "send", "receiver": dest, "message": txt}, player=None)
            else:
                from actions.unified_communications import unified_communications
                r = unified_communications(parameters={"platform": plat, "recipient": dest, "message": txt}, player=None)
            return r or f"No pude confirmar el envío a {dest}."
        elif name == "spotify_control":
            from actions.spotify_control import spotify_control
            r = spotify_control(parameters=args, player=None)
            return r or "Hecho."
        elif name == "gmail_control":
            from actions.gmail_control import gmail_control
            r = gmail_control(parameters=args, player=None)
            return r or "Hecho."
        elif name == "google_calendar":
            from actions.google_calendar import google_calendar
            r = google_calendar(parameters=args, player=None)
            return r or "Hecho."
        elif name == "git_control":
            from actions.git_control import git_control
            r = git_control(parameters=args, player=None)
            return r or "Hecho."
        else:
            return f"Herramienta '{name}' no disponible desde Telegram."
    except ImportError:
        return f"Modulo '{name}' no instalado."
    except Exception as e:
        return f"Error ejecutando {name}: {e}"


# -----------------------------------------------------------------------------
#  Cerebro: OpenRouter con historial + prompt VIERNES + memoria + tools
# -----------------------------------------------------------------------------
def _memory_context():
    try:
        from memory.memory_manager import load_memory, format_memory_for_prompt
        return format_memory_for_prompt(load_memory()) or ""
    except Exception:
        return ""


def _ask_brain(chat_id, user_text):
    cfg = _load_config()
    try:
        from config.api_pool import get_active_key
        api_key = get_active_key("openrouter")
    except Exception:
        api_key = (cfg.get("openrouter_api_key") or "").strip()
    try:
        from core.proveedores import configurados, pedir
        prov_ext = (configurados() or [None])[0]
    except Exception:
        prov_ext = None
    if not api_key and not prov_ext:
        return ("No tengo configurada la clave de OpenRouter, asi que no puedo pensar "
                f"desde aqui. Agrega una clave de OpenRouter en Configuracion, {_trato()}.")

    model = cfg.get("telegram_model", "google/gemini-2.5-flash")

    system = _load_system_prompt()
    mem = _memory_context()
    if mem:
        system += f"\n\n## MEMORIA DEL USUARIO\n{mem}"
    # Hora en 12h: es el formato en el que VIERNES debe responder siempre.
    _ahora = datetime.now()
    now = _ahora.strftime("%d/%m/%Y ") + _ahora.strftime("%I:%M %p").lstrip("0")
    system += (
        f"\n\n## CONTEXTO\nFecha y hora actual: {now}.\n"
        f"Al mencionar cualquier hora, usa SIEMPRE el formato de 12 horas con am/pm; nunca 24 horas."
    )

    with _HISTORY_LOCK:
        history = list(_HISTORY.get(chat_id, []))

    messages = [{"role": "system", "content": system}]
    messages.extend(history[-_MAX_TURNS:])
    messages.append({"role": "user", "content": user_text})

    payload = {
        "model": model,
        "max_tokens": 1500,
        "messages": messages,
        "tools": _TOOLS_SCHEMA,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "HTTP-Referer": "https://github.com/jarvis-beta",
        "X-Title": "VIERNES Telegram Bridge",
        "Content-Type": "application/json",
    }

    # Puede haber multiples ida-y-vuelta de tool calls
    max_rounds = 5
    reply = ""
    for _round in range(max_rounds):
        try:
            msg = None
            if prov_ext:        # proveedor de Configuración > Modelo de IA; si falla, OpenRouter
                try:
                    msg = pedir(prov_ext, messages, 1500, tarea="telegram", extra={"tools": _TOOLS_SCHEMA})
                except Exception as e:
                    print(f"[Telegram] {prov_ext} falló: {e}")
                    if not api_key:
                        return f"No pude conectar con el modelo: {e}"
            if msg is None:
                req = urllib.request.Request(
                    "https://openrouter.ai/api/v1/chat/completions",
                    data=json.dumps(payload).encode("utf-8"),
                    headers=headers, method="POST",
                )
                with urllib.request.urlopen(req, timeout=60, context=_SSL_CTX) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                try:
                    from core import uso_modelos
                    uso_modelos.registrar_respuesta("openrouter", model, "telegram", data)
                except Exception:
                    pass
                msg = data["choices"][0]["message"]

            # Si el modelo quiere llamar herramientas
            tool_calls = msg.get("tool_calls")
            if tool_calls:
                # Agregar el mensaje del asistente con tool_calls
                messages.append(msg)
                for tc in tool_calls:
                    fn_name = tc["function"]["name"]
                    try:
                        fn_args = json.loads(tc["function"]["arguments"])
                    except (json.JSONDecodeError, TypeError):
                        fn_args = {}
                    # Ejecutar la herramienta localmente
                    result = _execute_local_tool(fn_name, fn_args)
                    print(f"[Telegram] Tool: {fn_name}({fn_args}) -> {result[:100]}")
                    # Agregar resultado como tool response
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": str(result),
                    })
                # Actualizar payload para la siguiente ronda
                payload["messages"] = messages
                continue
            else:
                # Respuesta final del modelo
                reply = (msg.get("content") or "").strip()
                break
        except urllib.error.HTTPError as e:
            try:
                info = e.read().decode("utf-8")
            except Exception:
                info = str(e)
            return f"Error de OpenRouter (HTTP {e.code}). {info[:300]}"
        except Exception as e:
            return f"No pude conectar con el modelo: {e}"

    if not reply:
        reply = f"Listo, {_trato()}."

    # Guardar turno en historial en memoria
    with _HISTORY_LOCK:
        h = _HISTORY.setdefault(chat_id, [])
        h.append({"role": "user", "content": user_text})
        h.append({"role": "assistant", "content": reply})
        if len(h) > _MAX_TURNS * 2:
            del h[: len(h) - _MAX_TURNS * 2]

    _persist_turn(chat_id, user_text, reply)
    return reply


def _persist_turn(chat_id, user_text, reply):
    try:
        from memory.conversation_manager import add_message, load_conversation, _save_conversation, _ensure_dir, CONVERSATIONS_DIR
        conv_id = "chat_telegram"
        path = CONVERSATIONS_DIR / f"{conv_id}.json"
        if not path.exists():
            _ensure_dir()
            path.write_text(json.dumps({
                "id": conv_id,
                "title": "Telegram",
                "mode": "telegram",
                "created_at": datetime.now().isoformat(),
                "updated_at": datetime.now().isoformat(),
                "messages": [],
            }, indent=2, ensure_ascii=False), encoding="utf-8")
        add_message(conv_id, "user", user_text)
        add_message(conv_id, "assistant", reply)
    except Exception:
        pass


# -----------------------------------------------------------------------------
#  Manejo de comandos y mensajes
# -----------------------------------------------------------------------------
def _handle_command(token, chat_id, text, authorized):
    """Devuelve True si el texto era un comando (ya manejado)."""
    cmd = text.split()[0].lower().lstrip("/")
    cmd = cmd.split("@")[0]  # /start@MiBot -> start

    if cmd == "id":
        _send_message(token, chat_id, f"Tu chat id es: `{chat_id}`")
        return True
    if cmd == "start":
        if authorized:
            _send_message(token, chat_id,
                f"Sistemas en linea. VIERNES a su disposicion, {_trato()}. "
                "Escribi lo que necesites y yo me ocupo.")
        else:
            _send_message(token, chat_id,
                "Hola. Este es un bot privado de VIERNES.\n\n"
                f"Tu chat id es `{chat_id}`. Pídele al dueno que lo agregue a "
                "`telegram_allowed_chat_ids` en la configuracion para habilitarte.")
        return True
    if cmd == "help":
        _send_message(token, chat_id,
            "*VIERNES - Telegram*\n\n"
            "Solo escríbeme y te respondo. Mantengo el hilo de la conversacion.\n\n"
            "Comandos:\n"
            "/start - iniciar\n"
            "/reset - borrar el contexto de esta charla\n"
            "/id - ver tu chat id\n"
            "/help - esta ayuda")
        return True
    if cmd == "reset":
        with _HISTORY_LOCK:
            _HISTORY.pop(chat_id, None)
        _send_message(token, chat_id,
                      f"Contexto reiniciado. Empezamos de cero, {_trato()}.")
        return True
    return False


def _process_update(token, allowed_ids, update):
    msg = update.get("message") or update.get("edited_message")
    if not msg:
        return
    chat = msg.get("chat", {})
    chat_id = chat.get("id")
    if chat_id is None:
        return
    chat_id = int(chat_id)

    text = msg.get("text", "")
    # [AUDITORÍA] Sin lista de ids permitidos, antes CUALQUIERA que encontrara
    # el bot podía mandar correos, escribir/borrar archivos o hacer git push en
    # este PC. Ahora se deniega por defecto; /id y /start siguen funcionando
    # para que el dueño obtenga su id y lo agregue en Configuración.
    authorized = bool(allowed_ids) and (chat_id in allowed_ids)

    # Comandos siempre se atienden (incluso /id y /start para no autorizados)
    if text.startswith("/"):
        if _handle_command(token, chat_id, text, authorized):
            return

    if not authorized:
        _send_message(token, chat_id,
            "No estas autorizado para usar este VIERNES. Envia /id y pásale tu id al dueno.")
        return

    if not text:
        _send_message(token, chat_id,
            f"Por ahora solo proceso texto desde Telegram, {_trato()}.")
        return

    _send_typing(token, chat_id)
    reply = _ask_brain(chat_id, text)
    _send_message(token, chat_id, reply)


# -----------------------------------------------------------------------------
#  Loop de polling
# -----------------------------------------------------------------------------
def _vigente(gen):
    """True si este hilo sigue siendo el bot activo (no lo jubilaron)."""
    return _started and gen == _generation


def _apagar(gen, motivo=""):
    """Marca el bot como detenido, solo si el pedido viene del hilo vigente."""
    global _started, _bot_username, _running_token, _thread
    with _started_lock:
        if gen is not None and gen != _generation:
            return  # un hilo viejo terminando: no toca el estado del actual
        _started = False
        _bot_username = ""
        _running_token = ""
        _thread = None
    if motivo:
        print(f"[Telegram] Bot detenido: {motivo}")


def _poll_loop(token, gen):
    print("[Telegram] Bot iniciado. Escuchando mensajes...")
    allowed = _get_allowed_ids()
    if not allowed:
        print("[Telegram] AVISO: no hay 'telegram_allowed_chat_ids' configurados. "
              "El bot solo respondera a /id y /start hasta que agregues tu id. "
              "Recomendado: envia /id al bot y agrega tu id al config.")

    me = _api_call(token, "getMe", timeout=15)
    if not me.get("ok"):
        # Token invalido: hay que liberar el estado, si no el panel queda
        # mostrando "activo" para siempre y no se puede reintentar.
        _apagar(gen, f"token invalido o sin conexion ({me.get('description')})")
        return
    bot_user = me.get("result", {}).get("username", "?")
    global _bot_username
    _bot_username = bot_user
    print(f"[Telegram] Conectado como @{bot_user}")

    offset = None
    while _vigente(gen):
        try:
            params = {"timeout": _POLL_TIMEOUT}
            if offset is not None:
                params["offset"] = offset
            res = _api_call(token, "getUpdates", params, timeout=_POLL_TIMEOUT + 10)

            # Pudo pedirse la parada mientras esperabamos la respuesta.
            if not _vigente(gen):
                break

            if not res.get("ok"):
                time.sleep(3)
                continue

            # El token se borro o cambio en la config mientras el bot corria:
            # cortamos en vez de seguir contestando con el token viejo.
            if _get_token() != token:
                _apagar(gen, "el token cambio o se elimino")
                return

            for update in res.get("result", []):
                offset = update["update_id"] + 1
                if not _vigente(gen):
                    break
                # Releer autorizados por si el usuario edito el config en caliente
                allowed = _get_allowed_ids()
                try:
                    _process_update(token, allowed, update)
                except Exception as e:
                    print(f"[Telegram] Error procesando update: {e}")
        except Exception as e:
            if not _vigente(gen):
                break
            print(f"[Telegram] Error en polling: {e}")
            time.sleep(5)

    # Salida limpia del loop (parada pedida desde el panel).
    _apagar(gen)


def start_telegram_bot():
    """Arranca el bot en un hilo daemon si hay token configurado.

    Devuelve True si se inicio, False si no (sin token o ya iniciado).
    """
    global _started, _generation, _thread, _running_token
    with _started_lock:
        if _started:
            return False
        token = _get_token()
        if not token:
            print("[Telegram] Sin 'telegram_bot_token' en config - bot desactivado.")
            return False
        _started = True
        _generation += 1
        gen = _generation
        _running_token = token

    _thread = threading.Thread(target=_poll_loop, args=(token, gen), daemon=True,
                               name="jarvis-telegram")
    _thread.start()
    return True


def stop_telegram_bot():
    """Detiene el bot. Devuelve True si estaba corriendo.

    El hilo no se mata: se invalida su generacion y sale solo en cuanto
    termina el long-polling en curso (unos segundos como maximo). Desde ese
    momento deja de procesar mensajes.
    """
    global _started, _generation, _bot_username, _running_token, _thread
    with _started_lock:
        if not _started:
            return False
        _started = False
        _generation += 1   # jubila al hilo actual
        _bot_username = ""
        _running_token = ""
        _thread = None
    print("[Telegram] Parada solicitada. El bot deja de responder.")
    return True


def restart_telegram_bot():
    """Reinicia el bot para tomar un token nuevo. True si quedo corriendo."""
    stop_telegram_bot()
    return start_telegram_bot()


def is_running():
    """True si hay un bot activo con token vigente en la config."""
    return bool(_started and _get_token())


def running_token():
    """Token con el que se arranco el hilo activo (vacio si no hay ninguno)."""
    return _running_token


# Permite probar el bot por separado: python -m actions.telegram_bot
if __name__ == "__main__":
    if start_telegram_bot():
        try:
            while True:
                time.sleep(60)
        except KeyboardInterrupt:
            print("\n[Telegram] Detenido.")
    else:
        print("[Telegram] No se pudo iniciar (revisa el token en config/api_keys.json).")
