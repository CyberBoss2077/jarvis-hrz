# -*- coding: utf-8 -*-
"""pdf_fonts.py — Fuentes con cobertura Unicode para los PDF de ReportLab.

Por qué existe: las 14 fuentes base de PDF (Helvetica, Times, Courier) usan la
codificación WinAnsi, que solo tiene 256 caracteres. Todo lo que no entra ahí se
dibuja como un cuadrado negro. En un documento de ciencias eso significa que
"H₂O" salía "H■O", y el título de la presentación quedaba con el cuadrado en
medio del nombre.

Los subíndices son el caso más visible: WinAnsi tiene ² y ³ (superíndices, por
herencia de los teclados) pero NINGÚN subíndice. De ahí que "m²" se viera bien y
"H₂O" no.

Solución: registrar una fuente TrueType del sistema que sí los tenga. Se busca
por orden de preferencia, comprobando la cobertura real de glifos en vez de
confiar en el nombre. Si no hay ninguna utilizable, se avisa a quien llama para
que use caracteres ASCII y el documento salga legible igualmente.
"""

from __future__ import annotations

import os
from pathlib import Path

def _simbolos_necesarios() -> str:
    """Todos los caracteres no-ASCII que puede producir el conversor de fórmulas.

    Se lee del propio módulo en vez de mantener una lista a mano: así, si mañana
    se añade un símbolo nuevo al conversor, la comprobación de la fuente lo tiene
    en cuenta sola y no aparece un cuadrado por sorpresa.
    """
    base = set("áéíóúüñÁÉÍÓÚÜÑ¿¡€ºª—…“”‘’·")
    try:
        from actions.formulas import _SIMBOLOS, _SUB, _SUP
        for v in _SIMBOLOS.values():
            base |= set(v)
        base |= set(_SUB.values()) | set(_SUP.values())
    except Exception:
        # Reserva mínima: los subíndices son lo que de verdad falla en WinAnsi.
        base |= set("₀₁₂₃₄₅₆₇₈₉⁰¹²³⁴⁵⁶⁷⁸⁹→ΔΩαπμ≥≤≈≠±×÷√∞∑∫°")
    return "".join(sorted(c for c in base if ord(c) > 127))


# Candidatas por orden de preferencia.
#
# Cambria va PRIMERA aunque Segoe UI sea más moderna: comprobando los cmap
# reales, Segoe UI le faltan 27 de los símbolos que usa el conversor (⇄ ⇒ ∈ ∪ ⊂
# ⟶ y otros de teoría de conjuntos y lógica), mientras Cambria los tiene todos.
# En un documento de ciencias eso es la diferencia entre la fórmula y un cuadrado.
#
# Cada entrada: (nombre a registrar, archivos regular/negrita/cursiva/negrita-cursiva)
_CANDIDATAS = [
    ("JarvisSans", "cambria.ttc", "cambriab.ttf", "cambriai.ttf", "cambriaz.ttf"),
    ("JarvisSans", "DejaVuSans.ttf", "DejaVuSans-Bold.ttf",
     "DejaVuSans-Oblique.ttf", "DejaVuSans-BoldOblique.ttf"),
    ("JarvisSans", "arialuni.ttf", None, None, None),
    ("JarvisSans", "seguisym.ttf", None, None, None),
    # Estas tres no cubren todo, pero sí los subíndices, que es el fallo grave.
    # Se aceptan con cobertura parcial antes que caer a Helvetica.
    ("JarvisSans", "segoeui.ttf", "segoeuib.ttf", "segoeuii.ttf", "segoeuiz.ttf"),
    ("JarvisSans", "calibri.ttf", "calibrib.ttf", "calibrii.ttf", "calibriz.ttf"),
    ("JarvisSans", "tahoma.ttf", "tahomabd.ttf", None, None),
]

# Resultado del registro, calculado una sola vez.
#   None  -> todavía no se ha intentado
#   dict  -> {"regular": ..., "bold": ..., "italic": ..., "bolditalic": ...}
#   False -> se intentó y no hay fuente Unicode disponible
_CACHE: dict | None | bool = None


def _dirs_fuentes() -> list[Path]:
    """Carpetas donde buscar TrueType, del sistema y del usuario."""
    rutas = []
    win = os.environ.get("WINDIR")
    if win:
        rutas.append(Path(win) / "Fonts")
    local = os.environ.get("LOCALAPPDATA")
    if local:
        # Windows 10+ permite instalar fuentes solo para el usuario actual.
        rutas.append(Path(local) / "Microsoft" / "Windows" / "Fonts")
    # Empaquetado: fuentes que se distribuyan con la app.
    rutas.append(Path(__file__).resolve().parent.parent / "assets" / "fonts")
    return [r for r in rutas if r.is_dir()]


def _localizar(archivo: str) -> Path | None:
    for carpeta in _dirs_fuentes():
        ruta = carpeta / archivo
        if ruta.is_file():
            return ruta
    return None


def _glifos(ruta: Path) -> set[int] | None:
    """Puntos de código que la fuente puede dibujar de verdad.

    Se lee el cmap. Fiarse del nombre no sirve: Arial parece una fuente completa
    y no tiene NI UN subíndice, que era justo el problema.
    """
    try:
        from fontTools.ttLib import TTFont as _FT
    except Exception:
        return None      # sin fontTools no se puede comprobar

    try:
        tt = _FT(str(ruta), fontNumber=0, lazy=True)
        soportados: set[int] = set()
        for tabla in tt["cmap"].tables:
            soportados |= set(tabla.cmap.keys())
        tt.close()
        return soportados
    except Exception:
        return None


def _faltantes(ruta: Path) -> str:
    """Qué símbolos necesarios NO tiene la fuente. Cadena vacía = cobertura total."""
    soportados = _glifos(ruta)
    if soportados is None:
        return ""        # no se pudo verificar: se acepta
    return "".join(c for c in _simbolos_necesarios() if ord(c) not in soportados)


def registrar() -> dict | None:
    """Registra una fuente Unicode en ReportLab. Devuelve sus nombres, o None.

    El diccionario trae las cuatro variantes ('regular', 'bold', 'italic',
    'bolditalic') ya listas para pasar a fontName. Si la fuente elegida no tiene
    cursiva propia, se repite la regular: mejor recto que un cuadrado.

    Se ejecuta una sola vez por proceso; las siguientes llamadas devuelven el
    resultado guardado.
    """
    global _CACHE
    if _CACHE is not None:
        return _CACHE or None

    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.fonts import addMapping
    except Exception as e:
        print(f"[FUENTES] ReportLab no disponible: {e}")
        _CACHE = False
        return None

    # Dos pasadas. En la primera solo se acepta una fuente con TODOS los glifos;
    # en la segunda se admite la mejor disponible, aunque le falte algo raro.
    # Con una sola pasada permisiva se cogía Segoe UI (le faltan 27 símbolos) y
    # con una sola estricta, un equipo sin Cambria se quedaba sin subíndices.
    for exigente in (True, False):
        elegida = _intentar(_CANDIDATAS, exigente, pdfmetrics, TTFont, addMapping)
        if elegida:
            _CACHE = elegida
            return elegida

    print("[FUENTES] Sin fuente Unicode: los subíndices irán en texto plano.")
    _CACHE = False
    return None


def _intentar(candidatas, exigente, pdfmetrics, TTFont, addMapping) -> dict | None:
    """Prueba las candidatas en orden y registra la primera que sirva."""
    for base, reg, negrita, cursiva, negrita_cursiva in candidatas:
        ruta_reg = _localizar(reg)
        if ruta_reg is None:
            continue
        faltan = _faltantes(ruta_reg)
        if faltan and exigente:
            continue

        try:
            nombres = {"regular": base}
            pdfmetrics.registerFont(TTFont(base, str(ruta_reg)))

            # Variantes: cada una es una fuente aparte en PDF. Si falta el
            # archivo, se apunta a la regular para no dejar huecos.
            for clave, archivo, sufijo in (
                ("bold", negrita, "-Bold"),
                ("italic", cursiva, "-Italic"),
                ("bolditalic", negrita_cursiva, "-BoldItalic"),
            ):
                ruta = _localizar(archivo) if archivo else None
                if ruta is None:
                    nombres[clave] = base
                    continue
                nombre = base + sufijo
                pdfmetrics.registerFont(TTFont(nombre, str(ruta)))
                nombres[clave] = nombre

            # addMapping enseña a ReportLab qué archivo usar cuando en un
            # Paragraph aparece <b> o <i>. Sin esto, las negritas del markdown se
            # dibujarían con la fuente regular y se perdería el énfasis.
            addMapping(base, 0, 0, nombres["regular"])
            addMapping(base, 1, 0, nombres["bold"])
            addMapping(base, 0, 1, nombres["italic"])
            addMapping(base, 1, 1, nombres["bolditalic"])

            if faltan:
                print(f"[FUENTES] Usando {ruta_reg.name}; sin glifo para: {faltan}")
            else:
                print(f"[FUENTES] Usando {ruta_reg.name} (Unicode completo).")
            nombres["faltan"] = faltan
            return nombres
        except Exception as e:
            print(f"[FUENTES] No pude registrar {reg}: {e}")
            continue
    return None


def disponible() -> bool:
    """¿Se pueden dibujar subíndices y símbolos científicos?"""
    return bool(registrar())


def familia() -> dict:
    """Nombres de fuente a usar, con Helvetica de reserva.

    Así quien llama no tiene que comprobar si hay Unicode: pide 'regular' o
    'bold' y recibe algo que siempre funciona.
    """
    nombres = registrar()
    if nombres:
        return {k: v for k, v in nombres.items() if k != "faltan"}
    return {
        "regular": "Helvetica",
        "bold": "Helvetica-Bold",
        "italic": "Helvetica-Oblique",
        "bolditalic": "Helvetica-BoldOblique",
    }


def sin_glifo() -> str:
    """Símbolos que la fuente elegida NO puede dibujar.

    Sirve para sustituirlos por un equivalente ASCII antes de escribirlos: es
    preferible leer "<=" que ver un cuadrado negro.
    """
    nombres = registrar()
    if not nombres:
        # Con las fuentes base falla todo lo no-ASCII.
        return _simbolos_necesarios()
    return nombres.get("faltan", "")


# Equivalente legible para cada símbolo, por si la fuente disponible no lo tiene.
# Se prefiere una aproximación entendible antes que un cuadrado negro: "<=" se
# lee, "■" no dice nada.
_RESPALDO = {
    "→": "->", "⟶": "-->", "←": "<-", "↔": "<->", "↦": "|->",
    "⇒": "=>", "⇐": "<=", "⇔": "<=>", "⇄": "<->", "⇌": "<->",
    "↑": "^", "↓": "v",
    "≥": ">=", "≤": "<=", "≠": "!=", "≈": "~", "≡": "=", "∼": "~",
    "≪": "<<", "≫": ">>", "∝": "prop. a",
    "±": "+/-", "∓": "-/+", "×": "x", "÷": "/", "·": ".",
    "√": "raiz", "∛": "raiz cub.", "∞": "infinito",
    "∑": "suma", "∏": "prod.", "∫": "integral", "∮": "integral",
    "∂": "d", "∇": "grad", "∠": "angulo", "⊥": "perp.", "∥": "paralelo",
    "∈": "en", "∉": "no en", "⊂": "subconj.", "⊆": "subconj.",
    "⊃": "contiene", "∪": "union", "∩": "interseccion", "∅": "vacio",
    "∀": "para todo", "∃": "existe", "∴": "por tanto", "∵": "porque",
    "…": "...", "⋯": "...", "′": "'", "°": " grados",
    # Subíndices y superíndices: se vuelve a la notación con marca, que es
    # justamente de donde venían. Peor que el glifo, pero correcto.
    "₀": "_0", "₁": "_1", "₂": "_2", "₃": "_3", "₄": "_4",
    "₅": "_5", "₆": "_6", "₇": "_7", "₈": "_8", "₉": "_9",
    "₊": "_+", "₋": "_-", "₌": "_=", "₍": "_(", "₎": "_)",
    "⁰": "^0", "¹": "^1", "²": "^2", "³": "^3", "⁴": "^4",
    "⁵": "^5", "⁶": "^6", "⁷": "^7", "⁸": "^8", "⁹": "^9",
    "⁺": "^+", "⁻": "^-", "⁼": "^=", "⁽": "^(", "⁾": "^)",
    # Griegas: se escriben con su nombre, como se leen en voz alta.
    "α": "alfa", "β": "beta", "γ": "gamma", "δ": "delta", "ε": "epsilon",
    "ζ": "zeta", "η": "eta", "θ": "theta", "ι": "iota", "κ": "kappa",
    "λ": "lambda", "μ": "mu", "ν": "nu", "ξ": "xi", "π": "pi", "ρ": "rho",
    "σ": "sigma", "τ": "tau", "υ": "upsilon", "φ": "phi", "χ": "chi",
    "ψ": "psi", "ω": "omega",
    "Γ": "Gamma", "Δ": "Delta", "Θ": "Theta", "Λ": "Lambda", "Ξ": "Xi",
    "Π": "Pi", "Σ": "Sigma", "Φ": "Phi", "Ψ": "Psi", "Ω": "Omega",
}


def asegurar_legible(texto: str) -> str:
    """Cambia los símbolos que la fuente no puede dibujar por texto normal.

    Es la red de seguridad para equipos donde no haya ninguna fuente con
    cobertura completa: en vez de cuadrados negros, el lector ve "N_2 + 3H_2 <->
    2NH_3", que se entiende.

    Si la fuente lo cubre todo (el caso normal en Windows, con Cambria), no toca
    nada y devuelve el texto tal cual.
    """
    if not texto:
        return texto
    faltan = sin_glifo()
    if not faltan:
        return texto
    for ch in faltan:
        if ch in texto:
            texto = texto.replace(ch, _RESPALDO.get(ch, "?"))
    return texto
