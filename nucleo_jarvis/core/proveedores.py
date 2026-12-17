"""proveedores.py — Texto (y visión) con cualquier proveedor compatible con OpenAI.

OpenAI, xAI, DeepSeek, Groq, Mistral, los servidores locales (Ollama, LM Studio)
y las capas de compatibilidad de Anthropic y Cohere hablan el mismo formato
`/chat/completions`, así que basta con cambiar la dirección y la clave. OpenRouter usa el mismo formato y se sigue llamando desde
openrouter_agent.py como siempre.

El modelo NO se escribe a mano: los nombres cambian cada pocos meses y uno fijo
termina dando 404. Se le pregunta a `/models` qué tiene el proveedor y se elige
el más nuevo que encaje con las pistas (los "mini", "flash" y "small", que son
rápidos y baratos). Para fijar uno: "<proveedor>_model" en la config.
"""
from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request

# proveedor: (dirección base, pistas del modelo preferido en orden)
PROVEEDORES = {
    "openai":   ("https://api.openai.com/v1", ("mini",)),
    "xai":      ("https://api.x.ai/v1", ("fast", "mini")),
    "deepseek": ("https://api.deepseek.com/v1", ("flash", "chat")),
    "groq":     ("https://api.groq.com/openai/v1", ("versatile", "instant")),
    "mistral":  ("https://api.mistral.ai/v1", ("mistral-small-latest", "mistral-medium-latest")),
    "anthropic": ("https://api.anthropic.com/v1", ("haiku", "sonnet")),
    "cohere":   ("https://api.cohere.ai/compatibility/v1", ("command-a-plus", "command-a", "command")),
    "nvidia":   ("https://integrate.api.nvidia.com/v1", ("llama-3.3-70b-instruct", "instruct")),
    "openrouter": ("https://openrouter.ai/api/v1", (":free",)),
    "local":    ("http://localhost:11434/v1", ()),
}
ORDEN = tuple(PROVEEDORES)
NOMBRES = {"openai": "OpenAI", "xai": "xAI (Grok)", "deepseek": "DeepSeek", "groq": "Groq",
           "mistral": "Mistral", "anthropic": "Anthropic (Claude)", "cohere": "Cohere",
           "local": "Modelo local", "nvidia": "NVIDIA", "chatgpt": "ChatGPT", "gemini": "Gemini", "openrouter": "OpenRouter"}
# Los que ven imágenes con su modelo por defecto. Local depende del modelo cargado: se intenta.
VISION = ("openai", "xai", "mistral", "anthropic", "local")
# Cohere no lista modelos en la capa de compatibilidad: se usa su API propia.
_URL_MODELOS = {"cohere": "https://api.cohere.com/v1/models?endpoint=chat&page_size=100"}

# Modelos que no son de chat: /models los lista igual.
_NO_CHAT = ("embed", "tts", "whisper", "audio", "realtime", "image", "dall",
            "moderation", "transcribe", "search", "guard", "ocr", "codex", "computer",
            "rerank", "vision")

_modelo_elegido: dict[tuple[str, str], str] = {}
_en_pausa: dict[tuple[str, str], tuple[float, str]] = {}   # (prov, clave) con 429 -> (hasta cuándo, motivo)


# Cuota restante que publica el propio proveedor en sus cabeceras (Groq, OpenAI...). Vacío hasta la primera llamada.
LIMITES: dict[str, dict] = {}


def _anotar_limite(url: str, cabeceras) -> None:
    prov = next((p for p, (base, _) in PROVEEDORES.items() if url.startswith(base)), "")
    try:
        tope = float(cabeceras.get("x-ratelimit-limit-requests"))
        queda = float(cabeceras.get("x-ratelimit-remaining-requests"))
        LIMITES[prov] = {"restante": max(0, min(100, round(100 * queda / tope))),
                         "reinicia": "en " + str(cabeceras.get("x-ratelimit-reset-requests") or "?")}
    except (TypeError, ValueError, ZeroDivisionError, AttributeError):
        pass


def _cfg() -> dict:
    try:
        from config.paths import read_config
        return read_config() or {}
    except Exception:
        return {}


def _base_y_clave(prov: str, entrada: str) -> tuple[str, str]:
    """En "local" la entrada del pool es la dirección del servidor."""
    if prov != "local":
        return PROVEEDORES[prov][0], entrada
    url = (entrada or PROVEEDORES["local"][0]).strip().rstrip("/")
    if len(url) >= 30 and not any(c in url for c in ":/") and "localhost" not in url:
        return "https://ollama.com/v1", url     # no es dirección: es una API key de Ollama Cloud
    if not url.startswith("http"):
        url = "http://" + url
    if not url.endswith("/v1"):
        url += "/v1"
    return url, ""


def _peticion(url: str, clave: str, datos: dict | None, timeout: float) -> dict:
    cab = {"Content-Type": "application/json", "User-Agent": "VIERNES/4.1"}  # sin UA, Cloudflare (Groq) da 403 1010
    if clave:
        cab["Authorization"] = f"Bearer {clave}"
    if "anthropic.com" in url:          # /models de Anthropic solo acepta su cabecera propia
        cab["x-api-key"] = clave
        cab["anthropic-version"] = "2023-06-01"
    req = urllib.request.Request(
        url, headers=cab, method="POST" if datos is not None else "GET",
        data=json.dumps(datos).encode("utf-8") if datos is not None else None)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        _anotar_limite(url, getattr(r, "headers", None))
        return json.loads(r.read().decode("utf-8"))


def elegir_modelo(ids: list[dict], pistas: tuple[str, ...]) -> str:
    """El más nuevo que sea de chat y encaje con la primera pista posible."""
    ids = [m if m.get("id") else {**m, "id": m.get("name", "")} for m in ids]   # Cohere usa "name"
    chat = [m for m in ids if m["id"] and not any(n in str(m["id"]).lower() for n in _NO_CHAT)]
    # "created" (OpenAI) es un número; "created_at" (Anthropic) una fecha ISO. Sin ninguno se respeta el orden.
    chat.sort(key=lambda m: str(m.get("created") or m.get("created_at") or "").rjust(25, "0"), reverse=True)
    for pista in pistas:
        for m in chat:
            if pista in str(m["id"]).lower():
                return m["id"]
    return chat[0]["id"] if chat else ""


def _modelo(prov: str, base: str, clave: str) -> str:
    fijo = str(_cfg().get(f"{prov}_model") or "").strip()
    if fijo:
        return fijo
    cache = (prov, base)
    if cache not in _modelo_elegido:
        datos = _peticion(_URL_MODELOS.get(prov, base + "/models"), clave, None, 15)
        modelo = elegir_modelo(datos.get("data") or datos.get("models") or [], PROVEEDORES[prov][1])
        if not modelo:
            raise RuntimeError(f"{prov} no tiene modelos de chat disponibles")
        print(f"[PROVEEDORES] {prov}: uso el modelo {modelo}")
        _modelo_elegido[cache] = modelo
    return _modelo_elegido[cache]


def configurados() -> list[str]:
    """Proveedores con clave, el preferido primero."""
    from config.api_pool import get_keys
    cfg = _cfg()
    con_clave = [p for p in ORDEN if get_keys(p, cfg)]
    pref = cfg.get("proveedor_texto")
    if pref in con_clave:
        con_clave.remove(pref)
        con_clave.insert(0, pref)
    return con_clave


def _contenido(mensaje: str, imagen: bytes | None, mime: str):
    if not imagen:
        return mensaje
    url = f"data:{mime};base64," + base64.b64encode(imagen).decode("ascii")
    return [{"type": "text", "text": mensaje}, {"type": "image_url", "image_url": {"url": url}}]


def pedir(prov: str, mensajes: list[dict], max_tokens: int = 3000, *, tarea: str = "texto",
          extra: dict | None = None) -> dict:
    """Manda una conversación ya armada (formato OpenAI) y devuelve el mensaje de respuesta.

    extra: campos adicionales del cuerpo, p. ej. {"tools": [...]}. Rota de clave si la actual se agotó.
    """
    from config.api_pool import get_active_key, key_count, rotate_key
    from core import uso_modelos
    ultimo: Exception | None = None
    for _ in range(max(1, key_count(prov))):
        base, clave = _base_y_clave(prov, get_active_key(prov))
        hasta, motivo = _en_pausa.get((prov, clave), (0.0, ""))
        if time.time() < hasta:                  # sigue sin cuota: ni se llama
            ultimo = RuntimeError(motivo)
            rotate_key(prov, "en pausa por cuota")
            continue
        modelo = ""
        try:
            modelo = _modelo(prov, base, clave)
            r = _peticion(base + "/chat/completions", clave,
                          {"model": modelo, "max_tokens": max_tokens, "messages": mensajes, **(extra or {})},
                          120 if prov == "local" else 60)
            uso_modelos.registrar_respuesta(prov, modelo, tarea, r)
            msg = dict((r.get("choices") or [{}])[0].get("message") or {})
            if isinstance(msg.get("content"), list):     # algunos devuelven bloques de texto
                msg["content"] = "".join(b.get("text", "") for b in msg["content"] if isinstance(b, dict))
            if (msg.get("content") or "").strip() or msg.get("tool_calls"):
                return msg
            ultimo = RuntimeError(f"{prov} devolvió una respuesta vacía")
            uso_modelos.registrar(prov, "respuesta vacía", "error")
            break
        except urllib.error.HTTPError as e:
            cuerpo = e.read().decode("utf-8", errors="replace")[:400]
            ultimo = RuntimeError(f"{prov} HTTP {e.code} ({modelo or 'sin modelo'}): {cuerpo}")
            print(f"[PROVEEDORES] {ultimo}")
            uso_modelos.registrar(prov, f"HTTP {e.code}", "error")
            if e.code == 404:
                _modelo_elegido.pop((prov, base), None)  # el modelo desapareció: se vuelve a elegir
            if e.code == 429:
                try:
                    espera = min(float((e.headers or {}).get("retry-after") or 0), 900.0)
                except ValueError:
                    espera = 0.0
                _en_pausa[(prov, clave)] = (time.time() + espera, str(ultimo))
            if e.code in (401, 402, 403, 429):
                rotate_key(prov, f"HTTP {e.code}")
                continue
            break
        except Exception as e:
            ultimo = RuntimeError(f"{prov}: {e}")
            uso_modelos.registrar(prov, type(e).__name__, "error")
            break
    raise ultimo or RuntimeError(f"{prov} no respondió")


def chat(prov: str, sistema: str, mensaje: str, max_tokens: int = 3000, *, imagen: bytes | None = None,
         mime: str = "image/jpeg", historial: list[dict] | None = None, tarea: str = "texto") -> str:
    """Pide una respuesta de texto a un proveedor.

    historial: turnos previos [{"role": "user"|"assistant", "content": str}].
    """
    return pedir(prov, [{"role": "system", "content": sistema}, *(historial or []),
                        {"role": "user", "content": _contenido(mensaje, imagen, mime)}],
                 max_tokens, tarea=tarea)["content"]


def pedir_con_respaldo(mensajes: list[dict], max_tokens: int = 3000, *, tarea: str = "texto",
                       extra: dict | None = None, con_imagen: bool = False) -> tuple[dict, str] | None:
    """Prueba pedir() con los proveedores configurados. Devuelve (mensaje, proveedor) o None si no hay o fallan."""
    for prov in configurados():
        if con_imagen and prov not in VISION:
            continue
        try:
            return pedir(prov, mensajes, max_tokens, tarea=tarea, extra=extra), prov
        except Exception as e:
            print(f"[PROVEEDORES] {str(e)[:120]}; pruebo el siguiente.")
    return None


def chat_con_respaldo(sistema: str, mensaje: str, max_tokens: int = 3000, *, imagen: bytes | None = None,
                      mime: str = "image/jpeg", tarea: str = "texto") -> tuple[str, str]:
    """Prueba los proveedores configurados en orden. Devuelve (texto, proveedor).

    Con imagen solo se prueban los que ven (VISION).
    Lanza la última excepción si todos fallan; quien llama decide el respaldo.
    """
    ultimo: Exception | None = None
    for prov in configurados():
        if imagen and prov not in VISION:
            continue
        try:
            return chat(prov, sistema, mensaje, max_tokens, imagen=imagen, mime=mime, tarea=tarea), prov
        except Exception as e:
            ultimo = e
            print(f"[PROVEEDORES] {str(e)[:120]}; pruebo el siguiente.")
    raise ultimo or RuntimeError("no hay proveedores configurados")


def vision(mensaje: str, imagen: bytes, mime: str = "image/jpeg", *, solo_preferido: bool = False,
           sistema: str = "Eres un asistente que analiza imágenes con precisión.", max_tokens: int = 1500) -> str:
    """Respuesta de un proveedor que ve imágenes, o "" si no hay ninguno o fallan todos.

    solo_preferido: prueba solo el proveedor que el usuario eligió como preferido (si ve imágenes).
    """
    provs = [p for p in configurados() if p in VISION]
    if solo_preferido:
        provs = provs[:1] if provs and provs[0] == _cfg().get("proveedor_texto") else []
    for prov in provs:
        try:
            return chat(prov, sistema, mensaje, max_tokens, imagen=imagen, mime=mime, tarea="vision")
        except Exception as e:
            print(f"[PROVEEDORES] visión: {str(e)[:120]}")
    return ""


if __name__ == "__main__":
    # Autoprueba sin red: elección de modelo y dirección de servidores locales.
    lista = [{"id": "text-embedding-3", "created": 9}, {"id": "gpt-x", "created": 5},
             {"id": "gpt-x-mini", "created": 3}, {"id": "gpt-y-mini", "created": 7}]
    assert elegir_modelo(lista, ("mini",)) == "gpt-y-mini"
    assert elegir_modelo(lista, ()) == "gpt-y-mini"
    assert elegir_modelo(lista, ("nada",)) == "gpt-y-mini"
    assert elegir_modelo([], ("mini",)) == ""
    claude = [{"id": "claude-sonnet-9", "created_at": "2026-05-01T00:00:00Z"},
              {"id": "claude-haiku-8", "created_at": "2025-01-01T00:00:00Z"},
              {"id": "claude-haiku-9", "created_at": "2026-06-01T00:00:00Z"}]
    assert elegir_modelo(claude, ("haiku", "sonnet")) == "claude-haiku-9"
    cohere = [{"name": "embed-v5"}, {"name": "command-a-vision"}, {"name": "command-a-plus-05-2026"}]
    assert elegir_modelo(cohere, ("command-a-plus", "command")) == "command-a-plus-05-2026"
    assert _contenido("hola", None, "image/jpeg") == "hola"
    assert _contenido("ve", b"x", "image/png")[1]["image_url"]["url"] == "data:image/png;base64,eA=="
    assert _base_y_clave("local", "localhost:1234") == ("http://localhost:1234/v1", "")
    assert _base_y_clave("local", "") == ("http://localhost:11434/v1", "")
    assert _base_y_clave("local", "a" * 32 + ".b") == ("https://ollama.com/v1", "a" * 32 + ".b")
    assert _base_y_clave("groq", "k")[1] == "k"
    # Un 429 pausa la clave: la segunda llamada no sale a la red y conserva el motivo real.
    import io
    from config import api_pool
    from core import uso_modelos
    llamadas, usos = [], []
    api_pool.get_active_key, api_pool.key_count, api_pool.rotate_key = lambda p: "k", lambda p: 1, lambda *a: "k"
    uso_modelos.registrar = lambda *a, **k: usos.append(a)

    def _peticion(url, *a):
        llamadas.append(url)
        raise urllib.error.HTTPError(url, 429, "x", {"retry-after": "60"}, io.BytesIO(b"limite TPM"))

    _modelo = lambda *a: "m"
    for _ in range(2):
        try:
            pedir("groq", [])
            raise AssertionError("debía fallar")
        except RuntimeError as e:
            assert "HTTP 429" in str(e) and "limite TPM" in str(e)
    assert len(llamadas) == 1 and usos == [("groq", "HTTP 429", "error")]
    print("ok")
