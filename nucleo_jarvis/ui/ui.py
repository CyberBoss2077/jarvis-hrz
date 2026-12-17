"""ui.py — Interfaz de VIERNES usando pywebview.

Ventana nativa ligera que renderiza assets/interfaz.html.
Comunicación bidireccional Python↔JS sin necesidad de PyQt6.
"""
from __future__ import annotations
import sys
import os
import re
import json
import queue
import threading
import time
from pathlib import Path

import webview

from memory.conversation_manager import (
    create_conversation, add_message, load_conversation,
    list_conversations, delete_conversation, delete_all_conversations,
)


def _data_dir() -> Path:
    """Carpeta de DATOS ESCRIBIBLES (config, sesión, caché del webview).
    Junto al .exe cuando está empaquetado, para que persistan; en desarrollo,
    la raíz del proyecto."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


def _assets_dir() -> Path:
    """Carpeta de RECURSOS DE SOLO LECTURA (los .html de la interfaz).
    En empaquetado se extraen a _MEIPASS; en desarrollo, la raíz del proyecto."""
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", None)
        if base:
            return Path(base) / "assets"
    return Path(__file__).resolve().parent.parent / "assets"


def _version_app() -> str:
    """Versión de esta compilación, leída de core/VERSION.

    Es el MISMO archivo que usa empaquetar.py para nombrar el instalador y para
    los metadatos del .exe, así que la cabecera de la interfaz no puede quedarse
    desfasada: antes el número estaba escrito a mano en el HTML y seguía diciendo
    3.1.0 aunque se publicara otra versión.

    `_assets_dir().parent` es la raíz de los recursos: en desarrollo la carpeta
    del proyecto y en el paquete la de extracción (_MEIPASS), donde el .spec deja
    core/ entera.
    """
    try:
        v = (_assets_dir().parent / "core" / "VERSION").read_text(
            encoding="utf-8").strip().lstrip("vV")
        if v:
            return v
    except Exception:
        pass
    return ""


def _icono_app() -> str | None:
    """Ruta del ícono de la aplicación, o None si no está.

    Se le pasa a webview.start() para que la ventana y la barra de tareas
    muestren el logo. Sin esto, la ventana hereda el ícono genérico de Python en
    desarrollo (el .exe empaquetado sí lo lleva incrustado, pero la ventana en sí
    no lo tomaba).
    """
    try:
        p = _assets_dir() / "img" / "logo-IA.ico"
        return str(p.absolute()) if p.is_file() else None
    except Exception:
        return None


def _config_dir() -> Path:
    """Carpeta config de datos escribibles (api_keys.json, tokens, .webview).

    Delega en config.paths para que TODA la app (incluida la empaquetada) use
    exactamente la misma carpeta, y para caer en %LOCALAPPDATA% si la carpeta
    del .exe es de solo lectura.
    """
    try:
        from config.paths import config_dir
        return config_dir()
    except Exception:
        return _data_dir() / "config"


def _leer_cfg() -> dict:
    """Lee api_keys.json con recuperación de respaldo si está corrupto."""
    try:
        from config.paths import read_config
        return read_config()
    except Exception:
        pass
    try:
        p = _config_dir() / "api_keys.json"
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


def _guardar_cfg(cfg: dict) -> None:
    """Guarda api_keys.json de forma atómica. Propaga el error si falla."""
    try:
        from config.paths import write_config
        write_config(cfg)
        return
    except ImportError:
        pass
    p = _config_dir() / "api_keys.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cfg, indent=4, ensure_ascii=False), encoding="utf-8")


def _plan_permite(feature: str) -> bool:
    """Indica si el plan de la sesión actual incluye una feature.

    Se consulta desde el backend para no depender solo de que la interfaz
    esconda un botón. Si algo falla al leer la sesión se deniega: es preferible
    a regalar una función de pago por un error de lectura.
    """
    try:
        from config.session import load_session
        from config.plans import has_feature
        sess = load_session() or {}
        return has_feature(sess.get("plan"), feature)
    except Exception as e:
        print(f"[PLAN] No se pudo comprobar '{feature}': {e}")
        return False


# ── config/motor.json de la V4 (sección "gmail") ─────────────────────────────
# La UI de V3 escribía este archivo a mano en tres sitios distintos: leía en
# utf-8 (el motor usa utf-8-sig, así que un BOM lo rompía), si no podía leerlo
# lo SOBRESCRIBÍA con solo {"gmail": …} (perdiendo voz, audio, WhatsApp…) y si
# fallaba la escritura devolvía ok igualmente. Ahora todo pasa por aquí.
def _motor_json_path() -> Path:
    return Path(__file__).resolve().parent.parent.parent / "config" / "motor.json"


def _leer_motor_json() -> dict | None:
    """Contenido de motor.json; None si no existe. Lanza si existe pero no se puede interpretar."""
    p = _motor_json_path()
    if not p.is_file():
        return None
    datos = json.loads(p.read_text(encoding="utf-8-sig") or "{}")
    if not isinstance(datos, dict):
        raise ValueError("motor.json no contiene un objeto JSON")
    return datos


def _guardar_motor_json(datos: dict) -> None:
    """Escritura atómica (temporal + os.replace): un cierre a medias nunca deja el archivo cortado."""
    import tempfile
    p = _motor_json_path()
    fd, tmp = tempfile.mkstemp(prefix="motor_", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(datos, indent=2, ensure_ascii=False))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
        tmp = None
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except Exception:
                pass


def _gmail_efectivo() -> tuple[str, str]:
    """(usuario, contraseña) que de verdad usa la herramienta de Gmail: motor.json primero, luego llaves."""
    try:
        m = _leer_motor_json()
    except Exception:
        m = None
    if m is not None and "gmail" in m:
        g = m.get("gmail")
        if not isinstance(g, dict) or not g.get("usuario"):
            return "", ""
        return (str(g.get("usuario") or g.get("user") or g.get("email") or "").strip(),
                str(g.get("password") or g.get("app_password") or "").strip())
    cfg = _leer_cfg()
    return (str(cfg.get("gmail_user") or "").strip(), str(cfg.get("gmail_app_password") or "").strip())


def _borrar_gmail_de_respaldos() -> None:
    """Al desvincular, la contraseña tampoco debe quedar en las copias .bak (y read_config las usa de respaldo)."""
    try:
        from config.paths import api_keys_path
        bak = api_keys_path().with_suffix(".json.bak")
        if bak.is_file():
            d = json.loads(bak.read_text(encoding="utf-8-sig") or "{}")
            if isinstance(d, dict) and ("gmail_user" in d or "gmail_app_password" in d):
                d.pop("gmail_user", None)
                d.pop("gmail_app_password", None)
                bak.write_text(json.dumps(d, indent=4, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        print(f"[GOOGLE] No pude limpiar el respaldo de llaves: {e}")
    try:
        mbak = _motor_json_path().with_suffix(".bak")
        if mbak.is_file():
            d = json.loads(mbak.read_text(encoding="utf-8-sig") or "{}")
            if isinstance(d, dict) and isinstance(d.get("gmail"), dict):
                d["gmail"] = None
                mbak.write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        print(f"[GOOGLE] No pude limpiar el respaldo de motor.json: {e}")


# Flag global: cuando es True, todas las llamadas a evaluate_js se ignoran
_shutting_down = False


def _terminar_proceso() -> None:
    """Mata el proceso al instante. Sin prototipos, ctypes trunca el pseudo-handle de
    GetCurrentProcess() a 32 bits y TerminateProcess falla en silencio (ERROR_INVALID_HANDLE):
    el proceso quedaba vivo. os._exit es el respaldo si la llamada vuelve."""
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.GetCurrentProcess.argtypes = []
        k32.TerminateProcess.restype = wintypes.BOOL
        k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k32.TerminateProcess(k32.GetCurrentProcess(), 0)
    except Exception:
        pass
    os._exit(0)

# Llamadas JS de las que solo interesa la ÚLTIMA cuando llegan varias seguidas.
# Son actualizaciones de estado visual: pintar las intermedias no aporta nada y
# cada una cuesta un viaje de ida y vuelta al webview.
_JS_SOLO_LA_ULTIMA = (
    "window.setAudioLevel",
    "window.updateState",
    "window.setCaption",
    # Fase del chat ("Pensando", "Buscando en internet"...): solo importa la
    # actual. El paréntesis evita confundirla con _pensandoChatFin(), que sí
    # debe ejecutarse siempre porque cierra la burbuja.
    "window._pensandoChat(",
    # [MEJORA] fotogramas de la ventanita de vista en vivo: solo vale el último
    "window.jvPipFrame",
)


def _coalescer_js(lote: list[str]) -> list[str]:
    """Quita las repeticiones obsoletas de un lote de JS, conservando el orden.

    De cada familia en `_JS_SOLO_LA_ULTIMA` sobrevive únicamente la última
    aparición; todo lo demás (mensajes de chat, imágenes, tarjetas) se mantiene
    intacto porque ahí cada llamada es un evento distinto que sí debe ejecutarse.
    """
    ultimo_indice: dict[str, int] = {}
    for i, js in enumerate(lote):
        for marca in _JS_SOLO_LA_ULTIMA:
            if marca in js:
                ultimo_indice[marca] = i
                break
    if not ultimo_indice:
        return lote
    vigentes = set(ultimo_indice.values())
    salida = []
    for i, js in enumerate(lote):
        repetible = next((m for m in _JS_SOLO_LA_ULTIMA if m in js), None)
        if repetible is not None and i not in vigentes:
            continue
        salida.append(js)
    return salida


def _purge_webview_cache(storage_path: str | None) -> None:
    """Elimina SOLO la caché (HTTP/código/GPU) de WebView2, conservando la
    sesión (cookies, localStorage, IndexedDB) para no cerrar el login.

    WebView2 mantiene una caché persistente en disco cuando se usa
    private_mode=False + storage_path fijo. Esa caché puede servir versiones
    viejas de CSS/JS y romper la interfaz. La limpiamos en cada arranque.
    """
    import shutil

    if not storage_path:
        return

    base = Path(storage_path) / "EBWebView" / "Default"
    if not base.exists():
        return

    # Directorios de caché seguros de borrar (NO contienen sesión/auth).
    cache_dirs = [
        "Cache",
        "Code Cache",
        "GPUCache",
        "DawnGraphiteCache",
        "DawnWebGPUCache",
        "GrShaderCache",
        "ShaderCache",
        "Service Worker/CacheStorage",
        "Service Worker/ScriptCache",
    ]

    for rel in cache_dirs:
        target = base / rel
        if target.exists():
            try:
                shutil.rmtree(target, ignore_errors=True)
            except Exception as e:
                print(f"[UI] No se pudo limpiar caché {rel}: {e}")

    print("[UI] Caché de WebView2 purgada (sesión conservada).")


def _huella_assets() -> str:
    """Huella de los archivos de interfaz: nombre + tamaño + fecha de cambio.

    Sirve para saber si el HTML/CSS/JS cambió desde el último arranque.
    """
    import hashlib

    partes = []
    try:
        base = _assets_dir()
        for p in sorted(base.glob("*")):
            if p.suffix.lower() in (".html", ".css", ".js"):
                st = p.stat()
                partes.append(f"{p.name}:{st.st_size}:{int(st.st_mtime)}")
    except Exception:
        return ""
    if not partes:
        return ""
    return hashlib.sha1("|".join(partes).encode("utf-8")).hexdigest()


def _purgar_cache_si_cambio_la_interfaz(storage_path: str | None) -> None:
    """Purga la caché de WebView2 SOLO si cambió algún archivo de la interfaz.

    Antes se purgaba en CADA arranque. El motivo era bueno (que nunca se sirva un
    CSS o un JS viejo después de actualizar), pero el precio se pagaba siempre:
    WebView2 tiene que volver a descargar los recursos, recompilar todo el
    JavaScript (la caché de código) y reconstruir las cachés de GPU y de shaders.
    Son varios megas y un buen rato de arranque en cada ejecución, para resolver
    un problema que solo existe cuando de verdad se ha tocado la interfaz.

    Con la huella se conserva el beneficio y desaparece el coste: si no cambió
    nada, la caché se queda y el arranque es mucho más rápido.
    """
    huella = _huella_assets()
    marca = None
    try:
        if storage_path:
            marca = Path(storage_path) / ".assets_fingerprint"
    except Exception:
        marca = None

    if huella and marca is not None and marca.is_file():
        try:
            if marca.read_text(encoding="utf-8").strip() == huella:
                print("[UI] Interfaz sin cambios: se conserva la caché de "
                      "WebView2 (arranque más rápido).")
                return
        except Exception:
            pass

    _purge_webview_cache(storage_path)

    if huella and marca is not None:
        try:
            marca.parent.mkdir(parents=True, exist_ok=True)
            marca.write_text(huella, encoding="utf-8")
        except Exception as e:
            # Sin la marca solo se pierde la optimización: se seguirá purgando
            # en cada arranque, que es el comportamiento anterior.
            print(f"[UI] No pude guardar la huella de la interfaz: {e}")


class _Api:
    """Exposed to JavaScript as window.pywebview.api"""

    def __init__(self, ui: "JarvisUI"):
        self.ui = ui

    # ---- Autenticación / Sesión ----

    def on_login_success(self, user):
        """Llamado desde login.html cuando el usuario inicia sesión correctamente.

        Guarda la sesión localmente y navega a la interfaz principal.
        `user` incluye: uid, email, name, photoURL, plan, provider.
        """
        try:
            # Solo se entra a la app si hay un usuario REAL con uid válido.
            # Esto evita que un login fallido (ej: "cuenta ya existe con otro
            # método") o un payload incompleto abra VIERNES "sin usuario".
            if not isinstance(user, dict) or not str(user.get("uid") or "").strip():
                return {"ok": False, "error": "Datos de sesión inválidos."}

            from config.session import save_session
            saved = save_session(user)
            if not isinstance(saved, dict) or saved.get("error") or not saved.get("uid"):
                return {"ok": False, "error": (saved or {}).get("error", "No se pudo guardar la sesión.")}
            import threading
            threading.Timer(0.05, self.ui._show_app_window).start()
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def start_browser_login(self, provider):
        """Sin login: esta build no habla con ningún servidor de cuentas."""
        return {"ok": True, "logged_in": True}

    def guardar_perfil(self, nombre, foto=None):
        """Nombre y foto del usuario (Configuración > Cuenta). La foto llega como data URL ya reducida."""
        from config.session import load_session, save_session
        nombre = str(nombre or "").strip()[:60]
        if foto is not None and not (isinstance(foto, str) and (foto == "" or foto.startswith("data:image/"))
                                     and len(foto) < 3_000_000):
            return {"ok": False, "error": "Imagen no válida."}
        user = load_session() or {}
        user["uid"] = user.get("uid") or "local"
        user["name"] = nombre or user.get("name", "")
        if foto is not None:
            user["photoURL"] = foto
        saved = save_session(user)
        return {"ok": not saved.get("error"), "error": saved.get("error", "")}

    def get_login_status(self):
        """Sin login: siempre hay sesión local."""
        return {"status": "success"}

    def get_session(self):
        """Devuelve la sesión actual + features del plan (para gating de UI)."""
        try:
            from config.session import load_session
            from config.plans import (
                normalize_plan, features_for_plan, plan_display_name,
                sidebar_hidden_ids, all_sidebar_ids,
                config_hidden_sections, all_config_sections,
                hidden_element_ids, all_element_ids,
            )
            sess = load_session()
            if not sess:
                return {"ok": False, "logged_in": False}
            plan = normalize_plan(sess.get("plan"))
            return {
                "ok": True,
                "logged_in": True,
                "user": sess,
                "plan": plan,
                "plan_name": plan_display_name(plan),
                "features": features_for_plan(plan),
                "hidden_sidebar_ids": sidebar_hidden_ids(plan),
                "all_sidebar_ids": all_sidebar_ids(),
                "hidden_config_sections": config_hidden_sections(plan),
                "all_config_sections": all_config_sections(),
                "hidden_element_ids": hidden_element_ids(plan),
                "all_element_ids": all_element_ids(),
                # Las lee interfaz.html; sin facturación van siempre vacías.
                "next_renewal": "",
                "billing_cycle": "",
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def refresh_plan(self):
        """Devuelve el plan y sus features. No verifica nada contra la red.

        Lo llama el frontend (interfaz.html) al cargar. En esta build de código
        abierto no hay planes de pago: siempre responde con todas las funciones
        habilitadas, sin consultar ningún servidor.
        """
        try:
            from config.session import load_session
            from config.plans import (
                normalize_plan, features_for_plan, plan_display_name,
                sidebar_hidden_ids, all_sidebar_ids,
                config_hidden_sections, all_config_sections,
                hidden_element_ids, all_element_ids,
            )

            sess = load_session() or {}
            plan = normalize_plan(sess.get("plan"))
            return {
                "ok": True,
                "logged_in": True,
                "verified": True,
                "changed": False,
                "plan": plan,
                "plan_name": plan_display_name(plan),
                "features": features_for_plan(plan),
                "sidebar_hidden": sidebar_hidden_ids(plan),
                "sidebar_all": all_sidebar_ids(),
                "config_hidden": config_hidden_sections(plan),
                "config_all": all_config_sections(),
                "element_hidden": hidden_element_ids(plan),
                "element_all": all_element_ids(),
                "next_renewal": "",
                "billing_cycle": "",
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def logout(self):
        """Sin cuentas: no hay sesión que cerrar."""
        return {"ok": True}

    def toggle_mute(self):
        self.ui.muted = not self.ui.muted
        if self.ui.muted:
            self.ui.set_state("MUTED")
            # Se apagó el micrófono: si el modo voz vino del chat, se vuelve allí.
            self.ui.salir_de_modo_voz()
            if self.ui.on_stop_command:
                self.ui.on_stop_command()
        else:
            self.ui.set_state("LISTENING")
            # Hablar con la esfera delante: activar el micrófono estando en el
            # chat dejaba al usuario mirando la caja de texto.
            self.ui.ir_a_modo_voz()
            jarvis = getattr(self.ui, "_jarvis_instance", None)
            if jarvis:
                jarvis._stop_requested.clear()
                # Activar el micrófono a mano equivale a llamarlo: abre la
                # ventana de atención y lo saca del reposo profundo.
                try:
                    jarvis._despertar("micrófono activado")
                except Exception:
                    pass

    def set_tts(self, enabled):
        """Fija el estado del TTS (ON/OFF). Persiste en config y reconecta si cambió."""
        enabled = bool(enabled)
        if enabled == self.ui.tts_enabled:
            return {"enabled": enabled}
        self.ui.tts_enabled = enabled
        try:
            cfg = _leer_cfg()
            cfg["tts_enabled"] = enabled
            _guardar_cfg(cfg)
        except Exception:
            pass
        # Disparar reconexión para cambiar modalidad (AUDIO vs TEXT)
        if self.ui.on_config_saved:
            try:
                self.ui.on_config_saved(_leer_cfg())
            except Exception:
                pass
        return {"enabled": enabled}

    def toggle_tts(self):
        """Toggle TTS: cuando OFF, VIERNES no reproduce audio (solo texto en chat)."""
        return self.set_tts(not self.ui.tts_enabled)

    def read_message_aloud(self, text):
        """Lee un mensaje en voz alta usando edge-tts con la voz de Jorge (es-MX-JorgeNeural)."""
        import threading

        # Detener lectura anterior si hay una
        self._stop_current_reading()

        def _play():
            try:
                import edge_tts
                import asyncio
                import tempfile
                import os
                import subprocess
                import time

                async def _generate():
                    communicate = edge_tts.Communicate(text, voice="es-MX-JorgeNeural")
                    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".mp3")
                    tmp_path = tmp.name
                    tmp.close()
                    await communicate.save(tmp_path)
                    return tmp_path

                loop = asyncio.new_event_loop()
                tmp_path = loop.run_until_complete(_generate())
                loop.close()

                # Reproducir MP3 en Windows usando PowerShell + WPF MediaPlayer
                ps_cmd = (
                    f"Add-Type -AssemblyName presentationCore; "
                    f"$player = New-Object System.Windows.Media.MediaPlayer; "
                    f"$player.Open([Uri]'{tmp_path}'); "
                    f"Start-Sleep -Milliseconds 300; "
                    f"$player.Play(); "
                    f"while($player.NaturalDuration.HasTimeSpan -eq $false){{ Start-Sleep -Milliseconds 100 }}; "
                    f"Start-Sleep -Milliseconds ($player.NaturalDuration.TimeSpan.TotalMilliseconds); "
                    f"$player.Close()"
                )
                proc = subprocess.Popen(
                    ["powershell", "-WindowStyle", "Hidden", "-Command", ps_cmd],
                    creationflags=0x08000000
                )
                self.ui._reading_proc = proc
                self.ui._reading_tmp = tmp_path
                proc.wait()

                # Limpiar archivo temporal
                try:
                    time.sleep(0.3)
                    os.unlink(tmp_path)
                except Exception:
                    pass
                self.ui._reading_proc = None
                self.ui._reading_tmp = None

                # Notificar al frontend que terminó
                self.ui._eval_js(
                    "document.querySelectorAll('.btn-leer-mensaje.leyendo').forEach(function(b) {"
                    "  b.classList.remove('leyendo');"
                    "  b.innerHTML = '<svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><polygon points=\"11 5 6 9 2 9 2 15 6 15 11 19 11 5\"/><path d=\"M15.54 8.46a5 5 0 0 1 0 7.07\"/><path d=\"M19.07 4.93a10 10 0 0 1 0 14.14\"/></svg>';"
                    "}); _isReadingAloud = false;"
                )

            except Exception as e:
                print(f"[TTS-READ] Error: {e}")
                self.ui._reading_proc = None
        threading.Thread(target=_play, daemon=True).start()
        return {"ok": True}

    def _stop_current_reading(self):
        """Detiene el proceso de lectura actual si hay uno."""
        proc = getattr(self.ui, '_reading_proc', None)
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        tmp = getattr(self.ui, '_reading_tmp', None)
        if tmp:
            try:
                import os
                os.unlink(tmp)
            except Exception:
                pass
        self.ui._reading_proc = None
        self.ui._reading_tmp = None

    def cerrar_vista_en_vivo(self):
        """[MEJORA] La X de la ventanita de vista en vivo: deja de ver pantalla/cámara."""
        try:
            if self.ui.on_vista_cerrar:
                self.ui.on_vista_cerrar()
        except Exception as e:
            print(f"[VISION] fallo al cerrar desde la ventanita: {e}")
        return {"ok": True}

    def stop_reading_aloud(self):
        """Detiene la lectura en voz alta actual."""
        self._stop_current_reading()
        return {"ok": True}

    def open_settings(self):
        # Use a short delay so the JS callback completes before page changes
        import threading
        threading.Timer(0.05, self.ui._show_settings_window).start()

    def go_back(self):
        import threading
        threading.Timer(0.05, self.ui._show_main_window).start()

    def minimize(self):
        # Con el modo segundo plano activo, minimizar deja a VIERNES como widget
        # flotante en vez de mandarlo a la barra de tareas.
        if self.ui.background_mode:
            self.ui.ir_a_widget()
            return
        if self.ui._window:
            self.ui._window.minimize()

    def get_background_mode(self):
        """Estado del modo segundo plano (lo consulta el modal de configuración)."""
        if not _plan_permite("background"):
            return {"enabled": False, "allowed": False}
        return {"enabled": bool(self.ui.background_mode), "allowed": True}

    def set_background_mode(self, enabled):
        """Activa o desactiva el modo segundo plano y lo guarda en config.

        El modo segundo plano no está en el plan Free: si se intenta activar sin
        plan, se rechaza aquí (no basta con ocultar el interruptor en la UI).
        """
        if bool(enabled) and not _plan_permite("background"):
            return {
                "ok": False,
                "enabled": False,
                "error": "El modo segundo plano requiere el plan Premium.",
            }
        try:
            valor = bool(enabled)
            self.ui.background_mode = valor
            cfg = _leer_cfg()
            cfg["background_mode"] = valor
            _guardar_cfg(cfg)
            # Si se desactiva mientras el widget está a la vista, volver a la
            # ventana normal para no dejar a VIERNES sin interfaz visible.
            if not valor and self.ui.widget_visible:
                self.ui.restaurar_desde_widget()
            return {"ok": True, "enabled": valor}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def set_filtro_ruido(self, nivel):
        """Filtro de ruido de fondo: 0 apagado, 1 bajo, 2 medio, 3 alto. Se aplica en caliente."""
        try:
            cfg = _leer_cfg()
            cfg["noise_filter"] = max(0, min(int(nivel), 3))
            _guardar_cfg(cfg)
            if self.ui.on_config_saved:
                self.ui.on_config_saved(cfg)
            return {"ok": True, "nivel": cfg["noise_filter"]}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def set_escucha_continua(self, enabled, ventana=None):
        """Guarda los ajustes de escucha continua y los aplica al instante.

        No hace falta reconectar la sesión para esto: el gestor de atención
        recarga sus parámetros en caliente.
        """
        try:
            cfg = _leer_cfg()
            cfg["continuous_listening"] = bool(enabled)
            if ventana is not None:
                # Se acota a un rango sensato: menos de 3s corta frases y más de
                # 60s deja el micrófono abierto más de lo razonable.
                cfg["attention_window_sec"] = max(3, min(int(ventana), 60))
            _guardar_cfg(cfg)

            jarvis = getattr(self.ui, "_jarvis_instance", None)
            if jarvis and getattr(jarvis, "atencion", None):
                jarvis.atencion.aplicar_config(cfg)
            return {
                "ok": True,
                "enabled": bool(enabled),
                "ventana": cfg.get("attention_window_sec", 10),
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def ir_a_widget(self):
        """Manda VIERNES al widget flotante (desde un botón de la interfaz)."""
        if not _plan_permite("background"):
            return {"ok": False, "error": "El modo segundo plano requiere el plan Premium."}
        try:
            self.ui.ir_a_widget()
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def toggle_maximize(self):
        if self.ui._window:
            if getattr(self.ui, "_is_maximized", False):
                self.ui._window.restore()
                self.ui._is_maximized = False
            else:
                self.ui._window.maximize()
                self.ui._is_maximized = True

    def close_window(self):
        # Con el modo segundo plano activo, cerrar NO termina el programa:
        # la ventana se oculta y VIERNES sigue disponible en el widget flotante.
        if self.ui.background_mode:
            self.ui.ir_a_widget()
            return
        os._exit(0)

    def save_settings(self, gemini_key, openrouter_key, voice, gpu, timezone_str, location="", mic_device=None, output_device=None, lat="", lon=""):
        """Guarda la configuración. `gemini_key` y `openrouter_key` aceptan una
        cadena (una sola clave) o una lista de claves (pool con rotación)."""
        try:
            cfg = _leer_cfg()

            from config.api_pool import set_keys, reset as _reset_pool
            _norm = lambda v: v if isinstance(v, list) else ([v] if v else [])
            set_keys(cfg, "gemini", _norm(gemini_key))
            set_keys(cfg, "openrouter", _norm(openrouter_key))
            _reset_pool()
            cfg["jarvis_voice"] = voice
            cfg["gpu_acceleration"] = gpu
            # La zona horaria SIEMPRE se toma del sistema, ya no se guarda en config
            cfg.pop("timezone", None)
            # --- Ubicación ---
            # Antes solo se guardaba el texto: si el usuario la escribía a mano
            # (sin usar el botón de detección) llegaban lat/lon vacíos, así que
            # user_lat/user_lon y user_coords_precise se quedaban con los de la
            # detección ANTERIOR. Resultado: el texto cambiaba pero el clima y
            # los mapas seguían apuntando a la ciudad vieja, y parecía que la
            # ubicación "no se dejaba cambiar".
            #
            # Desde que existe el formulario por niveles, la ubicación se guarda
            # antes por save_structured_location y aquí llega ya resuelta, así
            # que este bloque solo actúa como respaldo. Un `location` vacío YA NO
            # borra nada: el borrado tiene su propio botón (clear_user_location)
            # y tratarlo como "borrar" hacía perder la ubicación detectada
            # automáticamente con solo guardar el resto de los ajustes.
            location = (location or "").strip()
            loc_previa = (cfg.get("user_location") or "").strip()
            if not location:
                pass
            elif lat and lon:
                cfg["user_location"] = location
                cfg["user_lat"] = str(lat)
                cfg["user_lon"] = str(lon)
                # Coords desde el botón de detección => GPS preciso.
                cfg["user_coords_precise"] = True
            elif location.lower() != loc_previa.lower():
                cfg["user_location"] = location
                # Texto nuevo escrito a mano: geocodificarlo para recalcular
                # coordenadas y país en vez de arrastrar los anteriores.
                try:
                    from actions.geolocation import geocode_text, country_code_from_name
                    geo = geocode_text(location)
                except Exception:
                    geo = None
                    country_code_from_name = None
                if geo and geo.get("lat") and geo.get("lon"):
                    cfg["user_lat"] = geo["lat"]
                    cfg["user_lon"] = geo["lon"]
                    cfg["user_coords_precise"] = True
                    if geo.get("city"):
                        cfg["user_city"] = geo["city"]
                    if geo.get("country_code"):
                        cfg["user_country_code"] = geo["country_code"]
                else:
                    # No se pudo geocodificar: descartar las coords y la ciudad
                    # viejas para que el clima use el texto nuevo y no otro lugar.
                    cfg["user_lat"] = ""
                    cfg["user_lon"] = ""
                    cfg["user_coords_precise"] = False
                    cfg["user_city"] = location.split(",")[0].strip()
                    try:
                        cc = country_code_from_name(location) if country_code_from_name else ""
                    except Exception:
                        cc = ""
                    if cc:
                        cfg["user_country_code"] = cc
                    else:
                        cfg.pop("user_country_code", None)
            cfg["mic_device"] = int(mic_device) if mic_device is not None and str(mic_device) != "-1" else None
            # Validar que el dispositivo de salida realmente tenga canales de salida.
            _out_dev = int(output_device) if output_device is not None and str(output_device) != "-1" else None
            if _out_dev is not None:
                try:
                    import sounddevice as sd
                    if int(sd.query_devices(_out_dev).get("max_output_channels", 0)) < 1:
                        _out_dev = None  # es un micrófono u otro sin salida -> predeterminado
                except Exception:
                    _out_dev = None
            cfg["output_device"] = _out_dev

            _guardar_cfg(cfg)

            # Verificar que realmente se escribió en disco. Sin esto, un fallo
            # de permisos (típico al instalar en Program Files) se veía como
            # "guardado correctamente" y al reabrir la app no había nada.
            verif = _leer_cfg()
            from config.api_pool import get_keys
            if _norm(gemini_key) and not get_keys("gemini", verif):
                return {
                    "ok": False,
                    "error": "No se pudo guardar en disco. Revisa los permisos "
                             f"de {_config_dir()}",
                }

            # La config ya está escrita en disco. Si avisar a VIERNES falla
            # (por ejemplo porque el event loop de la sesión murió), eso no
            # invalida el guardado: se registra y se sigue, en vez de mostrarle
            # al usuario "Error al guardar" sobre algo que sí se guardó.
            if self.ui.on_config_saved:
                try:
                    self.ui.on_config_saved(cfg)
                except Exception as e:
                    print(f"[CONFIG] Guardado OK, pero no se pudo avisar a la sesión: {e}")
            # Refrescar la caché de ubicación con la nueva config.
            try:
                from actions.geolocation import invalidate_cache
                invalidate_cache()
            except Exception:
                pass
            print(f"[CONFIG] Guardada en {_config_dir() / 'api_keys.json'}")
            return {"ok": True}
        except Exception as e:
            print(f"[CONFIG] Error al guardar: {e}")
            return {"ok": False, "error": str(e)}

    def save_api_keys(self, provider, keys):
        """Guarda la lista de API keys de UN proveedor ('gemini'|'openrouter').

        La usa el gestor de APIs del modal de Configuración. Solo toca las
        claves de ese proveedor, no el resto de la config. Verifica en disco
        antes de responder ok, para que un fallo de permisos no pase por
        guardado exitoso.
        """
        try:
            provider = str(provider)
            from config.api_pool import _FIELDS
            if provider not in _FIELDS:
                return {"ok": False, "error": "Proveedor inválido."}

            if isinstance(keys, str):
                keys = [keys]
            limpias = [str(k).strip() for k in (keys or []) if str(k).strip()]

            from config.api_pool import get_keys, set_keys, reset as _reset_pool
            cfg = _leer_cfg()
            set_keys(cfg, provider, limpias)
            _guardar_cfg(cfg)
            _reset_pool()

            # Verificar que realmente quedó escrito en disco.
            guardadas = get_keys(provider, _leer_cfg())
            if limpias and not guardadas:
                return {
                    "ok": False,
                    "error": "No se pudo guardar en disco. Revisa los permisos "
                             f"de {_config_dir()}",
                }

            print(f"[CONFIG] {provider}: {len(guardadas)} key(s) guardada(s).")
            # Ya está en disco: un fallo al avisar a la sesión no lo invalida.
            if self.ui.on_config_saved:
                try:
                    self.ui.on_config_saved(cfg)
                except Exception as e:
                    print(f"[CONFIG] Guardado OK, pero no se pudo avisar a la sesión: {e}")
            return {"ok": True, "keys": guardadas}
        except Exception as e:
            print(f"[CONFIG] Error guardando keys de {provider}: {e}")
            return {"ok": False, "error": str(e)}

    def set_text_provider(self, provider):
        """Proveedor que se prueba primero para el texto ("" = el orden de siempre)."""
        try:
            from core.proveedores import PROVEEDORES
            provider = str(provider or "")
            if provider and provider not in PROVEEDORES:
                return {"ok": False, "error": "Proveedor inválido."}
            cfg = _leer_cfg()
            if provider and provider != "chatgpt":
                from config.api_pool import get_keys
                if not get_keys(provider, cfg):
                    from core.proveedores import NOMBRES
                    return {"ok": False, "error": f"Primero pega la clave de {NOMBRES.get(provider, provider)} "
                                                  "en su tarjeta (APIs) y guárdala."}
            cfg["proveedor_texto"] = provider
            _guardar_cfg(cfg)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def set_conversation_model(self, provider):
        """Modelo que piensa las respuestas de la conversación ("" = Gemini Live, como siempre)."""
        try:
            from core.proveedores import PROVEEDORES
            provider = str(provider or "")
            if provider and provider != "chatgpt" and provider not in PROVEEDORES:
                return {"ok": False, "error": "Proveedor inválido."}
            cfg = _leer_cfg()
            if provider and provider != "chatgpt":
                from config.api_pool import get_keys
                if not get_keys(provider, cfg):
                    from core.proveedores import NOMBRES
                    return {"ok": False, "error": f"Primero pega la clave de {NOMBRES.get(provider, provider)} "
                                                  "en su tarjeta (APIs) y guárdala."}
            cfg["cerebro_conversacion"] = provider
            _guardar_cfg(cfg)
            if self.ui.on_config_saved:      # el motor reconecta la sesión con el modo nuevo
                self.ui.on_config_saved(cfg)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_model_usage(self, dias=30):
        try:
            from core import uso_modelos
            from core.proveedores import NOMBRES
            r = uso_modelos.resumen(max(1, min(int(dias or 30), 90)))
            r["nombres"] = {**NOMBRES, "claude_code": "Claude Code", "codex": "Codex", "gemini_cli": "Gemini CLI"}
            return r
        except Exception as e:
            return {"proveedores": [], "error": str(e)}

    def delete_api_key(self, which, index=None):
        """Elimina API key(s) del archivo de config.

        which: 'gemini' | 'openrouter' | 'all'
        index: si se indica, borra SOLO esa clave del pool (0 = la primera).
               Si es None, borra todas las del proveedor.
        """
        try:
            cfg = _leer_cfg()

            from config.api_pool import get_keys, set_keys, reset as _reset_pool

            from config.api_pool import _FIELDS
            proveedores = (list(_FIELDS) if str(which) == "all"
                           else [str(which)] if str(which) in _FIELDS else [])

            if not proveedores:
                return {"ok": False, "error": "Clave inválida."}

            for prov in proveedores:
                claves = get_keys(prov, cfg)
                if index is None:
                    claves = []
                else:
                    i = int(index)
                    if 0 <= i < len(claves):
                        claves.pop(i)
                set_keys(cfg, prov, claves)

            _reset_pool()
            _guardar_cfg(cfg)
            print(f"[CONFIG] API key(s) eliminada(s): {proveedores} idx={index}")
            if self.ui.on_config_saved:
                try:
                    self.ui.on_config_saved(cfg)
                except Exception as e:
                    print(f"[CONFIG] Borrado OK, pero no se pudo avisar a la sesión: {e}")
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def save_location_coords(self, lat, lon):
        """Guarda las coordenadas GPS PRECISAS del usuario (desde el botón de config).

        Marca las coordenadas como precisas para que VIERNES (geolocation.py) las
        priorice sobre la detección por IP y reporte la misma ubicación exacta.
        """
        try:
            cfg = _leer_cfg()
            cfg["user_lat"] = str(lat)
            cfg["user_lon"] = str(lon)
            cfg["user_coords_precise"] = True
            import time as _t
            cfg["user_coords_updated"] = _t.strftime("%Y-%m-%dT%H:%M:%S")
            # Resolver el país de estas coordenadas: las noticias lo necesitan
            # para traer la edición local correcta.
            try:
                import urllib.request as _ur, json as _json, urllib.parse as _up
                _params = _up.urlencode({
                    "lat": str(lat), "lon": str(lon), "format": "json",
                    "addressdetails": "1", "accept-language": "es", "zoom": "10",
                })
                _req = _ur.Request(
                    f"https://nominatim.openstreetmap.org/reverse?{_params}",
                    headers={"User-Agent": "VIERNES/1.0"},
                )
                with _ur.urlopen(_req, timeout=6) as _r:
                    _a = (_json.loads(_r.read().decode()) or {}).get("address") or {}
                _cc = (_a.get("country_code") or "").upper()
                if len(_cc) == 2:
                    cfg["user_country_code"] = _cc
            except Exception:
                pass
            _guardar_cfg(cfg)
            # Invalidar la caché en memoria de geolocation para que use las nuevas coords.
            try:
                from actions.geolocation import invalidate_cache
                invalidate_cache()
            except Exception:
                pass
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---- Idioma en el que habla VIERNES ----

    @staticmethod
    def _tabla_idiomas():
        """Tabla de idiomas, venga de donde venga.

        Se prueban tres sitios, en este orden:
          1. `main`, que es donde vivía y donde puede estar actualizada.
          2. `__main__`, que es el nombre REAL del script de arranque en la app
             empaquetada: ahí `import main` falla, y ese fallo era justo el que
             dejaba el desplegable de idiomas con solo "Automático" y "español".
          3. `config/idiomas.py`, la copia del repo, que siempre está.

        Devuelve (IDIOMAS_JARVIS, IDIOMA_DEFAULT, IDIOMA_AUTO, normalizar_idioma).
        """
        import importlib
        for modulo in ("main", "__main__"):
            try:
                m = importlib.import_module(modulo)
                if all(hasattr(m, a) for a in
                       ("IDIOMAS_JARVIS", "IDIOMA_DEFAULT", "IDIOMA_AUTO", "normalizar_idioma")):
                    return (m.IDIOMAS_JARVIS, m.IDIOMA_DEFAULT,
                            m.IDIOMA_AUTO, m.normalizar_idioma)
            except Exception:
                pass
        from config.idiomas import (IDIOMAS_JARVIS, IDIOMA_DEFAULT, IDIOMA_AUTO,
                                    normalizar_idioma)
        return IDIOMAS_JARVIS, IDIOMA_DEFAULT, IDIOMA_AUTO, normalizar_idioma

    def get_languages(self):
        """Idiomas disponibles y el que está elegido ahora.

        El primer elemento es el modo automático (responder en el idioma del
        usuario); el resto son idiomas fijos ordenados por nombre.
        """
        try:
            (IDIOMAS_JARVIS, IDIOMA_DEFAULT, IDIOMA_AUTO,
             normalizar_idioma) = self._tabla_idiomas()
        except Exception as e:
            return {"ok": False, "error": str(e), "items": []}
        cfg = _leer_cfg()
        # normalizar_idioma traduce los códigos viejos que ya no acepta la API
        # (es-ES -> es-US), así el selector no muestra una opción inexistente.
        actual = normalizar_idioma(cfg.get("jarvis_language")) or IDIOMA_DEFAULT
        items = [{"code": c, "name": n} for c, n in IDIOMAS_JARVIS.items()]
        items.sort(key=lambda i: i["name"])
        items.insert(0, {
            "code": IDIOMA_AUTO,
            "name": "Automático (el idioma en el que le hables)",
            "auto": True,
        })
        return {"ok": True, "items": items, "current": actual}

    def set_language(self, code):
        """Guarda el idioma y reconecta la sesión para que se aplique ya.

        No basta con guardarlo: el idioma va en el prompt y en la config de voz,
        que se arman al conectar. Sin reconectar, VIERNES seguiría hablando en el
        idioma anterior hasta el siguiente arranque.
        """
        try:
            normalizar_idioma = self._tabla_idiomas()[3]
            # Se guarda SIEMPRE normalizado: un código que la API no acepte
            # cierra la sesión con un 1007 y la deja reintentando en bucle.
            code = normalizar_idioma(code)
            if not code:
                return {"ok": False, "error": "Idioma no disponible."}
            cfg = _leer_cfg()
            if cfg.get("jarvis_language") == code:
                return {"ok": True, "code": code, "changed": False}
            cfg["jarvis_language"] = code
            _guardar_cfg(cfg)
            if self.ui.on_config_saved:
                try:
                    self.ui.on_config_saved(cfg)
                except Exception as e:
                    print(f"[CONFIG] Idioma guardado, aviso a la sesión falló: {e}")
            return {"ok": True, "code": code, "changed": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---- Ubicación estructurada: país -> estado -> municipio -> dirección ----

    def get_countries(self):
        """Lista de países para el selector de Configuración."""
        try:
            from actions.geolocation import list_countries
            return {"ok": True, "items": list_countries()}
        except Exception as e:
            return {"ok": False, "error": str(e), "items": []}

    def search_states(self, country_code, query=""):
        """Sugerencias de estado/provincia/departamento dentro de un país."""
        try:
            from actions.geolocation import search_states
            return search_states(country_code, query)
        except Exception as e:
            return {"ok": False, "error": str(e), "items": []}

    def search_cities(self, country_code, query="", state=""):
        """Sugerencias de municipio/ciudad, acotadas al país y estado elegidos."""
        try:
            from actions.geolocation import search_cities
            return search_cities(country_code, query, state)
        except Exception as e:
            return {"ok": False, "error": str(e), "items": []}

    def get_structured_location(self):
        """Ubicación guardada por campos, para repoblar el formulario."""
        try:
            from actions.geolocation import get_structured_location
            return get_structured_location()
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def save_structured_location(self, country="", state="", city="", address=""):
        """Guarda la ubicación elegida por niveles y recalcula coordenadas."""
        try:
            from actions.geolocation import set_structured_location
            res = set_structured_location(country, state, city, address)
            if res.get("ok") and self.ui.on_config_saved:
                try:
                    self.ui.on_config_saved(_leer_cfg())
                except Exception as e:
                    print(f"[CONFIG] Ubicación guardada, aviso a la sesión falló: {e}")
            return res
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def clear_user_location(self):
        """Borra la ubicación guardada para que se vuelva a detectar/configurar."""
        try:
            from actions.geolocation import clear_location
            return {"ok": True, "deleted": clear_location()}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def set_user_location(self, texto):
        """Cambia la ubicación del usuario a partir de un texto y la geocodifica.

        Recalcula coordenadas y país, e invalida la caché, para que el cambio se
        refleje de inmediato en clima, mapas y noticias.
        """
        try:
            from actions.geolocation import set_manual_location
            return set_manual_location(str(texto or ""))
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_user_location_info(self):
        """Ubicación efectiva que está usando VIERNES ahora mismo (para diagnóstico)."""
        try:
            from actions.geolocation import get_current_location, country_name_from_code
            info = get_current_location(force_refresh=True)
            info["country_name"] = country_name_from_code(info.get("country_code") or "")
            return {"ok": True, **info}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_settings(self):
        try:
            cfg = _leer_cfg()
            # Ajustes con valor de fábrica: si nunca se guardaron, la interfaz
            # debe verlos ya activos y no apagados. La lectura de voz viene
            # encendida en todos los planes.
            cfg.setdefault("tts_enabled", True)
            # Exponer los pools de claves ya normalizados (incluye el formato
            # antiguo de una sola clave) para que la UI liste todas.
            try:
                from config.api_pool import get_keys, _FIELDS
                for _p in _FIELDS:
                    cfg[f"{_p}_api_keys"] = get_keys(_p, cfg)
            except Exception:
                pass
            return cfg
        except Exception:
            pass
        return {}

    # ---- Forma de dirigirse al usuario (señor / jefe / lo que elija) ----

    # Se usan si el usuario no configuró nada.
    _HONORIFICOS_DEFAULT = ["señor", "jefe"]
    _HONORIFICO_MAX = 6
    _HONORIFICO_LARGO = 24

    @classmethod
    def _normalizar_honorificos(cls, valores):
        """Limpia la lista: sin vacíos, sin repetidos, recortada y con tope."""
        if isinstance(valores, str):
            valores = [valores]
        if not isinstance(valores, list):
            return []
        limpios = []
        vistos = set()
        for v in valores:
            texto = str(v or "").strip()
            if not texto:
                continue
            texto = texto[:cls._HONORIFICO_LARGO]
            clave = texto.lower()
            if clave in vistos:
                continue
            vistos.add(clave)
            limpios.append(texto)
            if len(limpios) >= cls._HONORIFICO_MAX:
                break
        return limpios

    def get_honorifics(self):
        """Formas de tratamiento configuradas. Si no hay, devuelve las de fábrica."""
        try:
            cfg = _leer_cfg()
            guardados = self._normalizar_honorificos(cfg.get("user_honorifics"))
            return {
                "ok": True,
                "honorifics": guardados or list(self._HONORIFICOS_DEFAULT),
                "is_default": not guardados,
                "defaults": list(self._HONORIFICOS_DEFAULT),
                "max": self._HONORIFICO_MAX,
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def save_honorifics(self, honorifics):
        """Guarda cómo quiere el usuario que VIERNES se dirija a él.

        Una lista vacía vuelve a los valores de fábrica en vez de dejar a
        VIERNES sin ninguna forma de tratamiento.
        """
        try:
            limpios = self._normalizar_honorificos(honorifics)
            cfg = _leer_cfg()
            if limpios:
                cfg["user_honorifics"] = limpios
            else:
                cfg.pop("user_honorifics", None)
            _guardar_cfg(cfg)

            efectivos = limpios or list(self._HONORIFICOS_DEFAULT)
            print(f"[CONFIG] Tratamiento del usuario: {', '.join(efectivos)}")

            # Los módulos de actions cachean el tratamiento unos segundos:
            # invalidarlo hace que el cambio se note en la respuesta siguiente.
            try:
                from actions.tratamiento import invalidar_cache
                invalidar_cache()
            except Exception:
                pass

            # Reconectar la sesión para que el prompt tome las formas nuevas.
            if self.ui.on_config_saved:
                try:
                    self.ui.on_config_saved(cfg)
                except Exception as e:
                    print(f"[CONFIG] Guardado OK, aviso a la sesión falló: {e}")

            return {
                "ok": True,
                "honorifics": efectivos,
                "is_default": not limpios,
            }
        except Exception as e:
            print(f"[CONFIG] Error guardando el tratamiento: {e}")
            return {"ok": False, "error": str(e)}

    # ---- Tonos de aviso (recordatorios, alarmas, tareas, notificaciones) ----

    def get_sound_settings(self):
        """Tonos elegidos por evento + catálogo disponible, para la interfaz."""
        try:
            from actions import sonidos
            return {
                "ok": True,
                "settings": sonidos.ajustes(),
                "catalog": sonidos.catalogo(),
                "events": sonidos.EVENTOS,
                "when": sonidos.CUANDO_SUENA,
                "defaults": dict(sonidos.DEFECTOS),
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def save_sound_setting(self, event, tone):
        """Guarda el tono de UN evento. `tone` puede ser 'ninguno' (silencio)."""
        try:
            from actions import sonidos
            ev = str(event or "").strip().lower()
            tn = str(tone or "").strip().lower()
            if ev not in sonidos.DEFECTOS:
                return {"ok": False, "error": "Evento desconocido."}
            if tn not in sonidos.TONOS:
                return {"ok": False, "error": "Tono desconocido."}

            clave_cfg = sonidos._CLAVES[ev]

            cfg = _leer_cfg()
            # Si coincide con el de fábrica no se guarda, para no ensuciar
            # la config con valores que ya son el defecto.
            if tn == sonidos.DEFECTOS[ev]:
                cfg.pop(clave_cfg, None)
            else:
                cfg[clave_cfg] = tn
            _guardar_cfg(cfg)
            print(f"[CONFIG] Tono de {ev}: {tn}")
            return {"ok": True, "event": ev, "tone": tn}
        except Exception as e:
            print(f"[CONFIG] Error guardando el tono: {e}")
            return {"ok": False, "error": str(e)}

    def test_sound(self, tone):
        """Suena una muestra del tono, para el botón de escuchar."""
        try:
            from actions import sonidos
            tn = str(tone or "").strip().lower()
            if tn not in sonidos.TONOS:
                return {"ok": False, "error": "Tono desconocido."}
            return {"ok": True, "played": sonidos.probar(tn)}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---- Color de la esfera (interfaz de voz + widget flotante) ----

    # Debe coincidir con las claves de assets/temas_esfera.js
    # Ordenados por tono, recorriendo el círculo cromático.
    _TEMAS_ESFERA = (
        "cyan", "azul", "indigo", "violeta", "magenta",
        "rosa", "rojo", "coral", "naranja", "oro", "lima",
        "verde", "esmeralda", "hielo", "acero", "arena",
        "grafito",
    )
    _TEMA_ESFERA_DEFECTO = "cyan"

    def get_app_version(self):
        """Versión de la app, para la cabecera de la interfaz."""
        v = _version_app()
        return {"ok": bool(v), "version": v}

    def check_updates(self, forzar=False):
        """Versión instalada (config/actualizaciones.py). No consulta ningún servidor."""
        try:
            from config.actualizaciones import comprobar
            r = comprobar(_version_app(), forzar=bool(forzar))
            if r.get("hay_actualizacion"):
                print(f"[ACTUALIZAR] Hay una versión nueva: {r.get('ultima')} (instalada {r.get('instalada')}).")
            return r
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def open_update_page(self):
        """Abre la página para descargar la versión nueva (siempre la misma URL, no la decide el JS)."""
        try:
            import webbrowser
            from config.actualizaciones import URL_ACTUALIZAR
            webbrowser.open(URL_ACTUALIZAR)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_sphere_theme(self):
        """Tema de color elegido para la esfera."""
        try:
            cfg = _leer_cfg()
            from core.apariencia import hex_valido
            tema = str(cfg.get("sphere_theme") or "").strip().lower()
            if tema not in self._TEMAS_ESFERA and not hex_valido(tema):
                tema = self._TEMA_ESFERA_DEFECTO
            return {
                "ok": True,
                "theme": tema,
                "themes": list(self._TEMAS_ESFERA),
                "default": self._TEMA_ESFERA_DEFECTO,
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def save_sphere_theme(self, theme):
        """Guarda el color de la esfera y lo propaga al widget flotante."""
        try:
            tema = str(theme or "").strip().lower()
            from core.apariencia import hex_valido
            if tema not in self._TEMAS_ESFERA and not hex_valido(tema):
                return {"ok": False, "error": "Tema desconocido."}

            cfg = _leer_cfg()
            if tema == self._TEMA_ESFERA_DEFECTO:
                cfg.pop("sphere_theme", None)   # el defecto no se guarda
            else:
                cfg["sphere_theme"] = tema
            _guardar_cfg(cfg)
            print(f"[CONFIG] Color de la esfera: {tema}")

            # Si el widget flotante está abierto, que cambie al instante en vez
            # de esperar a que se reabra.
            try:
                self.ui.aplicar_tema_widget(tema)
            except Exception:
                pass

            return {"ok": True, "theme": tema}
        except Exception as e:
            print(f"[CONFIG] Error guardando el color de la esfera: {e}")
            return {"ok": False, "error": str(e)}

    # ---- Preferencias visuales de la interfaz (tema, colores, fuente, fondo) ----
    # El color de acento NO va aquí: es el de la esfera (sphere_theme).

    def get_ui_prefs(self):
        """Preferencias visuales guardadas, con defecto para lo que falte o no valga."""
        try:
            from core import apariencia
            return {"ok": True, "prefs": apariencia.leer(_leer_cfg().get("ui_prefs"))}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _guardar_apariencia(self, cfg, prefs):
        if prefs:
            cfg["ui_prefs"] = prefs
        else:
            cfg.pop("ui_prefs", None)
        _guardar_cfg(cfg)
        try:
            self.ui.aplicar_apariencia_widget()
        except Exception:
            pass

    def save_ui_prefs(self, cambios):
        """Guarda una o varias preferencias visuales. Rechaza claves o valores desconocidos."""
        try:
            from core import apariencia
            cfg = _leer_cfg()
            try:
                prefs = apariencia.combinar(cfg.get("ui_prefs"), cambios)
            except ValueError as e:
                return {"ok": False, "error": f"Valor no válido: {e}"}
            self._guardar_apariencia(cfg, prefs)
            return {"ok": True}
        except Exception as e:
            print(f"[CONFIG] Error guardando la apariencia: {e}")
            return {"ok": False, "error": str(e)}

    def recordar_look(self):
        """Foto del aspecto actual, para «Volver a mi look anterior»."""
        try:
            cfg = _leer_cfg()
            cfg["look_anterior"] = {"ui_prefs": cfg.get("ui_prefs") or {}, "sphere_theme": cfg.get("sphere_theme") or ""}
            _guardar_cfg(cfg)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def volver_look(self):
        try:
            from core import apariencia
            cfg = _leer_cfg()
            previo = cfg.get("look_anterior")
            if not isinstance(previo, dict):
                return {"ok": False, "error": "No hay un look anterior guardado."}
            base = apariencia.leer({})
            prefs = {k: v for k, v in apariencia.leer(previo.get("ui_prefs")).items() if v != base[k]}
            r = self.save_sphere_theme(previo.get("sphere_theme") or self._TEMA_ESFERA_DEFECTO)
            if not r.get("ok"):
                return r
            self._guardar_apariencia(_leer_cfg(), prefs)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # La imagen de fondo va en su propio archivo: no debe engordar la config.
    def get_fondo_imagen(self):
        try:
            from core import apariencia
            p = _config_dir() / "fondo_ui.txt"
            url = p.read_text(encoding="ascii") if p.is_file() else ""
            return {"ok": True, "imagen": url if apariencia.imagen_valida(url) else ""}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def save_fondo_imagen(self, data_url):
        """Guarda la imagen de fondo (data URL); vacío = quitarla."""
        try:
            from core import apariencia
            p = _config_dir() / "fondo_ui.txt"
            if not data_url:
                p.unlink(missing_ok=True)
                return {"ok": True}
            if not apariencia.imagen_valida(data_url):
                return {"ok": False, "error": "La imagen debe ser JPG, PNG o WebP de hasta 4 MB."}
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(data_url, encoding="ascii")
            os.replace(tmp, p)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_planes(self, forzar=False):
        try:
            from core import uso_planes
            from core.proveedores import LIMITES, NOMBRES
            extra = [{"nombre": NOMBRES.get(p, p), "ventanas": [{"nombre": "Cuota", **v}]} for p, v in LIMITES.items()]
            return {"ok": True, "planes": uso_planes.planes(bool(forzar)) + extra}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---- Agentes locales, conectores y tareas en curso ----

    def get_agentes(self, forzar=False):
        try:
            from core import agentes
            from motor import ia_locales
            return {"ok": True, "lista": agentes.estado(ia_locales.detectar(bool(forzar)))}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def iniciar_sesion_agente(self, ident):
        try:
            from core import agentes
            return agentes.iniciar_sesion(ident)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def instalar_agente(self, ident):
        """La interfaz ya confirmó con el usuario; el comando sale de la lista fija de core/agentes."""
        try:
            from core import agentes
            return agentes.instalar(ident)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---- Spotify (sin cuenta: sesión de medios de Windows) ----

    def get_spotify(self):
        try:
            from core import tarjeta_spotify
            return tarjeta_spotify.estado()
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def spotify_orden(self, accion):
        try:
            from core import tarjeta_spotify
            return tarjeta_spotify.orden(str(accion))
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def abrir_spotify(self):
        from core import tarjeta_spotify
        return tarjeta_spotify.abrir()

    def get_actividad(self):
        """Conectores configurados y trabajo en segundo plano. Solo lee lo local (sin red)."""
        try:
            cfg = _leer_cfg()
            conectores = []
            try:
                from actions import telegram_bot as _tg
                conectores.append({"nombre": "Telegram", "estado": "activo" if _tg.is_running() and _tg._get_token()
                                   else ("configurado" if _tg._get_token() else "sin configurar")})
            except Exception:
                pass
            try:
                from actions.google_auth import status as _gs
                st = _gs()
                conectores.append({"nombre": "Google", "estado": "conectado" if st.get("gmail_token") or st.get("calendar_token")
                                   else "sin configurar"})
            except Exception:
                pass
            conectores.append({"nombre": "GitHub", "estado": "configurado" if str(cfg.get("github_token") or "").strip()
                               else "sin configurar"})
            sp = self.get_spotify()
            if sp.get("ok"):
                conectores.append({"nombre": "Spotify", "estado": "sonando" if sp["sonando"]
                                   else ("abierto" if sp["abierto"] else "cerrado")})
            g = getattr(self.ui, "_gancho_motor", None)
            motor = g() if g is not None else None
            tareas = ["Un agente de código está trabajando"] if getattr(motor, "_pia_ocupado", False) else []
            return {"ok": True, "conectores": conectores, "tareas": tareas}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---- Atajos de teclado globales ----

    def get_hotkey_settings(self):
        """Devuelve la config de atajos + las combinaciones disponibles."""
        try:
            from config.hotkeys import (
                ACTIONS, AVAILABLE_COMBOS, load_config, get_manager,
            )
            cfg = load_config()
            mgr = get_manager()
            estado = mgr.state() if mgr else {}
            return {
                "ok": True,
                "enabled": cfg["enabled"],
                "toggle_mic": cfg["hotkey_toggle_mic"],
                "interrupt": cfg["hotkey_interrupt"],
                "combos": list(AVAILABLE_COMBOS),
                "labels": {clave: label for clave, _hid, label in ACTIONS},
                "errors": estado.get("errors", []),
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def save_hotkey_settings(self, enabled, toggle_mic, interrupt):
        """Guarda los atajos y los re-registra en caliente (sin reiniciar).

        Si Windows rechaza alguna combinación (por ejemplo porque otra app ya
        la tiene tomada), la config queda guardada pero se avisa en `warnings`
        para que el usuario elija otra.
        """
        try:
            from config.hotkeys import save_config, validate, reload as _reload

            enabled = bool(enabled)
            error = validate(toggle_mic, interrupt)
            if error:
                return {"ok": False, "error": error}

            cfg = save_config(enabled, toggle_mic, interrupt)
            _reload()

            # Dar un instante al hilo de hotkeys para re-registrar y reportar.
            import time
            time.sleep(0.25)
            warnings = []
            try:
                from config.hotkeys import get_manager
                mgr = get_manager()
                if mgr:
                    warnings = mgr.state().get("errors", [])
            except Exception:
                pass

            estado = "activados" if enabled else "desactivados"
            print(f"[HOTKEY] Atajos {estado}: "
                  f"{cfg['hotkey_toggle_mic']} / {cfg['hotkey_interrupt']}")
            return {
                "ok": True,
                "enabled": cfg["enabled"],
                "toggle_mic": cfg["hotkey_toggle_mic"],
                "interrupt": cfg["hotkey_interrupt"],
                "warnings": warnings,
            }
        except Exception as e:
            print(f"[HOTKEY] Error al guardar: {e}")
            return {"ok": False, "error": str(e)}

    def get_telegram_settings(self):
        """Devuelve la configuracion actual del bot de Telegram."""
        try:
            cfg = _leer_cfg()
            ids = cfg.get("telegram_allowed_chat_ids", [])
            if isinstance(ids, (int, str)):
                ids = [ids]
            return {
                "ok": True,
                "token": cfg.get("telegram_bot_token", "") or "",
                "allowed_ids": ", ".join(str(i) for i in ids),
                "model": cfg.get("telegram_model", "google/gemini-2.5-flash"),
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def save_telegram_settings(self, token, allowed_ids, model=""):
        """Guarda la config del bot y lo arranca, detiene o reinicia segun el token.

        - Sin token: se detiene el bot (antes quedaba corriendo para siempre).
        - Token nuevo o distinto: se reinicia para que tome el token correcto.
        - Mismo token y ya corriendo: no se toca nada.
        """
        try:
            cfg = _leer_cfg()
            cfg["telegram_bot_token"] = (token or "").strip()
            # Parsear ids separados por coma / espacio / salto de linea
            ids = []
            for chunk in re.split(r"[,\s]+", str(allowed_ids or "")):
                chunk = chunk.strip()
                if not chunk:
                    continue
                try:
                    ids.append(int(chunk))
                except ValueError:
                    pass
            cfg["telegram_allowed_chat_ids"] = ids
            cfg["telegram_model"] = (model or "").strip() or "google/gemini-2.5-flash"
            _guardar_cfg(cfg)

            nuevo_token = cfg["telegram_bot_token"]
            started = False
            stopped = False
            verified = None

            try:
                from actions import telegram_bot as _tg
            except Exception as e:
                return {"ok": True, "started": False, "warning": str(e)}

            try:
                if not nuevo_token:
                    # Se borraron las credenciales: hay que apagar el bot.
                    stopped = _tg.stop_telegram_bot()
                else:
                    verified = _tg.verify_token(nuevo_token)
                    if _tg.is_running() and _tg.running_token() == nuevo_token:
                        started = True          # ya andaba con este mismo token
                    else:
                        started = _tg.restart_telegram_bot()
            except Exception as e:
                return {"ok": True, "started": False, "warning": str(e)}

            return {
                "ok": True,
                "started": started,
                "stopped": stopped,
                "running": _tg.is_running(),
                "verified": verified,
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def set_telegram_enabled(self, enabled):
        """Activa o desactiva el bot a mano, sin tocar el token guardado."""
        try:
            from actions import telegram_bot as _tg
            if enabled:
                if not _tg._get_token():
                    return {"ok": False, "error": "No hay token guardado."}
                verified = _tg.verify_token(_tg._get_token())
                if not verified.get("ok"):
                    return {"ok": False, "error": verified.get("error", "Token invalido")}
                _tg.start_telegram_bot()
            else:
                _tg.stop_telegram_bot()
            return {
                "ok": True,
                "running": _tg.is_running(),
                "username": getattr(_tg, "_bot_username", "") or "",
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_telegram_status(self):
        """Devuelve el estado del bot: configurado, corriendo y username."""
        try:
            from actions import telegram_bot as _tg
            token = _tg._get_token()
            # running exige token vigente: sin credenciales no puede estar
            # "activo" aunque haya quedado un hilo dando vueltas.
            return {
                "ok": True,
                "configured": bool(token),
                "running": _tg.is_running(),
                "username": getattr(_tg, "_bot_username", "") or "",
                # True si el hilo corre con un token distinto al guardado
                # (el usuario cambio el token y no reinicio todavia).
                "stale": bool(token and _tg.is_running()
                              and _tg.running_token() != token),
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def telegram_clear_chat(self, conv_id):
        """Limpia los mensajes de la conversacion de Telegram sin eliminar el archivo."""
        try:
            from memory.conversation_manager import load_conversation, _save_conversation
            conv = load_conversation(conv_id)
            if conv:
                conv["messages"] = []
                _save_conversation(conv)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_google_status(self):
        """Devuelve el estado de la configuracion de Google (credenciales y tokens)."""
        try:
            # Se consulta al MISMO módulo que usan las herramientas de Gmail y
            # Calendar. Así la interfaz no puede decir "conectado" mientras
            # VIERNES no encuentra el archivo (que era justo el síntoma del bug
            # en la app empaquetada).
            from actions.google_auth import status as _google_status
            st = _google_status()
            print(f"[GOOGLE] Estado: {st}")
            # Lo mismo que lee la herramienta de Gmail (motor.json primero), no otra fuente.
            gmail_user, gmail_pass = _gmail_efectivo()

            from actions.cuentas_google import cargar_cuentas
            cuentas = cargar_cuentas(solo_con_password=False)

            return {
                "ok": True,
                "credentials": st["credentials"],
                "gmail_token": st["gmail_token"],
                "calendar_token": st["calendar_token"],
                "config_dir": st["config_dir"],
                "gmail_configured": bool(gmail_user and gmail_pass),
                "gmail_user": gmail_user,
                # [AUDITORÍA] La contraseña ya no se devuelve al JS en claro.
                "gmail_has_password": bool(gmail_pass),
                "gmail_guardado_en": "config/motor.json y config/llaves.json" if gmail_pass else "",
                # Varias cuentas (la primera es la principal). Sin contraseñas.
                "gmail_cuentas": [{
                    "user": c["user"], "nombre": c.get("nombre", ""), "principal": i == 0,
                    "calendario": c.get("calendario", True) is not False, "has_password": bool(c.get("password")),
                } for i, c in enumerate(cuentas)],
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ── Varias cuentas de Google (actions/cuentas_google.py) ──────────────────
    def _cuentas_google(self) -> list:
        from actions.cuentas_google import cargar_cuentas
        try:
            _leer_motor_json()      # si motor.json está dañado, no se toca nada
        except Exception as e:
            raise RuntimeError(f"No pude leer config/motor.json ({e}); no guardé nada para no dañarlo.")
        # Si aún no hay sección "gmail" en motor.json, la cuenta vieja de llaves.json se migra al guardar.
        return cargar_cuentas(solo_con_password=False)

    def _guardar_cuentas_google(self, cuentas: list) -> None:
        """motor.json (lo que usan las herramientas) + espejo de la principal en llaves.json (compatibilidad V3)."""
        from actions.cuentas_google import guardar_cuentas
        guardar_cuentas(cuentas)        # si motor.json no existe lo crea; si está dañado, lanza y no escribe
        cfg = _leer_cfg()
        if cuentas:
            cfg["gmail_user"] = cuentas[0]["user"]
            cfg["gmail_app_password"] = cuentas[0].get("password", "")
        else:
            cfg.pop("gmail_user", None)
            cfg.pop("gmail_app_password", None)
        _guardar_cfg(cfg)

    def save_gmail_credentials(self, user: str, password: str, nombre=None, calendario=None):
        """AÑADE una cuenta de Google (o actualiza la que tenga ese correo): correo + contraseña de aplicación.

        La primera cuenta que se añade es la principal. Las demás se suman a la lista
        (antes cada guardado reemplazaba la única cuenta).
        """
        try:
            u = (user or "").strip()
            p = (password or "").strip().replace(" ", "").replace("-", "")
            if not u or "@" not in u:
                return {"ok": False, "error": "Debes completar el correo de Gmail."}
            if p and len(p) != 16:
                return {"ok": False, "error": f"La contraseña de aplicación tiene 16 letras (pegaste {len(p)})."}

            cuentas = self._cuentas_google()
            existente = next((c for c in cuentas if c["user"].lower() == u.lower()), None)
            # Mismo correo y campo vacío: se conserva su contraseña.
            if not p and existente:
                p = existente.get("password", "")
            if not p:
                return {"ok": False, "error": f"Para vincular {u} debes ingresar su contraseña de aplicación (16 letras)."}

            if existente:
                existente["password"] = p
                if nombre is not None:
                    existente["nombre"] = str(nombre).strip()
                if calendario is not None:
                    existente["calendario"] = bool(calendario)
            else:
                cuentas.append({"user": u, "password": p, "nombre": str(nombre or "").strip(),
                                "calendario": True if calendario is None else bool(calendario)})
            self._guardar_cuentas_google(cuentas)

            # Comprobar que quedó legible donde lo busca la herramienta.
            from actions.cuentas_google import cargar_cuentas
            if not any(c["user"].lower() == u.lower() and c["password"] == p for c in cargar_cuentas()):
                return {"ok": False, "error": "Se escribió, pero al releer no coincide. Revisa config/motor.json."}

            print(f"[GOOGLE] Cuenta de Google {'actualizada' if existente else 'añadida'}: {u} "
                  f"({len(cuentas)} en total)")
            return {"ok": True, "user": u, "nueva": not existente, "total": len(cuentas),
                    "guardado_en": "config/motor.json y config/llaves.json"}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def remove_gmail_account(self, user: str):
        """Quita UNA cuenta. Si era la principal, la siguiente pasa a serlo."""
        try:
            cuentas = self._cuentas_google()
            quedan = [c for c in cuentas if c["user"].lower() != (user or "").strip().lower()]
            if len(quedan) == len(cuentas):
                return {"ok": False, "error": f"No hay ninguna cuenta {user}."}
            self._guardar_cuentas_google(quedan)
            if not quedan:
                _borrar_gmail_de_respaldos()
            print(f"[GOOGLE] Cuenta quitada: {user} (quedan {len(quedan)})")
            return {"ok": True, "total": len(quedan)}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def set_primary_gmail_account(self, user: str):
        """La cuenta indicada pasa a ser la principal (desde la que se envía y se crean eventos)."""
        try:
            cuentas = self._cuentas_google()
            elegida = next((c for c in cuentas if c["user"].lower() == (user or "").strip().lower()), None)
            if not elegida:
                return {"ok": False, "error": f"No hay ninguna cuenta {user}."}
            self._guardar_cuentas_google([elegida] + [c for c in cuentas if c is not elegida])
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def update_gmail_account(self, user: str, nombre=None, calendario=None):
        """Cambia el nombre corto ('Trabajo') o activa/apaga el calendario de una cuenta."""
        try:
            cuentas = self._cuentas_google()
            c = next((c for c in cuentas if c["user"].lower() == (user or "").strip().lower()), None)
            if not c:
                return {"ok": False, "error": f"No hay ninguna cuenta {user}."}
            if nombre is not None:
                c["nombre"] = str(nombre).strip()[:30]
            if calendario is not None:
                c["calendario"] = bool(calendario)
            self._guardar_cuentas_google(cuentas)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def test_calendar_credentials(self, user: str = "", password: str = ""):
        """Prueba el calendario (CalDAV) de una cuenta: la contraseña dada o la guardada para ese correo."""
        try:
            from actions.google_calendar import probar_calendario
            u = (user or "").strip()
            p = (password or "").strip()
            if u and not p:
                c = next((c for c in self._cuentas_google() if c["user"].lower() == u.lower()), None)
                p = (c or {}).get("password", "")
            return probar_calendario(u, p)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def disconnect_gmail(self):
        """Desvincula la cuenta de Gmail guardada."""
        try:
            cfg = _leer_cfg()
            if "gmail_user" in cfg or "gmail_app_password" in cfg:
                cfg.pop("gmail_user", None)
                cfg.pop("gmail_app_password", None)
                _guardar_cfg(cfg)

            try:
                m_data = _leer_motor_json()
                if m_data is not None:
                    m_data["gmail"] = None  # explícitamente desvinculado
                    _guardar_motor_json(m_data)
            except Exception as e:
                return {"ok": False, "error": f"No pude desvincular en config/motor.json: {e}"}
            _borrar_gmail_de_respaldos()

            print("[GOOGLE] Cuenta de Gmail desvinculada exitosamente.")
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def test_gmail_credentials(self, user: str = "", password: str = ""):
        """Prueba la conexión directa IMAP y SMTP."""
        try:
            from actions.gmail_control import test_mail_connection
            return test_mail_connection(user=user, password=password)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def save_google_credentials(self, content):
        """Guarda el contenido del archivo google_credentials.json."""
        try:
            cfg_dir = _config_dir()
            cfg_dir.mkdir(parents=True, exist_ok=True)
            path = cfg_dir / "google_credentials.json"
            # Validar que es JSON valido...
            datos = json.loads(content)
            # ...y que es de verdad un client_secrets de OAuth. Subir el JSON de
            # una cuenta de servicio (u otro archivo cualquiera) dejaba a VIERNES
            # fallando después, en el momento de autorizar, con un error opaco.
            if not isinstance(datos, dict) or not ({"installed", "web"} & set(datos)):
                return {
                    "ok": False,
                    "error": "Ese archivo no es el de credenciales OAuth. En Google Cloud Console crea un ID de cliente de tipo 'Aplicacion de escritorio' y sube el JSON que descarga (debe contener la clave \"installed\").",
                }
            path.write_text(content, encoding="utf-8")
            # Comprobar que quedó escrito donde las herramientas lo van a leer.
            if not path.is_file():
                return {"ok": False, "error": f"No pude guardar el archivo en {cfg_dir}."}
            print(f"[GOOGLE] Credenciales guardadas en {path}")
            return {"ok": True}
        except json.JSONDecodeError:
            return {"ok": False, "error": "El contenido no es JSON valido."}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def open_url_in_browser(self, url):
        """Abre una URL en el navegador del sistema."""
        try:
            import webbrowser
            from urllib.parse import urlparse
            # [AUDITORÍA] En Windows webbrowser.open usa os.startfile: una URL
            # file:///…/algo.exe venida del JS se EJECUTABA. Solo web y correo.
            if urlparse(str(url or "")).scheme.lower() not in ("http", "https", "mailto"):
                return {"ok": False, "error": "Solo se pueden abrir enlaces web (http/https)."}
            webbrowser.open(url)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def disconnect_google(self):
        """Elimina los tokens de Google para desconectar Gmail y Calendar.

        Solo quita la autorización (tokens); el archivo de credenciales
        google_credentials.json se conserva para poder volver a autorizar sin
        subirlo de nuevo. Para borrar también las credenciales usar
        delete_google_credentials().
        """
        try:
            cfg_dir = _config_dir()
            gmail_token = cfg_dir / "google_token.json"
            cal_token = cfg_dir / "google_token_calendar.json"
            if gmail_token.exists():
                gmail_token.unlink()
            if cal_token.exists():
                cal_token.unlink()
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def delete_google_credentials(self):
        """Elimina POR COMPLETO las credenciales de Google y sus tokens."""
        try:
            cfg_dir = _config_dir()
            archivos = [
                cfg_dir / "google_credentials.json",
                cfg_dir / "google_token.json",
                cfg_dir / "google_token_calendar.json",
            ]
            borrados = []
            for f in archivos:
                if f.exists():
                    f.unlink()
                    borrados.append(f.name)
            # Borrar también las credenciales de Gmail directo
            cfg = _leer_cfg()
            if "gmail_user" in cfg or "gmail_app_password" in cfg:
                cfg.pop("gmail_user", None)
                cfg.pop("gmail_app_password", None)
                _guardar_cfg(cfg)
                borrados.append("gmail_direct_config")

            try:
                m_data = _leer_motor_json()
                if m_data is not None and m_data.get("gmail") is not None:
                    # null = desvinculado explícito: así no «revive» una cuenta vieja desde llaves.json.
                    m_data["gmail"] = None
                    _guardar_motor_json(m_data)
                    borrados.append("motor_json_gmail")
            except Exception as e:
                return {"ok": False, "error": f"No pude borrar Gmail de config/motor.json: {e}"}
            _borrar_gmail_de_respaldos()

            print(f"[GOOGLE] Credenciales eliminadas: {borrados or 'nada que borrar'}")
            return {"ok": True, "deleted": borrados}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ------------------------------------------------------------------
    #  Restablecer VIERNES: dejarlo como recién instalado
    # ------------------------------------------------------------------

    # Preferencias que NO son datos personales ni credenciales. Se conservan
    # para que la app siga arrancando usable (idioma, voz por defecto, etc).
    _RESET_CONSERVAR = (
        "os_system",
        "language",
        "jarvis_theme",
        "thinking_sound",
    )

    def get_reset_preview(self):
        """Qué se va a borrar, para mostrarlo antes de confirmar."""
        try:
            cfg = _leer_cfg()
            cfg_dir = _config_dir()

            def _tiene(*claves):
                for c in claves:
                    v = cfg.get(c)
                    if isinstance(v, list) and v:
                        return True
                    if isinstance(v, str) and v.strip():
                        return True
                return False

            items = []
            if _tiene("gemini_api_key", "gemini_api_keys"):
                items.append("API keys de Gemini")
            if _tiene("openrouter_api_key", "openrouter_api_keys"):
                items.append("API keys de OpenRouter")
            if _tiene("telegram_bot_token"):
                items.append("Bot de Telegram")
            if _tiene("github_token"):
                items.append("Token de GitHub")
            if (cfg_dir / "google_credentials.json").exists():
                items.append("Credenciales de Google (Gmail y Calendar)")
            if _tiene("user_location", "user_lat", "user_city",
                      "user_country", "user_state", "user_address",
                      "user_location_manual"):
                items.append("Ubicación guardada (país, municipio y dirección)")
            if any(k in cfg for k in ("mic_device", "output_device", "jarvis_voice")):
                items.append("Dispositivos de audio y voz")
            if any(k.startswith("hotkey") for k in cfg):
                items.append("Atajos de teclado")
            if cfg.get("user_honorifics"):
                items.append("Forma de dirigirse a ti")
            if cfg.get("ui_prefs"):
                items.append("Apariencia de la interfaz")
            if cfg.get("sphere_theme"):
                items.append("Color de la esfera")
            if any(k.startswith("sound_") for k in cfg):
                items.append("Sonidos de aviso")

            return {"ok": True, "items": items}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def reset_jarvis(self, borrar_conversaciones=False):
        """Deja VIERNES como recién instalado.

        Borra credenciales, API keys y toda la configuración personal. Las
        conversaciones y la memoria solo se tocan si `borrar_conversaciones`
        es True, porque son cosas distintas: alguien puede querer reconfigurar
        las claves sin perder su historial.

        Devuelve el detalle de lo borrado para poder mostrarlo en la UI.
        """
        detalle = {"config": [], "archivos": [], "errores": []}
        try:
            # --- 1) Detener el bot de Telegram antes de borrar su token ---
            try:
                from actions import telegram_bot as _tg
                if _tg.stop_telegram_bot():
                    detalle["archivos"].append("bot de Telegram detenido")
            except Exception as e:
                detalle["errores"].append(f"Telegram: {e}")

            # --- 2) Limpiar la config, conservando solo preferencias neutras ---
            try:
                cfg_previa = _leer_cfg()
                cfg_nueva = {
                    k: cfg_previa[k]
                    for k in self._RESET_CONSERVAR
                    if k in cfg_previa
                }
                detalle["config"] = sorted(
                    k for k in cfg_previa if k not in cfg_nueva
                )
                _guardar_cfg(cfg_nueva)
            except Exception as e:
                detalle["errores"].append(f"config: {e}")
                return {"ok": False, "error": str(e), "detalle": detalle}

            # --- 3) Vaciar el pool de API keys en memoria ---
            try:
                from config.api_pool import reset as _reset_pool
                _reset_pool()
            except Exception as e:
                detalle["errores"].append(f"pool de keys: {e}")

            # --- 4) Borrar archivos de credenciales y datos personales ---
            cfg_dir = _config_dir()
            objetivos = [
                cfg_dir / "google_credentials.json",
                cfg_dir / "google_token.json",
                cfg_dir / "google_token_calendar.json",
                cfg_dir / "user_profile.json",
                cfg_dir / "goals.json",
                cfg_dir / "fondo_ui.txt",
                cfg_dir / "api_keys.json.bak",
            ]
            for f in objetivos:
                try:
                    if f.exists():
                        f.unlink()
                        detalle["archivos"].append(f.name)
                except Exception as e:
                    detalle["errores"].append(f"{f.name}: {e}")

            # --- 5) Memoria y conversaciones (solo si se pidió) ---
            if borrar_conversaciones:
                try:
                    from memory.conversation_manager import delete_all_conversations
                    n = delete_all_conversations()
                    detalle["archivos"].append(f"{n} conversación(es)")
                except Exception as e:
                    detalle["errores"].append(f"conversaciones: {e}")
                try:
                    from memory.memory_manager import MEMORY_PATH as _MEM
                    if _MEM.exists():
                        _MEM.unlink()
                        detalle["archivos"].append("memoria del usuario")
                except Exception as e:
                    detalle["errores"].append(f"memoria: {e}")

            # --- 6) Ubicación: borrarla explícitamente ---
            # El paso 2 ya la saca de la config, pero se limpia aparte porque
            # geolocation guarda su propia caché en memoria y vuelve a persistir
            # la ubicación en cuanto alguien le pregunta. Sin esto, VIERNES seguía
            # dando el clima y las noticias del usuario anterior después de un
            # restablecimiento.
            try:
                from actions.geolocation import clear_location
                if clear_location():
                    detalle["archivos"].append("ubicación del usuario")
            except Exception as e:
                detalle["errores"].append(f"ubicación: {e}")

            # --- 7) Invalidar cachés que quedaron con datos viejos ---
            try:
                from actions.geolocation import invalidate_cache
                invalidate_cache()
            except Exception:
                pass
            try:
                from actions.tratamiento import invalidar_cache as _inv_trato
                _inv_trato()
            except Exception:
                pass

            # --- 8) Avisar a la sesión para que suelte la API key cacheada ---
            if self.ui.on_config_saved:
                try:
                    self.ui.on_config_saved({})
                except Exception as e:
                    detalle["errores"].append(f"aviso a la sesión: {e}")

            print(f"[RESET] VIERNES restablecido. "
                  f"Claves borradas: {len(detalle['config'])}, "
                  f"archivos: {len(detalle['archivos'])}")
            if detalle["errores"]:
                print(f"[RESET] Con avisos: {detalle['errores']}")

            return {"ok": True, "detalle": detalle}
        except Exception as e:
            print(f"[RESET] Error: {e}")
            return {"ok": False, "error": str(e), "detalle": detalle}

    def get_github_status(self):
        """Devuelve el estado de la conexion con GitHub."""
        try:
            cfg = _leer_cfg()
            token = (cfg.get("github_token") or "").strip()
            if not token:
                return {"ok": True, "token": False, "connected": False, "username": ""}
            # Verificar token contra la API
            import urllib.request
            req = urllib.request.Request("https://api.github.com/user", headers={
                "Authorization": f"Bearer {token}",
                "User-Agent": "JARVIS-AI",
            })
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    return {"ok": True, "token": True, "connected": True, "username": data.get("login", "")}
            except Exception:
                return {"ok": True, "token": True, "connected": False, "username": ""}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def save_github_token(self, token):
        """Guarda el token de GitHub y verifica la conexion."""
        try:
            cfg = _leer_cfg()
            cfg["github_token"] = (token or "").strip()
            _guardar_cfg(cfg)
            # Verificar
            if cfg["github_token"]:
                import urllib.request
                req = urllib.request.Request("https://api.github.com/user", headers={
                    "Authorization": f"Bearer {cfg['github_token']}",
                    "User-Agent": "JARVIS-AI",
                })
                try:
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                        return {"ok": True, "username": data.get("login", "")}
                except Exception as e:
                    return {"ok": True, "username": "", "warning": "Token guardado pero no se pudo verificar."}
            return {"ok": True, "username": ""}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def authorize_google(self):
        """Ejecuta el flujo OAuth de Google para Gmail y Calendar."""
        try:
            # Delegado en actions/google_auth.py: un solo flujo OAuth para toda
            # la app, que guarda el token en la carpeta escribible canónica con
            # los dos nombres (Gmail y Calendar).
            from actions.google_auth import get_credentials, TOKEN_NAMES

            scopes = [
                "https://www.googleapis.com/auth/gmail.modify",
                "https://www.googleapis.com/auth/calendar.events",
            ]
            creds, err = get_credentials(scopes, port=8090)
            if err:
                return {"ok": False, "error": err}

            # Confirmar que el token quedó realmente escrito en disco: si la
            # carpeta no fuera escribible, la autorización se perdería al
            # cerrar y el usuario volvería a ver "no encuentra la configuración".
            from actions.google_auth import config_dir as _gdir
            destino = _gdir()
            if not any((destino / n).is_file() for n in TOKEN_NAMES):
                return {
                    "ok": False,
                    "error": f"Autoricé con Google pero no pude guardar el token en {destino}. Revisa los permisos de esa carpeta.",
                }
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def detect_precise_location(self):
        """Detectar ubicación precisa usando geolocalización por IP avanzada + reverse geocoding."""
        import urllib.request
        # Intentar con ipinfo.io que da coordenadas
        try:
            req = urllib.request.Request("https://ipapi.co/json/",
                                        headers={"User-Agent": "VIERNES/1.0"})
            resp = urllib.request.urlopen(req, timeout=8)
            data = json.loads(resp.read().decode())
            lat = data.get("latitude")
            lon = data.get("longitude")
            if lat and lon:
                # Reverse geocoding con Nominatim para dirección precisa
                rev_url = (
                    f"https://nominatim.openstreetmap.org/reverse?"
                    f"lat={lat}&lon={lon}&format=json&accept-language=es"
                    f"&addressdetails=1&zoom=18"
                )
                req2 = urllib.request.Request(rev_url, headers={"User-Agent": "VIERNES/1.0"})
                resp2 = urllib.request.urlopen(req2, timeout=8)
                geo = json.loads(resp2.read().decode())
                if geo and geo.get("address"):
                    a = geo["address"]
                    road = a.get("road") or a.get("street") or a.get("pedestrian") or ""
                    house_number = a.get("house_number") or ""
                    neighbourhood = a.get("neighbourhood") or a.get("suburb") or a.get("quarter") or ""
                    city = a.get("city") or a.get("town") or a.get("village") or a.get("municipality") or ""
                    state = a.get("state") or ""
                    country = a.get("country") or ""

                    parts = []
                    if road:
                        parts.append(f"{road} #{house_number}" if house_number else road)
                    if neighbourhood:
                        parts.append(neighbourhood)
                    if city:
                        parts.append(city)
                    if state:
                        parts.append(state)
                    if country:
                        parts.append(country)

                    # `address` va aparte del texto: el formulario de ubicación
                    # necesita país/estado/municipio por separado para rellenar
                    # cada campo, y partir el texto por comas no es fiable.
                    return {
                        "ok": True,
                        "location": ", ".join(parts),
                        "address": a,
                        "lat": lat,
                        "lon": lon,
                    }
            # Si no hay coordenadas, devolver solo ciudad
            if data.get("city"):
                loc = ", ".join(filter(None, [data.get("city"), data.get("region"), data.get("country_name")]))
                return {
                    "ok": True,
                    "location": loc + " (aprox. por IP)",
                    "address": {
                        "country": data.get("country_name") or "",
                        "country_code": (data.get("country_code") or "").upper(),
                        "state": data.get("region") or "",
                        "city": data.get("city") or "",
                    },
                    "lat": lat,
                    "lon": lon,
                }
        except Exception as e:
            return {"ok": False, "error": str(e)}
        return {"ok": False, "error": "No se pudo detectar la ubicación"}

    def get_audio_devices(self):
        """Return lists of input and output audio devices (deduplicated by name)."""
        try:
            import sounddevice as sd
            devices = sd.query_devices()
            inputs = []
            outputs = []
            seen_in = set()
            seen_out = set()
            for idx, dev in enumerate(devices):
                name = dev.get('name', f'Device {idx}').strip()
                if int(dev.get('max_input_channels', 0)) > 0:
                    if name not in seen_in:
                        seen_in.add(name)
                        inputs.append({"id": idx, "name": name})
                if int(dev.get('max_output_channels', 0)) > 0:
                    if name not in seen_out:
                        seen_out.add(name)
                        outputs.append({"id": idx, "name": name})
            return {"inputs": inputs, "outputs": outputs}
        except Exception as e:
            return {"inputs": [], "outputs": [], "error": str(e)}

    # ---- Conversation Management API ----

    def open_folder(self, path):
        """Abre el explorador de archivos en la carpeta del archivo y lo selecciona."""
        try:
            import subprocess
            from pathlib import Path as _P
            p = _P(path)
            if p.is_file():
                # Abre la carpeta y selecciona el archivo
                subprocess.Popen(["explorer", "/select,", str(p)])
            else:
                subprocess.Popen(["explorer", str(p if p.is_dir() else p.parent)])
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def open_file(self, path):
        """Abre un archivo con su aplicación por defecto (Word, Excel, PDF, etc.)."""
        try:
            from pathlib import Path as _P
            p = _P(path)
            if not p.exists():
                return {"ok": False, "error": "El archivo no existe."}
            # [AUDITORÍA] Este método lo llama el JS con rutas que salen del chat.
            # Abrir documentos sí; lanzar ejecutables o scripts, no.
            _peligrosas = {".exe", ".bat", ".cmd", ".com", ".ps1", ".psm1", ".vbs", ".vbe", ".js",
                           ".jse", ".wsf", ".wsh", ".hta", ".msi", ".msp", ".scr", ".pif", ".lnk",
                           ".reg", ".cpl", ".jar", ".url", ".appref-ms"}
            if p.suffix.lower() in _peligrosas:
                return {"ok": False, "error": "Por seguridad no abro programas ni scripts desde el chat."}
            try:
                os.startfile(str(p))  # type: ignore[attr-defined]
            except Exception:
                import subprocess
                subprocess.Popen(["cmd", "/c", "start", "", str(p)], shell=False)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def resolve_gmaps_link(self, url):
        """Resuelve un link corto de Google Maps a una dirección legible."""
        import urllib.request
        import re as _re
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "VIERNES/1.0"})
            resp = urllib.request.urlopen(req, timeout=10)
            final_url = resp.url
            # Intentar extraer coordenadas: @lat,lon o /search/lat,lon o /place/lat,lon
            m = _re.search(r"@(-?\d+\.\d+),(-?\d+\.\d+)", final_url)
            if not m:
                m = _re.search(r"/(?:search|place)/(-?\d+\.\d+),\+?(-?\d+\.\d+)", final_url)
            if m:
                lat, lon = m.group(1), m.group(2)
                geo_url = f"https://nominatim.openstreetmap.org/reverse?format=json&lat={lat}&lon={lon}&zoom=16&addressdetails=1"
                req2 = urllib.request.Request(geo_url, headers={"User-Agent": "VIERNES/1.0"})
                resp2 = urllib.request.urlopen(req2, timeout=8)
                data = json.loads(resp2.read().decode())
                return {
                    "ok": True,
                    "address": data.get("display_name", f"{lat}, {lon}"),
                    # Campos separados para rellenar el formulario por niveles.
                    "components": data.get("address") or {},
                    "lat": lat,
                    "lon": lon,
                }
            m2 = _re.search(r"/place/([^/@?]+)", final_url)
            if m2:
                place = m2.group(1).replace("+", " ").replace("%20", " ")
                return {"ok": True, "address": place}
            return {"ok": False, "error": "No se pudo extraer la ubicación del link."}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def send_text_message(self, text):
        """Envía un mensaje de texto al backend de voz (on_text_command)."""
        if text and self.ui.on_text_command:
            # Igual que por voz: si pregunta por alguien y el widget está a la
            # vista, se busca su imagen en paralelo.
            try:
                jarvis = getattr(self.ui, "_jarvis_instance", None)
                if jarvis and hasattr(jarvis, "_buscar_imagen_widget"):
                    jarvis._buscar_imagen_widget(text)
            except Exception:
                pass
            self.ui.on_text_command(text)

    def send_image_message(self, data_url, caption=""):
        """Recibe una imagen (data URL base64) desde el chat y la envía al
        backend para que Gemini la analice.

        data_url: string tipo 'data:image/png;base64,....'
        caption:  texto opcional que el usuario escribió junto a la imagen.
        """
        try:
            import base64, tempfile, time

            if not data_url or "," not in data_url:
                return {"ok": False, "error": "Imagen inválida."}

            # Separar cabecera (data:image/png;base64) del contenido base64.
            header, b64 = data_url.split(",", 1)
            # Detectar la extensión a partir del mime type.
            mime = "image/png"
            if ":" in header and ";" in header:
                mime = header.split(":", 1)[1].split(";", 1)[0] or "image/png"
            ext_map = {
                "image/png": ".png", "image/jpeg": ".jpg", "image/jpg": ".jpg",
                "image/webp": ".webp", "image/gif": ".gif", "image/bmp": ".bmp",
            }
            ext = ext_map.get(mime, ".png")

            raw = base64.b64decode(b64)

            # Guardar en un archivo temporal para que el backend lo procese.
            tmp_dir = Path(tempfile.gettempdir()) / "jarvis_imgs"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            fname = tmp_dir / f"img_{int(time.time()*1000)}{ext}"
            fname.write_bytes(raw)

            if self.ui.on_image_command:
                self.ui.on_image_command(str(fname), caption or "")
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def conv_create(self, mode="chat", title=""):
        """Crea una nueva conversación. mode: 'chat' o 'voice'."""
        try:
            conv = create_conversation(mode=mode, title=title)
            return {"ok": True, "conversation": conv}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def conv_list(self, mode=None):
        """Lista todas las conversaciones. mode: 'chat', 'voice', o None para todas."""
        try:
            convs = list_conversations(mode=mode if mode else None)
            return {"ok": True, "conversations": convs}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def conv_load(self, conv_id):
        """Carga una conversación completa con mensajes."""
        try:
            conv = load_conversation(conv_id)
            if conv is None:
                return {"ok": False, "error": "No encontrada"}
            return {"ok": True, "conversation": conv}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def conv_add_message(self, conv_id, role, content):
        """Agrega un mensaje a una conversación."""
        try:
            add_message(conv_id, role, content)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def conv_delete(self, conv_id):
        """Elimina una conversación (no permite borrar las de Telegram)."""
        try:
            if str(conv_id) == "chat_telegram":
                return {"ok": False, "error": "El chat de Telegram no se puede eliminar. Usa limpiar."}
            ok = delete_conversation(conv_id)
            return {"ok": ok}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def conv_delete_all(self):
        """Elimina todas las conversaciones excepto las de Telegram."""
        try:
            from memory.conversation_manager import CONVERSATIONS_DIR, _lock
            count = 0
            CONVERSATIONS_DIR.mkdir(parents=True, exist_ok=True)
            with _lock:
                for f in CONVERSATIONS_DIR.glob("*.json"):
                    if f.stem == "chat_telegram":
                        continue  # proteger las de Telegram
                    f.unlink()
                    count += 1
            return {"ok": True, "deleted": count}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---- Tareas (Tasks) API ----

    def tareas_list(self):
        """Devuelve todas las tareas ordenadas de la fecha más próxima a la más lejana."""
        try:
            from actions.tareas import _load, _ordenar_por_fecha
            items = _ordenar_por_fecha(_load())
            return {"ok": True, "tareas": items}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def tareas_add(self, description, date="", time=""):
        """Crea una tarea manualmente desde la interfaz. La fecha es obligatoria."""
        try:
            from actions.tareas import crear_tarea
            if not (description or "").strip():
                return {"ok": False, "error": "La descripción es obligatoria."}
            if not (date or "").strip():
                return {"ok": False, "error": "La fecha es obligatoria."}
            tarea = crear_tarea(description, date or "", time or "")
            return {"ok": True, "tarea": tarea}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def tareas_update(self, task_id, description="", date="", time=""):
        """Edita una tarea existente desde la interfaz. La fecha es obligatoria."""
        try:
            from actions.tareas import editar_tarea
            if not (description or "").strip():
                return {"ok": False, "error": "La descripción es obligatoria."}
            if not (date or "").strip():
                return {"ok": False, "error": "La fecha es obligatoria."}
            tarea = editar_tarea(task_id, description=description, date=date, time=(time or ""))
            if tarea is None:
                return {"ok": False, "error": "No se encontró la tarea."}
            return {"ok": True, "tarea": tarea}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def tareas_complete(self, task_id):
        """Marca una tarea como completada por su ID."""
        try:
            from actions.tareas import tareas as _tareas_action
            msg = _tareas_action({"action": "complete", "task_id": task_id})
            return {"ok": True, "message": msg}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def tareas_delete(self, task_id):
        """Elimina una tarea por su ID."""
        try:
            from actions.tareas import tareas as _tareas_action
            msg = _tareas_action({"action": "delete", "task_id": task_id})
            return {"ok": True, "message": msg}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---- Recordatorios / Alarmas API ----

    def recordatorios_list(self, kind=None):
        """Devuelve los pendientes ordenados. Si `kind` es 'reminder' o 'alarm', filtra por tipo."""
        try:
            from actions.recordatorios import listar_todo, listar_pendientes_por_tipo
            if kind in ("reminder", "alarm"):
                items = listar_pendientes_por_tipo(kind)
            else:
                # «Todo» de verdad: pendientes + alarmas (activas o no) + historial de lo que ya sonó.
                # Antes devolvía listar_pendientes(), que excluía TODAS las alarmas.
                items = listar_todo()
            return {"ok": True, "recordatorios": items}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def recordatorios_add(self, message, trigger_at="", kind="reminder", recurrence="none", action_prompt="", weekdays=None):
        """Crea un recordatorio/alarma desde la interfaz. `trigger_at` viene en ISO (fecha+hora)."""
        try:
            from actions.recordatorios import crear_recordatorio
            if not (message or "").strip():
                return {"ok": False, "error": "La descripción es obligatoria."}
            if not (trigger_at or "").strip():
                return {"ok": False, "error": "La fecha y hora son obligatorias."}
            # Crear en UN SOLO paso con el instante exacto (evita placeholders en
            # el pasado que el runner dispararía antes de fijar la hora real).
            item = crear_recordatorio(message, kind=kind, recurrence=recurrence,
                                      action_prompt=action_prompt, weekdays=weekdays,
                                      trigger_at_iso=trigger_at)
            if item is None:
                return {"ok": False, "error": "No se pudo crear el recordatorio."}
            return {"ok": True, "recordatorio": item}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def recordatorios_update(self, rem_id, message="", trigger_at="", recurrence="none", kind="reminder", action_prompt=None, weekdays=None):
        """Edita un recordatorio/alarma existente desde la interfaz."""
        try:
            from actions.recordatorios import editar_recordatorio_exacto
            if not (message or "").strip():
                return {"ok": False, "error": "La descripción es obligatoria."}
            if not (trigger_at or "").strip():
                return {"ok": False, "error": "La fecha y hora son obligatorias."}
            item = editar_recordatorio_exacto(
                rem_id, message=message, trigger_at_iso=trigger_at,
                recurrence=recurrence, kind=kind, action_prompt=action_prompt, weekdays=weekdays
            )
            if item is None:
                return {"ok": False, "error": "No se encontró el recordatorio."}
            return {"ok": True, "recordatorio": item}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def recordatorios_delete(self, rem_id):
        """Elimina un recordatorio por su ID."""
        try:
            from actions.recordatorios import eliminar_recordatorio
            elim = eliminar_recordatorio(rem_id)
            if elim is None:
                return {"ok": False, "error": "No se encontró el recordatorio."}
            return {"ok": True, "recordatorio": elim}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def clima_get(self, force_refresh=False):
        """Devuelve el clima enriquecido para el panel visual, según la ubicación actual."""
        try:
            from actions.clima_panel import obtener_clima
            if force_refresh:
                try:
                    from actions.geolocation import invalidate_cache
                    invalidate_cache()
                except Exception:
                    pass
            return obtener_clima()
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def clima_recalcular_ubicacion(self, lat="", lon=""):
        """Guarda coords GPS precisas (desde el navegador) y devuelve el clima actualizado."""
        try:
            if lat and lon:
                self.save_location_coords(str(lat), str(lon))
            from actions.geolocation import invalidate_cache
            invalidate_cache()
            from actions.clima_panel import obtener_clima
            return obtener_clima()
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---- Sismos (monitor sísmico) API ----

    def sismos_get(self, dias=7, force_refresh=False):
        """Devuelve los sismos recientes cerca del usuario para el panel visual."""
        try:
            from actions.sismos_panel import obtener_sismos
            if force_refresh:
                try:
                    from actions.geolocation import invalidate_cache
                    invalidate_cache()
                except Exception:
                    pass
            return obtener_sismos(dias=int(dias))
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def sismos_config_get(self):
        """Devuelve la configuración actual de alertas sísmicas."""
        try:
            from actions.sismos_panel import obtener_config
            return {"ok": True, "config": obtener_config()}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def sismos_config_set(self, alertas=None, mag_voz=None, radio_km=None,
                          mag_global=None, sonido_todos=None):
        """Guarda los umbrales de alerta sísmica desde la interfaz."""
        try:
            from actions.sismos_panel import guardar_config
            cfg = guardar_config(alertas=alertas, mag_voz=mag_voz, radio_km=radio_km,
                                 mag_global=mag_global, sonido_todos=sonido_todos)
            return {"ok": True, "config": cfg}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def sismos_probar(self, nivel="moderado"):
        """Dispara una alerta sísmica DE PRUEBA para que el usuario la escuche."""
        try:
            from actions.sismos_panel import probar_alerta
            # inject_fn viene del asistente cuando está conectado: así la prueba
            # también se escucha por voz, no solo el sonido y el aviso visual.
            # `player` tiene que ser la ventana (JarvisUI: write_log y _eval_js), no
            # esta API: con `self` el aviso visual fallaba en silencio y solo sonaba el tono.
            inject = getattr(self, "_sismos_inject_fn", None) or getattr(self.ui, "_sismos_inject_fn", None)
            return probar_alerta(nivel=nivel, inject_fn=inject, player=self.ui, jarvis=None)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def sismos_globales_get(self, dias=3, mag_minima=6.0):
        """Devuelve los terremotos grandes recientes en todo el mundo."""
        try:
            from actions.sismos_panel import sismos_globales
            return sismos_globales(dias=int(dias), mag_minima=float(mag_minima))
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def recordatorios_toggle(self, rem_id, enabled):
        """Activa/desactiva una alarma o recordatorio sin eliminarlo."""
        try:
            from actions.recordatorios import set_enabled
            item = set_enabled(rem_id, bool(enabled))
            if item is None:
                return {"ok": False, "error": "No se encontró el elemento."}
            return {"ok": True, "recordatorio": item}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---- Noticias (periódico) API ----

    def noticias_get_images(self, links):
        """Resuelve varias imágenes EN PARALELO. Devuelve {link: url}.

        El panel llamaba una por una y cada imagen costaba ~1.5s, así que la
        octava tardaba más de 10s en aparecer. En lote bajan a ~2s en total.
        """
        try:
            from actions.noticias import fetch_og_images
            if isinstance(links, str):
                links = [links]
            return {"ok": True, "images": fetch_og_images(list(links or []))}
        except Exception as e:
            return {"ok": False, "images": {}, "error": str(e)}


class MockRoot:
    """Compatibility shim — main.py calls ui.root.mainloop()."""

    def __init__(self, ui: "JarvisUI"):
        self.ui = ui

    def mainloop(self):
        # Asegurar que la ventana gráfica se cree en el escritorio interactivo del usuario
        if sys.platform == "win32":
            try:
                import ctypes
                user32 = ctypes.windll.user32
                h_desk = user32.OpenDesktopW("Default", 0, False, 0x01FF)
                if h_desk:
                    user32.SetThreadDesktop(h_desk)
            except Exception:
                pass

        # Decidir pantalla inicial: si ya hay sesión, ir directo a la app;
        # Sin pantalla de login: esta build entra directo a la interfaz.
        assets_dir = _assets_dir()
        logged = True
        html_path = str((assets_dir / "interfaz.html").absolute())
        self.ui._logged_in = logged
        self.ui._window = webview.create_window(
            "VIERNES AI",
            url=html_path,
            js_api=self.ui._api,
            width=1280,
            height=800,
            min_size=(600, 500),
            frameless=False,
            maximized=True,
            background_color="#000000",
            text_select=False,
        )
        self.ui._is_maximized = True
        self.ui._window.events.closed += self.ui._on_closed
        self.ui._window.events.shown += self.ui._on_shown
        # Interceptar el cierre nativo (la X de la barra de título). Devolver
        # False cancela el cierre: con el modo segundo plano activo, la ventana
        # se oculta y VIERNES sigue vivo en el widget flotante.
        self.ui._window.events.closing += self.ui._on_closing
        # Minimizar con el modo activo también manda al widget.
        try:
            self.ui._window.events.minimized += self.ui._on_minimized
        except Exception:
            pass
        # http_server=True: sirve los archivos locales vía http://127.0.0.1:<port>
        # en vez de file://, porque la interfaz usa APIs del navegador que no
        # funcionan en un origen file://.
        # private_mode=False + storage_path: conserva localStorage / IndexedDB,
        # donde la interfaz guarda sus preferencias entre arranques.
        try:
            _storage = str((_config_dir() / ".webview").absolute())
        except Exception:
            _storage = None
        # Purga la caché HTTP/de código de WebView2 SOLO si cambió la interfaz,
        # para que nunca se sirva un CSS/JS viejo pero sin pagar el coste de
        # reconstruirla en todos los arranques (ver la función).
        # NO se borran cookies/localStorage/IndexedDB -> se conserva la sesión.
        _purgar_cache_si_cambio_la_interfaz(_storage)
        # `icon` existe desde pywebview 4.3. Se comprueba la firma en lugar de
        # confiar en la versión: si no está soportado, se arranca sin ícono en vez
        # de morir con un TypeError.
        _extra = {}
        _icono = _icono_app()
        if _icono:
            try:
                import inspect
                if "icon" in inspect.signature(webview.start).parameters:
                    _extra["icon"] = _icono
            except Exception:
                pass
        # Destellos verdes al mover o pulsar cosas: en WebView2 son un artefacto
        # de composición por GPU, no un error de la app. Esta interfaz usa 28
        # capas con `backdrop-filter: blur()` más un canvas animado, que es la
        # combinación que los dispara en algunos drivers Intel/AMD.
        #
        # Con "webview_sin_gpu": true en config/motor.json se le pide a WebView2
        # que componga por software. Si los destellos desaparecen, la causa era
        # esa; si siguen igual, hay que buscar en otro lado. Apagado por
        # defecto; si vuelve el destello, pon "webview_sin_gpu": true.
        try:
            if _leer_cfg().get("webview_sin_gpu", False):   # GPU encendida: el destello venía de los backdrop-filter, ya quitados
                previo = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "")
                os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
                    previo + " --disable-gpu-compositing"
                ).strip()
                print("[UI] Composición por GPU desactivada (webview_sin_gpu).")
        except Exception as e:
            print(f"[UI] No pude aplicar webview_sin_gpu: {e}")

        webview.start(
            debug=False,
            http_server=True,
            private_mode=False,
            storage_path=_storage,
            **_extra,
        )
        # If we get here, window was closed — force exit immediately
        _terminar_proceso()

    def after(self, ms: int, func):
        threading.Timer(ms / 1000.0, func).start()


class JarvisUI:
    """Public API consumed by main.py — drop-in replacement using pywebview."""

    def __init__(self, face_path=""):
        self._api = _Api(self)
        self._window: webview.Window | None = None
        self._is_maximized = False
        self._logged_in = False

        # ---- Puente hacia el webview, sin bloquear a quien lo usa ----
        # Todo el JS sale por esta cola y lo ejecuta un solo hilo. Es lo que
        # mantiene el audio fluido: el callback del micrófono y el bucle de
        # reproducción encolan y siguen, en vez de esperar a la interfaz.
        self._js_queue: queue.Queue = queue.Queue(maxsize=512)
        self._js_thread = threading.Thread(
            target=self._js_worker, name="jarvis-js", daemon=True
        )
        self._js_thread.start()
        # Último nivel de audio enviado y cuándo: sirve para limitar la esfera a
        # ~25 fps en vez de los 60+ que produciría el micrófono.
        self._ultimo_nivel = -1.0
        self._ultimo_nivel_t = 0.0
        # Estado ya reflejado en la interfaz, para no repetir el mismo JS.
        self._estado_pintado = ""
        # Aurora de los bordes de la pantalla: caché del ajuste de config, para
        # no leer el archivo en cada llamada a herramienta.
        self._glow_cfg = True
        self._glow_cfg_ts = 0.0

        # ---- Modo segundo plano (widget flotante) ----
        # Si está activo, cerrar o minimizar la ventana principal no termina el
        # programa: VIERNES se queda como widget encima de las demás ventanas.
        # Requiere plan de pago: si el usuario bajó a Free con el flag guardado,
        # el modo queda desactivado en vez de seguir vigente por inercia.
        try:
            self.background_mode = bool(
                _leer_cfg().get("background_mode", False)
            ) and _plan_permite("background")
        except Exception:
            self.background_mode = False
        self._widget = None
        self._en_widget = False
        # Temporizador de cierre del panel del widget. Se guarda para poder
        # CANCELARLO: si no, cada pausa de audio dejaba uno pendiente y el panel
        # se cerraba en mitad de la respuesta.
        self._timer_cierre_panel = None
        # Control de la imagen de entidad por turno.
        self._imagen_turno_hecha = False
        self._sujeto_buscado = ""

        self.root = MockRoot(self)

        self.muted = True
        # True mientras VIERNES teclea en la pantalla del usuario: el rótulo
        # rojo "Escribiendo" tiene prioridad sobre cualquier otro estado.
        self._escribiendo = False
        # Cuándo se tomó el pestillo y cuánto puede durar. Sin caducidad, si la
        # escritura muere sin pasar por su 'finally' (excepción, cancelación,
        # reconexión de la sesión) el pestillo se queda echado y la barra se
        # congela: sigue funcionando todo, pero visualmente parece apagada.
        self._escribiendo_ts = 0.0
        self._escribiendo_ttl = 180.0
        # ── Arranque ────────────────────────────────────────────────────────
        # Mientras VIERNES se está inicializando, la esfera muestra en qué paso va
        # en vez de mentir. Antes el arranque se veía así: "INACTIVO" un rato y
        # luego "PROCESANDO" (el mismo rótulo que usa para pensar una respuesta),
        # o sea que no había forma de distinguir "todavía estoy cargando" de
        # "estoy pensando" ni de saber cuándo se podía empezar a hablar.
        #
        # Es un PESTILLO, igual que el de escritura: mientras está echado, los
        # estados normales no pintan. Si no, el `set_state("THINKING")` del
        # conectar y el `MUTED/ARMED` del "Conectado." se comerían el aviso a
        # mitad del arranque.
        self._en_arranque = False
        self._arranque_txt = ""
        self._arranque_paso = 0      # orden del último paso mostrado
        self._arranque_ts = 0.0
        # Una vez terminado, el arranque NO se repite. Importa por dos razones:
        # las reconexiones no deben volver a tapar la esfera con un cartel de
        # carga, y hay hilos de fondo que avisan tarde de su propio paso.
        self._arranque_terminado = False
        # Caducidad: si el arranque se atasca (sin clave, sin red, micrófono que
        # no abre), el pestillo se suelta solo. Quedarse en "INICIANDO" para
        # siempre sería peor que el problema que esto viene a resolver.
        self._arranque_ttl = 90.0
        # Cargar estado TTS desde config (persiste entre sesiones).
        # Viene ACTIVA de fábrica en todos los planes: si el usuario nunca la
        # tocó, VIERNES responde con voz. Solo queda apagada si la apagó él.
        self.tts_enabled = True
        try:
            self.tts_enabled = bool(_leer_cfg().get("tts_enabled", True))
        except Exception:
            pass
        self.current_file = ""

        self.on_text_command = None
        self.on_image_command = None
        self.on_stop_command = None
        self.on_config_saved = None
        self.on_vista_cerrar = None   # [MEJORA] X de la ventanita de vista en vivo

        self.jarvis_response_buffer = ""
        self._jarvis_instance = None
        self._reading_proc = None
        self._reading_tmp = None

        # Compatibility: main.py accesses ui._win for shutdown signal
        self._win = self

    # ── Compatibility shims ──
    class _ShutdownSignal:
        def __init__(self, ui):
            self.ui = ui
        def emit(self):
            # Lo aprendido de las costumbres se baja a disco con retraso (para no
            # escribir en cada acción), así que aquí hay que forzarlo: `os._exit`
            # no ejecuta los cierres normales ni los handlers de atexit, y sin
            # esto se perderían los últimos minutos de aprendizaje en cada cierre.
            try:
                from core import habitos
                habitos.guardar(forzar=True)
            except Exception:
                pass
            os._exit(0)

    @property
    def _shutdown_sig(self):
        return self._ShutdownSignal(self)

    def showMinimized(self):
        if self._window:
            self._window.minimize()

    def showNormal(self):
        if self._window:
            self._window.restore()

    def activateWindow(self):
        if self._window:
            self._window.restore()

    # ── Public API ──

    def wait_for_api_key(self):
        pass

    def write_log(self, text: str):
        pass

    # ── Arranque: qué está cargando y cuándo se puede hablar ───────────────

    def set_arranque(self, texto: str, paso: int = 0):
        """Muestra en la esfera en qué paso del arranque va VIERNES.

        `paso` es un número de orden y sirve para que los avisos no vayan hacia
        atrás. Hace falta porque el arranque NO es secuencial: el precalentado de
        módulos corre en su propio hilo y puede terminar después de que la sesión
        ya se haya conectado. Sin este orden, la esfera pasaría de "Conectando"
        a "Optimizando módulos" y parecería que retrocede.
        """
        if _shutting_down or self._arranque_terminado:
            # Una vez que el arranque acabó, no se vuelve a entrar: hay hilos de
            # fondo (el precalentado de módulos) que terminan tarde y avisan
            # cuando VIERNES ya está operativo. Sin esta puerta, ese aviso tardío
            # volvería a echar el pestillo y taparía la esfera con un cartel de
            # carga en mitad de una conversación.
            return
        if paso and paso < self._arranque_paso:
            return
        self._arranque_paso = paso or self._arranque_paso
        self._arranque_txt = texto or ""
        if not self._en_arranque:
            self._en_arranque = True
            self._arranque_ts = time.time()
        self._pintar_arranque()

    def _pintar_arranque(self):
        """Manda el paso actual a la interfaz y al widget."""
        import json as _json
        self._estado_pintado = "BOOTING"
        self._eval_js(
            "if(window.updateState) window.updateState('BOOTING');"
            "if(window.setArranqueTexto) window.setArranqueTexto("
            f"{_json.dumps(self._arranque_txt)});"
        )
        self._sincronizar_widget("BOOTING")

    def fin_arranque(self, listo: bool = True, aviso: float = 1.4):
        """Se suelta el pestillo del arranque y la esfera vuelve a la verdad.

        Con `listo=True` se enseña "LISTO" un momento antes de volver al estado
        normal. Es la parte que de verdad hacía falta: no basta con que
        desaparezca el cartel de carga, tiene que haber una señal afirmativa de
        "ya puedes hablar".

        Con `listo=False` se libera en silencio. Se usa cuando el arranque NO
        terminó bien (falta la clave de Gemini, por ejemplo): ahí decir "LISTO"
        sería mentir, y lo que el usuario necesita ver es el estado real.
        """
        if _shutting_down or not self._en_arranque:
            return
        if not listo:
            aviso = 0.0
        else:
            self._arranque_txt = "LISTO"
            self._pintar_arranque()

        def _soltar():
            self._en_arranque = False
            self._arranque_terminado = True
            self._arranque_txt = ""
            self._arranque_paso = 0
            try:
                self.forzar_repintado_estado()
            except Exception:
                pass

        if aviso > 0:
            t = threading.Timer(aviso, _soltar)
            t.daemon = True
            t.start()
        else:
            _soltar()

    def _arranque_bloquea(self) -> bool:
        """¿Hay que ignorar este cambio de estado por estar arrancando?

        Con caducidad: si el arranque nunca llegó a su fin (falta la clave de
        Gemini, el micrófono no abre), el pestillo se suelta solo y la interfaz
        vuelve a contar la verdad en vez de quedarse congelada en "INICIANDO".
        """
        if not self._en_arranque:
            return False
        if time.time() - self._arranque_ts > self._arranque_ttl:
            print("[UI] El arranque tardó demasiado; suelto el aviso de carga.")
            self._en_arranque = False
            self._arranque_terminado = True
            self._arranque_txt = ""
            self._arranque_paso = 0
            return False
        return True

    def _estado_actual(self) -> str:
        """Estado real de VIERNES en reposo, para no inventarse "escuchando".

        El micrófono apagado manda (es una decisión del usuario). Si está abierto,
        se pregunta al gestor de atención, que sabe si está transmitiendo, esperando
        su nombre o en reposo profundo.
        """
        if self.muted:
            return "MUTED"
        jarvis = getattr(self, "_jarvis_instance", None)
        if jarvis is not None:
            try:
                return jarvis._estado_reposo()
            except Exception:
                pass
        return "LISTENING"

    def set_state(self, state: str):
        """Actualiza el estado de la esfera.

        Estados: MUTED (micrófono APAGADO por el usuario), ARMED (a la espera de
        «VIERNES»), ASLEEP (reposo profundo), LISTENING (transmitiendo), THINKING,
        SPEAKING, WRITING.

        ARMED y ASLEEP implican micrófono VIVO: se escucha en local buscando la
        palabra clave, pero no sale audio del equipo. Solo MUTED apaga el oído, y
        a ese estado se llega únicamente con el atajo de teclado o el botón; nunca
        por una orden de voz, porque VIERNES se quedaría sordo a su propio nombre.
        """
        if _shutting_down:
            return
        # Durante el arranque manda el aviso de carga. El `muted` sí se actualiza
        # (es el estado real del micrófono y lo consulta el resto del programa);
        # lo único que se retiene es el REPINTADO.
        if state == "MUTED":
            self.muted = True
        elif state in ("LISTENING", "ARMED", "ASLEEP"):
            self.muted = False
        if self._arranque_bloquea():
            return
        # If muted, always show MUTED regardless of requested state.
        # WRITING es la excepción: VIERNES está tecleando en el editor del usuario
        # y eso hay que verlo aunque el micrófono esté silenciado.
        if state == "WRITING":
            self._escribiendo = True
            self._escribiendo_ts = time.time()
            efectivo = "WRITING"
        elif state == "WRITING_DONE":
            # Fin del tecleado: se libera el pestillo y se vuelve al estado normal,
            # que puede ser espera o reposo, no solo escuchando.
            self._escribiendo = False
            self._escribiendo_ts = 0.0
            efectivo = self._estado_actual()
        else:
            # Mientras escribe, el rótulo rojo manda. Sin este pestillo el audio
            # que aún esté sonando dispara set_speaking(True) -> "Respondiendo"
            # y el rojo se perdería a mitad del tecleado.
            if self._escribiendo:
                # Red de seguridad: si el pestillo lleva demasiado tiempo echado,
                # la escritura murió sin avisar. Se suelta solo, porque el usuario
                # no tiene forma de saber que la barra está bloqueada.
                if time.time() - self._escribiendo_ts > self._escribiendo_ttl:
                    self._escribiendo = False
                    self._escribiendo_ts = 0.0
                    print("[UI] El pestillo de escritura caducó; suelto la barra.")
                else:
                    return
            efectivo = ("MUTED"
                        if (self.muted and state not in ("LISTENING", "ARMED", "ASLEEP"))
                        else state)
        # Si la esfera ya muestra ese estado, no hay nada que hacer. Esto importa
        # porque el bucle de reproducción llama a set_speaking(True) por CADA
        # bloque de audio (uno cada 20 ms) y antes cada uno repintaba "SPEAKING".
        if efectivo == self._estado_pintado:
            # Aunque la ventana grande ya lo muestre, el widget puede haberse
            # creado u ocultado en medio y estar desfasado: su set_state ignora
            # las órdenes mientras no es visible. Se le refresca aparte.
            self._sincronizar_widget(efectivo)
            return
        self._estado_pintado = efectivo
        self._eval_js(f"if(window.updateState) window.updateState('{efectivo}');")
        # Reflejar el mismo estado en el widget flotante.
        self._sincronizar_widget(efectivo)

    def _sincronizar_widget(self, efectivo: str):
        """Pone el widget flotante en 'efectivo' si le hace falta.

        El widget descarta los cambios de estado mientras está oculto, así que al
        volver puede estar mostrando algo viejo ("Inactivo" cuando en realidad
        está escuchando). Aquí se compara con lo que él cree y se corrige.
        """
        w = self._widget
        if w is None:
            return
        try:
            if not w.visible:
                return
            if getattr(w, "_estado", None) == efectivo:
                return
            w.set_state(efectivo)
        except Exception:
            pass

    def pedir_dato(self, pregunta: str, ayuda: str = "", placeholder: str = "",
                   multilinea: bool = False, timeout: float = 180.0):
        """Pide un dato al usuario con un cuadro emergente. BLOQUEA hasta tener respuesta.

        Devuelve el texto escrito, o None si canceló o se agotó el tiempo.

        Existe para el modo segundo plano: ahí no hay ventana de chat, y dictar
        una URL por voz ("hache te te pe dos puntos barra barra...") es horrible.
        Se llama desde un hilo de herramientas, nunca desde el de webview.
        """
        if _shutting_down:
            return None
        try:
            from ui.prompt_widget import PromptWidget
        except Exception as e:
            print(f"[UI] No pude cargar el cuadro de entrada: {e}")
            return None
        try:
            return PromptWidget(self).preguntar(
                pregunta, ayuda, placeholder, multilinea, timeout
            )
        except Exception as e:
            print(f"[UI] Fallo pidiendo el dato: {e}")
            return None

    def forzar_repintado_estado(self):
        """Recalcula y repinta el estado real, saltándose la caché.

        Es la salida de emergencia para cuando la barra se quedó mostrando algo
        que ya no es cierto. La usa el widget al hacerse visible.
        """
        if _shutting_down:
            return
        self._escribiendo = False
        self._escribiendo_ts = 0.0
        self._estado_pintado = ""
        self.set_state(self._estado_actual())

    def noticias_show_fin(self):
        """Avisa al front de que VIERNES dejó de hablar.

        El periódico deja de seguir la lectura (la nota resaltada) pero se queda
        abierto para leerlo con calma; se cierra con la X, Esc o un clic fuera.
        """
        if _shutting_down:
            return
        self._eval_js("if(window._periodicoFin) window._periodicoFin();")
        self._programar_cierre_panel()

    def _programar_cierre_panel(self, segundos: float = 1.2):
        """Programa el cierre del panel del widget, cancelando el anterior.

        El retardo es CORTO a propósito: en cuanto VIERNES calla, el panel debe
        irse casi al momento (antes eran 7 s y el widget se quedaba plantado en
        pantalla con la ficha abierta mucho después de terminar de hablar). El
        margen que queda solo cubre los micro-huecos de audio entre frases.

        Cancelar el temporizador anterior es imprescindible: durante una
        respuesta larga hay pausas que disparan set_speaking(False) ->
        set_speaking(True) varias veces, y sin cancelar, uno de esos cierres
        saltaba en mitad de la respuesta y borraba la imagen.
        """
        if self._widget is None:
            return
        try:
            if self._timer_cierre_panel is not None:
                self._timer_cierre_panel.cancel()
        except Exception:
            pass
        try:
            self._timer_cierre_panel = threading.Timer(
                segundos, self._cerrar_panel_widget
            )
            self._timer_cierre_panel.daemon = True
            self._timer_cierre_panel.start()
        except Exception:
            self._timer_cierre_panel = None

    def _cancelar_cierre_panel(self):
        """Anula un cierre pendiente (VIERNES volvió a hablar)."""
        try:
            if self._timer_cierre_panel is not None:
                self._timer_cierre_panel.cancel()
                self._timer_cierre_panel = None
        except Exception:
            pass

    def _cerrar_panel_widget(self):
        """Cierra el panel del widget, salvo que VIERNES esté hablando otra vez."""
        self._timer_cierre_panel = None
        try:
            jarvis = getattr(self, "_jarvis_instance", None)
            if jarvis is not None and getattr(jarvis, "_is_speaking", False):
                # Sigue respondiendo: no cerrar, reintentar enseguida.
                self._programar_cierre_panel(0.6)
                return
            if self._widget:
                self._widget.cerrar_panel()
        except Exception:
            pass

    def widget_set_imagen(self, url: str, titulo: str = ""):
        """Pone la imagen de la respuesta en curso en el widget flotante."""
        if _shutting_down or self._widget is None:
            return
        try:
            self._widget.set_imagen(url or "", titulo or "")
        except Exception:
            pass

    def _intentar_imagen_desde_respuesta(self):
        """Busca la imagen usando el sujeto con el que arranca la respuesta.

        Es la vía más fiable: la transcripción del micrófono llega troceada y con
        errores ("¿Quién es Nikola" se resolvía como "Nicolás"), mientras que la
        respuesta dice el nombre bien escrito. Solo actúa si aún no hay imagen
        para este turno y se ha acumulado suficiente texto.
        """
        if self._imagen_turno_hecha:
            return
        buf = self.jarvis_response_buffer or ""
        if len(buf) < 25:      # esperar a tener el sujeto completo
            return
        # Freno de 1 s. Esto se llamaba en CADA trozo de transcripción (5-20 por
        # segundo) y cada llamada hacía un import y una extracción de sujeto sobre
        # el búfer completo, en el MISMO hilo del bucle asyncio que drena el audio
        # del micrófono. Es trabajo que competía directamente con el envío de voz.
        # El sujeto no cambia de un trozo al siguiente: mirarlo una vez por
        # segundo basta.
        ahora = time.monotonic()
        if ahora - getattr(self, "_ultimo_intento_img", 0.0) < 1.0:
            return
        self._ultimo_intento_img = ahora
        try:
            from actions.entity_image import extraer_sujeto, buscar_imagen
            sujeto = extraer_sujeto(buf)
            if not sujeto or len(sujeto) < 3:
                return
            if sujeto.lower() == self._sujeto_buscado:
                return
            self._sujeto_buscado = sujeto.lower()

            def _tarea():
                try:
                    r = buscar_imagen(sujeto)
                    if r and r.get("imagen") and not self._imagen_turno_hecha:
                        self.mostrar_imagen_entidad(
                            r["imagen"], r.get("titulo", ""), r.get("resumen", ""),
                            r.get("url", ""),
                        )
                except Exception as e:
                    print(f"[IMG] fallo desde la respuesta: {e}")

            threading.Thread(target=_tarea, daemon=True).start()
        except Exception:
            pass

    def reiniciar_imagen_turno(self):
        """Nuevo turno: se permite volver a buscar imagen."""
        self._imagen_turno_hecha = False
        self._sujeto_buscado = ""
        self._ultimo_intento_img = 0.0

    # ---- [MEJORA] Ventanita flotante de vista en vivo (pantalla / cámara) ----
    def vista_previa_frame(self, jpeg_b64: str, modo: str, profesor: bool = False):
        """Pinta un fotograma pequeño en la ventanita. Se llama desde el hilo de
        captura; va por la cola de JS (no bloquea) y se coalesce: si la interfaz
        va atrasada, solo se pinta el último."""
        if _shutting_down or not jpeg_b64:
            return
        import json as _json
        self._eval_js(
            "window.jvPipFrame && window.jvPipFrame("
            f"{_json.dumps('data:image/jpeg;base64,' + jpeg_b64)}, "
            f"{_json.dumps(modo or '')}, {'true' if profesor else 'false'});"
        )

    def vista_previa_mostrar(self, modo: str, profesor: bool = False):
        if _shutting_down:
            return
        import json as _json
        self._eval_js(f"window.jvPipMostrar && window.jvPipMostrar({_json.dumps(modo or '')}, "
                      f"{'true' if profesor else 'false'});")

    def vista_previa_ocultar(self):
        if _shutting_down:
            return
        self._eval_js("window.jvPipOcultar && window.jvPipOcultar();")

    def mostrar_imagen_entidad(self, url: str, titulo: str = "", resumen: str = "",
                               fuente_url: str = ""):
        """Muestra la ficha de una persona/lugar/cosa preguntada.

        Va a los DOS sitios: al widget flotante (si está a la vista) y al chat de
        la ventana principal. Antes solo iba al widget, así que preguntando desde
        la ventana normal no se veía ninguna imagen.
        """
        if _shutting_down or not url:
            return
        self._imagen_turno_hecha = True
        # Widget flotante
        if self._widget is not None:
            try:
                self._widget.set_imagen(url, titulo)
            except Exception as e:
                print(f"[IMG] fallo al enviar al widget: {e}")
        # Chat de la ventana principal
        try:
            import json as _json
            self._eval_js(
                "if(window._mostrarImagenEntidad) window._mostrarImagenEntidad("
                f"{_json.dumps(url)}, {_json.dumps(titulo or '')}, "
                f"{_json.dumps(resumen or '')}, {_json.dumps(fuente_url or '')});"
            )
        except Exception:
            pass

    def widget_mostrar_imagen(self, ruta_o_url: str, texto: str = ""):
        """Muestra una imagen (y texto) en el panel del widget flotante."""
        if _shutting_down or self._widget is None:
            return
        try:
            src = str(ruta_o_url or "")
            # Una ruta local hay que convertirla a data URL: el widget se sirve
            # por http y no puede leer archivos del disco directamente.
            if src and not src.lower().startswith(("http://", "https://", "data:")):
                p = Path(src)
                if p.exists():
                    import base64
                    mime = {
                        ".png": "image/png", ".jpg": "image/jpeg",
                        ".jpeg": "image/jpeg", ".gif": "image/gif",
                        ".webp": "image/webp", ".bmp": "image/bmp",
                    }.get(p.suffix.lower(), "image/png")
                    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
                    src = f"data:{mime};base64,{b64}"
                else:
                    src = ""
            self._widget.set_respuesta(texto or self.jarvis_response_buffer, src)
        except Exception:
            pass

    def set_audio_level(self, level: float):
        """Nivel del micrófono para la esfera, limitado a ~25 fps.

        Se llama desde el callback del micrófono, que corre cada 16 ms en un hilo
        de tiempo real de PortAudio: cualquier trabajo aquí retrasa la captura y
        se oye como cortes. Por eso se descartan los valores casi idénticos y se
        respeta un intervalo mínimo; el ojo no nota la diferencia.
        """
        if _shutting_down:
            return
        nivel = 0.0 if level < 0 else (1.0 if level > 1 else float(level))
        ahora = time.monotonic()
        if (
            abs(nivel - self._ultimo_nivel) < 0.04
            and (ahora - self._ultimo_nivel_t) < 0.04
        ):
            return
        self._ultimo_nivel = nivel
        self._ultimo_nivel_t = ahora
        self._eval_js(f"if(window.setAudioLevel) window.setAudioLevel({nivel:.3f});")

    def clear_jarvis_response(self):
        if _shutting_down:
            return
        self.jarvis_response_buffer = ""
        self._eval_js("if(window.clearCaption) window.clearCaption();")

    def stream_jarvis_chunk(self, chunk: str):
        if _shutting_down:
            return
        text = chunk.replace("VIERNES:", "")
        if text.strip():
            if self.jarvis_response_buffer:
                # No inventar un espacio donde el modelo puso un salto de línea.
                # Antes se hacía .strip() a cada trozo y se unía todo con " ",
                # así que listas, títulos y párrafos llegaban al chat como un
                # único muro de texto ilegible.
                if (self.jarvis_response_buffer.endswith(("\n", " ", "\t"))
                        or text[:1] in ("\n", " ", "\t")):
                    self.jarvis_response_buffer += text
                else:
                    self.jarvis_response_buffer += " " + text
            else:
                self.jarvis_response_buffer = text.lstrip()
            # json.dumps escapa saltos y comillas correctamente; el reemplazo a
            # mano de antes obligaba a destruir los "\n" para no romper el JS.
            import json as _json
            self._eval_js(
                "if(window.setCaption) window.setCaption("
                f"{_json.dumps(self.jarvis_response_buffer)});"
            )
            # Mostrar también lo que dice en el widget flotante. Si había un
            # cierre programado, se anula: VIERNES sigue respondiendo.
            if self._widget is not None:
                try:
                    self._cancelar_cierre_panel()
                    self._widget.set_texto(self.jarvis_response_buffer)
                except Exception:
                    pass
            # Red de seguridad para la imagen: la respuesta casi siempre empieza
            # nombrando al sujeto ("Nikola Tesla fue un inventor..."), lo que es
            # más fiable que la transcripción del micrófono. Si por la vía normal
            # no llegó ninguna foto, se busca a partir de ese nombre.
            self._intentar_imagen_desde_respuesta()

    # Nombre de herramienta -> qué contarle al usuario mientras corre. Lo que
    # aparece en el chat es "Buscando en internet", no "web_search".
    _FASES_TOOL: dict = {
        "web_search": "Buscando en internet",
        "openrouter_agent": "Investigando",
        "resolver_ejercicio": "Resolviendo el ejercicio",
        "deep_research": "Investigando a fondo",
        "screen_vision": "Mirando tu pantalla",
        "screen_process": "Mirando tu pantalla",
        "visual_click": "Mirando tu pantalla",
        "code_agent": "Escribiendo código",
        "code_helper": "Revisando el código",
        "dev_agent": "Trabajando en el proyecto",
        "codebase": "Leyendo el proyecto",
        "git_control": "Trabajando con Git",
        "file_controller": "Trabajando con tus archivos",
        "file_processor": "Leyendo el archivo",
        "document_creator": "Creando el documento",
        "image_generation": "Generando la imagen",
        "gmail_control": "Revisando el correo",
        "google_calendar": "Consultando el calendario",
        "google_drive": "Buscando en Drive",
        "google_maps": "Consultando el mapa",
        "weather_report": "Consultando el clima",
        "flight_finder": "Buscando vuelos",
        "spotify_control": "Controlando la música",
        "youtube_video": "Buscando el video",
        "whatsapp": "Enviando por WhatsApp",
        "send_message": "Enviando el mensaje",
        "browser_control": "Usando el navegador",
        "computer_control": "Controlando el equipo",
        "app_control": "Abriendo la aplicación",
        "desktop_control": "Controlando el escritorio",
        "system_monitor": "Revisando el sistema",
        "windows_settings": "Ajustando Windows",
        "computer_settings": "Ajustando el equipo",
        "tareas": "Revisando tus tareas",
        "recordatorios": "Revisando recordatorios",
        "sismos": "Revisando actividad sísmica",
        "knowledge_base": "Consultando tu base de conocimiento",
        "terminal_agent": "Ejecutando en la terminal",
    }

    # Herramientas que encienden la aurora alrededor de la pantalla.
    #
    # SOLO las que de verdad MIRAN la pantalla. Antes también estaban las de
    # investigar (web_search, deep_research, openrouter_agent, noticias,
    # codebase) y eso estaba mal: preguntar «¿quién es Albert Einstein?» dispara
    # openrouter_agent, así que la pantalla se iluminaba entera como si VIERNES
    # estuviera espiando el escritorio cuando lo único que hacía era buscar un
    # dato. La aurora significa «te estoy mirando la pantalla»; usarla para otra
    # cosa la convierte en ruido y, peor, en una señal engañosa.
    #
    # `vision_guardian` queda fuera a propósito: es un monitor que captura cada
    # cierto tiempo en segundo plano, así que encendería la aurora a intervalos
    # para siempre en vez de señalar una acción concreta.
    _TOOLS_AURORA: frozenset = frozenset({
        "screen_vision", "screen_process", "visual_click",
    })

    def glow_pantalla(self, encender: bool, tema: str = "") -> None:
        """Enciende o apaga la aurora de los bordes de la pantalla.

        Nunca lanza: es puramente decorativo, así que si el efecto falla (una
        versión de Windows que no lo admita, por ejemplo) VIERNES tiene que seguir
        funcionando exactamente igual.
        """
        if _shutting_down:
            return
        try:
            if encender and not self._glow_permitido():
                return
            from ui import screen_glow
            if encender:
                # Sin tema explícito toma el color de la esfera, así la aurora y
                # la esfera son siempre del mismo tono.
                screen_glow.mostrar(tema)
            else:
                screen_glow.ocultar()
        except Exception as e:
            print(f"[UI] Aurora de pantalla no disponible: {e}")

    def _glow_permitido(self) -> bool:
        """¿Está habilitada la aurora? Se puede apagar desde la config.

        Se cachea porque `set_chat_phase_tool` se llama en cada herramienta y no
        vale la pena leer el archivo cada vez.
        """
        ahora = time.time()
        if self._glow_cfg_ts and (ahora - self._glow_cfg_ts) < 30.0:
            return self._glow_cfg
        try:
            self._glow_cfg = bool(_leer_cfg().get("screen_glow", True))
        except Exception:
            self._glow_cfg = True
        self._glow_cfg_ts = ahora
        return self._glow_cfg

    def ir_a_modo_voz(self):
        """Pone la ventana principal en modo voz (la esfera).

        Se llama al activar el micrófono: si el usuario estaba en el chat de
        texto, seguía viendo la caja de escribir mientras hablaba, sin esfera ni
        señal de que se le estuviera escuchando.
        """
        if _shutting_down:
            return
        self._eval_js("if(window._jarvisModoVoz) window._jarvisModoVoz();")

    def salir_de_modo_voz(self):
        """Devuelve la ventana al chat si el modo voz vino de ahí."""
        if _shutting_down:
            return
        self._eval_js("if(window._jarvisModoVozFin) window._jarvisModoVozFin();")

    def set_chat_phase(self, fase: str):
        """Muestra en el chat qué está haciendo VIERNES ahora mismo.

        La respuesta puede tardar (búsquedas, herramientas, varias vueltas del
        modelo) y sin esto el chat se queda en blanco: el usuario no sabe si su
        mensaje llegó. La burbuja se cierra sola cuando empieza a llegar texto.
        """
        if _shutting_down or not fase:
            return
        import json as _json
        self._eval_js(
            f"if(window._pensandoChat) window._pensandoChat({_json.dumps(fase)});"
        )

    def set_chat_phase_tool(self, nombre: str):
        """Igual que set_chat_phase, pero traduciendo el nombre de la herramienta."""
        etiqueta = self._FASES_TOOL.get(nombre)
        if not etiqueta:
            # Herramienta sin etiqueta propia: mejor algo genérico y honesto que
            # soltarle al usuario el nombre interno de la función.
            etiqueta = "Trabajando en eso"
        self.set_chat_phase(etiqueta)
        # Aurora en los bordes de la pantalla. Si la herramienta que arranca NO es
        # de las que la encienden, se apaga: así una acción normal después de
        # mirar la pantalla deja de iluminar en vez de arrastrar el efecto.
        self.glow_pantalla(nombre in self._TOOLS_AURORA)

    def tool_card_start(self, info: dict):
        """Tarjeta de actividad en el chat: icono de la marca (Gmail, WhatsApp…), título y detalle, animada
        mientras la herramienta corre. Si la interfaz es antigua y no la conoce, cae a la burbuja de fase."""
        if _shutting_down or not info:
            return
        import json as _json
        nombre = str(info.get("nombre") or "")
        etiqueta = str(info.get("titulo") or self._FASES_TOOL.get(nombre) or "Trabajando en eso")
        self._eval_js(
            f"if(window._toolCardInicio) window._toolCardInicio({_json.dumps(info, ensure_ascii=False)});"
            f"else if(window._pensandoChat) window._pensandoChat({_json.dumps(etiqueta, ensure_ascii=False)});"
        )
        self.glow_pantalla(nombre in self._TOOLS_AURORA)

    def tool_card_end(self, info: dict):
        """Marca la tarjeta como terminada (ok / error) con su duración."""
        if _shutting_down or not info:
            return
        import json as _json
        self._eval_js(f"if(window._toolCardFin) window._toolCardFin({_json.dumps(info, ensure_ascii=False)});")

    def clear_chat_phase(self):
        """Cierra la burbuja de estado del chat."""
        if _shutting_down:
            return
        self._eval_js("if(window._pensandoChatFin) window._pensandoChatFin();")
        # Se acabó el trabajo (o ya hay respuesta en pantalla): fuera la aurora.
        self.glow_pantalla(False)

    def add_chat_message(self, text: str, role: str = "asistente"):
        """Inyecta un mensaje completo directamente en el chat (ej: bloques de código)."""
        if _shutting_down or not text:
            return
        import json as _json
        safe = _json.dumps(text)
        safe_role = _json.dumps(role)
        # Ya hay contenido real en pantalla: la burbuja de estado sobra.
        self.clear_chat_phase()
        self._eval_js(
            f"if(window._agregarMensajeChat) window._agregarMensajeChat({safe_role}, {safe});"
        )

    def add_solution_message(self, text: str):
        """Inyecta un bloque de SOLUCIÓN (una resolución paso a paso) dejando
        arriba un hueco para la explicación que VIERNES va a decir a continuación.

        Sin esto, la explicación hablada aparecía como una burbuja suelta DEBAJO
        del desarrollo: el usuario leía primero el procedimiento entero y al
        final el resumen, justo al revés de como se lee un ejercicio.
        """
        if _shutting_down or not text:
            return
        import json as _json
        self.clear_chat_phase()
        self._eval_js(
            f"if(window._agregarMensajeSolucion) window._agregarMensajeSolucion({_json.dumps(text)});"
            f"else if(window._agregarMensajeChat) window._agregarMensajeChat('asistente', {_json.dumps(text)});"
        )

    def add_api_key_notice(self, provider: str = "gemini"):
        """Avisa en el chat que falta una API key, con un botón para configurarla.

        Antes el aviso era solo texto ("abre Configuración e ingresa tu key"), y
        el usuario tenía que encontrar la opción por su cuenta. La tarjeta la
        pinta el front (_tarjetaAvisoApis) para reutilizar el mismo botón que ya
        abre el gestor de keys del proveedor.
        """
        if _shutting_down:
            return
        import json as _json
        prov = _json.dumps(str(provider or "gemini"))
        self.clear_chat_phase()
        self._eval_js(
            f"if(window._avisarApiKeyFaltante) window._avisarApiKeyFaltante({prov});"
        )

    def add_file_card(self, full_path: str, file_name: str, language: str = ""):
        """Inyecta una tarjeta de archivo guardado con botones para abrir el
        documento o su ubicación. 'language' se usa como meta/etiqueta opcional."""
        if _shutting_down or not full_path:
            return
        import json as _json
        from pathlib import Path as _P
        p = _P(full_path)
        ext = p.suffix.lower().lstrip(".")
        folder = p.parent.name or str(p.parent)
        payload = _json.dumps({
            "path": str(p),
            "name": file_name or p.name,
            "ext": ext,
            "folder": folder,
            "meta": language or "",
        })
        self._eval_js(
            f"if(window._agregarTarjetaArchivo) window._agregarTarjetaArchivo({payload});"
        )

    # ── Internal ──

    def _eval_js(self, code: str):
        """Encola JS para ejecutarlo en el hilo despachador (NO bloquea al llamante).

        `evaluate_js` de pywebview es SÍNCRONO: bloquea al hilo que lo llama
        hasta que WebView2 contesta, y eso puede irse a decenas de ms. El
        problema es quién lo llamaba: el callback del micrófono (cada 16 ms) y
        el bucle de reproducción (cada 20 ms). Con la interfaz tardando más que
        el propio audio, el callback llegaba tarde a su siguiente bloque, el
        micrófono soltaba muestras y la voz salía a trompicones.

        Aquí solo se deja el JS en una cola y se vuelve al audio de inmediato.
        Un único hilo lo ejecuta en orden, así que la interfaz se ve igual pero
        el audio ya no espera a nadie.
        """
        if _shutting_down or not self._window:
            return
        try:
            self._js_queue.put_nowait(code)
        except Exception:
            pass

    def _eval_js_sync(self, code: str):
        """Ejecuta JS y espera el resultado. Solo para quien necesite el valor."""
        if _shutting_down or not self._window:
            return None
        try:
            return self._window.evaluate_js(code)
        except Exception:
            return None

    def _js_worker(self):
        """Vacía la cola de JS contra el webview, un elemento a la vez.

        Al vaciar la cola se DESCARTAN los estados intermedios repetidos: si en
        el mismo lote llegan diez actualizaciones del subtítulo, solo importa la
        última. Sin esto, la interfaz acumularía retraso durante una respuesta
        larga y el texto seguiría apareciendo mucho después de que VIERNES
        terminara de hablar.
        """
        while not _shutting_down:
            try:
                code = self._js_queue.get(timeout=0.2)
            except Exception:
                continue
            if code is None:
                break
            # Coalescer: agrupa lo que se haya acumulado y se queda con la
            # última versión de cada llamada repetitiva (subtítulo, estado,
            # nivel de audio), preservando el orden de lo demás.
            lote = [code]
            try:
                while len(lote) < 64:
                    lote.append(self._js_queue.get_nowait())
            except Exception:
                pass
            if len(lote) > 1:
                lote = _coalescer_js(lote)
            for js in lote:
                if _shutting_down or not self._window:
                    return
                try:
                    self._window.evaluate_js(js)
                except Exception:
                    pass

    # ── Modo segundo plano (widget flotante) ──

    @property
    def widget_visible(self) -> bool:
        return bool(self._en_widget and self._widget and self._widget.visible)

    def _get_widget(self):
        """Crea el gestor del widget la primera vez que se necesita."""
        if self._widget is None:
            try:
                from ui.widget import JarvisWidget
                self._widget = JarvisWidget(self)
            except Exception as e:
                print(f"[UI] No se pudo preparar el widget: {e}")
                return None
        return self._widget

    def aplicar_apariencia_widget(self):
        """Tema y colores al widget flotante, si está abierto."""
        if self._widget is None or not self._widget.visible:
            return
        try:
            self._widget.recargar_apariencia()
        except Exception as e:
            print(f"[WIDGET] apariencia: {e}")

    def aplicar_tema_widget(self, tema: str):
        """Propaga el color de la esfera al widget flotante, si está abierto.

        No lo crea a propósito: si el widget no existe todavía, tomará el tema
        de la config cuando se abra.
        """
        if self._widget is None or not self._widget.visible:
            return
        try:
            self._widget.set_tema(tema)
        except Exception as e:
            print(f"[UI] No se pudo aplicar el tema al widget: {e}")

    def _recordar_tamano_ventana(self):
        """Anota si la ventana está maximizada, leyéndolo del sistema.

        El flag `_is_maximized` solo lo actualiza nuestro botón de maximizar, así
        que si el usuario usa los botones nativos de Windows queda desfasado. Al
        preguntarle a Win32 nos aseguramos de restaurar el tamaño correcto al
        volver del widget.
        """
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            titulo = "VIERNES AI"
            encontrado = []

            @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            def _cb(hwnd, _):
                largo = user32.GetWindowTextLengthW(hwnd)
                if largo:
                    buf = ctypes.create_unicode_buffer(largo + 1)
                    user32.GetWindowTextW(hwnd, buf, largo + 1)
                    if buf.value == titulo:
                        encontrado.append(hwnd)
                        return False
                return True

            user32.EnumWindows(_cb, 0)
            if encontrado:
                hwnd = encontrado[0]
                # Si ya está minimizada (llegamos aquí desde el evento
                # `minimized`), IsZoomed diría False y perderíamos el dato: en
                # ese caso se conserva el flag que ya teníamos.
                if not user32.IsIconic(hwnd):
                    self._is_maximized = bool(user32.IsZoomed(hwnd))
        except Exception:
            pass

    def ir_a_widget(self):
        """Oculta la ventana principal y muestra el widget flotante.

        Si el widget no se puede crear, la ventana principal se queda visible:
        es preferible a dejar a VIERNES funcionando sin ninguna interfaz.
        """
        w = self._get_widget()
        if w is None or not w.mostrar():
            print("[UI] El widget no está disponible; se mantiene la ventana.")
            try:
                if self._window:
                    self._window.show()
                    self._window.restore()
            except Exception:
                pass
            return False
        self._en_widget = True
        # Reflejar el estado actual en el widget. No basta con mirar `muted`: si
        # VIERNES está en espera de su nombre o en reposo, el widget debe mostrarlo
        # y no un genérico "escuchando" que sería mentira.
        try:
            w.set_state(self._estado_actual())
        except Exception:
            pass
        # Recordar si estaba maximizada ANTES de ocultarla, para devolverla al
        # mismo tamaño cuando el usuario vuelva del widget.
        self._recordar_tamano_ventana()
        # Ocultar la ventana grande DESPUÉS de tener el widget listo, para que no
        # haya un instante sin nada en pantalla.
        try:
            if self._window:
                self._window.hide()
        except Exception:
            pass
        return True

    def restaurar_desde_widget(self):
        """Vuelve a la ventana principal y esconde el widget."""
        self._en_widget = False
        try:
            if self._window:
                self._window.show()
                self._window.restore()
                # show() + restore() devuelven la ventana a su tamaño "normal"
                # (1280x800), así que si estaba maximizada hay que volver a
                # maximizarla; si no, el usuario la ve pequeña al regresar.
                if getattr(self, "_is_maximized", False):
                    self._window.maximize()
        except Exception:
            pass
        if self._widget:
            try:
                self._widget.ocultar()
            except Exception:
                pass
        return True

    def _on_closed(self):
        """Window closed — kill process immediately using Win32 TerminateProcess."""
        global _shutting_down
        _shutting_down = True
        # Soltar la ventana por capas de la aurora antes de matar el proceso: es
        # una ventana nativa aparte y sus recursos GDI no cuelgan de webview.
        try:
            from ui import screen_glow
            screen_glow.cerrar()
        except Exception:
            pass
        _terminar_proceso()

    def _on_closing(self):
        """Cierre de la ventana principal.

        Devolver False CANCELA el cierre (pywebview trata `closing` como evento
        bloqueante). Así, con el modo segundo plano activo, la X ya no mata el
        programa: oculta la ventana y deja el widget flotante.
        """
        if _shutting_down or not self.background_mode:
            return True  # comportamiento normal: cerrar de verdad
        # El paso al widget se hace en un temporizador, NO aquí: `closing` es un
        # evento bloqueante del hilo de la GUI y crear/ocultar ventanas dentro
        # de él puede colgar la interfaz.
        try:
            threading.Timer(0.01, self.ir_a_widget).start()
        except Exception as e:
            print(f"[UI] Error al pasar al widget: {e}")
            return True
        return False

    def _on_minimized(self):
        """Minimizar con el modo segundo plano activo deja el widget flotante."""
        if _shutting_down or not self.background_mode or self._en_widget:
            return
        try:
            threading.Timer(0.01, self.ir_a_widget).start()
        except Exception:
            pass

    def _on_shown(self):
        """Window shown — set initial state.

        Si VIERNES todavía está arrancando, lo que se pinta es el aviso de carga y
        no "INACTIVO". Y hay que repintarlo AQUÍ a propósito: la sesión arranca en
        su hilo antes de que exista la ventana, y `_eval_js` descarta en silencio
        todo lo que se le mande sin ventana. Los primeros pasos del arranque caen
        justo en ese hueco, así que este es el único punto donde se recuperan.
        """
        if self._en_arranque:
            self._pintar_arranque()
            # Y otra vez un instante después: "shown" puede llegar antes de que
            # el JS de la página esté definido, y entonces este primer aviso se
            # pierde (el JS va envuelto en `if(window.updateState)`).
            def _reintentar():
                if self._en_arranque:
                    self._pintar_arranque()
            t = threading.Timer(0.8, _reintentar)
            t.daemon = True
            t.start()
            return
        self._eval_js("if(window.updateState) window.updateState('MUTED');")

    def _show_app_window(self):
        """Navega desde el login hacia la interfaz principal de VIERNES."""
        try:
            assets_dir = _assets_dir()
            html_path = str((assets_dir / "interfaz.html").absolute())
            self._logged_in = True
            if self._window:
                self._window.load_url(html_path)
        except Exception as e:
            print(f"[UI] Error navegando a la app: {e}")

    def _show_login_window(self):
        """Sin pantalla de login: se queda en la interfaz."""
        self._show_app_window()

    def _show_settings_window(self):
        """Settings are now an in-page modal, no navigation needed."""
        pass

    def _show_main_window(self):
        """No longer needed since settings is now an in-page modal."""
        pass

    def _toggle_mute(self):
        self._api.toggle_mute()

    def ensure_startup_shortcut(self):
        pass
