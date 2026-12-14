import json
import urllib.request
import urllib.error
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _api_file() -> Path:
    """Ruta canónica de api_keys.json (válida también empaquetado)."""
    try:
        from config.paths import api_keys_path
        return api_keys_path()
    except Exception:
        return BASE_DIR / "config" / "api_keys.json"

def _get_api_key() -> str:
    """Clave de OpenRouter activa del pool (admite varias claves)."""
    try:
        from config.api_pool import get_active_key
        return get_active_key("openrouter")
    except Exception:
        pass
    try:
        ruta = _api_file()
        if ruta.exists():
            data = json.loads(ruta.read_text(encoding="utf-8"))
            return data.get("openrouter_api_key", "")
    except Exception:
        pass
    return ""

# Instrucciones de formato para el agente especialista. El chat de VIERNES ya
# renderiza markdown y fórmulas LaTeX con KaTeX, así que las respuestas se
# piden en ese formato: antes llegaban como un párrafo corrido y una ecuación
# escrita "a mano" (x^2 + 2x = 0) que se leía peor de lo necesario.
_SYSTEM_ESPECIALISTA = (
    "Eres un Agente Especialista delegado por VIERNES. Responde de forma clara y "
    "directa en español.\n\n"
    "FORMATO DE LA RESPUESTA (el chat renderiza markdown y LaTeX con KaTeX):\n"
    "- Usa markdown: '## Título' para secciones, '- ' para viñetas, "
    "'1. ' para pasos numerados, **negrita** para lo importante, tablas markdown "
    "para datos comparables, '> ' para el resultado final o una nota clave.\n"
    "- Matemáticas: SIEMPRE en LaTeX. Fórmulas dentro de una frase entre $...$ "
    "(ejemplo: $x^2 + 2x - 8 = 0$) y las ecuaciones importantes o desarrollos en "
    "su propia línea entre $$...$$. Usa \\frac{a}{b}, \\sqrt{x}, \\int, \\sum, "
    "\\lim_{x \\to 0}, \\cdot, \\pm, \\Delta. NUNCA escribas fórmulas en texto "
    "plano tipo 'x^2' o '(-b +/- raiz(b^2-4ac))/2a'.\n"
    "- Código: siempre en bloques cercados con ```lenguaje.\n\n"
    "SI ES UN EJERCICIO (matemáticas, física, química) resuélvelo COMPLETO con "
    "este esquema:\n"
    "## Enunciado  (qué se pide y los datos, en una o dos líneas)\n"
    "## Resolución  (pasos numerados; en cada paso una frase que explique QUÉ se "
    "hace y POR QUÉ, y debajo la fórmula en $$...$$)\n"
    "## Resultado  (el valor final en $$...$$ dentro de una cita '> ')\n"
    "## Verificación  (sustituye el resultado y comprueba que cierra)\n"
    "No te saltes pasos algebraicos: se debe poder seguir la cuenta línea por línea."
)


def _con_gemini(query: str) -> str:
    """Respaldo por Gemini, que es la vía gratuita del usuario.

    Existe porque el prompt del sistema OBLIGA a usar `openrouter_agent` para
    cualquier razonamiento pesado. Sin este respaldo, un usuario sin saldo de
    OpenRouter (o sin clave) se queda sin ninguna de esas capacidades: VIERNES
    contestaba "Error de OpenruRouter (HTTP 402)" a cada pregunta compleja,
    teniendo una clave de Gemini perfectamente válida al lado.
    """
    from core.gemini_client import generar
    return generar(f"{_SYSTEM_ESPECIALISTA}\n\n---\n\n{query}", para_vision=False)


def openrouter_agent(query: str, model: str = "google/gemini-2.5-flash") -> str:
    """
    Delega una tarea de texto compleja a OpenRouter usando el modelo especificado.
    Si una clave está agotada o es inválida, prueba con la siguiente del pool.
    Si OpenRouter no está disponible, se resuelve con Gemini.

    Antes que OpenRouter van los proveedores de Configuración > Modelo de IA
    (OpenAI, xAI, DeepSeek, Groq, Mistral, Anthropic, Cohere, locales), el preferido primero.
    """
    try:
        from core.proveedores import chat_con_respaldo, configurados
        if configurados():
            texto, prov = chat_con_respaldo(_SYSTEM_ESPECIALISTA, query, tarea="agente")
            print(f"[AGENTE] Resuelto con {prov}.")
            return texto
    except Exception as e:
        print(f"[AGENTE] Proveedores extra fallaron ({str(e)[:100]}); sigo con OpenRouter/Gemini.")

    if not _get_api_key():
        # Sin clave de OpenRouter no se avisa y se abandona: se resuelve con
        # Gemini y el usuario no nota nada. OpenRouter es opcional, no requisito.
        try:
            return _con_gemini(query)
        except Exception as e:
            return (
                "No pude procesar la petición: no hay clave de OpenRouter y "
                f"Gemini falló ({e}). Revisa las claves en Configuración."
            )

    try:
        from config.api_pool import key_count
        intentos = max(1, key_count("openrouter"))
    except Exception:
        intentos = 1

    url = "https://openrouter.ai/api/v1/chat/completions"
    payload = {
        "model": model,
        # 1500 tokens cortaban a la mitad cualquier resolución paso a paso
        # (un ejercicio de cálculo con desarrollo se va fácil a 2000).
        "max_tokens": 3000,
        "messages": [
            {"role": "system", "content": _SYSTEM_ESPECIALISTA},
            {"role": "user", "content": query}
        ]
    }

    ultimo_error = "desconocido"
    for _ in range(intentos):
        headers = {
            "Authorization": f"Bearer {_get_api_key()}",
            "HTTP-Referer": "https://github.com/jarvis-beta",
            "X-Title": "VIERNES AI Assistant",
            "Content-Type": "application/json"
        }
        try:
            req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=30) as response:
                response_data = json.loads(response.read().decode("utf-8"))
                try:
                    from core import uso_modelos
                    uso_modelos.registrar_respuesta("openrouter", model, "agente", response_data)
                except Exception:
                    pass
                if response_data.get("choices"):
                    return response_data["choices"][0]["message"]["content"]
                return "Error: Respuesta inesperada de OpenRouter."
        except urllib.error.HTTPError as e:
            error_info = e.read().decode("utf-8", errors="replace")
            ultimo_error = f"HTTP {e.code}: {error_info}"
            # Clave agotada/inválida -> rotar y reintentar con la siguiente.
            if e.code in (401, 402, 403, 429):
                try:
                    from config.api_pool import rotate_key
                    rotate_key("openrouter", f"HTTP {e.code}")
                    continue
                except Exception:
                    pass
            break
        except Exception as e:
            ultimo_error = str(e)
            break

    # OpenRouter no pudo: se cae a Gemini en lugar de devolver el error al
    # modelo. El caso típico es el 402 por saldo agotado, y no tiene sentido
    # rendirse cuando hay una clave de Gemini gratis configurada.
    print(f"[OPENROUTER] Falló ({ultimo_error[:80]}); resolviendo con Gemini.")
    try:
        return _con_gemini(query)
    except Exception as e:
        return (f"No pude procesar la petición. OpenRouter: {ultimo_error[:120]}. "
                f"Gemini: {e}")
