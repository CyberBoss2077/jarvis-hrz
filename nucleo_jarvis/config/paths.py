"""paths.py — Rutas canónicas de los DATOS ESCRIBIBLES de VIERNES.

Este módulo existe para arreglar un bug de la app empaquetada: cada módulo
resolvía por su cuenta la ruta de `config/api_keys.json`, y en modo frozen
(PyInstaller) no todos llegaban al mismo archivo.

  - La interfaz (ui/ui.py) escribía en  <carpeta del .exe>/config/api_keys.json
  - Los módulos de actions/ usaban Path(__file__).parent.parent, que en modo
    frozen apunta DENTRO del bundle (_internal/), o sea a la copia semilla de
    solo lectura. Resultado: guardabas la key y VIERNES seguía sin verla.
  - actions/screen_vision.py usaba la ruta relativa "config/api_keys.json",
    que depende del directorio de trabajo actual (si el .exe se lanzaba desde
    otra carpeta, no encontraba nada).

Ahora TODOS pasan por aquí. Además:
  - Si la carpeta del .exe no es escribible (típico al instalar en
    "Program Files"), se usa %LOCALAPPDATA%\\JARVIS-HRZ y se migra la config.
  - Las escrituras son ATÓMICAS (archivo temporal + reemplazo) y con copia de
    respaldo, para que un cierre forzado no deje el JSON a medias. Un JSON
    corrupto era la otra causa de "se borraron mis API keys".
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path

# NO se renombra con el asistente. Es la carpeta de datos
# (%LOCALAPPDATA%\\JARVIS-HRZ): dentro viven las cuentas de Google, los tokens,
# la memoria y la configuración. Cambiar este nombre crea una carpeta vacía al
# lado y deja todo eso huérfano. Si algún día se cambia, hace falta migrar.
_APP_NAME = "JARVIS-HRZ"
_lock = threading.RLock()
_cached_dir: Path | None = None


def _is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _bundle_dir() -> Path:
    """Carpeta de RECURSOS empaquetados (solo lectura). _MEIPASS en frozen."""
    if _is_frozen():
        base = getattr(sys, "_MEIPASS", None)
        if base:
            return Path(base)
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


def _preferred_dir() -> Path:
    """Ubicación preferida de los datos escribibles."""
    if _is_frozen():
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


def _fallback_dir() -> Path:
    """Ubicación alternativa cuando no se puede escribir junto al .exe."""
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if base:
        return Path(base) / _APP_NAME
    return Path.home() / f".{_APP_NAME.lower()}"


def _is_writable(directory: Path) -> bool:
    """Comprueba de verdad que se puede escribir (no basta os.access en Windows)."""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / ".jarvis_write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except Exception:
        return False


def data_dir() -> Path:
    """Carpeta raíz de datos escribibles. Se resuelve una sola vez."""
    global _cached_dir
    with _lock:
        if _cached_dir is not None:
            return _cached_dir

        preferida = _preferred_dir()
        if _is_writable(preferida / "config"):
            _cached_dir = preferida
        else:
            alterna = _fallback_dir()
            alterna.mkdir(parents=True, exist_ok=True)
            print(
                f"[PATHS] La carpeta de la app no es escribible ({preferida}). "
                f"Usando {alterna}"
            )
            _migrar_config(preferida, alterna)
            _cached_dir = alterna

        (_cached_dir / "config").mkdir(parents=True, exist_ok=True)
        return _cached_dir


def _migrar_config(origen: Path, destino: Path) -> None:
    """Copia la config existente a la ubicación alterna (una sola vez)."""
    try:
        src = origen / "config" / "api_keys.json"
        dst = destino / "config" / "api_keys.json"
        if src.exists() and not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            print("[PATHS] Config migrada a la carpeta de datos del usuario.")
    except Exception as e:
        print(f"[PATHS] No se pudo migrar la config: {e}")


def config_dir() -> Path:
    """Carpeta config escribible (api_keys.json, session.json, tokens...)."""
    d = data_dir() / "config"
    d.mkdir(parents=True, exist_ok=True)
    return d


def api_keys_path() -> Path:
    """Ruta canónica de api_keys.json. La única válida para toda la app."""
    # [V4] Las llaves NO se copian a la V4 (constitución, regla 11): si el motor V4 fija JARVIS_V4_LLAVES, se lee de ahí
    # (el api_keys.json original de la V3). Sin esa variable, el comportamiento es el de siempre.
    externa = os.environ.get("JARVIS_V4_LLAVES")
    if externa:
        return Path(externa)
    return config_dir() / "api_keys.json"


def _leer_config_con_estado() -> tuple[dict, bool]:
    """Lee la config y dice además si la lectura fue FIABLE.

    Devuelve (datos, fiable). `fiable` es False cuando hay un archivo con
    contenido en disco pero no se pudo interpretar ni él ni su respaldo. Esa
    distinción es la pieza que faltaba: un dict vacío puede significar "no hay
    config todavía" (normal, primer arranque) o "no pude leerla" (grave), y
    tratar los dos casos igual es lo que permitía borrar la config entera.
    """
    ruta = api_keys_path()
    with _lock:
        habia_algo = False
        for candidato in (ruta, ruta.with_suffix(".json.bak")):
            try:
                if not candidato.exists():
                    continue
                texto = candidato.read_text(encoding="utf-8").strip()
                if not texto:
                    continue
                habia_algo = True
                datos = json.loads(texto)
                if isinstance(datos, dict):
                    if candidato != ruta:
                        print("[PATHS] api_keys.json corrupto: recuperado del respaldo.")
                        write_config(datos)
                    return datos, True
            except Exception as e:
                habia_algo = True
                print(f"[PATHS] No se pudo leer {candidato.name}: {e}")
        # Si no había NADA en disco, un dict vacío es la respuesta correcta y
        # fiable (primer arranque). Si había algo y no se pudo leer, no lo es.
        return {}, not habia_algo


def read_config() -> dict:
    """Lee api_keys.json de forma tolerante a fallos.

    Si el archivo está corrupto (JSON a medias por un cierre forzado), intenta
    recuperar el respaldo `.bak` en lugar de devolver un dict vacío, que era lo
    que hacía "desaparecer" todas las claves guardadas.
    """
    return _leer_config_con_estado()[0]


def write_config(cfg: dict) -> None:
    """Guarda api_keys.json de forma ATÓMICA, con respaldo previo.

    Escribe primero en un temporal de la misma carpeta y luego lo reemplaza con
    os.replace (operación atómica). Así el archivo real nunca queda a medias,
    ni siquiera si se corta la luz o se mata el proceso al guardar.
    Lanza excepción si no se pudo guardar, para que la UI avise al usuario.
    """
    ruta = api_keys_path()
    with _lock:
        ruta.parent.mkdir(parents=True, exist_ok=True)

        # Respaldo del contenido válido anterior.
        try:
            if ruta.exists() and ruta.stat().st_size > 0:
                shutil.copy2(ruta, ruta.with_suffix(".json.bak"))
        except Exception:
            pass

        texto = json.dumps(cfg, indent=4, ensure_ascii=False)
        tmp_path = None
        try:
            fd, tmp_path = tempfile.mkstemp(
                prefix="api_keys_", suffix=".tmp", dir=str(ruta.parent)
            )
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(texto)
                f.flush()
                os.fsync(f.fileno())   # asegura que llegue al disco
            os.replace(tmp_path, ruta)  # atómico
            tmp_path = None
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass


def update_config(cambios: dict) -> dict:
    """Lee, aplica cambios y guarda. Devuelve la config resultante.

    Hacerlo bajo el mismo lock evita que dos guardados simultáneos (p. ej. la
    UI y el bot de Telegram) se pisen y se pierdan campos.

    SE NIEGA A ESCRIBIR si no pudo leer antes la config existente, y esto es lo
    importante de esta función. Antes hacía `cfg = read_config()` y confiaba en
    el resultado; cuando esa lectura fallaba (archivo abierto por otro proceso,
    antivirus, escritura a medias) devolvía `{}`, los cambios se fusionaban
    sobre la nada y se guardaba una config que solo contenía el último cambio.
    Pasó de verdad: un guardado de geolocalización dejó api_keys.json con 7
    claves y se llevó por delante las claves de Gemini, la voz, el micrófono y
    los atajos. Y como el guardado siguiente refrescó el `.bak` con esa versión
    ya mutilada, también se perdió la vía de recuperación.

    Ahora, si la lectura no es fiable, se lanza excepción y NO se toca el
    archivo: perder el cambio que se quería guardar es infinitamente preferible
    a perder toda la configuración del usuario.
    """
    with _lock:
        cfg, fiable = _leer_config_con_estado()
        if not fiable:
            raise OSError(
                "No se pudo leer la configuración existente; no se guarda nada "
                "para no sobrescribirla. Revisá config/api_keys.json."
            )
        cfg.update(cambios or {})
        write_config(cfg)
        return cfg


def seed_config_if_missing() -> None:
    """Primer arranque de la app empaquetada: crea api_keys.json si no existe.

    Copia la semilla incluida en el bundle (o el .example) para que la app
    arranque con algo válido. NUNCA sobrescribe la config del usuario.
    """
    ruta = api_keys_path()
    if ruta.exists():
        return
    bundle = _bundle_dir() / "config"
    for nombre in ("api_keys.json", "api_keys.example.json"):
        origen = bundle / nombre
        try:
            if origen.exists() and origen.resolve() != ruta.resolve():
                shutil.copy2(origen, ruta)
                print(f"[PATHS] Config inicial creada desde {nombre}.")
                return
        except Exception:
            continue
    try:
        write_config({})
        print("[PATHS] Config inicial vacía creada.")
    except Exception as e:
        print(f"[PATHS] No se pudo crear la config inicial: {e}")
