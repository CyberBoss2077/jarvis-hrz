# -*- coding: utf-8 -*-
import webbrowser
import urllib.parse
import urllib.request
import json

def unified_communications(parameters: dict, player=None) -> str:
    """
    Centraliza el envío y consulta de mensajes en múltiples plataformas (WhatsApp, Telegram, Discord, Gmail).
    """
    platform = parameters.get("platform", "").lower()
    action = parameters.get("action", "").lower()
    recipient = parameters.get("recipient", "")  # Número, email, ID de chat, webhook URL
    message = parameters.get("message", "")
    
    if not platform:
        return "Error: Debes especificar una plataforma de comunicación (whatsapp, telegram, discord, gmail)."

    if platform == "whatsapp":
        # Extendemos el soporte de WhatsApp
        if not recipient or not message:
            return "Error: WhatsApp requiere un 'recipient' (número o contacto) y un 'message'."
        
        encoded_msg = urllib.parse.quote(message)
        phone = "".join(filter(str.isdigit, recipient))
        
        if phone:
            url = f"https://web.whatsapp.com/send?phone={phone}&text={encoded_msg}"
        else:
            url = f"https://web.whatsapp.com/send?text={encoded_msg}"
            
        webbrowser.open(url)
        return f"Abriendo chat de WhatsApp Web con {recipient} para enviar el mensaje: '{message}'."

    elif platform == "telegram":
        # Envío simplificado a Telegram usando Bot API HTTP
        # [AUDITORÍA] El token se lee de la config (el mismo del bot de Telegram).
        # Antes solo se aceptaba por parámetro y el aviso tenía el "abrir
        # Telegram Web" DESPUÉS del return, así que nunca se abría nada.
        cfg = {}
        try:
            from config.paths import read_config
            cfg = read_config() or {}
        except Exception:
            pass
        token = (parameters.get("token") or cfg.get("telegram_bot_token") or "").strip()
        chat_id = str(recipient or "").strip()
        if not chat_id.lstrip("-").isdigit():
            # Por nombre no se puede: Telegram solo acepta ids numéricos. Si hay
            # un único chat autorizado (el del dueño), se usa ese.
            ids = cfg.get("telegram_allowed_chat_ids") or []
            if isinstance(ids, str):
                ids = [x.strip() for x in ids.split(",") if x.strip()]
            chat_id = str(ids[0]) if len(ids) == 1 and chat_id.lower() in ("", "yo", "me", "mi", "mí") else ""
        if not token or not chat_id:
            webbrowser.open("https://web.telegram.org")
            return (
                "No pude enviarlo por Telegram automáticamente: hace falta el token del bot en "
                "Configuración y el id numérico del chat (el destinatario manda /id al bot). "
                "Abrí Telegram Web para que lo envíes a mano."
            )

        url = f"https://api.telegram.org/bot{token}/sendMessage"
        payload = {
            "chat_id": chat_id,
            "text": message
        }
        
        try:
            req = urllib.request.Request(
                url, 
                data=json.dumps(payload).encode("utf-8"), 
                headers={"Content-Type": "application/json"},
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=10) as response:
                res = json.loads(response.read().decode("utf-8"))
                if res.get("ok"):
                    return f"Mensaje de Telegram enviado con éxito al ID {chat_id}."
                return f"Telegram respondió con error: {res.get('description')}"
        except Exception as e:
            webbrowser.open("https://web.telegram.org")
            return f"No se pudo enviar a Telegram automáticamente: {e}. Abrí Telegram Web."

    elif platform == "discord":
        # Envío mediante Webhook a canales de Discord
        webhook_url = recipient # Para discord, el recipient es la URL de webhook del canal
        if not webhook_url or not webhook_url.startswith("https://discord.com/api/webhooks"):
            return "Error: Discord requiere un Discord Webhook URL válido como 'recipient'."
            
        payload = {
            "content": message,
            "username": "VIERNES AI Assistant"
        }
        
        try:
            req = urllib.request.Request(
                webhook_url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=10):
                return "Notificación de Discord enviada con éxito al canal del Webhook."
        except Exception as e:
            return f"Error enviando notificación a Discord: {e}"

    elif platform in ("gmail", "email", "correo", "mail"):
        # [AUDITORÍA] Antes solo abría un mailto: sin enviar nada. Ahora envía de
        # verdad por el mismo motor que gmail_control (acepta nombres de contacto).
        if not recipient or not message:
            return "Error: el correo requiere un destinatario ('recipient') y un 'message'."
        from actions.gmail_control import gmail_control
        return gmail_control({
            "action": "send", "to": recipient, "body": message,
            "subject": parameters.get("subject") or "Mensaje de VIERNES",
        }, player=player)

    else:
        return f"Plataforma '{platform}' no soportada actualmente por la central de comunicaciones."
