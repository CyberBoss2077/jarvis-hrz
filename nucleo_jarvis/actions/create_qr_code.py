# -*- coding: utf-8 -*-
"""create_qr_code.py — Códigos QR listos para imprimir y escanear.

Qué se cuida aquí, porque un QR mal generado no escanea:

- Corrección de errores ALTA (nivel H, 30%): el código sigue leyéndose aunque
  esté algo sucio, arrugado o mal impreso. El nivel L de antes se rompía con
  cualquier defecto.
- Zona de silencio de 4 módulos, que es lo que exige la norma ISO/IEC 18004. Sin
  ese margen blanco alrededor, muchos lectores no encuentran el código.
- Tamaño en píxeles suficiente para imprimir sin pixelar.
- Versión automática según la cantidad de datos, en vez de fijarla a 1: una URL
  larga no cabe en la versión 1 y antes fallaba.
- Contraste real. El QR se lee por diferencia de luminosidad, así que si se pide
  color se comprueba que sea lo bastante oscuro sobre el fondo.
"""

from __future__ import annotations

import os
import re

import qrcode
from qrcode.constants import ERROR_CORRECT_H, ERROR_CORRECT_L, ERROR_CORRECT_M, ERROR_CORRECT_Q

_NIVELES = {
    "l": ERROR_CORRECT_L, "bajo": ERROR_CORRECT_L,
    "m": ERROR_CORRECT_M, "medio": ERROR_CORRECT_M,
    "q": ERROR_CORRECT_Q, "alto": ERROR_CORRECT_Q,
    "h": ERROR_CORRECT_H, "maximo": ERROR_CORRECT_H, "máximo": ERROR_CORRECT_H,
}

# Zona de silencio mínima que pide la norma. Por debajo de 4 módulos, los
# lectores empiezan a fallar.
_BORDE_MINIMO = 4


def _resolver_destino(file_path: str, nombre_sugerido: str = "qrcode.png") -> str:
    """Convierte lo que pida el modelo en una ruta absoluta y escribible.

    Hace falta porque el modelo manda rutas al estilo Unix ('~/Desktop/qr.png')
    y Python NO expande la virgulilla solo: `open('~/Desktop/x.png')` busca
    literalmente una carpeta llamada "~" y falla con "No such file or directory".

    También cubre rutas vacías, carpetas en español ('Escritorio' cuando la real
    es 'Desktop'), carpetas que no existen y rutas sin extensión.
    """
    ruta = (file_path or "").strip().strip('"').strip("'")

    if not ruta:
        return os.path.join(_carpeta_por_defecto(), nombre_sugerido)

    ruta = os.path.expanduser(os.path.expandvars(ruta.replace("/", os.sep)))

    if not os.path.isabs(ruta):
        ruta = os.path.join(_carpeta_por_defecto(), ruta)

    ruta = _corregir_carpeta_idioma(ruta)

    if os.path.isdir(ruta) or ruta.endswith(os.sep):
        ruta = os.path.join(ruta, nombre_sugerido)

    if os.path.splitext(ruta)[1].lower() not in (".png", ".jpg", ".jpeg", ".webp"):
        ruta = os.path.splitext(ruta)[0] + ".png"

    carpeta = os.path.dirname(ruta)
    if carpeta:
        os.makedirs(carpeta, exist_ok=True)
    return ruta


def _carpeta_por_defecto() -> str:
    """Dónde dejar el QR si no se dice: Escritorio, y si no, Descargas o casa."""
    home = os.path.expanduser("~")
    for nombre in ("Desktop", "Escritorio", "Downloads", "Descargas"):
        candidata = os.path.join(home, nombre)
        if os.path.isdir(candidata):
            return candidata
    return home


def _corregir_carpeta_idioma(ruta: str) -> str:
    """Cambia Desktop<->Escritorio (y Downloads<->Descargas) si hace falta.

    Windows en español muestra "Escritorio" pero la carpeta real suele llamarse
    "Desktop". Si el modelo escribe la que no existe, se prueba la equivalente
    antes de crear una carpeta nueva y dejar el archivo donde nadie lo busca.
    """
    equivalentes = {
        "desktop": "Escritorio", "escritorio": "Desktop",
        "downloads": "Descargas", "descargas": "Downloads",
        "documents": "Documentos", "documentos": "Documents",
        "pictures": "Imágenes", "imágenes": "Pictures", "imagenes": "Pictures",
    }
    carpeta, archivo = os.path.split(ruta)
    if not carpeta or os.path.isdir(carpeta):
        return ruta
    padre, hoja = os.path.split(carpeta)
    alternativa = equivalentes.get(hoja.lower())
    if alternativa and padre and os.path.isdir(os.path.join(padre, alternativa)):
        return os.path.join(padre, alternativa, archivo)
    return ruta


def _normalizar_contenido(dato: str) -> str:
    """Prepara el contenido del QR.

    Si parece un dominio suelto ('jarvis-hrz.com'), se le pone https://. Sin
    esquema, al escanear con el móvil no se abre el navegador: se trata como
    texto plano y el usuario solo ve la cadena.
    """
    dato = (dato or "").strip()
    if not dato:
        return dato
    # Ya trae esquema o es otro tipo de contenido con prefijo (wifi:, mailto:,
    # tel:, geo:, BEGIN:VCARD...): se respeta tal cual.
    if re.match(r"^[A-Za-z][A-Za-z0-9+.\-]*:", dato) or dato.startswith("BEGIN:"):
        return dato
    # Dominio: algo.algo sin espacios, con TLD de al menos 2 letras.
    if re.match(r"^[\w\-.]+\.[A-Za-z]{2,}(?:[/?#].*)?$", dato):
        return "https://" + dato
    return dato


def _color_valido(color: str, por_defecto: str) -> str:
    """Acepta nombres y hex; descarta lo que no se entienda."""
    c = (color or "").strip().lower()
    if not c:
        return por_defecto
    nombres = {
        "negro": "black", "blanco": "white", "azul": "#1A3C6E",
        "rojo": "#B5342E", "verde": "#1B7F4B", "morado": "#5B2C8D",
        "naranja": "#D2691E", "gris": "#4B5563",
    }
    c = nombres.get(c, c)
    if re.match(r"^#?[0-9a-f]{6}$", c):
        return c if c.startswith("#") else "#" + c
    if re.match(r"^[a-z]+$", c):
        return c
    return por_defecto


def _luminosidad(color: str) -> float:
    """Luminancia aproximada 0..1. Sirve para comprobar el contraste."""
    basicos = {"black": 0.0, "white": 1.0, "red": 0.3, "blue": 0.2,
               "green": 0.35, "gray": 0.5, "grey": 0.5}
    c = (color or "").lower()
    if c in basicos:
        return basicos[c]
    m = re.match(r"^#([0-9a-f]{6})$", c)
    if not m:
        return 0.5
    h = m.group(1)
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def create_qr_code(parameters: dict, player=None) -> str:
    """Genera un código QR escaneable y lo guarda como imagen.

    Parámetros que acepta:
      url / text / data — el contenido. Una URL, un texto, un teléfono, una red
                          WiFi... Si es un dominio suelto se le añade https://.
      file_path         — dónde guardarlo. Por defecto, el Escritorio.
      size              — lado aproximado en píxeles (por defecto 900).
      error_correction  — l | m | q | h  (por defecto h, la más robusta).
      fill_color        — color del código (por defecto negro).
      back_color        — color del fondo (por defecto blanco).
    """
    dato = (parameters.get("url") or parameters.get("text")
            or parameters.get("data") or parameters.get("content") or "")
    dato = _normalizar_contenido(str(dato))
    if not dato:
        return (
            "Falta el contenido del código QR. Decime qué tiene que llevar: una "
            "dirección web, un texto, un teléfono..."
        )

    nivel = _NIVELES.get(str(parameters.get("error_correction", "h")).lower(),
                         ERROR_CORRECT_H)
    relleno = _color_valido(parameters.get("fill_color"), "black")
    fondo = _color_valido(parameters.get("back_color"), "white")

    # Un QR se lee por diferencia de luminosidad. Si el color pedido no contrasta
    # con el fondo, el lector no distingue los módulos: mejor negro sobre blanco
    # que un código bonito que no escanea.
    if abs(_luminosidad(relleno) - _luminosidad(fondo)) < 0.45:
        relleno, fondo = "black", "white"

    try:
        lado = int(parameters.get("size") or 900)
    except (TypeError, ValueError):
        lado = 900
    lado = max(200, min(lado, 4000))

    try:
        destino = _resolver_destino(parameters.get("file_path", ""))
    except Exception as e:
        return f"No pude preparar la carpeta de destino: {e}"

    try:
        # version=None + fit=True: la librería elige el tamaño de rejilla según
        # los datos. Fijarla en 1 hacía que una URL larga no cupiera y fallara.
        qr = qrcode.QRCode(
            version=None,
            error_correction=nivel,
            border=_BORDE_MINIMO,
            box_size=10,
        )
        qr.add_data(dato)
        qr.make(fit=True)

        # box_size ajustado al tamaño pedido: se calcula cuántos píxeles por
        # módulo hacen falta. Así el QR sale nítido a la medida deseada en vez de
        # reescalarse después, que es lo que lo deja borroso y difícil de leer.
        modulos = qr.modules_count + _BORDE_MINIMO * 2
        qr.box_size = max(4, round(lado / modulos))

        img = qr.make_image(fill_color=relleno, back_color=fondo)
        img.save(destino)
    except PermissionError:
        return (
            f"No tengo permiso para escribir en {destino}. Probá con otra "
            "carpeta, como el Escritorio."
        )
    except Exception as e:
        return f"Error al generar el código QR: {e}"

    real = qr.modules_count * qr.box_size + _BORDE_MINIMO * 2 * qr.box_size
    return (
        f"Código QR generado y guardado en: {destino}\n"
        f"Contenido: {dato}\n"
        f"{real}x{real} px, corrección de errores alta: escanea bien incluso "
        "impreso o algo dañado."
    )
