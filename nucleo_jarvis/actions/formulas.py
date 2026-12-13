# -*- coding: utf-8 -*-
"""formulas.py — Convierte fórmulas científicas a texto legible.

Por qué existe: cuando se le pide un documento sobre química, física o
matemáticas, el modelo escribe las fórmulas en LaTeX porque es la notación
estándar. El problema es que en la diapositiva salía el código crudo:

    $6CO_2 + 6H_2O + Luz \\to C_6H_{12}O_6 + 6O_2$

en vez de la ecuación de la fotosíntesis. Los símbolos `$`, `_`, `{}` y `\\to`
no significan nada para quien lee la presentación.

Aquí se traduce a caracteres Unicode reales (₂, →, ⇌, Δ, ±, ≤) y, cuando el
motor lo permite, a etiquetas de subíndice y superíndice. Con eso:

    6CO₂ + 6H₂O + Luz → C₆H₁₂O₆ + 6O₂

Dos modos de salida:
  - `formato="markup"`: usa <sub>/<super>, que ReportLab entiende en sus
    Paragraph. Es lo que se usa en PDF y presentaciones, y da la tipografía
    correcta (subíndice de verdad, no un carácter aproximado).
  - `formato="unicode"`: solo caracteres, sin etiquetas. Para Word, Excel y
    texto plano, donde no hay marcado que interpretar.
"""

from __future__ import annotations

import re

# ── Símbolos LaTeX -> Unicode ──────────────────────────────────────────────
# Solo los que aparecen de verdad en documentos de ciencias y matemáticas de
# nivel divulgativo, que es lo que genera el modelo.
_SIMBOLOS = {
    # Flechas de reacción: imprescindibles en química.
    r"\rightarrow": "→", r"\to": "→", r"\longrightarrow": "⟶",
    r"\Rightarrow": "⇒", r"\implies": "⇒",
    r"\leftarrow": "←", r"\gets": "←", r"\Leftarrow": "⇐",
    r"\leftrightarrow": "↔", r"\Leftrightarrow": "⇔", r"\iff": "⇔",
    # Equilibrio químico. Se usa "⇄" (U+21C4) y no "⇌" (U+21CC): son casi
    # idénticos a la vista, pero el segundo falta en Segoe UI, Calibri, Arial y
    # el resto de fuentes normales de Windows, así que se dibujaba como un
    # cuadrado negro. Solo lo tienen Cambria y Segoe UI Symbol.
    r"\rightleftharpoons": "⇄", r"\rightleftarrows": "⇄",
    r"\leftrightharpoons": "⇄", r"\equilibrium": "⇄",
    r"\uparrow": "↑", r"\downarrow": "↓", r"\mapsto": "↦",
    # Operadores y relaciones.
    r"\times": "×", r"\cdot": "·", r"\div": "÷", r"\pm": "±", r"\mp": "∓",
    r"\leq": "≤", r"\le": "≤", r"\geq": "≥", r"\ge": "≥",
    r"\neq": "≠", r"\ne": "≠", r"\approx": "≈", r"\equiv": "≡",
    r"\sim": "∼", r"\propto": "∝", r"\ll": "≪", r"\gg": "≫",
    # Cálculo y conjuntos.
    r"\infty": "∞", r"\partial": "∂", r"\nabla": "∇",
    r"\sum": "∑", r"\prod": "∏", r"\int": "∫", r"\oint": "∮",
    r"\sqrt": "√", r"\angle": "∠", r"\perp": "⊥", r"\parallel": "∥",
    r"\in": "∈", r"\notin": "∉", r"\subset": "⊂", r"\subseteq": "⊆",
    r"\supset": "⊃", r"\cup": "∪", r"\cap": "∩", r"\emptyset": "∅",
    r"\forall": "∀", r"\exists": "∃", r"\therefore": "∴", r"\because": "∵",
    # Griegas minúsculas.
    r"\alpha": "α", r"\beta": "β", r"\gamma": "γ", r"\delta": "δ",
    r"\epsilon": "ε", r"\varepsilon": "ε", r"\zeta": "ζ", r"\eta": "η",
    r"\theta": "θ", r"\iota": "ι", r"\kappa": "κ", r"\lambda": "λ",
    r"\mu": "μ", r"\nu": "ν", r"\xi": "ξ", r"\pi": "π", r"\rho": "ρ",
    r"\sigma": "σ", r"\tau": "τ", r"\upsilon": "υ", r"\phi": "φ",
    r"\varphi": "φ", r"\chi": "χ", r"\psi": "ψ", r"\omega": "ω",
    # Griegas mayúsculas.
    r"\Gamma": "Γ", r"\Delta": "Δ", r"\Theta": "Θ", r"\Lambda": "Λ",
    r"\Xi": "Ξ", r"\Pi": "Π", r"\Sigma": "Σ", r"\Phi": "Φ",
    r"\Psi": "Ψ", r"\Omega": "Ω",
    # Grados, unidades y espacios.
    r"\degree": "°", r"\circ": "°", r"\prime": "′", r"\ldots": "…",
    r"\dots": "…", r"\cdots": "⋯",
    r"\quad": "  ", r"\qquad": "    ", r"\,": " ", r"\;": " ", r"\:": " ",
    r"\!": "", r"\ ": " ",
}

# Dígitos y signos como subíndice / superíndice en Unicode.
# Solo cifras y signos. Las letras se dejan aparte a propósito: Unicode no tiene
# subíndice para todo el alfabeto (falta la 'f', por ejemplo), así que 'v_f - v_i'
# saldría medio convertido, "v_f - vᵢ", que se lee peor que dejar los dos igual.
_SUB = {"0": "₀", "1": "₁", "2": "₂", "3": "₃", "4": "₄", "5": "₅",
        "6": "₆", "7": "₇", "8": "₈", "9": "₉",
        "+": "₊", "-": "₋", "=": "₌", "(": "₍", ")": "₎"}

_SUP = {"0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴", "5": "⁵",
        "6": "⁶", "7": "⁷", "8": "⁸", "9": "⁹",
        "+": "⁺", "-": "⁻", "=": "⁼", "(": "⁽", ")": "⁾"}


def _a_unicode(texto: str, tabla: dict) -> str | None:
    """Pasa 'texto' a subíndice o superíndice. None si algún carácter no se puede.

    Se exige que TODOS los caracteres tengan equivalente: media palabra en
    subíndice y media normal se lee peor que dejarla entera como está.
    """
    salida = []
    for ch in texto:
        equiv = tabla.get(ch)
        if equiv is None:
            return None
        salida.append(equiv)
    return "".join(salida)


def _escapar(t: str) -> str:
    """Escapa lo que ReportLab interpretaría como etiqueta."""
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _indices(texto: str, formato: str) -> str:
    """Convierte los _sub y ^sup de LaTeX.

    Acepta las dos formas que usa el modelo: con llaves (`H_{2}O`, `x^{2n}`) y
    sin ellas para un solo carácter (`H_2O`, `x^2`).
    """
    def reemplazo(m: re.Match) -> str:
        marca = m.group(1)          # _ o ^
        cuerpo = m.group(2) or m.group(3) or ""
        es_sub = marca == "_"
        if formato == "markup":
            etiqueta = "sub" if es_sub else "super"
            return f"<{etiqueta}>{_escapar(cuerpo)}</{etiqueta}>"
        uni = _a_unicode(cuerpo, _SUB if es_sub else _SUP)
        if uni is not None:
            return uni
        # Sin equivalente Unicode se conserva la notación, que al menos se
        # entiende: 'x^(n+1)' es legible, 'xn+1' sería incorrecto. Con un solo
        # carácter no hacen falta paréntesis: 'v_f' se lee mejor que 'v_(f)'.
        return f"{marca}{cuerpo}" if len(cuerpo) == 1 else f"{marca}({cuerpo})"

    return re.sub(r"([_^])(?:\{([^{}]*)\}|(\w))", reemplazo, texto)


def _fracciones(texto: str) -> str:
    r"""Pasa \frac{a}{b} a a/b, con paréntesis solo si hacen falta.

    No se intenta dibujar la fracción apilada: en una diapositiva a una línea de
    alto no cabe, y 'a/b' se lee sin problema.
    """
    def reemplazo(m: re.Match) -> str:
        num, den = m.group(1).strip(), m.group(2).strip()
        # Paréntesis si el término es compuesto, para no cambiar el significado:
        # \frac{a+b}{2} es (a+b)/2, no a+b/2.
        if re.search(r"[+\-\s]", num) and len(num) > 1:
            num = f"({num})"
        if re.search(r"[+\-\s]", den) and len(den) > 1:
            den = f"({den})"
        return f"{num}/{den}"

    # Varias pasadas por si hay fracciones anidadas.
    for _ in range(3):
        nuevo = re.sub(r"\\d?frac\{([^{}]*)\}\{([^{}]*)\}", reemplazo, texto)
        if nuevo == texto:
            break
        texto = nuevo
    return texto


def _raices(texto: str) -> str:
    r"""\sqrt{x} -> √(x), y \sqrt[3]{x} -> ∛(x) cuando existe el símbolo."""
    indices = {"2": "√", "3": "∛", "4": "∜"}

    def con_indice(m: re.Match) -> str:
        simbolo = indices.get(m.group(1).strip(), None)
        cuerpo = m.group(2).strip()
        if simbolo:
            return f"{simbolo}({cuerpo})"
        return f"({cuerpo})^(1/{m.group(1).strip()})"

    texto = re.sub(r"\\sqrt\[([^\]]+)\]\{([^{}]*)\}", con_indice, texto)
    return re.sub(r"\\sqrt\{([^{}]*)\}", lambda m: f"√({m.group(1).strip()})", texto)


def _limpiar_comandos(texto: str) -> str:
    r"""Quita los comandos LaTeX que solo dan formato y no aportan significado.

    \text{...}, \mathrm{...}, \mathbf{...} envuelven contenido que ya se ve bien
    tal cual, así que se deja solo el contenido. Los \begin/\end de entornos y
    los \left \right se eliminan porque sin motor LaTeX no hacen nada.
    """
    # Comandos con un argumento entre llaves: se conserva el argumento.
    for cmd in ("text", "mathrm", "mathbf", "mathit", "mathsf", "mathtt",
                "textbf", "textit", "operatorname", "bm", "boldsymbol"):
        for _ in range(3):
            nuevo = re.sub(r"\\" + cmd + r"\{([^{}]*)\}", r"\1", texto)
            if nuevo == texto:
                break
            texto = nuevo
    # \left( \right] -> ( ]
    # El \b del final es imprescindible: sin él, \rightleftharpoons perdía su
    # prefijo "\right" y quedaba el texto suelto "leftharpoons".
    texto = re.sub(r"\\(left|right|big|Big|bigg|Bigg)\b\s*", "", texto)
    # Entornos sin motor LaTeX: se quitan las marcas y se respetan los saltos.
    texto = re.sub(r"\\(begin|end)\{[^{}]*\}", "", texto)
    texto = texto.replace(r"\\", "\n")
    return texto


def _simbolos(texto: str) -> str:
    r"""Sustituye los comandos de símbolo por su carácter Unicode.

    Se ordenan de más largo a más corto porque unos son prefijo de otros: si se
    tradujera `\le` antes que `\leq`, quedaría "≤q".

    En LaTeX el espacio tras un comando alfabético es solo un separador, no parte
    del texto. Pero no se puede quitar siempre:

      - `\Delta S` es una magnitud: "ΔS" junto, porque el espacio solo estaba
        para cerrar el nombre del comando.
      - `A \to B` es una relación entre dos términos: "A → B" necesita los
        espacios, o quedaría "A →B".

    La regla es el tipo de símbolo. Las letras (griegas) se pegan a lo que sigue;
    los operadores y las flechas conservan su espacio.
    """
    for cmd in sorted(_SIMBOLOS, key=len, reverse=True):
        if cmd not in texto:
            continue
        simbolo = _SIMBOLOS[cmd]
        if not cmd[-1].isalpha():
            texto = texto.replace(cmd, simbolo)
            continue
        # \b para que \pi no se coma el principio de \pion.
        patron = re.escape(cmd) + r"\b"
        if simbolo.isalpha():
            # Griega: absorbe el espacio que la separa del término siguiente.
            texto = re.sub(patron + r"[ \t]+(?=[A-Za-z0-9])", simbolo, texto)
        texto = re.sub(patron, simbolo, texto)
    return texto


def convertir(texto: str, formato: str = "unicode") -> str:
    """Traduce las fórmulas de 'texto' a algo legible.

    'formato':
      - "markup":  subíndices con <sub>/<super> (ReportLab: PDF, presentaciones).
      - "unicode": solo caracteres (Word, Excel, TXT y cualquier campo plano).

    Convierte tanto las fórmulas delimitadas ($...$, \\(...\\), $$...$$) como la
    notación suelta que el modelo escribe sin delimitar, del tipo "H_2O" o "m^2"
    en medio de una frase.
    """
    if not texto or ("_" not in texto and "^" not in texto
                     and "\\" not in texto and "$" not in texto):
        return texto

    def procesar(cuerpo: str) -> str:
        cuerpo = _limpiar_comandos(cuerpo)
        cuerpo = _fracciones(cuerpo)
        cuerpo = _raices(cuerpo)
        cuerpo = _simbolos(cuerpo)
        cuerpo = _indices(cuerpo, formato)
        # Cualquier comando que haya quedado sin traducir: fuera la barra, que
        # se vea la palabra en vez de '\algo'.
        cuerpo = re.sub(r"\\([A-Za-z]+)", r"\1", cuerpo)
        return cuerpo.strip()

    # 1) Bloques delimitados. Se quitan los delimitadores, que no se leen.
    #    $$...$$ primero, o el patrón de $...$ partiría el bloque en dos.
    texto = re.sub(r"\$\$(.+?)\$\$", lambda m: procesar(m.group(1)),
                   texto, flags=re.DOTALL)
    texto = re.sub(r"\\\[(.+?)\\\]", lambda m: procesar(m.group(1)),
                   texto, flags=re.DOTALL)
    texto = re.sub(r"\\\((.+?)\\\)", lambda m: procesar(m.group(1)), texto)
    # $...$ de una línea. Se exige que no empiece por espacio ni dígito para no
    # tocar precios: "$5 y $10" no es una fórmula.
    texto = re.sub(r"\$(?!\s)([^$\n]{1,300}?)(?<!\s)\$",
                   lambda m: procesar(m.group(1)), texto)

    # 2) Notación suelta, fuera de delimitadores. Pasa en dos situaciones: el
    #    modelo escribe "CO_2" o "km^2" en prosa sin marcarlo como fórmula, y
    #    quien llama puede pasarnos el cuerpo de una fórmula ya sin los '$'
    #    (así lo hace document_creator, que los quita antes para escaparlos por
    #    separado). Se aplica el mismo tratamiento completo que dentro de un
    #    bloque: antes solo se hacían los índices y los \frac quedaban crudos.
    texto = _limpiar_comandos(texto)
    texto = _fracciones(texto)
    texto = _raices(texto)
    texto = _simbolos(texto)
    texto = _indices(texto, formato)
    # Comandos que hayan quedado sin traducir: se quita la barra para que se lea
    # la palabra en vez de '\algo'.
    return re.sub(r"\\([A-Za-z]+)", r"\1", texto)


def a_unicode(texto: str) -> str:
    """Atajo para el formato plano."""
    return convertir(texto, "unicode")


def a_markup(texto: str) -> str:
    """Atajo para el formato de ReportLab."""
    return convertir(texto, "markup")
