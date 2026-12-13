# -*- coding: utf-8 -*-
"""vosk_setup.py — Consigue el modelo de reconocimiento LOCAL de la palabra clave.

La escucha continua de VIERNES depende de poder reconocer "VIERNES" sin salir del
equipo: si cada palabra que se oye en la habitación tuviera que viajar a la nube,
sería un despropósito de cuota y de privacidad. Ese trabajo lo hace Vosk con un
modelo pequeño de español (~39 MB).

El modelo NO se versiona en el repositorio (está en .gitignore, y con razón: son
decenas de megas de binarios). Este módulo lo descarga la primera vez y lo deja
en la carpeta de datos escribibles. Se ejecuta en segundo plano al arrancar, así
que VIERNES abre igual de rápido; la escucha continua se activa sola en cuanto el
modelo está listo.

Fuente: https://alphacephei.com/vosk/models (modelos oficiales de Vosk, Apache 2.0).
"""
from __future__ import annotations

import shutil
import threading
import zipfile
from pathlib import Path

# Modelo pequeño de español. Es el equilibrio correcto para una palabra clave:
# suficiente para "jarvis" y ligero en CPU y memoria.
MODELO_URL = "https://alphacephei.com/vosk/models/vosk-model-small-es-0.42.zip"
MODELO_NOMBRE = "vosk-model-small-es-0.42"

# Archivos que debe contener un modelo válido. Sirve para no dar por bueno un
# directorio que quedó a medias por una descarga cortada.
_MARCADORES = ("am", "conf", "graph")

_lock = threading.Lock()
_hilo: threading.Thread | None = None


def _destino() -> Path:
    """Carpeta donde vive el modelo (dentro de los datos escribibles)."""
    try:
        from config.paths import data_dir
        return data_dir() / "config" / "vosk_model"
    except Exception:
        return Path(__file__).resolve().parent / "vosk_model"


def modelo_valido(ruta: Path | None = None) -> bool:
    """True si en esa carpeta hay un modelo Vosk completo."""
    d = Path(ruta) if ruta else _destino()
    if not d.is_dir():
        return False
    return all((d / m).exists() for m in _MARCADORES)


def ruta_modelo() -> Path | None:
    """Ruta del modelo si está listo para usar; None si aún no lo está."""
    d = _destino()
    return d if modelo_valido(d) else None


def descargar(progreso=None) -> Path | None:
    """Descarga y descomprime el modelo. Devuelve su ruta, o None si falló.

    `progreso` recibe mensajes legibles para el log de la interfaz.
    """
    import urllib.request

    def avisar(msg: str):
        print(f"[VOSK] {msg}")
        if progreso:
            try:
                progreso(msg)
            except Exception:
                pass

    destino = _destino()
    with _lock:
        if modelo_valido(destino):
            return destino

        destino.parent.mkdir(parents=True, exist_ok=True)
        zip_tmp = destino.parent / f"{MODELO_NOMBRE}.zip.part"
        extraido = destino.parent / MODELO_NOMBRE

        try:
            avisar("Descargando el modelo de voz local (39 MB, solo esta vez)...")
            # Se descarga a un .part y se renombra al final: si se corta la
            # conexión no queda un zip corrupto que parezca completo.
            with urllib.request.urlopen(MODELO_URL, timeout=120) as r, \
                    open(zip_tmp, "wb") as f:
                total = int(r.headers.get("Content-Length") or 0)
                leidos = 0
                ultimo_aviso = 0
                while True:
                    trozo = r.read(262144)
                    if not trozo:
                        break
                    f.write(trozo)
                    leidos += len(trozo)
                    if total:
                        pct = int(leidos * 100 / total)
                        if pct >= ultimo_aviso + 25:
                            ultimo_aviso = pct
                            avisar(f"Modelo de voz: {pct}%")

            avisar("Descomprimiendo...")
            if extraido.exists():
                shutil.rmtree(extraido, ignore_errors=True)
            with zipfile.ZipFile(zip_tmp) as z:
                z.extractall(destino.parent)

            if not modelo_valido(extraido):
                avisar("El paquete descargado no tiene la forma esperada.")
                return None

            if destino.exists():
                shutil.rmtree(destino, ignore_errors=True)
            extraido.rename(destino)
            avisar("Modelo de voz local listo. Escucha continua disponible.")
            return destino

        except Exception as e:
            avisar(f"No se pudo obtener el modelo de voz: {e}")
            return None
        finally:
            for basura in (zip_tmp, extraido):
                try:
                    if basura.is_dir():
                        shutil.rmtree(basura, ignore_errors=True)
                    elif basura.exists():
                        basura.unlink()
                except Exception:
                    pass


def asegurar_en_segundo_plano(progreso=None, al_terminar=None) -> None:
    """Lanza la descarga en un hilo si el modelo falta. No bloquea el arranque."""
    global _hilo

    if modelo_valido():
        if al_terminar:
            try:
                al_terminar(_destino())
            except Exception:
                pass
        return
    if _hilo is not None and _hilo.is_alive():
        return

    def _tarea():
        ruta = descargar(progreso=progreso)
        if ruta and al_terminar:
            try:
                al_terminar(ruta)
            except Exception:
                pass

    _hilo = threading.Thread(target=_tarea, daemon=True, name="vosk-setup")
    _hilo.start()
