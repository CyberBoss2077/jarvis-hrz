"""google_auth.py — Autenticación OAuth compartida para las herramientas de Google.

Existe para arreglar un bug que solo aparecía en la app EMPAQUETADA: la interfaz
guardaba `google_credentials.json` y los tokens en la carpeta escribible que
decide `config/paths.py` (junto al .exe, o %LOCALAPPDATA%\\JARVIS-HRZ si esa es
de solo lectura), pero `actions/gmail_control.py` y `actions/google_calendar.py`
los buscaban en `Path(__file__).parent.parent/config`, que en modo frozen apunta
DENTRO del bundle (`_internal/`). Resultado: configurabas Google correctamente y
VIERNES seguía respondiendo "No se encontro google_credentials.json en config/".
En desarrollo las dos rutas coinciden, así que el fallo era invisible.

Ahora las dos herramientas pasan por aquí:
  - La ruta se resuelve EN TIEMPO DE LLAMADA (no al importar), porque
    `config.paths.data_dir()` cachea su decisión y necesita que el bootstrap de
    main.py ya haya corrido.
  - Si el usuario dejó las credenciales en una ubicación antigua (dentro del
    bundle, junto al .exe o en el directorio de trabajo), se detectan y se
    migran a la carpeta canónica en lugar de fallar.
  - El token se escribe con TODOS sus nombres conocidos, de modo que Gmail y
    Calendar comparten la autorización igual que hace la interfaz.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

# Nombre del archivo de credenciales OAuth (el que descarga el usuario de
# Google Cloud Console y sube por la pantalla "Herramientas de Google").
CREDENTIALS_NAME = "google_credentials.json"

# Los dos nombres de token que usa la app. La interfaz escribe ambos con el
# mismo contenido; aquí se mantienen sincronizados para que autorizar desde
# Gmail deje también autorizado Calendar y al revés.
TOKEN_NAMES = ("google_token.json", "google_token_calendar.json")

ERROR_SIN_CREDENCIALES = (
    "No encuentro el archivo de credenciales de Google. Abri Ajustes > "
    "Herramientas de Google y subi el google_credentials.json que descargaste "
    "de Google Cloud Console (OAuth 2.0, tipo Aplicacion de escritorio)."
)


def config_dir() -> Path:
    """Carpeta CANÓNICA y escribible de config. La misma para toda la app."""
    try:
        from config.paths import config_dir as _cfg_dir
        return _cfg_dir()
    except Exception:
        # Último recurso si config.paths no está disponible: replicar su lógica.
        if getattr(sys, "frozen", False):
            base = Path(sys.executable).parent
        else:
            base = Path(__file__).resolve().parent.parent
        d = base / "config"
        try:
            d.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        return d


def _carpetas_legadas() -> list[Path]:
    """Otras carpetas `config` donde pueden haber quedado las credenciales.

    Cubre las rutas que usaban las versiones anteriores y los sitios donde un
    usuario podría haber copiado el archivo a mano.
    """
    candidatas: list[Path] = []

    def _add(p: Path | None) -> None:
        if p is not None:
            candidatas.append(p / "config")

    # La ruta que usaban gmail_control/google_calendar antes de este arreglo.
    _add(Path(__file__).resolve().parent.parent)
    # Raíz del proyecto V4
    _add(Path(__file__).resolve().parent.parent.parent)
    ext = os.environ.get("JARVIS_V4_LLAVES")
    if ext:
        candidatas.append(Path(ext).parent)
    if getattr(sys, "frozen", False):
        # Recursos empaquetados (_internal / _MEIPASS) y carpeta del .exe.
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            _add(Path(meipass))
        _add(Path(sys.executable).parent)
    # Directorio de trabajo actual (la app no hace chdir, así que varía).
    try:
        _add(Path(os.getcwd()))
    except Exception:
        pass

    # Deduplicar conservando el orden.
    vistas: set[str] = set()
    unicas: list[Path] = []
    for c in candidatas:
        clave = str(c).lower()
        if clave not in vistas:
            vistas.add(clave)
            unicas.append(c)
    return unicas


def _buscar_y_migrar(nombre: str) -> Path | None:
    """Devuelve la ruta canónica del archivo, migrándolo si estaba en otro sitio.

    Si el archivo ya está en la carpeta canónica se devuelve tal cual. Si no,
    se busca en las ubicaciones legadas y se COPIA a la canónica (nunca se
    mueve: el original puede estar en un árbol de solo lectura). Si no aparece
    en ningún sitio, devuelve None.
    """
    destino = config_dir() / nombre
    try:
        if destino.is_file() and destino.stat().st_size > 0:
            return destino
    except Exception:
        pass

    for carpeta in _carpetas_legadas():
        origen = carpeta / nombre
        try:
            if not (origen.is_file() and origen.stat().st_size > 0):
                continue
            if origen.resolve() == destino.resolve():
                return destino
            destino.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(origen, destino)
            print(f"[GOOGLE] {nombre} migrado desde {carpeta} a {destino.parent}")
            return destino
        except Exception as e:
            print(f"[GOOGLE] No pude migrar {nombre} desde {carpeta}: {e}")
            # Aunque no se pueda copiar, si se puede LEER sirve igual.
            try:
                if origen.is_file():
                    return origen
            except Exception:
                pass
    return None


def credentials_path() -> Path | None:
    """Ruta del google_credentials.json, o None si no está configurado."""
    ruta = _buscar_y_migrar(CREDENTIALS_NAME)
    if ruta is None:
        return None
    # Validar que es un client_secrets de verdad. Un archivo corrupto o vacío
    # hacía estallar el flujo OAuth con un error incomprensible.
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
        if not isinstance(datos, dict) or not ({"installed", "web"} & set(datos)):
            print(f"[GOOGLE] {ruta} no tiene el formato de client_secrets.")
            return None
    except Exception as e:
        print(f"[GOOGLE] {ruta} ilegible o JSON invalido: {e}")
        return None
    return ruta


def _token_existente(scopes: list[str]):
    """Carga el token guardado (de cualquiera de sus nombres), o None."""
    from google.oauth2.credentials import Credentials

    for nombre in TOKEN_NAMES:
        ruta = _buscar_y_migrar(nombre)
        if ruta is None:
            continue
        try:
            datos = json.loads(ruta.read_text(encoding="utf-8"))
            if not datos.get("refresh_token"):
                continue
            return Credentials.from_authorized_user_info(datos, scopes)
        except Exception as e:
            print(f"[GOOGLE] Token {nombre} invalido: {e}")
    return None


def _guardar_token(creds) -> None:
    """Escribe el token en la carpeta canónica con todos sus nombres.

    Un fallo al guardar no debe tumbar la operación en curso: las credenciales
    en memoria siguen sirviendo para esta llamada.
    """
    try:
        contenido = creds.to_json()
    except Exception as e:
        print(f"[GOOGLE] No pude serializar el token: {e}")
        return
    destino = config_dir()
    for nombre in TOKEN_NAMES:
        try:
            (destino / nombre).write_text(contenido, encoding="utf-8")
        except Exception as e:
            print(f"[GOOGLE] No pude guardar {nombre} en {destino}: {e}")


def get_credentials(scopes: list[str], port: int = 8090):
    """Devuelve (credenciales, None) o (None, mensaje_de_error).

    Reutiliza el token guardado, lo refresca si expiró y solo lanza el flujo
    OAuth del navegador como último recurso.
    """
    try:
        from google.auth.transport.requests import Request
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as e:
        return None, (
            "Faltan las librerias de Google en esta instalacion "
            f"({e}). Reinstala VIERNES o ejecuta: pip install "
            "google-auth-oauthlib google-api-python-client"
        )

    creds_file = credentials_path()
    if creds_file is None:
        return None, ERROR_SIN_CREDENCIALES

    creds = _token_existente(list(scopes))

    if creds and creds.valid:
        return creds, None

    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            _guardar_token(creds)
            return creds, None
        except Exception as e:
            print(f"[GOOGLE] Fallo el refresco del token, reautorizando: {e}")
            creds = None

    try:
        flow = InstalledAppFlow.from_client_secrets_file(str(creds_file), list(scopes))
        creds = flow.run_local_server(port=port, open_browser=True, prompt="consent")
    except Exception as e:
        return None, (
            "No pude completar la autorizacion con Google "
            f"({e}). Revisa que el google_credentials.json sea de tipo "
            "'Aplicacion de escritorio' y volve a intentarlo."
        )

    _guardar_token(creds)
    return creds, None


def build_service(nombre_api: str, version: str, scopes: list[str], port: int = 8090):
    """Construye un cliente de la API de Google ya autenticado.

    Devuelve (servicio, None) o (None, mensaje_de_error).
    """
    creds, err = get_credentials(scopes, port=port)
    if err:
        return None, err
    try:
        from googleapiclient.discovery import build
        return build(nombre_api, version, credentials=creds), None
    except Exception as e:
        return None, f"No pude conectar con {nombre_api}: {e}"


def status() -> dict:
    """Estado de la configuración de Google, para la interfaz y diagnósticos."""
    cfg = config_dir()
    creds = credentials_path()
    return {
        "config_dir": str(cfg),
        "credentials": creds is not None,
        "credentials_path": str(creds) if creds else None,
        "gmail_token": (cfg / "google_token.json").is_file(),
        "calendar_token": (cfg / "google_token_calendar.json").is_file(),
        "frozen": bool(getattr(sys, "frozen", False)),
    }
