"""entity_image.py — Busca la imagen representativa de una persona, personaje,
lugar o cosa a partir de una consulta en lenguaje natural.

La usa el widget flotante: cuando se pregunta "quién es X", además del texto se
muestra su foto. La fuente es Wikipedia (API pública, sin clave), que devuelve la
imagen principal del artículo en un solo viaje usando generator=search.

Detalles que importan:
  - Se limpia la consulta ("jarvis dime quién es X" -> "X"), porque la búsqueda
    con la frase entera devuelve resultados peores.
  - Se prueba primero en español y luego en inglés: muchos personajes de ficción
    y temas técnicos solo tienen imagen en la edición inglesa.
  - Hay caché en memoria: la misma pregunta no se consulta dos veces.
"""

from __future__ import annotations

import json
import re
import threading
import time
import unicodedata
import urllib.parse
import urllib.request

_UA = "VIERNES/1.0 (asistente personal)"
_TIMEOUT = 7

# Caché {consulta_normalizada: resultado|None}
_CACHE: dict = {}
_lock = threading.Lock()

# Muletillas que estorban a la búsqueda. Se quitan por delante.
_PREFIJOS = (
    "oye viernes", "viernes", "hey viernes",
    "me puedes decir", "puedes decirme", "podrias decirme",
    "dime quien es", "dime quién es", "dime que es", "dime qué es",
    "dime quienes son", "dime quiénes son",
    "cuentame sobre", "cuéntame sobre", "cuentame de", "cuéntame de",
    "hablame de", "háblame de", "hablame sobre", "háblame sobre",
    "informacion sobre", "información sobre", "informacion de", "información de",
    "que sabes sobre", "qué sabes sobre", "que sabes de", "qué sabes de",
    "donde esta", "dónde está", "donde queda", "dónde queda",
    "donde se encuentra", "dónde se encuentra",
    "conoces a", "conoces el", "conoces la", "sabes quien es", "sabes quién es",
    "buscame", "búscame", "busca", "muestrame", "muéstrame", "ensename", "enséñame",
    "quien es", "quién es", "quienes son", "quiénes son",
    "quien fue", "quién fue", "quienes fueron", "quiénes fueron",
    "quien era", "quién era", "quienes eran", "quiénes eran",
    "que es", "qué es", "cual es", "cuál es", "como es", "cómo es",
    "que fue", "qué fue", "que era", "qué era", "que son", "qué son",
    "dime quien fue", "dime quién fue", "sabes quien fue", "sabes quién fue",
    "who is", "what is", "tell me about",
)

_ARTICULOS = ("el ", "la ", "los ", "las ", "un ", "una ", "the ")


def _normalizar(texto: str) -> str:
    """Deja solo el nombre de la entidad: quita muletillas, signos y artículos."""
    q = (texto or "").strip()
    # Quitar signos de apertura/cierre EN CUALQUIER POSICIÓN, no solo en los
    # extremos: en "Oye Viernes, ¿quién es X?" el '¿' va en medio y bloqueaba el
    # recorte de la muletilla, así que se buscaba "quién es X" tal cual en
    # Wikipedia y salía el artículo equivocado.
    q = q.replace("¿", " ").replace("¡", " ").replace("?", " ").replace("!", " ")
    q = re.sub(r"\s+", " ", q).strip(" .,;:\"'")
    bajo = q.lower()

    # Quitar muletillas por delante, de la más larga a la más corta para que
    # "dime quien es" gane a "quien es" y no queden restos.
    # Se exige que termine en LÍMITE DE PALABRA: si no, "como" recortaba
    # "como estas hoy" y dejaba "tas hoy".
    cambiado = True
    while cambiado:
        cambiado = False
        for pref in sorted(_PREFIJOS, key=len, reverse=True):
            if bajo.startswith(pref) and (
                len(bajo) == len(pref) or not bajo[len(pref)].isalnum()
            ):
                q = q[len(pref):].strip(" ,;:-")
                bajo = q.lower()
                cambiado = True
                break

    for art in _ARTICULOS:
        if bajo.startswith(art):
            q = q[len(art):].strip()
            bajo = q.lower()
            break

    # "foto de X" / "imagen de X" -> X
    q = re.sub(r"^(una?\s+)?(foto|imagen|fotografia|fotografía)\s+(de|del|de la)\s+",
               "", q, flags=re.IGNORECASE).strip()

    return q.strip(" ¿?¡!.,;:\"'")


def _sin_acentos(s: str) -> str:
    t = unicodedata.normalize("NFD", (s or "").lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn")


# Palabras que no aportan identidad al comparar título y búsqueda.
_VACIAS = {
    "de", "del", "la", "las", "los", "el", "un", "una", "y", "o", "a", "en",
    "para", "por", "con", "su", "sus", "que", "cual", "fue", "es", "the", "of",
    "and", "in", "on", "to",
}


def _tokens(s: str) -> set:
    return {p for p in re.split(r"[^\wáéíóúñ]+", _sin_acentos(s)) if p and p not in _VACIAS}


def _coincide(titulo: str, buscado: str) -> bool:
    """¿El artículo encontrado es realmente el que se buscaba?

    La búsqueda de Wikipedia es difusa: al pedir "aportes de Einstein a la
    termodinámica" devolvía "Historia de la termodinámica", y con eso salía una
    imagen y un título sin relación con la persona preguntada. Se exige que el
    título comparta lo esencial con el término buscado.
    """
    t_tokens = _tokens(titulo)
    b_tokens = _tokens(buscado)
    if not t_tokens or not b_tokens:
        return False

    # El título debe estar CONTENIDO en lo buscado, o casi.
    # 'Albert Einstein' vs 'albert einstein aportes' -> vale.
    # 'Historia de la termodinamica' vs 'aportes einstein termodinamica' -> no,
    # porque 'historia' no aparece en la búsqueda.
    fuera = t_tokens - b_tokens
    if not fuera:
        return True
    # Se tolera 1 palabra extra solo si el título es largo y coincide casi todo.
    if len(fuera) == 1 and len(t_tokens) >= 3 and len(t_tokens & b_tokens) >= 2:
        return True
    return False


def _consultar_wikipedia(termino: str, lang: str, px: int) -> dict | None:
    """Una sola llamada: busca el artículo y devuelve su imagen y su resumen.

    generator=search + redirects resuelve el título real (incluidas
    redirecciones) y trae la imagen en el mismo viaje.
    """
    try:
        params = urllib.parse.urlencode({
            "action": "query",
            "generator": "search",
            "gsrsearch": termino,
            "gsrlimit": "1",
            "prop": "pageimages|extracts",
            "piprop": "thumbnail",
            "pithumbsize": str(px),
            "exintro": "1",
            "explaintext": "1",
            "redirects": "1",
            "format": "json",
        })
        url = f"https://{lang}.wikipedia.org/w/api.php?{params}"
        req = urllib.request.Request(url, headers={"User-Agent": _UA})
        # Un reintento corto: Wikipedia limita las ráfagas de peticiones y
        # devolvía vacío cuando varias consultas salían seguidas.
        datos = None
        for intento in range(2):
            try:
                with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
                    datos = json.loads(resp.read().decode("utf-8", "replace"))
                break
            except Exception:
                if intento == 0:
                    time.sleep(0.6)
                else:
                    raise
        if not datos:
            return None

        paginas = (datos.get("query") or {}).get("pages") or {}
        for _, pg in paginas.items():
            thumb = (pg.get("thumbnail") or {}).get("source")
            if not thumb:
                continue
            titulo = pg.get("title") or termino
            # Descartar resultados tangenciales de la búsqueda difusa.
            if not _coincide(titulo, termino):
                continue
            extracto = re.sub(r"\s+", " ", pg.get("extract") or "").strip()
            return {
                "titulo": titulo,
                "imagen": thumb,
                "resumen": extracto[:300],
                "lang": lang,
                # Enlace al artículo: la ficha del chat cita la fuente y deja
                # abrirla, en vez de mostrar una foto suelta sin procedencia.
                "url": "https://{}.wikipedia.org/wiki/{}".format(
                    lang, urllib.parse.quote(titulo.replace(" ", "_"))
                ),
            }
    except Exception:
        pass
    return None


def normalizar(texto: str) -> str:
    """Nombre limpio de la entidad ('¿quién es X?' -> 'X'). Público."""
    return _normalizar(texto)


def buscar_imagen(consulta: str, px: int = 420) -> dict | None:
    """Devuelve {'titulo', 'imagen', 'resumen', 'lang'} o None si no hay imagen.

    Prueba en español y luego en inglés (muchos personajes de ficción y temas
    técnicos solo tienen imagen en la edición inglesa).
    """
    termino = _normalizar(consulta)
    if not termino or len(termino) < 2:
        return None

    clave = termino.lower()
    with _lock:
        if clave in _CACHE:
            return _CACHE[clave]

    resultado = None
    for lang in ("es", "en"):
        resultado = _consultar_wikipedia(termino, lang, px)
        if resultado:
            break

    with _lock:
        if len(_CACHE) > 200:
            _CACHE.clear()
        # Solo se cachean los ACIERTOS. Cachear los fallos hacía que un corte de
        # red momentáneo (o un nombre aún incompleto de la transcripción) dejara
        # la entidad marcada como "sin imagen" para el resto de la sesión, y ya
        # no volvía a intentarse. Eso explicaba parte de la intermitencia.
        if resultado:
            _CACHE[clave] = resultado
    return resultado


# Preguntas que piden identificar algo o a alguien: son las que merecen imagen.
_PIDE_ENTIDAD = re.compile(
    # Personas, personajes y cosas
    r"\b(qui[eé]n(es)?\s+(es|son|fue|fueron|era)|"
    r"qu[eé]\s+(es|son|fue|era)|cu[aá]l\s+es|"
    r"who\s+(is|was)|what\s+is|"
    r"mu[eé]strame|ens[eé][nñ]ame|"
    r"(foto|fotografia|fotograf[íi]a|imagen|imagenes|im[aá]genes)\s+de|"
    r"c[oó]mo\s+(es|son|se\s+ve|luce)|"
    # Lugares: "dónde está/queda X", "háblame de X", "cuéntame de X"
    r"d[oó]nde\s+(est[aá]|queda|se\s+encuentra)|"
    r"h[aá]blame\s+(de|sobre)|cu[eé]ntame\s+(de|sobre)|"
    r"informaci[oó]n\s+(de|sobre)|qu[eé]\s+sabes\s+(de|sobre)|"
    r"conoces\s+(a|el|la)|sabes\s+qui[eé]n)\b",
    re.IGNORECASE,
)


# Frases que coinciden con el patrón pero NO piden una foto de nada: son
# preguntas sobre el propio usuario o su contexto ("cuál es mi ubicación").
_EXCLUIR = re.compile(
    r"\b(mi|mis|mío|mía|tu|tus|nuestra|nuestro)\b|"
    r"\b(hora|fecha|d[íi]a|clima|tiempo|temperatura|bater[íi]a|"
    r"volumen|wifi|contrase[nñ]a|correo|agenda|tarea|recordatorio)\b",
    re.IGNORECASE,
)


def parece_pregunta_de_entidad(texto: str) -> bool:
    """True si la frase del usuario pide identificar a alguien, algo o un lugar."""
    t = texto or ""
    if _EXCLUIR.search(t):
        return False
    return bool(_PIDE_ENTIDAD.search(t))


# La respuesta suele empezar nombrando al sujeto: "Nikola Tesla fue un
# inventor...", "Stephen Hawking fue un físico...". Se aprovecha eso como fuente
# MÁS FIABLE que la transcripción del micrófono, que llega troceada y con errores
# ("¿Quién es Nikola" se resolvía como "Nicolás").
_SUJETO = re.compile(
    r"^\s*(?:[¡¿]*\s*)?"
    r"(?P<nombre>(?:[A-ZÁÉÍÓÚÑ][\wÁÉÍÓÚÑáéíóúñ'’.-]*"
    r"(?:\s+(?:de|del|la|las|los|van|von|da|di|el)\s+|\s+)?){1,4})"
    r"\s+(?:fue|es|era|son|fueron|eran)\b",
)


def extraer_sujeto(respuesta: str) -> str:
    """Nombre propio con el que empieza la respuesta, o '' si no se reconoce.

    'Nikola Tesla fue un inventor serbio' -> 'Nikola Tesla'
    'Es una ciudad de Francia'            -> '' (no empieza por nombre propio)
    """
    txt = (respuesta or "").strip()
    if not txt:
        return ""
    m = _SUJETO.match(txt)
    if not m:
        return ""
    nombre = re.sub(r"\s+", " ", m.group("nombre")).strip(" .,;:-")
    # Descartar arranques que no son un nombre propio de verdad.
    if len(nombre) < 3 or nombre.lower() in (
        "el", "la", "los", "las", "esto", "eso", "aquello", "ella", "él",
        "este", "esta", "usted", "yo", "hoy", "ayer", "mañana", "aqui", "aquí",
    ):
        return ""
    # Debe empezar por mayúscula (nombre propio).
    if not nombre[0].isupper():
        return ""
    return nombre
