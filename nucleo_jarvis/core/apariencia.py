"""apariencia.py — Validación de las preferencias visuales que manda la interfaz.

Los colores de cada tema viven en assets/viernes_ds.js; aquí solo se decide qué
se puede guardar. El acento NO va aquí: es `sphere_theme` (nombre o #rrggbb).
"""
from __future__ import annotations

import base64
import binascii
import re

# El primero de cada lista es el defecto y no se guarda.
OPCIONES = {
    "tema": ("grafito", "clasico", "frio", "calido", "dracula", "cyber", "claro", "rosa"),
    "fuente": ("sistema", "tecnica", "serif", "bahnschrift", "georgia", "cascadia",
               "inter", "plex", "noto", "jetbrains", "nunito", "lora"),
    "texto": ("normal", "chico", "grande", "enorme"),
    "fondo": ("liso", "cuadricula", "puntos", "imagen"),
}
RANGOS = {"velo": (0, 95, 55), "desenfoque": (0, 24, 0)}   # mínimo, máximo, defecto
CLAVES_COLOR = ("fondo", "islas", "texto", "tarjetas", "menus", "bordes", "texto2", "ok", "aviso", "error")
_HEX = re.compile(r"^#[0-9a-f]{6}$")
_IMAGEN = re.compile(r"^data:image/(?:jpeg|png|webp);base64,([A-Za-z0-9+/]+={0,2})$")
MAX_IMAGEN = 6_000_000   # caracteres del data URL (~4.5 MB de imagen)


def hex_valido(v) -> str:
    """'#rrggbb' en minúsculas, o '' si no lo es."""
    v = str(v or "").strip().lower()
    return v if _HEX.match(v) else ""


def _colores(v, estricto: bool) -> dict:
    """{tema: {clave: #hex}}. Con `estricto`, cualquier cosa rara es un error; si no, se ignora."""
    out: dict = {}
    if not isinstance(v, dict):
        if estricto:
            raise ValueError("colores")
        return out
    for tema, mapa in v.items():
        if tema not in OPCIONES["tema"] or not isinstance(mapa, dict):
            if estricto:
                raise ValueError("colores")
            continue
        for clave, color in mapa.items():
            if clave in CLAVES_COLOR and hex_valido(color):
                out.setdefault(tema, {})[clave] = hex_valido(color)
            elif estricto:
                raise ValueError("colores")
    return out


def leer(guardadas) -> dict:
    """Preferencias completas: defecto para lo que falte o no valga."""
    g = guardadas if isinstance(guardadas, dict) else {}
    prefs = {k: (g.get(k) if g.get(k) in v else v[0]) for k, v in OPCIONES.items()}
    for k, (lo, hi, defecto) in RANGOS.items():
        n = g.get(k)
        prefs[k] = n if type(n) is int and lo <= n <= hi else defecto
    prefs["colores"] = _colores(g.get("colores"), False)
    return prefs


def combinar(guardadas, cambios) -> dict:
    """Lo que hay que guardar tras aplicar `cambios`. ValueError si algo no vale.

    `colores` reemplaza el mapa entero (así «Restaurar» puede quitar uno).
    """
    if not isinstance(cambios, dict) or not cambios:
        raise ValueError("sin cambios")
    nuevo = leer(guardadas)
    for k, v in cambios.items():
        if k in OPCIONES and v in OPCIONES[k]:
            nuevo[k] = v
        elif k in RANGOS and type(v) is int and RANGOS[k][0] <= v <= RANGOS[k][1]:
            nuevo[k] = v
        elif k == "colores":
            nuevo[k] = _colores(v, True)
        else:
            raise ValueError(k)
    base = leer({})
    return {k: v for k, v in nuevo.items() if v != base[k]}


def imagen_valida(data_url) -> bool:
    """data URL JPEG/PNG/WebP, con tamaño acotado y base64 que de verdad decodifica a una imagen."""
    if not isinstance(data_url, str) or len(data_url) > MAX_IMAGEN:
        return False
    m = _IMAGEN.match(data_url)
    if not m:
        return False
    try:
        crudo = base64.b64decode(m.group(1), validate=True)
    except (binascii.Error, ValueError):
        return False
    return crudo.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")) or (crudo[:4] == b"RIFF" and crudo[8:12] == b"WEBP")


if __name__ == "__main__":
    assert leer(None)["tema"] == "grafito" and leer({"tema": "x", "velo": 999})["velo"] == 55
    assert leer({"tema": "claro", "fuente": "serif"})["fuente"] == "serif"
    assert combinar({}, {"tema": "claro"}) == {"tema": "claro"}
    assert combinar({"tema": "claro"}, {"tema": "grafito"}) == {}
    c = combinar({}, {"colores": {"claro": {"fondo": "#ABCDEF"}}})
    assert c == {"colores": {"claro": {"fondo": "#abcdef"}}}
    assert combinar(c, {"colores": {}}) == {}
    for malo in ({}, {"tema": "x"}, {"otra": 1}, {"velo": "5"}, {"velo": True},
                 {"colores": {"claro": {"fondo": "red;}"}}}, {"colores": {"nope": {}}}):
        try:
            combinar({}, malo)
        except ValueError:
            continue
        raise AssertionError(malo)
    png = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n123").decode()
    assert imagen_valida(png)
    assert not imagen_valida("data:image/svg+xml;base64,PHN2Zz4=")
    assert not imagen_valida("data:image/png;base64,aG9sYQ==")
    assert not imagen_valida("https://x/y.png")
    assert hex_valido(" #FF00aa ") == "#ff00aa" and not hex_valido("#fff")
    print("ok")
