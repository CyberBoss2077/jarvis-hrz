"""idiomas.py — Idiomas en los que VIERNES puede hablar.

POR QUÉ EXISTE ESTE ARCHIVO
---------------------------
La tabla vivía solo en `main.py`, y la interfaz la pedía con
`from main import IDIOMAS_JARVIS`. En desarrollo eso funciona, pero en la app
EMPAQUETADA el script de arranque se importa como `__main__`, no como `main`:
el import falla, `get_languages()` devuelve `ok: False` y el desplegable se
queda con las dos opciones de relleno que trae el HTML ("Automático" y
"español"). De ahí el "se me perdieron los idiomas".

Ahora la tabla está en un módulo normal, importable siempre. `ui.py` sigue
prefiriendo la de `main.py` si está disponible, así que una instalación que ya
funcionaba no cambia de comportamiento; esto es la red debajo.

Los códigos son los que acepta la API de audio. No se inventan: un código que
no reconozca cierra la sesión con un 1007 y la deja reintentando en bucle.
"""
from __future__ import annotations

IDIOMAS_JARVIS = {
    "es-US": "español (México)",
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

# Modo automático: VIERNES contesta en el idioma en el que le hablen, cambiando
# de uno a otro dentro de la misma conversación. Se guarda con este valor y no
# con un código BCP-47 porque no es un idioma: es una regla de conducta.
IDIOMA_AUTO = "auto"

# Códigos guardados por versiones viejas que la API ya no acepta. Se traducen al
# vuelo para que a nadie le quede una config que rompe la conexión.
_IDIOMAS_MIGRACION = {
    "es-ES": "es-US",
    "es-419": "es-US",
    "en-GB": "en-US",
    "zh-CN": "en-US",   # el chino no lo soporta el modelo de audio
    "ar-XA": "ar-EG",
}


def normalizar_idioma(code: str) -> str:
    """Devuelve un código que la API acepta, o cadena vacía si no se reconoce."""
    code = str(code or "").strip()
    if code == IDIOMA_AUTO or code in IDIOMAS_JARVIS:
        return code
    if code in _IDIOMAS_MIGRACION:
        return _IDIOMAS_MIGRACION[code]
    # Por prefijo: "es-CO", "es_MX" y demás caen en el español soportado.
    base = code.replace("_", "-").split("-")[0].lower()
    if base:
        for c in IDIOMAS_JARVIS:
            if c.split("-")[0].lower() == base:
                return c
    return ""
