"""web_search.py — Búsqueda web real.

Antes este módulo era un stub que devolvía la frase "Search results retrieved
from search index." sin buscar nada. El modelo recibía esa frase, no tenía
ningún dato con el que responder y se quedaba callado o improvisaba. Ahora
devuelve resultados de verdad, ya resumidos para leerlos en voz alta.

Fuentes, en orden:
  1. DuckDuckGo (sin API key).
  2. OpenRouter como respaldo, si DuckDuckGo falla o no devuelve nada.
"""
from __future__ import annotations

import re
import warnings
from contextlib import contextmanager
from actions.tratamiento import trato


@contextmanager
def _silencio():
    """Silencia el aviso de renombrado de duckduckgo_search, que ensucia la consola."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        yield


# El aviso de renombrado de duckduckgo_search se emite desde el constructor con
# stacklevel propio, así que un catch_warnings local no lo atrapa. Se filtra por
# mensaje una sola vez, al cargar el módulo.
warnings.filterwarnings("ignore", message=r".*renamed to.*ddgs.*")


def _cargar_ddgs():
    """Devuelve la clase DDGS del paquete que esté instalado, o None.

    El paquete se renombró de 'duckduckgo_search' a 'ddgs', así que se prueban
    los dos nombres para funcionar con cualquiera de ellos.
    """
    try:
        from ddgs import DDGS
        return DDGS
    except Exception:
        pass
    try:
        with _silencio():
            from duckduckgo_search import DDGS
        return DDGS
    except Exception:
        return None


def _ddg_text(query: str, max_results: int = 6) -> list[dict]:
    """Resultados de DuckDuckGo. Lista vacía si no hay o si falla."""
    DDGS = _cargar_ddgs()
    if DDGS is None:
        return []
    try:
        with _silencio():
            with DDGS() as d:
                return [r for r in d.text(query, max_results=max_results) if r]
    except Exception:
        return []


def _ddg_news(query: str, max_results: int = 5) -> list[dict]:
    DDGS = _cargar_ddgs()
    if DDGS is None:
        return []
    try:
        with _silencio():
            with DDGS() as d:
                return [r for r in d.news(query, max_results=max_results) if r]
    except Exception:
        return []


def _limpiar(txt: str) -> str:
    """Quita HTML y espacios sobrantes de un fragmento de resultado."""
    t = re.sub(r"<[^>]+>", "", txt or "")
    return re.sub(r"\s+", " ", t).strip()


def _resumir(query: str, resultados: list[dict]) -> str:
    """Convierte los resultados en una respuesta hablada, vía OpenRouter.

    Si el resumen falla, se devuelven los fragmentos en crudo: es mejor dar
    información algo desordenada que quedarse en silencio.
    """
    trozos = []
    for i, r in enumerate(resultados[:6], 1):
        titulo = _limpiar(r.get("title") or "")
        cuerpo = _limpiar(r.get("body") or r.get("excerpt") or "")
        fuente = _limpiar(r.get("source") or r.get("href") or r.get("url") or "")
        if titulo or cuerpo:
            trozos.append(f"[{i}] {titulo}\n{cuerpo}\nFuente: {fuente}")

    if not trozos:
        return ""

    contexto = "\n\n".join(trozos)

    try:
        from actions.openrouter_agent import openrouter_agent
        prompt = (
            f"El usuario preguntó: \"{query}\"\n\n"
            f"Estos son resultados de búsqueda web actuales:\n\n{contexto}\n\n"
            "Responde a la pregunta en español, de forma directa y natural, como si "
            "lo dijeras en voz alta. Máximo 4 frases. Usa solo lo que aparece en los "
            "resultados; si son contradictorios o insuficientes, dilo. No enumeres "
            "los resultados ni menciones que vienen de una búsqueda. No incluyas URLs."
        )
        r = openrouter_agent(query=prompt)
        if r and not r.lower().startswith(("error", "falta configurar")):
            return r.strip()
    except Exception:
        pass

    # Respaldo sin resumir: los dos primeros fragmentos.
    crudo = " ".join(
        _limpiar(x.get("body") or x.get("excerpt") or "") for x in resultados[:2]
    )
    return crudo[:600]


# ── [MEJORA] Búsqueda rápida ─────────────────────────────────────────────────
# Antes: DuckDuckGo (1-3 s) + OTRO modelo para resumir (2-5 s) = ~7 s de silencio.
# Ahora: los resultados limpios van DIRECTO al modelo de voz, que los resume él mismo
# mientras habla. Si hay llave de Tavily ("tavily_api_key" en config), se usa primero:
# es más rápido y trae una respuesta directa. Caché de 10 min para preguntas repetidas.
# Volver al resumen con otro modelo: "resumir_busquedas": true en config/api_keys.json.
import time as _time
import threading as _threading

_CACHE: dict = {}
_CACHE_TTL = 600.0
_cache_lock = _threading.Lock()


def _cfg() -> dict:
    try:
        from config.paths import read_config
        return read_config() or {}
    except Exception:
        return {}


def _cache_get(clave):
    with _cache_lock:
        v = _CACHE.get(clave)
    if v and _time.time() - v[0] < _CACHE_TTL:
        return v[1]
    return None


def _cache_put(clave, valor):
    with _cache_lock:
        _CACHE[clave] = (_time.time(), valor)
        if len(_CACHE) > 200:
            for k in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:50]:
                _CACHE.pop(k, None)


def _tavily(query: str, noticias: bool = False, max_results: int = 5):
    """Devuelve (respuesta_directa, resultados) o None si no hay llave o falla."""
    clave = (_cfg().get("tavily_api_key") or "").strip()
    if not clave:
        return None
    try:
        import requests
        r = requests.post(
            "https://api.tavily.com/search",
            json={"api_key": clave, "query": query, "max_results": max_results,
                  "search_depth": "basic", "include_answer": True,
                  "topic": "news" if noticias else "general"},
            timeout=6,
        )
        if r.status_code != 200:
            return None
        d = r.json()
        res = [{"title": x.get("title", ""), "body": x.get("content", ""),
                "href": x.get("url", ""), "date": x.get("published_date", "")}
               for x in d.get("results", [])]
        return (d.get("answer") or "", res) if res or d.get("answer") else None
    except Exception:
        return None


def _para_voz(query: str, resultados: list[dict], directa: str = "") -> str:
    """Resultados compactos para que el modelo de voz los cuente en 1-3 frases."""
    from datetime import datetime
    trozos = []
    if directa:
        trozos.append(f"Respuesta directa: {_limpiar(directa)[:250]}")
    for i, r in enumerate(resultados[:3], 1):
        titulo = _limpiar(r.get("title") or "")
        cuerpo = _limpiar(r.get("body") or r.get("excerpt") or "")[:200]
        fuente = _limpiar(r.get("source") or r.get("href") or r.get("url") or "")
        fuente = re.sub(r"^https?://(www\.)?", "", fuente).split("/")[0]
        fecha = _limpiar(r.get("date") or "")[:10]
        if titulo or cuerpo:
            trozos.append(f"[{i}] {titulo}. {cuerpo} ({fuente}{', ' + fecha if fecha else ''})")
    if not trozos:
        return ""
    hoy = datetime.now().strftime("%d/%m/%Y %H:%M")
    return (f"Resultados web para «{query}» ({hoy}):\n" + "\n".join(trozos) +
            "\n\n(Instrucción: Resume los datos relevantes en 1 o 2 frases directas y naturales. No leas URLs.)")


def _buscar_rapido(query: str, noticias: bool = False) -> str:
    clave = ("news" if noticias else "text", query.lower().strip())
    en_cache = _cache_get(clave)
    if en_cache:
        return en_cache
    tv = _tavily(query, noticias)
    if tv:
        texto = _para_voz(query, tv[1], tv[0])
    else:
        res = (_ddg_news(query, max_results=3) or _ddg_text(query, max_results=3)) if noticias \
            else _ddg_text(query, max_results=3)
        if not res:
            return ""
        texto = _para_voz(query, res)
    if texto:
        _cache_put(clave, texto)
    return texto


def web_search(parameters: dict, player=None) -> str:
    """Busca en la web y devuelve una respuesta lista para decir en voz alta."""
    parameters = parameters or {}
    query = (parameters.get("query") or "").strip()
    mode = (parameters.get("mode") or "search").lower().strip()
    items = parameters.get("items") or []
    aspect = (parameters.get("aspect") or "").strip()

    if not query and items:
        query = " vs ".join(str(i) for i in items)
    if not query:
        return "No me dijiste qué buscar."

    def log(msg: str):
        if player and hasattr(player, "write_log"):
            try:
                player.write_log(msg)
            except Exception:
                pass

    # ── Comparar dos o más cosas ──
    if mode in ("compare", "comparar") and items:
        lista = [str(i) for i in items]
        consulta = " vs ".join(lista) + (f" {aspect}" if aspect else "")
        log(f"🔎 Comparando: {consulta}")
        res = _ddg_text(consulta, max_results=6)
        if not res:
            res = _ddg_text(" ".join(lista), max_results=6)
        if not res:
            return _sin_resultados(query)
        # [AUDITORÍA] Comparar también va rápido: el propio VIERNES compara con los datos
        # (antes pasaba por otro modelo y tardaba ~7 s). Resumen externo solo si se pide.
        if not _cfg().get("resumir_busquedas"):
            return _para_voz(consulta, res) + " Compáralos en pocas frases."
        return _resumir(
            f"Compara {' y '.join(lista)}" + (f" en cuanto a {aspect}" if aspect else ""),
            res,
        ) or _sin_resultados(query)

    # ── Noticias ── [MEJORA] rápido: Tavily/DDG + caché, sin segundo modelo
    if mode in ("news", "noticias"):
        log(f"📰 Buscando noticias: {query}")
        return _buscar_rapido(query, noticias=True) or _sin_resultados(query)

    # ── Búsqueda normal ── [MEJORA] rápido: Tavily/DDG + caché, sin segundo modelo
    log(f"🔎 Buscando: {query}")
    return _buscar_rapido(query) or _sin_resultados(query)


def _sin_resultados(query: str) -> str:
    """Respaldo ágil: devolver mensaje directo sin atascar la voz en un segundo modelo."""
    return (f"No encontré información web reciente sobre «{query}». "
            "Responde con tu conocimiento general de forma breve y natural.")
