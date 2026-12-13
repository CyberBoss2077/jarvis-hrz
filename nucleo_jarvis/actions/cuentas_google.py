"""cuentas_google.py — Varias cuentas de Google (Gmail + Calendar) con contraseña de aplicación.

Una sola contraseña de aplicación de 16 letras sirve para las dos cosas:
  - Gmail por IMAP/SMTP (imap.gmail.com / smtp.gmail.com).
  - Google Calendar por CalDAV (https://www.google.com/calendar/dav/<correo>/events).
Sin Google Cloud Console ni OAuth.

Formato en config/motor.json (sección "gmail"):

    "gmail": {
      "usuario": "principal@gmail.com",      # espejo de la cuenta principal (compatibilidad con 4.0.1)
      "password": "abcdefghijklmnop",
      "cuentas": [
        {"usuario": "principal@gmail.com", "password": "...", "nombre": "Personal", "calendario": true},
        {"usuario": "trabajo@gmail.com",   "password": "...", "nombre": "Trabajo",  "calendario": true}
      ]
    }

La primera de "cuentas" es la PRINCIPAL (la que se usa si no se dice otra).
El formato viejo ({"usuario", "password"} sin "cuentas") se sigue leyendo como una sola cuenta.
"gmail": null significa desvinculado a propósito (no se revive nada de llaves.json).
"""
from __future__ import annotations

import json
import os
import tempfile
import unicodedata
from pathlib import Path
from typing import Any

IMAP_POR_DEFECTO = "imap.gmail.com"
SMTP_POR_DEFECTO = "smtp.gmail.com"


def motor_json_path() -> Path:
    return Path(__file__).resolve().parent.parent.parent / "config" / "motor.json"


def limpiar_password(p: Any) -> str:
    return str(p or "").strip().replace(" ", "").replace("-", "")


def _sin_tildes(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto or "")
    return "".join(c for c in t if not unicodedata.combining(c)).lower().strip()


def _normalizar_cuenta(c: Any) -> dict[str, Any] | None:
    if not isinstance(c, dict):
        return None
    user = str(c.get("usuario") or c.get("user") or c.get("email") or "").strip()
    if not user:
        return None
    return {
        "user": user,
        "password": limpiar_password(c.get("password") or c.get("app_password")),
        "nombre": str(c.get("nombre") or c.get("alias") or "").strip(),
        "calendario": c.get("calendario", True) is not False,
        "imap_server": c.get("imap_server") or IMAP_POR_DEFECTO,
        "smtp_server": c.get("smtp_server") or SMTP_POR_DEFECTO,
    }


def cuentas_de_seccion(g_sec: Any) -> list[dict[str, Any]]:
    """Lista normalizada de cuentas a partir de la sección "gmail" de motor.json (principal primero)."""
    if not isinstance(g_sec, dict):
        return []
    salida: list[dict[str, Any]] = []
    vistos: set[str] = set()
    lista = g_sec.get("cuentas")
    if isinstance(lista, list):
        for c in lista:
            n = _normalizar_cuenta(c)
            if n and n["user"].lower() not in vistos:
                vistos.add(n["user"].lower())
                salida.append(n)
    # Formato viejo (una sola cuenta) o espejo de la principal.
    n = _normalizar_cuenta(g_sec)
    if n and n["user"].lower() not in vistos:
        salida.insert(0, n) if not salida else salida.append(n)
    return salida


def _leer_motor() -> dict | None:
    p = motor_json_path()
    if not p.is_file():
        return None
    datos = json.loads(p.read_text(encoding="utf-8-sig") or "{}")
    if not isinstance(datos, dict):
        raise ValueError("motor.json no contiene un objeto JSON")
    return datos


def _cuentas_de_llaves() -> list[dict[str, Any]]:
    """Respaldo: credenciales viejas de llaves.json / api_keys.json (una sola cuenta)."""
    candidatos: list[Path] = []
    ext = os.environ.get("JARVIS_V4_LLAVES")
    if ext and Path(ext).is_file():
        candidatos.append(Path(ext))
    try:
        from config.paths import api_keys_path
        p = api_keys_path()
        if p.is_file():
            candidatos.append(p)
    except Exception:
        pass
    v4 = Path(__file__).resolve().parent.parent.parent / "config" / "api_keys.json"
    if v4.is_file():
        candidatos.append(v4)
    for f in candidatos:
        try:
            d = json.loads(f.read_text(encoding="utf-8-sig"))
            user = str(d.get("gmail_user") or d.get("email_user") or d.get("email") or "").strip()
            pwd = limpiar_password(d.get("gmail_app_password") or d.get("email_password") or d.get("gmail_password"))
            if user and pwd:
                return [{
                    "user": user, "password": pwd, "nombre": "", "calendario": True,
                    "imap_server": d.get("gmail_imap_server") or IMAP_POR_DEFECTO,
                    "smtp_server": d.get("gmail_smtp_server") or SMTP_POR_DEFECTO,
                }]
        except Exception as e:
            print(f"[GMAIL] Error leyendo configuración de {f}: {e}")
    return []


def cargar_cuentas(solo_con_password: bool = True) -> list[dict[str, Any]]:
    """Todas las cuentas configuradas, la principal primero."""
    try:
        m = _leer_motor()
    except Exception as e:
        print(f"[GMAIL] Error leyendo configuración de motor.json: {e}")
        m = None
    if m is not None and "gmail" in m:
        cuentas = cuentas_de_seccion(m.get("gmail"))   # null o vacío = desvinculado: no se mira llaves.json
    else:
        cuentas = _cuentas_de_llaves()
    if solo_con_password:
        cuentas = [c for c in cuentas if c.get("password")]
    return cuentas


def etiqueta(c: dict[str, Any]) -> str:
    """'Trabajo (trabajo@gmail.com)' o solo el correo."""
    return f"{c['nombre']} ({c['user']})" if c.get("nombre") else c["user"]


def elegir(cuentas: list[dict[str, Any]], pedido: Any) -> tuple[list[dict[str, Any]], str]:
    """Cuentas que corresponden a lo que dijo el usuario.

    - vacío            -> [] (quien llama decide: principal o todas)
    - 'todas'/'all'    -> todas
    - correo, nombre ('trabajo'), parte del correo, o número ('2') -> esa cuenta
    Devuelve (lista, error). Si no coincide ninguna, error con las opciones.
    """
    texto = _sin_tildes(str(pedido or ""))
    if not texto:
        return [], ""
    if texto in ("todas", "todos", "all", "todas las cuentas", "*"):
        return list(cuentas), ""
    if texto in ("principal", "main", "default", "por defecto"):
        return cuentas[:1], ""
    if texto.isdigit() and 1 <= int(texto) <= len(cuentas):
        return [cuentas[int(texto) - 1]], ""
    exactas = [c for c in cuentas if texto in (c["user"].lower(), _sin_tildes(c.get("nombre", "")))]
    if exactas:
        return exactas[:1], ""
    parciales = [c for c in cuentas
                 if texto in c["user"].lower() or (c.get("nombre") and texto in _sin_tildes(c["nombre"]))
                 or (c.get("nombre") and _sin_tildes(c["nombre"]) in texto)]
    if len(parciales) == 1:
        return parciales, ""
    opciones = "; ".join(etiqueta(c) for c in cuentas) or "ninguna"
    if len(parciales) > 1:
        return [], f"'{pedido}' coincide con varias cuentas: {opciones}. Pregúntale al usuario cuál."
    return [], f"No tengo ninguna cuenta '{pedido}'. Cuentas configuradas: {opciones}."


# ── Escritura (la usa la interfaz) ────────────────────────────────────────────

def _escribir_motor(datos: dict) -> None:
    p = motor_json_path()
    fd, tmp = tempfile.mkstemp(prefix="motor_", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(datos, indent=2, ensure_ascii=False))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
        tmp = None
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except Exception:
                pass


def seccion_desde_cuentas(cuentas: list[dict[str, Any]]) -> dict | None:
    """Sección "gmail" para motor.json a partir de la lista (None si no queda ninguna)."""
    if not cuentas:
        return None
    lista = []
    for c in cuentas:
        item = {"usuario": c["user"], "password": c.get("password", ""),
                "nombre": c.get("nombre", ""), "calendario": c.get("calendario", True) is not False}
        if c.get("imap_server") and c["imap_server"] != IMAP_POR_DEFECTO:
            item["imap_server"] = c["imap_server"]
        if c.get("smtp_server") and c["smtp_server"] != SMTP_POR_DEFECTO:
            item["smtp_server"] = c["smtp_server"]
        lista.append(item)
    return {"usuario": lista[0]["usuario"], "password": lista[0]["password"], "cuentas": lista}


def guardar_cuentas(cuentas: list[dict[str, Any]]) -> None:
    """Escribe la lista en motor.json sin tocar el resto de ajustes. Lanza si motor.json no se puede leer."""
    m = _leer_motor()
    if m is None:
        m = {}
    m["gmail"] = seccion_desde_cuentas(cuentas)
    _escribir_motor(m)
