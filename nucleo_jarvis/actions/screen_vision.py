"""screen_vision.py — VIERNES mira la pantalla del usuario.

POR QUÉ USA GEMINI Y NO OPENROUTER

Antes este módulo mandaba la captura a OpenRouter pidiendo el modelo
`google/gemini-2.5-flash`. O sea: pagaba a un intermediario por un modelo de
Gemini al que VIERNES ya tiene acceso directo con la clave que el usuario tiene
configurada. En cuanto se agotaba el saldo de OpenRouter, mirar la pantalla
dejaba de funcionar con un HTTP 402 ("This request requires more credits"),
aunque la clave de Gemini estuviera perfecta y sin gastar.

Ahora se llama a Gemini directamente, que es gratis en el plan del usuario.
OpenRouter queda solo como respaldo, y únicamente si hay clave suya configurada:
así quien la tenga sigue cubierto, pero nunca se gasta saldo sin necesidad.
"""
import base64
import io
import json
import urllib.error
import urllib.request
from pathlib import Path

from mss import mss
from PIL import Image

def _api_file() -> Path:
    """Ruta canónica de api_keys.json (respaldo si el pool no está disponible).

    Antes era la ruta relativa "config/api_keys.json", que dependía del
    directorio de trabajo y fallaba en la app empaquetada.
    """
    try:
        from config.paths import api_keys_path
        return api_keys_path()
    except Exception:
        return Path(__file__).resolve().parent.parent / "config" / "api_keys.json"


def _clave(proveedor: str) -> str:
    """Clave activa del proveedor, con respaldo al campo legado del config."""
    try:
        from config.api_pool import get_active_key
        clave = get_active_key(proveedor)
        if clave:
            return clave
    except Exception:
        pass
    try:
        data = json.loads(_api_file().read_text(encoding="utf-8"))
        return data.get(f"{proveedor}_api_key", "") or ""
    except Exception:
        return ""


def _capturar(monitor: int = 0) -> bytes:
    """Captura la pantalla y devuelve un JPEG comprimido.

    `monitor`: 0 = todas las pantallas juntas, 1 = principal, 2 = la segunda.
    Antes este parámetro se ignoraba y siempre se capturaba la principal, así
    que en un equipo con dos pantallas VIERNES describía la que no era.
    """
    with mss() as sct:
        try:
            idx = int(monitor)
        except Exception:
            idx = 0
        # mss expone monitors[0] como la unión de todas; el resto, una por una.
        if idx < 0 or idx >= len(sct.monitors):
            idx = 0
        captura = sct.grab(sct.monitors[idx])
        img = Image.frombytes("RGB", captura.size, captura.bgra, "raw", "BGRX")
        # Se reduce para ahorrar tokens y ancho de banda sin perder legibilidad
        # del texto en pantalla.
        img.thumbnail((1280, 720), Image.Resampling.BILINEAR)
        buffer = io.BytesIO()
        img.save(buffer, format="JPEG", quality=65)
        return buffer.getvalue()


def _instruccion(accion: str, pregunta: str) -> str:
    """Traduce la acción de la herramienta a lo que se le pide al modelo.

    `action` también se ignoraba antes: daba igual pedir 'describe' o 'read',
    siempre se mandaba la misma pregunta genérica.
    """
    accion = (accion or "describe").strip().lower()
    if accion == "read":
        return ("Transcribe TODO el texto visible en esta captura de pantalla, "
                "respetando el orden de lectura. Sin comentarios tuyos.")
    if accion == "help":
        return (f"Esta es una captura de mi pantalla. Ayúdame con lo que estoy "
                f"haciendo: {pregunta}. Sé concreto y práctico.")
    if accion == "question":
        return f"Esta es una captura de mi pantalla. {pregunta}"
    return ("Describe brevemente qué hay en esta captura de mi pantalla: qué "
            "aplicación es y qué se está haciendo. Dos o tres frases.")


def _con_gemini(imagen: bytes, instruccion: str) -> str:
    """Analiza la captura con Gemini. Devuelve el texto o lanza excepción.

    La cadena de modelos y la rotación de claves las gestiona core.gemini_client:
    si el modelo está saturado (503) se pasa al siguiente, y si la clave está sin
    cuota (429) se rota. Antes esto era un modelo fijo y cualquiera de las dos
    cosas dejaba a VIERNES sin poder mirar la pantalla.
    """
    from core.gemini_client import generar
    return generar(instruccion, imagen=imagen, mime="image/jpeg")


def _con_openrouter(imagen: bytes, instruccion: str) -> str:
    """Respaldo por OpenRouter. Solo se usa si hay clave y Gemini falló."""
    clave = _clave("openrouter")
    if not clave:
        raise RuntimeError("no hay clave de OpenRouter")

    b64 = base64.b64encode(imagen).decode("utf-8")
    payload = {
        "model": "google/gemini-2.5-flash",
        "max_tokens": 1500,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": instruccion},
            {"type": "image_url",
             "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
        ]}],
    }
    req = urllib.request.Request(
        "https://openrouter.ai/api/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {clave}",
            "HTTP-Referer": "https://github.com/jarvis-beta",
            "X-Title": "VIERNES AI Assistant",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            datos = json.loads(r.read().decode("utf-8"))
        return datos["choices"][0]["message"]["content"]
    except urllib.error.HTTPError as e:
        detalle = e.read().decode("utf-8", errors="replace")[:200]
        raise RuntimeError(f"HTTP {e.code}: {detalle}") from e


def screen_vision(parameters: dict, player=None) -> str:
    """Captura la pantalla y la analiza. Gemini primero; OpenRouter de respaldo."""
    parameters = parameters or {}
    pregunta = (parameters.get("query") or parameters.get("text")
                or parameters.get("question") or "¿Qué hay en mi pantalla?")
    accion = parameters.get("action") or "describe"
    instruccion = _instruccion(accion, pregunta)

    if player:
        try:
            player.write_log("Mirando la pantalla...")
        except Exception:
            pass

    try:
        imagen = _capturar(parameters.get("monitor", 0))
    except Exception as e:
        return f"Error al capturar la pantalla: {e}"

    # El proveedor preferido de Configuración > Modelo de IA va primero si ve imágenes.
    from core.proveedores import vision
    texto = vision(instruccion, imagen, solo_preferido=True)
    if texto:
        return texto
    try:
        return _con_gemini(imagen, instruccion)
    except Exception as e_gemini:
        print(f"[VISION] Gemini falló: {e_gemini}")
        texto = vision(instruccion, imagen)
        if texto:
            return texto
        # Solo se recurre a OpenRouter si el usuario tiene clave suya. Si no,
        # se devuelve el error real de Gemini, que es el que hay que arreglar.
        if not _clave("openrouter"):
            return (f"No pude analizar la pantalla: {e_gemini}. "
                    f"Díselo al usuario en una frase.")
        try:
            print("[VISION] Reintentando por OpenRouter...")
            return _con_openrouter(imagen, instruccion)
        except Exception as e_or:
            return (f"No pude analizar la pantalla. Gemini: {e_gemini}. "
                    f"OpenRouter: {e_or}. Díselo al usuario en una frase.")
