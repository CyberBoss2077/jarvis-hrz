# -*- coding: utf-8 -*-
"""resolver_ejercicio.py — Resuelve ejercicios y los muestra bien formateados en el chat.

Por qué existe: VIERNES habla. Todo lo que responde llega al chat como la
transcripción de lo que dice, y una resolución de matemáticas dictada en voz
alta es ilegible ("equis al cuadrado más dos equis menos ocho igual a cero,
entonces equis igual a menos b más menos raíz de...").

Este módulo hace lo contrario: pide la resolución COMPLETA en markdown con
LaTeX, la inyecta tal cual en el chat (donde KaTeX la renderiza como en un
libro: fracciones, integrales, raíces) y le devuelve a VIERNES solo una frase
para decir en voz alta. Así el usuario ve el desarrollo paso a paso y escucha
el resultado.

Sirve para álgebra, cálculo, trigonometría, física, química, estadística y
cualquier ejercicio con desarrollo. Acepta el enunciado escrito o una FOTO del
ejercicio (la lee y la resuelve).
"""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.request
from pathlib import Path

# ── Claves ────────────────────────────────────────────────────────────────────

def _api_file() -> Path:
    try:
        from config.paths import api_keys_path
        return api_keys_path()
    except Exception:
        return Path(__file__).resolve().parent.parent / "config" / "api_keys.json"


def _key(proveedor: str) -> str:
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


# ── Instrucciones al modelo ───────────────────────────────────────────────────
# El formato es exactamente el que sabe pintar el chat: markdown + $...$ / $$...$$.

_INSTRUCCIONES = """Eres un profesor experto que resuelve ejercicios con el desarrollo COMPLETO, \
paso a paso, como para copiarlo al cuaderno.

Tu respuesta se muestra en un chat que RENDERIZA markdown y LaTeX con KaTeX.
Por eso el formato es obligatorio y no admite variantes:

- Fórmulas dentro de una frase: entre $ y $. Ejemplo: la ecuación $x^2 + 2x - 8 = 0$.
- Fórmulas importantes y cada paso del desarrollo: en su propia línea entre $$ y $$.
- Usa LaTeX de verdad: \\frac{a}{b}, \\sqrt{x}, \\sqrt[3]{x}, x^{2}, x_{1}, \\int_{a}^{b},
  \\sum_{i=1}^{n}, \\lim_{x \\to 0}, \\frac{dy}{dx}, \\cdot, \\pm, \\neq, \\leq, \\Delta,
  \\alpha, \\pi, \\theta, \\Rightarrow, \\therefore, \\text{...} para palabras dentro de una fórmula,
  \\begin{cases}...\\end{cases} para sistemas y \\begin{aligned}...\\end{aligned} para cadenas de
  igualdades alineadas.
- PROHIBIDO escribir matemáticas en texto plano: nada de "x^2", "raiz(9)", "(-b+/-...)/2a",
  "integral de x dx" ni fracciones con barra suelta. Todo va en LaTeX.
- Markdown para la estructura: '## Sección', '1. ' para los pasos, '- ' para viñetas,
  **negrita** para lo clave, tablas markdown para datos comparables, '> ' para destacar.
- Nada de emojis.

EL OBJETIVO — leelo dos veces: el usuario va a COPIAR esto en su cuaderno tal como está.
Así que el PROCEDIMIENTO tiene que estar COMPLETO: todas y cada una de las líneas de la
cuenta, en orden, sin saltarse ni un paso algebraico, como lo escribiría un profesor en el
pizarrón. Si al copiarlo al cuaderno queda un hueco donde el alumno tiene que adivinar qué
pasó, está MAL.

Lo que tiene que ser BREVE es la PROSA, no la matemática. Cada paso se explica en UNA frase
corta; el desarrollo, en cambio, va entero. Nada de "y simplificando se obtiene": muestra la
simplificación línea por línea.

ESTRUCTURA EXACTA, solo estas cuatro secciones y en este orden:

## Enunciado
UNA sola línea: qué se pide, con la expresión en LaTeX. Nada más.

## Resolución
Pasos numerados (1., 2., 3., tantos como haga falta: si el ejercicio necesita diez, van diez).
Cada paso:
- Empieza con **dos o tres palabras en negrita** que nombren la acción
  (ej: **Quitamos el paréntesis.**, **Agrupamos semejantes.**, **Aplicamos la cuadrática.**).
- Después, en la MISMA línea, una frase corta que explique QUÉ se hace y POR QUÉ. Una sola.
- Debajo, el desarrollo de ese paso en UN bloque $$...$$, con TODAS las líneas intermedias.
- Si aplicas una fórmula conocida, escríbela primero en general y después sustituida con los
  números. Las dos cosas, en el mismo bloque.

CÓMO SE ESCRIBE EL DESARROLLO (esto es lo que lo hace copiable): las cadenas de igualdades
van SIEMPRE en un único bloque con \\begin{aligned} ... \\end{aligned}, un & antes de cada =
y \\\\ al final de cada línea, para que los signos = queden alineados en columna igual que en
el cuaderno. Ejemplo del formato exacto:

$$\\begin{aligned}
x^2 + (-3x - x^2 + 5) &= x^2 - 3x - x^2 + 5 \\\\
&= (x^2 - x^2) - 3x + 5 \\\\
&= 0 \\cdot x^2 - 3x + 5 \\\\
&= -3x + 5
\\end{aligned}$$

Un bloque por paso con todas sus líneas dentro. NO abras un $$...$$ suelto por cada línea de
cuenta: eso llena la pantalla de cajitas y se lee peor. Pero tampoco borres líneas para
ahorrar espacio: todas van, dentro del aligned.

## Resultado
> **El resultado**, con la fórmula en $$...$$ y las unidades si corresponde.

## Verificación
El procedimiento de la comprobación, también completo: sustituye el resultado en el enunciado
original y desarrolla la cuenta línea por línea en un aligned, hasta el valor final. Si hay
que comparar dos expresiones (la original y la simplificada), haz las dos y cierra diciendo
que coinciden. Si el ejercicio no admite comprobación (una definición, una demostración),
omite la sección entera.

PROHIBIDO: secciones de "Estrategia", "Conceptos", "Para no olvidarlo", "Recomendaciones",
consejos genéricos, errores típicos, resúmenes finales o despedidas. Nada de relleno: el
espacio es para el procedimiento. Solo las cuatro secciones de arriba.

REGLAS DE FONDO:
- Si hay varias soluciones ($x_1$ y $x_2$), dalas todas y descarta las que no sirvan, en la
  misma línea.
- Si el enunciado está incompleto o ambiguo, resuélvelo con el supuesto más razonable y dilo
  en media línea; no te quedes preguntando.
- Redacta en español, tuteando, claro y directo.

AL FINAL, después de todo, agrega una última línea que empiece EXACTAMENTE por "HABLADO:" y
que contenga la explicación PARA DECIR EN VOZ ALTA: de 2 a 4 frases, en lenguaje hablado
normal, contando qué se hizo y cuánto dio. Sin markdown, sin LaTeX, sin símbolos: los
números y las operaciones en palabras ("equis al cuadrado" no; mejor "el término cuadrático
se cancela, así que queda menos tres equis más cinco"). Esa línea NO se muestra al usuario:
es el guion de lo que se le va a decir.
"""

_INSTRUCCIONES_IMAGEN = (
    "La imagen contiene el ejercicio. Primero transcríbelo con exactitud (respetando "
    "exponentes, fracciones, índices de raíz y límites de integración) y ponlo en la sección "
    "'## Enunciado' en LaTeX. Si hay VARIOS ejercicios, resuélvelos todos, uno tras otro, "
    "separados por '---' y con un '## Ejercicio N' delante de cada uno. Si algo de la foto "
    "no se lee bien, dilo en una línea y sigue con la interpretación más razonable."
)

_MIMES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
}


# ── Llamadas al modelo ────────────────────────────────────────────────────────

def _openrouter(prompt: str, img_b64: str = "", mime: str = "", modelo: str = "") -> str:
    """Pide la resolución a OpenRouter. Rota de clave si la actual está agotada."""
    api_key = _key("openrouter")
    if not api_key:
        return ""

    try:
        from config.api_pool import key_count
        intentos = max(1, key_count("openrouter"))
    except Exception:
        intentos = 1

    contenido: list = [{"type": "text", "text": prompt}]
    if img_b64:
        contenido.append({
            "type": "image_url",
            "image_url": {"url": f"data:{mime or 'image/png'};base64,{img_b64}"},
        })

    payload = {
        # Modelo con buen razonamiento matemático y visión. Un desarrollo con
        # verificación se va a 2000-3000 tokens: con menos, sale cortado.
        "model": modelo or "google/gemini-2.5-flash",
        "max_tokens": 4000,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": _INSTRUCCIONES},
            {"role": "user", "content": contenido},
        ],
    }

    for _ in range(intentos):
        api_key = _key("openrouter")
        if not api_key:
            return ""
        req = urllib.request.Request(
            "https://openrouter.ai/api/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "HTTP-Referer": "https://github.com/jarvis-beta",
                "X-Title": "VIERNES AI Assistant",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if data.get("choices"):
                return (data["choices"][0]["message"].get("content") or "").strip()
            return ""
        except urllib.error.HTTPError as e:
            if e.code in (401, 402, 403, 429):
                try:
                    from config.api_pool import rotate_key
                    rotate_key("openrouter", f"HTTP {e.code}")
                    continue
                except Exception:
                    return ""
            return ""
        except Exception:
            return ""
    return ""


def _gemini(prompt: str, img_bytes: bytes = b"", mime: str = "") -> str:
    """Vía principal: el pedido contra Gemini, que es gratis para el usuario.

    Usa core.gemini_client para no depender de un modelo concreto: el que estaba
    fijo aquí ("gemini-2.5-flash") tarda 28 s cuando está saturado y devuelve 503
    cuando no, mientras hay modelos equivalentes que responden en 2 s.
    """
    try:
        from core.gemini_client import generar
        return generar(
            f"{_INSTRUCCIONES}\n\n---\n\n{prompt}",
            imagen=img_bytes or None,
            mime=mime or "image/png",
            para_vision=bool(img_bytes),
        )
    except Exception as e:
        print(f"[EJERCICIO] Gemini falló: {e}")
        return ""


# ── Texto para decir en voz alta ──────────────────────────────────────────────

def _sin_latex(texto: str) -> str:
    """Deja una fórmula en algo pronunciable. No es perfecto: es para una frase."""
    t = texto
    t = re.sub(r"\$\$?([^$]*)\$\$?", r"\1", t)
    # Varias pasadas: las llaves anidadas (\frac{...\sqrt{...}...}{...}) solo se
    # resuelven de dentro hacia fuera, y con una sola pasada quedaba
    # "b a la 2-4ac2a" en vez de la fracción hablada.
    for _ in range(4):
        antes = t
        t = re.sub(r"\\d?frac\{([^{}]*)\}\{([^{}]*)\}", r"(\1) sobre (\2)", t)
        t = re.sub(r"\\sqrt\{([^{}]*)\}", r"raíz de (\1)", t)
        t = re.sub(r"\\text\{([^{}]*)\}", r"\1", t)
        if t == antes:
            break
    t = t.replace("\\ ", " ").replace("\\,", " ")
    # Símbolos que SÍ hay que decir. Sin esto el barrido genérico de comandos
    # los borraba y "A = \pi r^2" se decía "A = r a la 2", sin el pi.
    for cmd, palabra in (
        ("\\pm", "más menos"), ("\\mp", "menos más"), ("\\cdot", "por"),
        ("\\times", "por"), ("\\div", "entre"), ("\\approx", "aproximadamente"),
        ("\\neq", "distinto de"), ("\\leq", "menor o igual que"),
        ("\\geq", "mayor o igual que"), ("\\infty", "infinito"),
        ("\\pi", "pi"), ("\\alpha", "alfa"), ("\\beta", "beta"),
        ("\\theta", "theta"), ("\\lambda", "lambda"), ("\\mu", "mu"),
        ("\\omega", "omega"), ("\\Delta", "delta"), ("\\rightarrow", "tiende a"),
        ("\\to", "tiende a"), ("\\Rightarrow", "entonces"),
        ("\\therefore", "por lo tanto"), ("\\log", "logaritmo de"),
        ("\\ln", "logaritmo natural de"), ("\\sin", "seno de"),
        ("\\cos", "coseno de"), ("\\tan", "tangente de"),
        ("\\int", "integral de"), ("\\sum", "suma de"), ("\\lim", "límite"),
        ("\\degree", "grados"), ("\\circ", "grados"),
    ):
        t = t.replace(cmd, f" {palabra} ")
    t = re.sub(r"\^\{?(\d+)\}?", r" a la \1", t)
    t = re.sub(r"_\{?(\d+)\}?", r" sub \1", t)
    t = re.sub(r"\\[a-zA-Z]+", " ", t)
    t = t.replace("{", "").replace("}", "").replace("**", "")
    t = re.sub(r"\s{2,}", " ", t)
    return t.strip(" .>*-")


def _resultado_hablado(solucion: str) -> str:
    """Extrae la sección '## Resultado' y la deja lista para decirla."""
    m = re.search(r"^##+\s*Resultado.*?$([\s\S]*?)(?=^##+\s|\Z)",
                  solucion, re.MULTILINE | re.IGNORECASE)
    if not m:
        return ""
    cuerpo = m.group(1).strip()
    cuerpo = re.sub(r"^\s*>\s?", "", cuerpo, flags=re.MULTILINE)
    linea = _sin_latex(" ".join(l.strip() for l in cuerpo.splitlines() if l.strip()))
    return linea[:220]


# ── Herramienta ───────────────────────────────────────────────────────────────

def resolver_ejercicio(parameters: dict, player=None) -> str:
    """Resuelve un ejercicio y lo escribe formateado en el chat.

    parameters:
      enunciado : el ejercicio (texto). Obligatorio salvo que venga imagen.
      imagen    : ruta de una foto/captura con el ejercicio (opcional).
      materia   : "matemáticas", "física", "química", "estadística"... (opcional)
      nivel     : "secundaria", "universidad"... (opcional)
      indicacion: pedido extra del usuario ("solo el resultado", "con gráfico",
                  "por el método de sustitución"). (opcional)
    """
    params = parameters or {}
    enunciado = (params.get("enunciado") or params.get("ejercicio")
                 or params.get("problema") or params.get("query") or "").strip()
    ruta_img = (params.get("imagen") or params.get("image") or params.get("path") or "").strip()
    materia = (params.get("materia") or "").strip()
    nivel = (params.get("nivel") or "").strip()
    indicacion = (params.get("indicacion") or params.get("extra") or "").strip()

    if not enunciado and not ruta_img:
        return ("[NO_HABLAR] No me llegó el ejercicio. Pídele al usuario que lo escriba "
                "o que adjunte la foto, en una frase.")

    if player:
        try:
            player.write_log("🧮 Resolviendo el ejercicio...")
        except Exception:
            pass
        # Mientras se piensa, el chat muestra en qué anda.
        try:
            player.set_chat_phase("Resolviendo el ejercicio")
        except Exception:
            pass

    # Imagen, si la hay.
    img_bytes, img_b64, mime = b"", "", ""
    if ruta_img:
        p = Path(ruta_img)
        if p.exists():
            try:
                img_bytes = p.read_bytes()
                img_b64 = base64.b64encode(img_bytes).decode("utf-8")
                mime = _MIMES.get(p.suffix.lower(), "image/png")
            except Exception:
                img_bytes, img_b64 = b"", ""

    # Pedido concreto.
    partes = []
    if img_b64 or img_bytes:
        partes.append(_INSTRUCCIONES_IMAGEN)
    if materia:
        partes.append(f"Materia: {materia}.")
    if nivel:
        partes.append(f"Nivel: {nivel}.")
    if enunciado:
        partes.append(f"Ejercicio a resolver:\n{enunciado}")
    if indicacion:
        partes.append(f"Indicación del usuario (respétala): {indicacion}")
    partes.append("Resuélvelo ahora con la estructura y el formato indicados.")
    prompt = "\n\n".join(partes)

    # GEMINI PRIMERO, OpenRouter de respaldo. Antes era al revés, y eso gastaba
    # saldo de OpenRouter para pedirle "google/gemini-2.5-flash": el mismo modelo
    # al que VIERNES llega gratis con la clave de Gemini del usuario. Cuando el
    # saldo se agotaba, resolver ejercicios devolvía HTTP 402 aunque la clave de
    # Gemini estuviera intacta.
    # Con un proveedor preferido en Configuración > Modelo de IA, ese va primero.
    from core import proveedores
    solucion = ""
    try:
        if img_bytes:
            solucion = proveedores.vision(prompt, img_bytes, mime or "image/jpeg", solo_preferido=True, max_tokens=4000)
        elif proveedores.configurados()[:1] == [proveedores._cfg().get("proveedor_texto")]:
            solucion, _ = proveedores.chat_con_respaldo("Eres un profesor experto.", prompt, 4000)
    except Exception as e:
        print(f"[EJERCICIO] proveedor preferido falló: {e}")
    if not solucion:
        solucion = _gemini(prompt, img_bytes, mime)
    if not solucion and img_bytes:
        solucion = proveedores.vision(prompt, img_bytes, mime or "image/jpeg", max_tokens=4000)
    if not solucion:
        solucion = _openrouter(prompt, img_b64, mime)

    if player:
        try:
            player.clear_chat_phase()
        except Exception:
            pass

    if not solucion:
        return ("[NO_HABLAR] No pude resolverlo: no hay una API key válida de OpenRouter "
                "ni de Gemini disponible, o el servicio falló. Díselo al usuario en una "
                "frase y sugiérele revisar las keys en Configuración.")

    # El guion hablado va al final, en una línea "HABLADO:". Se saca del texto
    # (no es para mostrar) y se le pasa a VIERNES para que lo diga: antes la
    # herramienta solo decía "no lo leas" y VIERNES se quedaba callado, así que
    # el usuario veía la solución sin que nadie le explicara nada.
    hablado = ""
    m_hab = re.search(r"^\s*HABLADO\s*:\s*([\s\S]+)$", solucion, re.MULTILINE | re.IGNORECASE)
    if m_hab:
        hablado = " ".join(m_hab.group(1).split())
        solucion = solucion[:m_hab.start()].rstrip()
    # Por si el modelo ignoró la línea: se arma con la sección Resultado.
    if not hablado:
        res = _resultado_hablado(solucion)
        hablado = (f"Lo resolví: {res}." if res else
                   "Lo resolví y te dejé el desarrollo paso a paso en el chat.")

    # La solución completa va al chat TAL CUAL: ahí se renderiza el markdown y
    # las fórmulas. Es lo que el usuario quiere ver.
    if player:
        try:
            # add_solution_message deja un hueco arriba del desarrollo para la
            # explicación que VIERNES dice a continuación, así queda todo en un
            # solo bloque y en el orden natural: primero el qué, después la
            # cuenta. Si la UI es vieja, cae en el mensaje normal.
            if hasattr(player, "add_solution_message"):
                player.add_solution_message(solucion)
            else:
                player.add_chat_message(solucion, "asistente")
        except Exception:
            pass
        # main.py la recoge de acá para guardarla en el historial de la
        # conversación (add_chat_message solo pinta, no persiste).
        try:
            player._ultima_solucion = solucion
        except Exception:
            pass

    return (
        "[ESCRITO_OK] El desarrollo paso a paso YA está escrito en el chat con las "
        "fórmulas bien formateadas: el usuario lo está viendo. No lo repitas por "
        "escrito ni vuelvas a llamar a esta herramienta.\n\n"
        "AHORA HABLA. Lo que digas se escribe ARRIBA del desarrollo, en el mismo "
        "bloque: es la entrada al ejercicio, no un cierre. Así que empieza DIRECTO "
        "con la explicación, sin preámbulos ('listo', 'ahí lo tienes', 'perfecto'). "
        "Usa esto como guion (puedes decirlo con tus palabras y tu tono, sin alargarlo):\n"
        f"«{hablado}»\n\n"
        "Reglas al decirlo: 2 a 4 frases, nada más. NO dictes el desarrollo entero ni "
        "enumeres los pasos uno por uno. NUNCA pronuncies notación ni comandos de LaTeX "
        "('frac', 'sqrt', 'dólar', 'barra', 'llave', 'asterisco'): dilo en palabras "
        "normales, como se lo explicarías a alguien de frente. Puedes cerrar remitiéndolo "
        "al chat («el desarrollo completo lo tienes ahí»)."
    )
