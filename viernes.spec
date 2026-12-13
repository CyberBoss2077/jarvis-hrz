# -*- mode: python ; coding: utf-8 -*-
"""viernes.spec — Empaquetado de VIERNES con PyInstaller.

    pyinstaller viernes.spec --noconfirm        (en Windows)

QUE METE Y QUE NO, Y POR QUE
----------------------------
El ejecutable lleva SOLO el runtime de Python y las librerias de terceros.
`motor/`, `memoria/` y `nucleo_jarvis/` se quedan FUERA a proposito y viajan
como carpetas normales al lado del .exe. No es un descuido: es el diseño que
ya tenia la version 4.0.2, y hay dos motivos.

  1. `motor/puente_v3.py` carga las herramientas en caliente con
     `importlib.import_module("actions.<nombre>")`. PyInstaller analiza imports
     estaticos; esos no los ve, y al empaquetarlos faltarian la mitad.
  2. Teniendo el codigo en disco se edita un .py y se reabre el .exe. Metido
     dentro, cualquier cambio obliga a reconstruir un GB.

Como las carpetas de la app no se analizan, sus dependencias de terceros hay
que nombrarlas a mano en `hiddenimports`: es la lista de requirements.txt.
"""
from PyInstaller.utils.hooks import collect_submodules

APP = "VIERNES"

# Las mismas de requirements.txt. Si añades una alli, añadela aqui.
TERCEROS = [
    "webview", "google.genai", "google.auth", "google_auth_oauthlib",
    "googleapiclient", "edge_tts", "sounddevice", "numpy", "scipy", "vosk",
    "mss", "cv2", "PIL", "pyautogui", "pygetwindow", "pyperclip", "psutil",
    "send2trash", "docx", "pptx", "openpyxl", "reportlab", "fontTools",
    "qrcode", "docx2pdf", "requests", "aiohttp", "cryptography", "ddgs",
    "duckduckgo_search", "youtube_transcript_api", "imageio_ffmpeg",
    "dateutil", "tzlocal", "playwright", "comtypes", "pycaw", "uiautomation",
]

ocultos = list(TERCEROS)
# Estos tres resuelven sus propios submodulos por nombre, asi que el analisis
# estatico se queda corto y hay que recogerlos enteros.
for paquete in ("google.genai", "googleapiclient", "comtypes"):
    try:
        ocultos += collect_submodules(paquete)
    except Exception:
        pass

a = Analysis(
    ["main.py"],
    pathex=["."],
    binaries=[],
    # Vacio: los datos (assets, telefono_web, vendor) van en las carpetas de la
    # app, al lado del .exe, no dentro.
    datas=[],
    hiddenimports=ocultos,
    hookspath=[],
    runtime_hooks=[],
    # El codigo de la app NO se empaqueta (ver cabecera).
    excludes=["motor", "memoria", "nucleo_jarvis", "tkinter", "matplotlib", "pytest"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP,
    debug=False,
    strip=False,
    upx=False,                 # UPX dispara falsos positivos de antivirus
    console=False,             # app de ventana: sin consola negra detras
    icon="nucleo_jarvis/assets/img/logo-IA.ico",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=APP,
)
