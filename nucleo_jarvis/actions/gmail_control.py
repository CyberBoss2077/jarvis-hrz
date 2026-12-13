"""gmail_control.py — Control completo de correo electrónico y Gmail para VIERNES.

Soporta:
  1. Contraseña de Aplicación de Google (IMAP/SMTP nativo) — RECOMENDADO:
     - 100% gratuito, sin límites, sin intermediarios ni pantallas rojas.
     - Requiere únicamente 'gmail_user' y 'gmail_app_password' (16 letras) en config/api_keys.json.
     - Lectura rápida (<300 ms) vía imap.gmail.com:993 (SSL).
     - Envío inmediato vía smtp.gmail.com:587 (TLS).
     - Compatible con índices intuitivos por voz ("el primer correo", "correo 1", "el último").
  2. Google OAuth 2.0 (Respaldo retrocompatible):
     - Si el usuario ya tiene configurado google_credentials.json y google_token.json.
"""
from __future__ import annotations

import base64
import email
import email.header
import email.utils
from email.message import EmailMessage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.base import MIMEBase
from email import encoders
import imaplib
import json
import mimetypes
import os
import re
import smtplib
import sys
import threading
import time
from pathlib import Path
from typing import Any

from actions.tratamiento import trato

_lock = threading.Lock()

# Caché en memoria de los últimos correos listados para resolver referencias
# por voz ("el primero", "el correo 1", "el último", etc.)
_LAST_EMAILS_CACHE: list[dict[str, Any]] = []


def _config_dir() -> Path:
    """Carpeta canónica de configuración de la app."""
    try:
        from config.paths import config_dir
        return config_dir()
    except Exception:
        if getattr(sys, "frozen", False):
            base = Path(sys.executable).parent
        else:
            base = Path(__file__).resolve().parent.parent
        return base / "config"


def _api_keys_path() -> Path | None:
    """Ruta del archivo api_keys.json, priorizando JARVIS_V4_LLAVES y paths canónicos."""
    externa = os.environ.get("JARVIS_V4_LLAVES")
    if externa and Path(externa).is_file():
        return Path(externa)
    try:
        from config.paths import api_keys_path
        p = api_keys_path()
        if p.is_file():
            return p
    except Exception:
        pass
    v4_cfg = Path(__file__).resolve().parent.parent.parent / "config" / "api_keys.json"
    if v4_cfg.is_file():
        return v4_cfg
    fallback = _config_dir() / "api_keys.json"
    if fallback.is_file():
        return fallback
    return None


def _load_mail_config() -> dict[str, str]:
    """Credenciales de la cuenta PRINCIPAL (compatibilidad). Las demás: _cuentas()."""
    cuentas = _cuentas()
    return dict(cuentas[0]) if cuentas else {}


def _cuentas() -> list[dict[str, Any]]:
    """Todas las cuentas con contraseña de aplicación, la principal primero (actions/cuentas_google.py)."""
    from actions.cuentas_google import cargar_cuentas
    return cargar_cuentas()


def _cfg_de(usuario: str | None, cuentas: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
    cuentas = cuentas if cuentas is not None else _cuentas()
    if not usuario:
        return cuentas[0] if cuentas else None
    for c in cuentas:
        if c["user"].lower() == str(usuario).lower():
            return c
    return None


def _decode_header_str(header_val: str | None) -> str:
    """Decodifica encabezados MIME con codificaciones complejas (=?utf-8?B?...?=)."""
    if not header_val:
        return "(sin dato)"
    try:
        decoded_parts = email.header.decode_header(header_val)
        res = []
        for part, enc in decoded_parts:
            if isinstance(part, bytes):
                # Un charset desconocido ("unknown-8bit") lanza LookupError: se
                # cae a latin-1, que nunca falla, en vez de perder la cabecera.
                try:
                    res.append(part.decode(enc or "utf-8", errors="replace"))
                except LookupError:
                    # Cabeceras con UTF-8 crudo (sin =?utf-8?...?=) llegan como
                    # "unknown-8bit": casi siempre son UTF-8 de verdad.
                    try:
                        res.append(part.decode("utf-8"))
                    except UnicodeDecodeError:
                        res.append(part.decode("latin-1", errors="replace"))
            else:
                # [AUDITORÍA] Las cabeceras sin encoded-words llegan como str.
                # Antes se descartaban y From/Subject/Date quedaban VACÍOS
                # (y responder decía "no pude determinar el remitente").
                res.append(str(part))
        val = "".join(res).strip()
        val = val.replace("\ufeff", "").replace("\u200b", "").replace("\u200e", "")
        return val
    except Exception:
        val = str(header_val).strip()
        return val.replace("\ufeff", "").replace("\u200b", "").replace("\u200e", "")


def _clean_body_text(raw_text: str) -> str:
    """Limpia saltos de línea repetidos y etiquetas HTML básicas."""
    if not raw_text:
        return ""
    raw_text = raw_text.replace("\ufeff", "").replace("\u200b", "").replace("\u200e", "")
    # Si viene con tags HTML, eliminar etiquetas comunes
    if "<html" in raw_text.lower() or "<div" in raw_text.lower() or "<p" in raw_text.lower():
        text = re.sub(r"(?i)<style.*?</style>", "", raw_text, flags=re.DOTALL)
        text = re.sub(r"(?i)<script.*?</script>", "", text, flags=re.DOTALL)
        text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>", "\n", text)
        text = re.sub(r"<[^>]+>", " ", text)
        import html as _html
        text = _html.unescape(text).replace("\xa0", " ")
    else:
        text = raw_text
    # Normalizar espacios
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def _extract_body_from_msg(msg: email.message.Message) -> str:
    """Extrae el cuerpo del mensaje, prefiriendo texto plano sobre HTML."""
    plain_text = ""
    html_text = ""
    if msg.is_multipart():
        for part in msg.walk():
            content_type = part.get_content_type()
            content_disposition = str(part.get("Content-Disposition") or "")
            if "attachment" in content_disposition:
                continue
            try:
                payload = part.get_payload(decode=True)
                if not payload:
                    continue
                charset = part.get_content_charset() or "utf-8"
                try:
                    decoded = payload.decode(charset, errors="replace")
                except LookupError:
                    try:
                        decoded = payload.decode("utf-8")
                    except UnicodeDecodeError:
                        decoded = payload.decode("latin-1", errors="replace")
                if content_type == "text/plain" and not plain_text:
                    plain_text = decoded
                elif content_type == "text/html" and not html_text:
                    html_text = decoded
            except Exception:
                pass
    else:
        try:
            payload = msg.get_payload(decode=True)
            if payload:
                charset = msg.get_content_charset() or "utf-8"
                plain_text = payload.decode(charset, errors="replace")
        except Exception:
            pass

    final = plain_text if plain_text else html_text
    return _clean_body_text(final) or "(sin contenido de texto)"


# ── Operaciones IMAP / SMTP ────────────────────────────────────────────────

def _connect_imap(cfg: dict[str, str]) -> tuple[imaplib.IMAP4_SSL | None, str | None]:
    """Establece conexión segura IMAP con timeout."""
    try:
        mail = imaplib.IMAP4_SSL(cfg["imap_server"], 993, timeout=12)
        mail.login(cfg["user"], cfg["password"])
        return mail, None
    except imaplib.IMAP4.error as e:
        err_msg = str(e).lower()
        if "authenticationfailed" in err_msg or "invalid credentials" in err_msg:
            return None, (
                "Credenciales de correo incorrectas. Si usas Gmail, recuerda que debes usar una "
                "'Contraseña de aplicación' de 16 caracteres generada en https://myaccount.google.com/apppasswords "
                "y tener activada la verificación en dos pasos (2FA)."
            )
        return None, f"Error al conectar con el servidor IMAP: {e}"
    except Exception as e:
        return None, f"No se pudo conectar a {cfg.get('imap_server')}: {e}"


def _buzon_especial(mail: imaplib.IMAP4_SSL, flag: str, respaldo: str) -> str:
    """Nombre real (entrecomillado) del buzón con el atributo `flag` (\\All, \\Trash...).

    Gmail cambia el nombre según el idioma de la cuenta ("[Gmail]/All Mail",
    "[Gmail]/Todos", "[Gmail]/Papelera"), así que se busca por atributo.
    """
    try:
        st, data = mail.list()
        if st == "OK":
            for raw in data or []:
                linea = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
                m = re.match(r'\((?P<flags>[^)]*)\)\s+"[^"]*"\s+(?P<name>.+)$', linea)
                if m and flag.lower() in m.group("flags").lower():
                    nombre = m.group("name").strip()
                    return nombre if nombre.startswith('"') else f'"{nombre}"'
    except Exception:
        pass
    return respaldo


def _sin_tildes(texto: str) -> str:
    import unicodedata
    t = unicodedata.normalize("NFKD", texto or "")
    return "".join(c for c in t if not unicodedata.combining(c)).lower().strip()


def _uid_search(mail: imaplib.IMAP4_SSL, consulta: str) -> list[bytes]:
    """Búsqueda que acepta tildes y ñ.

    `mail.search(None, '"Andrés"')` revienta con UnicodeEncodeError porque
    imaplib codifica en ASCII. Se manda la consulta como literal UTF-8 con la
    sintaxis de búsqueda de Gmail (X-GM-RAW), la misma de la caja de búsqueda
    web ("from:carlos", "subject:factura", "reunión"). Si el servidor no es
    Gmail, se cae a TEXT, que también va como literal.
    """
    for criterio in ("X-GM-RAW", "TEXT"):
        try:
            mail.literal = consulta.encode("utf-8")
            st, data = mail.uid("SEARCH", "CHARSET", "UTF-8", criterio)
            if st == "OK":
                return (data[0] or b"").split() if data else []
        except Exception:
            continue
        finally:
            mail.literal = None
    return []


def _cabeceras(mail: imaplib.IMAP4_SSL, uid: bytes | str, campos: str) -> tuple[email.message.Message | None, str]:
    """Descarga solo las cabeceras pedidas de un UID. Devuelve (mensaje, flags)."""
    uid_b = uid if isinstance(uid, bytes) else str(uid).encode("ascii")
    st, data = mail.uid("FETCH", uid_b, f"(BODY.PEEK[HEADER.FIELDS ({campos})] FLAGS)")
    if st != "OK" or not data:
        return None, ""
    raw, flags = b"", ""
    for item in data:
        if isinstance(item, tuple) and len(item) > 1:
            raw = item[1]
            flags += item[0].decode("ascii", errors="ignore") if isinstance(item[0], bytes) else ""
        elif isinstance(item, bytes):
            flags += item.decode("ascii", errors="ignore")
    if not raw:
        return None, flags
    return email.message_from_bytes(raw), flags


def _entrada_cache(idx: int, uid: bytes, buzon: str, msg: email.message.Message,
                   cuenta: str = "") -> dict[str, Any]:
    return {
        "index": idx,
        "imap_id": uid.decode("ascii") if isinstance(uid, bytes) else str(uid),
        "mailbox": buzon,
        "account": cuenta,
        "from": _decode_header_str(msg.get("From")),
        "subject": _decode_header_str(msg.get("Subject")) or "(sin asunto)",
        "date": _decode_header_str(msg.get("Date"))[:22],
        "msg_id": msg.get("Message-ID", ""),
    }


def _corto(texto: str, n: int) -> str:
    return texto if len(texto) <= n else texto[: n - 3] + "..."


def _remitente_corto(from_str: str) -> str:
    nombre, direccion = email.utils.parseaddr(from_str)
    return _corto(nombre.strip('" ') or direccion or from_str, 28)


def _a_entero(valor: Any, defecto: int, minimo: int = 1, maximo: int = 20) -> int:
    try:
        n = int(float(str(valor).strip()))
    except (TypeError, ValueError):
        n = defecto
    return max(minimo, min(n, maximo))


def _en_paralelo(func, cuentas: list[dict[str, Any]], *args) -> list[Any]:
    """Ejecuta func(cfg, *args) para cada cuenta a la vez (cada IMAP tarda ~1 s), conservando el orden."""
    if len(cuentas) == 1:
        return [func(cuentas[0], *args)]
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(4, len(cuentas))) as ex:
        return list(ex.map(lambda c: func(c, *args), cuentas))


def _listar_cuenta(cfg: dict[str, Any], unread_only: bool, count: int) -> dict[str, Any]:
    """Correos recientes (o no leídos) de UNA cuenta: {'items': [(uid, msg, flags)], 'total', 'error'}."""
    mail, err = _connect_imap(cfg)
    if err:
        return {"items": [], "total": 0, "error": err}
    assert mail is not None
    try:
        mail.select("INBOX", readonly=True)
        status, data = mail.uid("SEARCH", None, "UNSEEN" if unread_only else "ALL")
        if status != "OK" or not data or not data[0]:
            return {"items": [], "total": 0, "error": ""}
        id_list = data[0].split()
        items = []
        for uid in reversed(id_list[-count:]):          # más reciente primero
            msg, flags = _cabeceras(mail, uid, "FROM SUBJECT DATE MESSAGE-ID")
            if msg is not None:
                items.append((uid, msg, flags))
        return {"items": items, "total": len(id_list), "error": ""}
    except Exception as e:
        return {"items": [], "total": 0, "error": f"Error leyendo {cfg['user']}: {e}"}
    finally:
        _cerrar(mail)


def _inbox_imap(cfg: dict[str, Any] | list[dict[str, Any]], params: dict[str, Any]) -> str:
    """Lista los correos más recientes o sin leer de una o varias cuentas."""
    global _LAST_EMAILS_CACHE
    from actions.cuentas_google import etiqueta
    cuentas = cfg if isinstance(cfg, list) else [cfg]
    count = _a_entero(params.get("count") or params.get("limit"), 5)
    unread_only = bool(params.get("unread") or params.get("unread_only") or str(params.get("action")).lower() == "unread")

    resultados = _en_paralelo(_listar_cuenta, cuentas, unread_only, count)
    varias = len(cuentas) > 1
    if not varias and resultados[0]["error"]:
        return resultados[0]["error"]

    cached_items: list[dict[str, Any]] = []
    lines: list[str] = []
    idx = 0
    for c, r in zip(cuentas, resultados):
        if varias:
            if r["error"]:
                lines.append(f"\n{etiqueta(c)}: no pude conectar ({r['error'][:120]})")
                continue
            if not r["items"]:
                lines.append(f"\n{etiqueta(c)}: " + ("sin correos nuevos." if unread_only else "bandeja vacía."))
                continue
            lines.append(f"\n{etiqueta(c)} ({len(r['items'])} de {r['total']}"
                         + (" sin leer):" if unread_only else " correos):"))
        elif r["items"]:
            lines.append(f"Bandeja de entrada ({len(r['items'])} de {r['total']} correos):")
        for uid, msg, flags in r["items"]:
            idx += 1
            entry = _entrada_cache(idx, uid, "INBOX", msg, c["user"])
            cached_items.append(entry)
            marker = "[Leído]" if "\\Seen" in flags else "[Nuevo]"
            lines.append(f"  {idx}. {marker} {_remitente_corto(entry['from'])} — "
                         f"{_corto(entry['subject'], 45)}  ({entry['date']})")

    if not cached_items:
        if varias:
            return ("No tienes correos nuevos sin leer en ninguna cuenta." if unread_only
                    else "No se encontraron correos en ninguna cuenta.") + "\n" + "\n".join(lines).strip()
        return "No tienes correos nuevos sin leer." if unread_only else "No se encontraron correos."

    _LAST_EMAILS_CACHE = cached_items
    if varias:
        lines.insert(0, f"Correos de {len(cuentas)} cuentas (la numeración sigue de una cuenta a otra):")
    lines.append("\nPuedes decirme: 'léeme el correo 1', o 'respóndele al correo 2'.")
    return "\n".join(lines).strip()


def _cerrar(mail) -> None:
    try:
        mail.close()
    except Exception:
        pass
    try:
        mail.logout()
    except Exception:
        pass


def _resolve_target(id_param: str | int | None) -> tuple[str, str, str] | None:
    """Resuelve 'el 1', 'el último', 'el de Carlos' o un UID a (uid, buzón, cuenta).

    `cuenta` es el correo de la cuenta donde está ese mensaje ('' = la principal).
    Sin referencia NO se elige uno a ciegas: antes caía al mensaje número 1
    del buzón (el más antiguo) y se le podía responder a otra persona.
    """
    if id_param is None or str(id_param).strip() == "":
        return None
    param_str = str(id_param).strip().lower()

    def _t(e: dict[str, Any]) -> tuple[str, str, str]:
        return e["imap_id"], e.get("mailbox", "INBOX"), e.get("account", "")

    if _LAST_EMAILS_CACHE:
        # La lista se muestra del más RECIENTE al más antiguo: "el primero" y
        # "el último (que llegó)" son la entrada 0.
        if param_str in ("primer", "primero", "el primero", "ultimo", "el ultimo",
                         "último", "el último", "reciente", "el mas reciente", "el más reciente"):
            return _t(_LAST_EMAILS_CACHE[0])
        try:
            num = int(param_str)
            for item in _LAST_EMAILS_CACHE:
                if item["index"] == num:
                    return _t(item)
        except ValueError:
            pass
        clave = _sin_tildes(param_str)
        for item in _LAST_EMAILS_CACHE:
            if clave in _sin_tildes(item["from"]) or clave in _sin_tildes(item["subject"]):
                return _t(item)
        # Un número pequeño que no está en la lista es un índice que no existe,
        # no un UID: mejor avisar que abrir un correo cualquiera.
        if param_str.isdigit() and int(param_str) <= 50:
            return None

    if param_str.isdigit():
        return param_str, "INBOX", ""
    return None


def _resolve_target_id(id_param: str | int | None) -> str | None:
    """Compatibilidad: solo el UID."""
    r = _resolve_target(id_param)
    return r[0] if r else None


def _cfg_objetivo(cfg: dict[str, Any], cuenta: str) -> dict[str, Any]:
    """Cuenta en la que hay que abrir un mensaje de la lista (la suya, no la principal)."""
    if cuenta and cuenta.lower() != str(cfg.get("user", "")).lower():
        otra = _cfg_de(cuenta)
        if otra:
            return otra
    return cfg


_SIN_REFERENCIA = ("No sé a qué correo te refieres. Primero pide 'ver mis correos' o "
                   "busca uno, y luego dime su número (ej.: 'léeme el correo 2').")


def _read_imap(cfg: dict[str, str], params: dict[str, Any]) -> str:
    """Lee el contenido detallado de un correo específico."""
    raw_id = params.get("message_id") or params.get("id") or params.get("correo_id") or params.get("index")
    target = _resolve_target(raw_id if raw_id not in (None, "") else ("1" if _LAST_EMAILS_CACHE else None))
    if not target:
        return _SIN_REFERENCIA
    uid, buzon, cuenta = target
    cfg = _cfg_objetivo(cfg, cuenta)

    mail, err = _connect_imap(cfg)
    if err:
        return err
    assert mail is not None

    try:
        mail.select(buzon, readonly=False)  # readonly=False para marcarlo como leído
        status, data = mail.uid("FETCH", uid.encode("ascii"), "(RFC822)")
        raw_email = next((it[1] for it in (data or []) if isinstance(it, tuple) and len(it) > 1), None)
        if status != "OK" or not raw_email:
            return f"No se pudo descargar ese correo (id {uid}). Pide de nuevo la bandeja."

        msg = email.message_from_bytes(raw_email)
        body = _extract_body_from_msg(msg)
        if len(body) > 3000:
            body = body[:2800] + "\n\n... [Contenido truncado por longitud]"
        adjuntos = [
            _decode_header_str(p.get_filename())
            for p in msg.walk()
            if p.get_filename() and "attachment" in str(p.get("Content-Disposition") or "").lower()
        ]
        en_cuenta = f"Cuenta: {cfg['user']}\n" if len(_cuentas()) > 1 else ""
        return (
            f"Detalle del correo:\n"
            + en_cuenta
            + f"De: {_decode_header_str(msg.get('From'))}\n"
            f"Para: {_decode_header_str(msg.get('To'))}\n"
            f"Asunto: {_decode_header_str(msg.get('Subject')) or '(sin asunto)'}\n"
            f"Fecha: {_decode_header_str(msg.get('Date'))}\n"
            + (f"Adjuntos: {', '.join(adjuntos)}\n" if adjuntos else "")
            + f"----------------------------------------\n{body}"
        )
    finally:
        _cerrar(mail)


def _buscar_cuenta(cfg: dict[str, Any], query: str, count: int) -> dict[str, Any]:
    """Búsqueda en UNA cuenta: {'items': [(uid, msg)], 'total', 'buzon', 'error'}."""
    mail, err = _connect_imap(cfg)
    if err:
        return {"items": [], "total": 0, "buzon": "INBOX", "error": err}
    assert mail is not None
    try:
        # Todo el correo, no solo INBOX: lo que el usuario ENVIÓ también cuenta
        # ("busca el correo que le mandé a Jorge").
        buzon = _buzon_especial(mail, "\\All", "INBOX")
        if mail.select(buzon, readonly=True)[0] != "OK":
            buzon = "INBOX"
            mail.select(buzon, readonly=True)
        ids = _uid_search(mail, query)
        items = []
        for uid in reversed(ids[-count:]):
            msg, _ = _cabeceras(mail, uid, "FROM TO SUBJECT DATE MESSAGE-ID")
            if msg is not None:
                items.append((uid, msg))
        return {"items": items, "total": len(ids), "buzon": buzon, "error": ""}
    except Exception as e:
        return {"items": [], "total": 0, "buzon": "INBOX", "error": f"Error buscando en {cfg['user']}: {e}"}
    finally:
        _cerrar(mail)


def _search_imap(cfg: dict[str, Any] | list[dict[str, Any]], params: dict[str, Any]) -> str:
    """Busca en TODO el correo (recibidos y enviados) de una o varias cuentas, con tildes y sintaxis de Gmail."""
    global _LAST_EMAILS_CACHE
    from actions.cuentas_google import etiqueta
    cuentas = cfg if isinstance(cfg, list) else [cfg]
    query = (params.get("query") or params.get("busqueda") or params.get("q") or "").strip()
    if not query:
        return "Indica qué deseas buscar (ejemplo: 'from:carlos', 'subject:factura' o una palabra clave)."

    count = _a_entero(params.get("count") or params.get("limit"), 5)
    resultados = _en_paralelo(_buscar_cuenta, cuentas, query, count)
    varias = len(cuentas) > 1
    if not varias and resultados[0]["error"]:
        return resultados[0]["error"]

    cached: list[dict[str, Any]] = []
    lines: list[str] = []
    idx = 0
    for c, r in zip(cuentas, resultados):
        if varias:
            if r["error"]:
                lines.append(f"\n{etiqueta(c)}: no pude buscar ({r['error'][:120]})")
                continue
            if not r["items"]:
                continue
            lines.append(f"\n{etiqueta(c)} ({len(r['items'])} de {r['total']}):")
        elif r["items"]:
            lines.append(f"Resultados de búsqueda para '{query}' ({len(r['items'])} de {r['total']}):")
        for uid, msg in r["items"]:
            idx += 1
            entry = _entrada_cache(idx, uid, r["buzon"], msg, c["user"])
            cached.append(entry)
            lines.append(f"  {idx}. {_corto(entry['from'], 40)} — {_corto(entry['subject'], 45)} ({entry['date']})")

    if not cached:
        return (f"No se encontraron correos que coincidan con '{query}'"
                + (f" en ninguna de tus {len(cuentas)} cuentas" if varias else "") + ". "
                "Si buscabas la dirección de un contacto, usa action='contacts'."
                + ("\n" + "\n".join(lines).strip() if lines else ""))
    # Se guardan: así "léeme el 2" o "respóndele al 1" funcionan tras buscar.
    _LAST_EMAILS_CACHE = cached
    if varias:
        lines.insert(0, f"Resultados de búsqueda para '{query}' en {len(cuentas)} cuentas:")
    lines.append("\nPuedes decirme: 'léeme el 1' o 'respóndele al 2'.")
    return "\n".join(lines).strip()


# ── Libreta de contactos de correo (se aprende sola) ─────────────────────────
# [AUDITORÍA] Muchos contactos no tienen NOMBRE en el correo (solo la dirección,
# p. ej. «hrz…andres…@gmail.com»), así que "Jorge Andrés" no se puede encontrar en
# el historial por más que se busque. La primera vez VIERNES propone candidatos y
# pregunta; cuando el usuario confirma y se envía, se guarda nombre -> dirección y
# desde entonces "envíale a Jorge Andrés" funciona directo.
_PENDIENTES_NOMBRE: dict[str, list[str]] = {}   # nombre pedido -> direcciones propuestas


def _libreta_ruta() -> Path:
    # Libreta de una instalación anterior: junto al archivo de llaves que el usuario configuró (JARVIS_V4_LLAVES), si existe.
    ext = os.environ.get("JARVIS_V4_LLAVES")
    v3_contacts = Path(ext).parent / "contactos_correo.json" if ext else Path("__no_existe__")
    target = _config_dir() / "contactos_correo.json"
    if not target.exists() and v3_contacts.exists():
        try:
            import shutil
            shutil.copy2(v3_contacts, target)
        except Exception:
            return v3_contacts
    return target


def _libreta() -> dict[str, dict[str, str]]:
    try:
        datos = json.loads(_libreta_ruta().read_text(encoding="utf-8"))
        return datos if isinstance(datos, dict) else {}
    except Exception:
        return {}


def _guardar_contacto(nombre: str, direccion: str) -> None:
    nombre, direccion = (nombre or "").strip(), (direccion or "").strip().lower()
    if not nombre or "@" not in direccion:
        return
    lib = _libreta()
    lib[_sin_tildes(nombre)] = {"name": nombre, "email": direccion}
    try:
        from core.archivos import escribir_atomico
        escribir_atomico(_libreta_ruta(), json.dumps(lib, indent=2, ensure_ascii=False))
    except Exception as e:
        print(f"[GMAIL] No pude guardar el contacto: {e}")


def _buscar_en_libreta(nombre: str) -> list[dict[str, Any]]:
    clave = _sin_tildes(nombre)
    lib = _libreta()
    if clave in lib:
        return [{**lib[clave], "veces": 999, "coinciden": 99, "total": 1, "libreta": True}]
    toks = [t for t in clave.split() if len(t) > 1]
    out = []
    for k, v in lib.items():
        if toks and all(t in k for t in toks):
            out.append({**v, "veces": 999, "coinciden": len(toks), "total": len(toks), "libreta": True})
    return out


def _buscar_contactos(cfg: dict[str, str], nombre: str, maximo_msgs: int = 120) -> list[dict[str, Any]]:
    """Como _buscar_contactos_cuenta, empezando por `cfg` y siguiendo por las demás cuentas si no aparece."""
    en_libreta = _buscar_en_libreta(nombre)
    if en_libreta:
        return en_libreta
    otras = [c for c in _cuentas() if c["user"].lower() != str(cfg.get("user", "")).lower()]
    for c in [cfg] + otras:
        res = _buscar_contactos_cuenta(c, nombre, maximo_msgs)
        if res:
            return res
    return []


def _buscar_contactos_cuenta(cfg: dict[str, str], nombre: str, maximo_msgs: int = 120) -> list[dict[str, Any]]:
    """Direcciones que corresponden a `nombre`, de la libreta o del historial de correo.

    Se busca cada palabra POR SEPARADO y se puntúa cuántas aparecen en el nombre o
    en la dirección (sin tildes): así "Jorge Andrés" encuentra «hrzandres…@gmail.com»
    aunque ese correo no tenga nombre. Orden: más palabras coincidentes, luego más
    correos intercambiados.
    """
    en_libreta = _buscar_en_libreta(nombre)
    if en_libreta:
        return en_libreta
    tokens = [t for t in _sin_tildes(nombre).replace(",", " ").split() if len(t) > 1]
    if not tokens:
        return []
    mail, err = _connect_imap(cfg)
    if err or mail is None:
        return []
    propios = {cfg.get("user", "").lower()} | {c["user"].lower() for c in _cuentas()}
    encontrados: dict[str, dict[str, Any]] = {}
    try:
        buzon = _buzon_especial(mail, "\\All", "INBOX")
        if mail.select(buzon, readonly=True)[0] != "OK":
            mail.select("INBOX", readonly=True)
        ids: list[bytes] = []
        vistos: set[bytes] = set()
        # Palabras con y sin tildes: Gmail no siempre iguala "andres" con "Andrés".
        originales = [w for w in re.split(r"[\s,]+", nombre.strip()) if len(w) > 1]
        for consulta in dict.fromkeys([nombre.strip()] + originales + tokens):
            for uid in _uid_search(mail, consulta):
                if uid not in vistos:
                    vistos.add(uid)
                    ids.append(uid)
        ids.sort(key=lambda u: int(u), reverse=True)          # más recientes primero
        # Cabeceras de TODOS en una sola petición (antes una por correo: 5-10 s).
        mensajes = []
        if ids:
            st, data = mail.uid("FETCH", b",".join(ids[:maximo_msgs]),
                                "(BODY.PEEK[HEADER.FIELDS (FROM TO CC)])")
            if st == "OK":
                mensajes = [email.message_from_bytes(it[1]) for it in (data or [])
                            if isinstance(it, tuple) and len(it) > 1]
        for msg in mensajes:
            campos = [_decode_header_str(msg.get(h)) for h in ("From", "To", "Cc") if msg.get(h)]
            for disp, addr in email.utils.getaddresses([c for c in campos if c != "(sin dato)"]):
                addr = (addr or "").strip().lower()
                if not addr or "@" not in addr or addr in propios:
                    continue
                if re.search(r"no-?reply|notifica|mailer-daemon|postmaster|drive-shares|bounce", addr):
                    continue                      # remitentes automáticos: nunca son "la persona"
                disp_dec = re.sub(r"\s*\((?:mediante|via|vía)[^)]*\)", "", (disp or "")).strip().strip('"')
                if "@" in disp_dec:
                    disp_dec = ""                 # "x@y.com" como nombre no es un nombre
                pajar = _sin_tildes(f"{disp_dec} {addr.split('@')[0]}")
                hits = sum(1 for t in tokens if t in pajar)
                if not hits:
                    continue
                e = encontrados.setdefault(addr, {"email": addr, "name": disp_dec, "veces": 0,
                                                  "coinciden": hits, "total": len(tokens)})
                e["veces"] += 1
                e["coinciden"] = max(e["coinciden"], hits)
                if disp_dec and not e["name"]:
                    e["name"] = disp_dec
    except Exception as e:
        print(f"[GMAIL] Búsqueda de contacto falló: {e}")
    finally:
        _cerrar(mail)
    return sorted(encontrados.values(), key=lambda x: (-x["coinciden"], -x["veces"]))


def _contactos(cfg: dict[str, str], params: dict[str, Any]) -> str:
    nombre = (params.get("query") or params.get("name") or params.get("to") or "").strip()
    if not nombre:
        return "Dime el nombre del contacto que quieres buscar."
    res = _buscar_contactos(cfg, nombre)
    if not res:
        return (f"No encontré a '{nombre}' en tu libreta ni en tu historial de correo. "
                "Pídele al usuario la dirección de correo exacta.")
    lineas = [f"Contactos que podrían ser '{nombre}':"]
    for i, c in enumerate(res[:6], 1):
        lineas.append(f"  {i}. {c['name'] or '(sin nombre)'} <{c['email']}>"
                      + (" — guardado en la libreta" if c.get("libreta") else f" — {c['veces']} correo(s)"))
    return "\n".join(lineas)


def _guardar_contacto_accion(params: dict[str, Any]) -> str:
    nombre = (params.get("name") or params.get("query") or "").strip()
    _n, direccion = email.utils.parseaddr(params.get("to") or params.get("email") or "")
    if not nombre or "@" not in (direccion or ""):
        return "Para guardar un contacto necesito el nombre (name) y la dirección de correo (to)."
    _guardar_contacto(nombre, direccion)
    return f"Listo: {nombre} queda guardado como {direccion}."


def _resolver_destinatarios(cfg: dict[str, str], texto: str) -> tuple[list[str], str]:
    """Convierte 'Jorge Andrés, ana@x.com' en direcciones. Devuelve (lista, error)."""
    salida: list[str] = []
    for parte in [p.strip() for p in re.split(r"[;,]", texto or "") if p.strip()]:
        nombre, addr = email.utils.parseaddr(parte)
        if addr and "@" in addr:
            addr_l = addr.lower()
            # Si esta dirección era una de las propuestas para un nombre, el usuario
            # la acaba de confirmar: se aprende para la próxima vez.
            for pedido, props in list(_PENDIENTES_NOMBRE.items()):
                if addr_l in props:
                    _guardar_contacto(pedido, addr_l)
                    _PENDIENTES_NOMBRE.pop(pedido, None)
                    print(f"[GMAIL] Contacto aprendido: {pedido} -> {addr_l}")
            salida.append(email.utils.formataddr((nombre, addr), charset="utf-8") if nombre else addr)
            continue
        cands = _buscar_contactos(cfg, parte)
        if not cands:
            return [], (f"No tengo la dirección de correo de '{parte}' (no está en la libreta ni en tu "
                        "historial). Pídele al usuario el correo exacto y vuelve a llamar a send con "
                        "'to' = esa dirección. No envíes nada todavía.")
        c = cands[0]
        completo = c.get("libreta") or c["coinciden"] >= c["total"]
        dominante = len(cands) == 1 or cands[1]["coinciden"] < c["coinciden"] or \
            c["veces"] >= 3 * cands[1]["veces"]
        if completo and dominante:
            salida.append(email.utils.formataddr((c["name"], c["email"]), charset="utf-8") if c["name"] else c["email"])
            continue
        # Coincidencia parcial o ambigua: NUNCA se envía sin confirmar.
        _PENDIENTES_NOMBRE[parte] = [x["email"] for x in cands[:4]]
        opciones = "; ".join(f"{x['name'] or '(sin nombre)'} <{x['email']}>" for x in cands[:4])
        return [], (f"[CONFIRMAR] No estoy seguro de cuál es la dirección de '{parte}'. Posibles: {opciones}. "
                    "Pregúntale al usuario, en una frase, si es alguna de esas (di solo la parte antes "
                    "de la arroba). Cuando confirme, vuelve a llamar a send con 'to' = esa dirección "
                    "(quedará guardada para la próxima vez). No envíes nada todavía.")
    if not salida:
        return [], "Necesito el destinatario (to) para poder enviar el mensaje."
    return salida, ""


def _smtp_enviar(cfg: dict[str, str], msg) -> None:
    with smtplib.SMTP(cfg["smtp_server"], 587, timeout=20) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(cfg["user"], cfg["password"])
        server.send_message(msg)


def _send_smtp(cfg: dict[str, str], params: dict[str, Any]) -> str:
    """Envía un correo vía SMTP con TLS. 'to' acepta direcciones o nombres de contacto."""
    to_txt = (params.get("to") or params.get("destinatario") or params.get("para") or "").strip()
    cc_txt = (params.get("cc") or "").strip()
    subject = (params.get("subject") or params.get("asunto") or "(sin asunto)").strip()
    body = (params.get("body") or params.get("cuerpo") or params.get("mensaje") or "").strip()
    attachment = (params.get("attachment") or params.get("adjunto") or "").strip().strip('"')

    if not to_txt:
        return "Necesito el destinatario (to): un correo o el nombre de un contacto."
    if not body:
        return "Necesito el cuerpo o contenido del correo que deseas enviar."
    if attachment:
        attachment = os.path.expandvars(os.path.expanduser(attachment))
        if not os.path.isfile(attachment):
            # Antes se enviaba SIN el adjunto y se decía "enviado exitosamente".
            return (f"No encontré el archivo adjunto '{attachment}'. No envié nada. "
                    "Confirma la ruta del archivo con el usuario.")

    destinatarios, err = _resolver_destinatarios(cfg, to_txt)
    if err:
        return err
    copias: list[str] = []
    if cc_txt:
        copias, err = _resolver_destinatarios(cfg, cc_txt)
        if err:
            return err

    try:
        msg = MIMEMultipart()
        msg["From"] = cfg["user"]
        msg["To"] = ", ".join(destinatarios)
        if copias:
            msg["Cc"] = ", ".join(copias)
        msg["Subject"] = str(email.header.Header(subject, "utf-8"))
        msg["Date"] = email.utils.formatdate(localtime=True)
        msg["Message-ID"] = email.utils.make_msgid()
        msg.attach(MIMEText(body, "plain", "utf-8"))

        if attachment:
            ctype, encoding = mimetypes.guess_type(attachment)
            if ctype is None or encoding is not None:
                ctype = "application/octet-stream"
            maintype, subtype = ctype.split("/", 1)
            with open(attachment, "rb") as fp:
                part = MIMEBase(maintype, subtype)
                part.set_payload(fp.read())
            encoders.encode_base64(part)
            part.add_header("Content-Disposition", "attachment",
                            filename=("utf-8", "", os.path.basename(attachment)))
            msg.attach(part)

        _smtp_enviar(cfg, msg)
        a_quien = ", ".join(_decode_header_str(d) for d in destinatarios)
        extra = f" con el adjunto {os.path.basename(attachment)}" if attachment else ""
        desde = f" desde {cfg['user']}" if len(_cuentas()) > 1 else ""
        return f"Correo enviado{desde} a {a_quien} con el asunto '{subject}'{extra}, {trato()}."
    except smtplib.SMTPAuthenticationError:
        return (
            "Error de autenticación SMTP: La contraseña de aplicación fue rechazada. "
            "Verifica el correo y el código de 16 caracteres en Configuración."
        )
    except smtplib.SMTPRecipientsRefused as e:
        return f"El servidor rechazó el destinatario: {', '.join(e.recipients)}. No se envió."
    except Exception as e:
        return f"No pude enviar el correo: {e}"


def _reply_smtp(cfg: dict[str, str], params: dict[str, Any]) -> str:
    """Responde a un correo existente manteniendo el hilo (In-Reply-To + References)."""
    raw_id = params.get("message_id") or params.get("id") or params.get("index")
    target = _resolve_target(raw_id if raw_id not in (None, "") else ("1" if _LAST_EMAILS_CACHE else None))
    body = (params.get("body") or params.get("cuerpo") or params.get("mensaje") or "").strip()
    if not body:
        return "Necesito el mensaje de respuesta para poder enviarlo."
    if not target:
        return _SIN_REFERENCIA
    uid, buzon, cuenta = target
    cfg = _cfg_objetivo(cfg, cuenta)   # se responde DESDE la cuenta que recibió el correo

    mail, err = _connect_imap(cfg)
    if err:
        return err
    assert mail is not None
    orig = None
    try:
        mail.select(buzon, readonly=True)
        status, data = mail.uid("FETCH", uid.encode("ascii"), "(RFC822.HEADER)")
        raw = next((it[1] for it in (data or []) if isinstance(it, tuple) and len(it) > 1), None)
        if status == "OK" and raw:
            orig = email.message_from_bytes(raw)
    finally:
        _cerrar(mail)

    if orig is None:
        return "No pude leer el correo original para responder. Pide de nuevo la bandeja."
    _nombre, to_addr = email.utils.parseaddr(str(orig.get("Reply-To") or orig.get("From") or ""))
    if not to_addr:
        return "No pude determinar el remitente original para responder."
    orig_subject = _decode_header_str(orig.get("Subject"))
    if orig_subject == "(sin dato)":
        orig_subject = ""
    orig_msg_id = (orig.get("Message-ID") or "").strip()
    reply_subject = orig_subject if orig_subject.lower().startswith("re:") else f"Re: {orig_subject}".strip()

    try:
        msg = MIMEText(body, "plain", "utf-8")
        msg["From"] = cfg["user"]
        msg["To"] = to_addr
        msg["Subject"] = str(email.header.Header(reply_subject, "utf-8"))
        msg["Date"] = email.utils.formatdate(localtime=True)
        if orig_msg_id:
            msg["In-Reply-To"] = orig_msg_id
            # Se conserva la cadena entera: sin ella los hilos largos se parten.
            msg["References"] = f"{(orig.get('References') or '').strip()} {orig_msg_id}".strip()
        _smtp_enviar(cfg, msg)
        desde = f" desde {cfg['user']}" if len(_cuentas()) > 1 else ""
        return f"Respuesta enviada{desde} a {to_addr} con asunto '{reply_subject}'."
    except Exception as e:
        return f"Error enviando respuesta: {e}"


def _modificar(cfg: dict[str, str], params: dict[str, Any], accion: str) -> str:
    """mark_read / archive / delete sobre un correo referenciado."""
    raw_id = params.get("message_id") or params.get("id") or params.get("index")
    target = _resolve_target(raw_id)
    if not target:
        return _SIN_REFERENCIA
    if accion == "delete" and not params.get("confirm"):
        return ("Para enviar ese correo a la papelera necesito confirmación: pregúntale al "
                "usuario y vuelve a llamar con confirm=true.")
    uid, buzon, cuenta = target
    cfg = _cfg_objetivo(cfg, cuenta)
    mail, err = _connect_imap(cfg)
    if err:
        return err
    assert mail is not None
    try:
        if mail.select(buzon, readonly=False)[0] != "OK":
            return "No pude abrir el buzón de ese correo."
        u = uid.encode("ascii")
        if accion == "mark_read":
            st, _ = mail.uid("STORE", u, "+FLAGS", "(\\Seen)")
            return "Marcado como leído." if st == "OK" else "No pude marcarlo como leído."
        if accion == "archive":
            # En Gmail archivar = quitar la etiqueta Recibidos.
            st, _ = mail.uid("STORE", u, "-X-GM-LABELS", "(\\Inbox)")
            if st != "OK" and buzon == "INBOX":
                archivo = _buzon_especial(mail, "\\All", "")
                if archivo and mail.uid("COPY", u, archivo)[0] == "OK":
                    mail.uid("STORE", u, "+FLAGS", "(\\Deleted)")
                    mail.expunge()
                    st = "OK"
            return "Correo archivado." if st == "OK" else "No pude archivar el correo."
        if accion == "delete":
            papelera = _buzon_especial(mail, "\\Trash", '"[Gmail]/Trash"')
            st, _ = mail.uid("COPY", u, papelera)
            if st != "OK":
                return "No pude mover el correo a la papelera."
            mail.uid("STORE", u, "+FLAGS", "(\\Deleted)")
            mail.expunge()
            return "Correo enviado a la papelera (se puede recuperar desde Gmail)."
        return f"Acción '{accion}' no soportada."
    finally:
        _cerrar(mail)


# ── Punto de entrada principal ──────────────────────────────────────────────

def gmail_control(parameters: dict[str, Any], player: Any = None) -> str:
    """Punto de entrada principal para el control de correo en VIERNES."""
    action = str(parameters.get("action") or "inbox").lower().strip()
    from actions.cuentas_google import elegir, etiqueta
    cuentas = _cuentas()
    pedido = (parameters.get("account") or parameters.get("cuenta") or parameters.get("from_account") or "")
    elegidas, err_cuenta = elegir(cuentas, pedido)

    # Abrir Gmail en navegador directamente (en la cuenta pedida, si hay varias)
    if action in ("open", "abrir", "open_web", "navegador"):
        import webbrowser
        from urllib.parse import quote
        url = "https://mail.google.com/mail/u/0/#inbox"
        if elegidas:
            url = f"https://mail.google.com/mail/?authuser={quote(elegidas[0]['user'])}#inbox"
        try:
            webbrowser.open(url)
        except Exception as e:
            return f"No pude abrir Gmail: {e}"
        if player:
            try:
                player.write_log("Gmail: abriendo en el navegador.")
            except Exception:
                pass
        return f"Abriendo tu correo de Gmail en el navegador, {trato()}."

    if action in ("accounts", "cuentas", "list_accounts"):
        if not cuentas:
            return "No hay ninguna cuenta de Gmail configurada. Se añaden en Ajustes > Google."
        lineas = [f"Cuentas de Gmail configuradas ({len(cuentas)}):"]
        for i, c in enumerate(cuentas, 1):
            lineas.append(f"  {i}. {etiqueta(c)}" + (" — principal" if i == 1 else "")
                          + ("" if c.get("calendario", True) else " — sin calendario"))
        lineas.append("Para usar otra que no sea la principal, indica account='<correo o nombre>'.")
        return "\n".join(lineas)

    # 1. Configuración nativa IMAP/SMTP (contraseña de aplicación), una o varias cuentas
    if cuentas:
        if err_cuenta:
            return err_cuenta
        cfg = elegidas[0] if elegidas else cuentas[0]
        # Leer y buscar sin decir cuenta = TODAS; enviar sin decir cuenta = la principal.
        para_listar = elegidas or cuentas
        with _lock:
            try:
                if action in ("inbox", "bandeja", "list", "listar"):
                    return _inbox_imap(para_listar, parameters)
                elif action in ("unread", "no_leidos", "noleidos"):
                    params_unread = dict(parameters)
                    params_unread["unread_only"] = True
                    return _inbox_imap(para_listar, params_unread)
                elif action in ("read", "leer", "ver", "detalle"):
                    return _read_imap(cfg, parameters)
                elif action in ("search", "buscar"):
                    return _search_imap(para_listar, parameters)
                elif action in ("send", "enviar", "redactar"):
                    return _send_smtp(cfg, parameters)
                elif action in ("reply", "responder"):
                    return _reply_smtp(cfg, parameters)
                elif action in ("contacts", "contact", "find_contact", "resolve_contact", "contactos"):
                    return _contactos(cfg, parameters)
                elif action in ("save_contact", "guardar_contacto", "add_contact"):
                    return _guardar_contacto_accion(parameters)
                elif action in ("mark_read", "marcar_leido"):
                    return _modificar(cfg, parameters, "mark_read")
                elif action in ("archive", "archivar"):
                    return _modificar(cfg, parameters, "archive")
                elif action in ("delete", "eliminar", "borrar", "trash"):
                    return _modificar(cfg, parameters, "delete")
                elif action in ("status", "estado", "check", "test", "probar", "connect", "conectar", "vincular"):
                    lineas = []
                    for c in para_listar:
                        test_res = test_mail_connection(c["user"], c["password"])
                        if test_res.get("ok"):
                            lineas.append(f"{etiqueta(c)}: conectada, {test_res.get('total_emails', 0)} correos en la bandeja.")
                        else:
                            lineas.append(f"{etiqueta(c)}: {test_res.get('error', 'No se pudo conectar.')}")
                    return "Estado de Gmail:\n" + "\n".join(lineas)
                else:
                    return (f"Acción '{action}' no reconocida. Acciones disponibles: inbox, unread, "
                            "read, send, reply, search, contacts, mark_read, archive, delete, open, status, accounts.")
            except Exception as e:
                return f"Error procesando correo: {e}"

    # 2. Respaldo retrocompatible: probar Google Cloud OAuth tradicional si existe
    try:
        from actions.google_auth import credentials_path, build_service
        cred_file = credentials_path()
        if cred_file and cred_file.exists():
            SCOPES = [
                "https://www.googleapis.com/auth/gmail.modify",
                "https://www.googleapis.com/auth/calendar.events",
            ]
            service, err = build_service("gmail", "v1", SCOPES, port=8090)
            if not err and service:
                # Ejecutar con el servicio OAuth antiguo
                if action == "inbox":
                    results = service.users().messages().list(userId="me", maxResults=5, labelIds=["INBOX"]).execute()
                    messages = results.get("messages", [])
                    if not messages:
                        return "Bandeja vacía."
                    lines = ["Bandeja de entrada (OAuth):"]
                    for m in messages:
                        msg_data = service.users().messages().get(userId="me", id=m["id"], format="metadata").execute()
                        headers = {h["name"]: h["value"] for h in msg_data.get("payload", {}).get("headers", [])}
                        lines.append(f"- {headers.get('From', '?')[:30]}: {headers.get('Subject', '')[:40]}")
                    return "\n".join(lines)
    except Exception:
        pass

    # 3. Guía amigable de 1 minuto si no está configurado
    return (
        "No tienes configurado tu correo en VIERNES.\n\n"
        "Configurarlo toma solo 1 minuto (sin Google Cloud Console):\n"
        "1. Activa la verificación en dos pasos en tu cuenta de Google si aún no la tienes.\n"
        "2. Entra a: https://myaccount.google.com/apppasswords\n"
        "3. Escribe 'VIERNES' como nombre de app y genera una Contraseña de Aplicación (16 letras).\n"
        "4. Coloca en config/api_keys.json:\n"
        "   \"gmail_user\": \"tu_correo@gmail.com\",\n"
        "   \"gmail_app_password\": \"las 16 letras generadas\"\n\n"
        "¡Y listo! Podrás pedirme leer, buscar y redactar correos por voz o chat."
    )


def test_mail_connection(user: str = "", password: str = "") -> dict[str, Any]:
    """Prueba la conexión IMAP y SMTP con las credenciales dadas o las guardadas en config."""
    # La cuenta guardada con ESE correo (o la principal si no se indica ninguno).
    cfg = dict(_cfg_de(user.strip()) or {}) if user else _load_mail_config()
    # Correo que no está guardado y sin contraseña nueva: no probarlo con la clave de OTRA cuenta.
    if user and not password and not cfg:
        return {"ok": False, "error": "Para probar otro correo, pega también su contraseña de aplicación (16 letras)."}
    if user:
        cfg["user"] = user.strip()
    if password:
        cfg["password"] = password.strip().replace(" ", "").replace("-", "")

    if not cfg.get("user") or not cfg.get("password"):
        return {
            "ok": False,
            "error": "Debes ingresar tu correo y la contraseña de aplicación de 16 caracteres.",
        }

    # 1. Probar IMAP (lectura)
    total_emails = 0
    try:
        mail = imaplib.IMAP4_SSL(cfg.get("imap_server", "imap.gmail.com"), 993, timeout=8)
        mail.login(cfg["user"], cfg["password"])
        mail.select("INBOX", readonly=True)
        status, data = mail.search(None, "ALL")
        if status == "OK" and data and data[0]:
            total_emails = len(data[0].split())
        mail.close()
        mail.logout()
    except Exception as e:
        err_msg = str(e).lower()
        if "authenticationfailed" in err_msg or "invalid credentials" in err_msg:
            return {
                "ok": False,
                "error": "Credenciales inválidas. Verifica que tu correo esté bien escrito y que la contraseña sea la de aplicación (16 letras) generada en Google con verificación en dos pasos activa.",
            }
        return {"ok": False, "error": f"Fallo al conectar con servidor IMAP ({cfg.get('imap_server')}): {e}"}

    # 2. Probar SMTP (envío)
    try:
        server = smtplib.SMTP(cfg.get("smtp_server", "smtp.gmail.com"), 587, timeout=8)
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(cfg["user"], cfg["password"])
        server.quit()
    except Exception as e:
        return {
            "ok": False,
            "error": f"Fallo al conectar con servidor SMTP ({cfg.get('smtp_server')}): {e}",
        }

    return {
        "ok": True,
        "user": cfg["user"],
        "total_emails": total_emails,
        "message": f"Conexión exitosa con Gmail. Tienes {total_emails} correos en tu bandeja de entrada.",
    }

