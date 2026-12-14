#!/usr/bin/env python3
"""main.py — Punto de entrada de VIERNES.

Arranca la aplicacion desde el codigo fuente, sin el ejecutable empaquetado:

    pip install -r requirements.txt
    python main.py

QUE HACE (Y QUE NO) ESTE ARCHIVO
--------------------------------
Casi nada, a proposito. Todo el cableado entre la interfaz y el motor (crear la
ventana, levantar el motor en su hilo, engancharle los callbacks, los atajos
globales y el vigilante de la ventana) ya vive en `motor/interfaz_v3.ejecutar()`.
Duplicarlo aqui habria creado dos arranques que se desincronizan al primer
cambio. Este archivo solo prepara el terreno y le cede el control.

POR QUE LA TABLA DE IDIOMAS ESTA AQUI
-------------------------------------
`nucleo_jarvis/ui/ui.py` ha pedido siempre los idiomas con `from main import
IDIOMAS_JARVIS`. Se reexportan desde `config/idiomas.py` para que esa via siga
funcionando tal cual. La tabla de verdad vive alli, no aqui: este archivo no se
incluye en la app empaquetada, y cuando faltaba, el desplegable de idiomas se
quedaba con dos opciones.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent

# `motor`, `memoria` y las demas carpetas del proyecto se importan por su nombre.
# Al lanzar `python main.py` la raiz ya entra en sys.path, pero no al hacer
# `python -m` ni al importarlo desde otro sitio, asi que se asegura aqui.
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

# `nucleo_jarvis/` es un arbol de paquetes aparte (`config`, `core`, `actions`,
# `ui`, `memory`, `agent`). Quien lo deja importable es `motor.legado.preparar()`,
# al que llama `ejecutar()`. Aqui solo se añade para poder leer la tabla de
# idiomas antes de arrancar.
_NUCLEO = RAIZ / "nucleo_jarvis"
if _NUCLEO.is_dir() and str(_NUCLEO) not in sys.path:
    sys.path.append(str(_NUCLEO))

# ---- Idiomas: reexportados para `from main import ...` (ver cabecera) ----
try:
    from config.idiomas import (                                   # type: ignore
        IDIOMAS_JARVIS, IDIOMA_DEFAULT, IDIOMA_AUTO, normalizar_idioma,
    )
except Exception:                      # pragma: no cover - solo si falta el arbol
    IDIOMAS_JARVIS, IDIOMA_DEFAULT, IDIOMA_AUTO = {"es-US": "español (México)"}, "es-US", "auto"

    def normalizar_idioma(code: str) -> str:
        return str(code or "").strip() or IDIOMA_DEFAULT


FALTA_ALGO = """
No puedo arrancar: falta una dependencia ({0}).

Instala todas con:

    pip install -r requirements.txt

Si ya lo hiciste, comprueba que estas usando el mismo Python:

    {1} -m pip install -r requirements.txt
"""


def comprobar_entorno() -> None:
    """Avisa de lo que falta ANTES de arrancar, con un mensaje util.

    Sin esto, faltar una libreria da un ImportError en medio del arranque, con
    una traza que no dice que hacer.
    """
    if sys.version_info < (3, 11):
        print(f"VIERNES necesita Python 3.11 o superior (tienes {sys.version.split()[0]}).")
        sys.exit(1)
    for carpeta in ("motor", "memoria", "nucleo_jarvis"):
        if not (RAIZ / carpeta).is_dir():
            print(f"Falta la carpeta '{carpeta}' junto a main.py. ¿Clonaste el repo entero?")
            sys.exit(1)
    if not (RAIZ / "config" / "llaves.json").is_file():
        # No es fatal: la app tiene pantalla para pedirla. Solo se avisa.
        print("[AVISO] No hay config/llaves.json. Copia config/llaves.example.json "
              "y pon tu clave de Gemini, o la app te la pedira al arrancar.")


def fijar_id_app() -> None:
    """Le da a VIERNES su propio ID en la barra de tareas de Windows.

    Sin esto, Windows agrupa la ventana bajo python.exe/pythonw.exe y muestra su icono.
    Debe ir antes de crear cualquier ventana.
    """
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("VIERNES.Asistente")
        except Exception:
            pass  # sin ID propio solo cambia el icono de la barra; no es fatal


def main() -> int:
    fijar_id_app()
    comprobar_entorno()
    try:
        from motor import interfaz_v3
    except ImportError as e:
        print(FALTA_ALGO.format(e.name or e, os.path.basename(sys.executable)))
        return 1
    try:
        interfaz_v3.ejecutar()      # crea la ventana, levanta el motor y bloquea
    except ImportError as e:
        print(FALTA_ALGO.format(e.name or e, os.path.basename(sys.executable)))
        return 1
    except KeyboardInterrupt:
        print("\n[VIERNES] Cerrado desde la consola.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
