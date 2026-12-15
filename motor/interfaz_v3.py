"""motor/interfaz_v3.py — arranca la interfaz ORIGINAL de VIERNES V3 (esfera, chat, ajustes) sobre el motor V4.

Problema que resuelve: la interfaz de V3 (`nucleo_jarvis/ui/`, ventana pywebview con ~30 llamadas desde el motor) es un producto
terminado que se conserva tal cual (constitución, regla 8: el motor se adapta a la interfaz, nunca al revés). Aquí:
  · `AdaptadorUI`  — lo que el Motor V4 llama (estado, usuario, jarvis, nivel…) traducido a la API de `JarvisUI`.
  · `JarvisUIV4`   — la misma clase de V3 con un solo cambio: `muted` avisa al motor cuando el usuario pulsa silenciar.
  · `ejecutar()`   — el equivalente de `main()` de V3: ventana en el hilo principal, motor en su propio hilo, atajos globales.
No hay lógica de tiempos aquí (regla 7): solo traducción.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from typing import Optional

from . import config, legado, metricas


class AdaptadorUI:
    """Interfaz que ve el Motor. Delegar en `JarvisUI` es opcional: cualquier fallo de pintado jamás debe tocar la voz."""

    def __init__(self, ui):
        self.ui = ui
        self.motor = None
        self._first_chunk = True
        self._n_turno = 0
        self._in_buf: list[str] = []
        self._out_buf: list[str] = []
        self._fase_pensando = False
        self._ventanita = True
        self._ids_turno: set = set()       # recuerdos ya iluminados en este turno (no repetir la animación)
        self._t_asociar: Optional[threading.Timer] = None
        # Deben existir desde el principio: __getattr__ reenvía lo desconocido a la interfaz y devolvería
        # una función vacía (así la ventanita flotante nunca llegaba a crearse).
        self._vf = None
        self._vista_mando_widget = False

    # ------------------------------------------------------------------ lo que el Motor llama
    def estado(self, nombre: str) -> None:
        try:
            self.ui.set_state(nombre)
            if nombre == "THINKING":
                if not self._fase_pensando:
                    self._fase_pensando = True
                    self.ui.set_chat_phase("Pensando")
                    self.cerebro("pensando", {})     # el núcleo se activa al instante, antes de cualquier búsqueda
                self._asociar_pronto()
            elif self._fase_pensando:
                self._fase_pensando = False
                self.ui.clear_chat_phase()
        except Exception:
            pass

    def estado_voz(self, nombre: str) -> None:
        """Estado REAL de la conversación (LISTENING | THINKING | SPEAKING), aunque el micrófono esté silenciado.
        El periódico y el clima en pantalla lo usan para cerrarse solos cuando VIERNES termina de hablar. Antes
        recibían el estado de la esfera, que con el micrófono silenciado es siempre «MUTED»: nunca veían
        «SPEAKING» y las ventanas se quedaban abiertas."""
        n = json.dumps(nombre)
        self._seguro(self.ui._eval_js, f"window._periodicoEstado && window._periodicoEstado({n});"
                                       f"window.climaEstado && window.climaEstado({n});")

    def cerrar_ventanas(self) -> None:
        """El usuario interrumpió a VIERNES: se quitan al instante el periódico y el clima que se abrieron por voz
        (los abiertos a mano se quedan)."""
        self._seguro(self.ui._eval_js, "window._periodicoCerrarAuto && window._periodicoCerrarAuto();"
                                       "window.climaCerrarAuto && window.climaCerrarAuto();")

    def usuario(self, texto: str) -> None:
        if not self._in_buf:
            # El usuario pide algo nuevo por voz: nuevo episodio en el chat (tarjetas y respuesta propias).
            self._seguro(self.ui._eval_js, "window._actNuevoEpisodio && window._actNuevoEpisodio();")
        self._in_buf.append(texto)
        self._asociar_pronto()

    def jarvis(self, texto: str) -> None:
        try:
            if self._first_chunk:
                self.ui.clear_jarvis_response()
                self._first_chunk = False
            self.ui.stream_jarvis_chunk(texto)
            self._out_buf.append(texto)
        except Exception:
            pass

    def turno_completo(self) -> None:
        """Cierra el turno en la interfaz. (Ya no hay historial de chats: lo dicho vive en la memoria, datos/memoria.db.)"""
        if self._t_asociar is not None:
            self._t_asociar.cancel()
        self._in_buf, self._out_buf, self._first_chunk = [], [], True
        self._ids_turno = set()
        try:
            self.ui.reiniciar_imagen_turno()
        except Exception:
            pass
        try:
            if hasattr(self.ui, "noticias_show_fin"):
                self.ui.noticias_show_fin()
        except Exception:
            pass
        # Limpia el subtítulo 3 s después… SOLO si en ese tiempo no empezó otro turno. Antes disparaba igual y, si
        # VIERNES seguía hablando (tras una herramienta), cortaba la respuesta en burbujas sueltas a media frase.
        self._n_turno += 1
        n = self._n_turno

        def _limpiar():
            if n == self._n_turno and self._first_chunk:
                self._seguro(self.ui.clear_jarvis_response)
        t = threading.Timer(3.0, _limpiar)
        t.daemon = True
        t.start()

    def herramienta(self, nombre: str) -> None:
        self._seguro(self.ui.set_chat_phase_tool, nombre)

    def herramienta_inicio(self, clave: str, nombre: str, info: dict) -> None:
        """Tarjeta de actividad en el chat (marca + título + detalle) en vez de la burbuja genérica."""
        self._seguro(self.ui.tool_card_start, {"id": clave, "nombre": nombre, **(info or {})})

    def herramienta_fin(self, clave: str, estado: str, seg: float) -> None:
        """estado: 'ok' | 'error' | 'pendiente' (la herramienta pidió confirmar y NO hizo la acción)."""
        self._seguro(self.ui.tool_card_end, {"id": clave, "ok": estado != "error",
                                             "pendiente": estado == "pendiente", "seg": round(float(seg), 1)})

    def vista_recargar(self) -> None:
        """VIERNES cambió por voz lo que mira: el selector del widget se pone al día."""
        if self._vf is not None:
            self._seguro(self._vf.vista_recargar)

    # ------------------------------------------------------------------ vista «Cerebro»
    def cerebro(self, tipo: str, datos: dict) -> None:
        """Pulso en la red neuronal de la interfaz. `_eval_js` encola y vuelve: nunca frena la voz ni la memoria."""
        try:
            self.ui._eval_js(f"window.cerebroPulso && window.cerebroPulso({json.dumps({'tipo': tipo, **(datos or {})})})")
        except Exception:
            pass

    def _asociar(self) -> None:
        """Lo que el usuario va diciendo activa recuerdos relacionados (búsqueda local de solo lectura, en otro hilo).
        Se llama mientras llega la transcripción (no al final): así la red se ilumina ANTES de que VIERNES conteste.
        Solo se avisan los recuerdos nuevos de este turno, para no repetir la misma animación."""
        # Corre en el hilo del temporizador (nunca en el bucle de voz): una lectura local de ~1 ms y un JS encolado.
        texto = " ".join(self._in_buf).strip()
        mem = getattr(self.motor, "memoria", None)
        if not texto or mem is None:
            return
        try:
            r = mem.asociar(texto)
            nuevos = [i for i in (r.get("datos") or []) if i not in self._ids_turno]
            if nuevos:
                self._ids_turno.update(nuevos)
                self.cerebro("asociacion", {"datos": nuevos, "consulta": texto[:120]})
        except Exception:
            pass

    def _asociar_pronto(self) -> None:
        """Agrupa los trozos de transcripción: asocia 0,25 s después del último (rápido, pero sin una búsqueda por sílaba)."""
        t = self._t_asociar
        if t is not None:
            t.cancel()
        t = threading.Timer(0.25, self._asociar)
        t.daemon = True
        self._t_asociar = t
        t.start()

    def log(self, texto: str) -> None:
        try:
            print(texto)
        except UnicodeEncodeError:
            print(texto.encode("ascii", "replace").decode("ascii"))
        self._seguro(self.ui.write_log, texto)

    def nivel(self, entrada: float, salida: float) -> None:
        m = self.motor
        # Esperando «Viernes» o dormido: la esfera se queda quieta (se ve de un vistazo que NO está transmitiendo).
        quieto = m is not None and m.estado_ui() in ("ARMED", "ASLEEP", "MUTED")
        self._seguro(self.ui.set_audio_level, float(max(0.0 if quieto else entrada, salida)))

    # ---- Vista en vivo de la PANTALLA en segundo plano: VIERNES pasa al widget y sale la ventanita flotante
    def _widget(self):
        """El widget del segundo plano, con el control de la vista ya enchufado."""
        try:
            w = self.ui._get_widget()
        except Exception:
            return None
        if w is not None and w.vision_api is None and self.motor is not None:
            from .vista_flotante import ControlVista
            w.vision_api = ControlVista(self.motor.vision, al_cerrar=self.motor.cerrar_vista)
        return w

    def _vista_pantalla(self, tipo: str, b64: str) -> None:
        w = self._widget()
        if w is None:
            return
        if tipo == "mostrar":
            self._vf = w
            w.vista_mostrar()                     # el widget ya sabe que tiene vista: nace (o crece) con ella
            if not getattr(self.ui, "_en_widget", False):
                try:
                    self._vista_mando_widget = bool(self.ui.ir_a_widget())
                except Exception:
                    self._vista_mando_widget = False
        elif tipo == "frame":
            if getattr(self.ui, "_en_widget", False):
                w.vista_frame(b64)
            else:                                 # abriste la ventana grande mientras mira: la ventanita de siempre
                self.ui.vista_previa_frame(b64, "pantalla", False)
        else:
            self._vf = None
            w.vista_ocultar()
            self._seguro(self.ui.vista_previa_ocultar)
            if self._vista_mando_widget:          # solo se vuelve si fuimos nosotros quienes lo mandamos
                self._vista_mando_widget = False
                self._seguro(self.ui.restaurar_desde_widget)

    def vista_previa(self, tipo: str, modo: str, profesor: bool, b64: str) -> None:
        vf_activa = self._vf is not None
        if modo == "pantalla" or (tipo == "ocultar" and vf_activa):
            try:
                if tipo == "mostrar":
                    self._ventanita = bool((config.cargar().get("vision") or {}).get("ventanita", True))
                if self._ventanita or tipo == "ocultar":
                    self._vista_pantalla(tipo, b64)
            except Exception as e:
                if tipo != "frame":
                    self.log(f"[VISION] vista en el widget: {type(e).__name__}: {e}")
            return
        try:
            if tipo == "mostrar":
                self._ventanita = bool((config.cargar().get("vision") or {}).get("ventanita", True))
                if self._ventanita:
                    self.ui.vista_previa_mostrar(modo, profesor)
            elif tipo == "frame":
                if self._ventanita:
                    self.ui.vista_previa_frame(b64, modo, profesor)
            else:
                self.ui.vista_previa_ocultar()
        except Exception:
            pass

    def fallo(self, mensaje: str) -> None:
        self.log(f"[ERROR] {mensaje}")
        self._seguro(self.ui.add_chat_message, mensaje, "asistente")

    # ------------------------------------------------------------------ lo que piden las herramientas de V3
    def pedir_dato(self, *a, **k):
        return self.ui.pedir_dato(*a, **k)

    def showMinimized(self):
        self.ui.showMinimized()

    def showNormal(self):
        self.ui.showNormal()

    def write_log(self, texto: str):
        self.ui.write_log(texto)

    def _eval_js(self, codigo: str) -> None:
        try:
            if hasattr(self.ui, "_eval_js"):
                self.ui._eval_js(codigo)
        except Exception:
            pass

    def apagar(self) -> None:
        """«Apaga VIERNES»: cierra la memoria limpiamente (copia incluida) y sale."""
        try:
            if self.motor is not None:
                self.motor.detener()
        finally:
            self.ui._win._shutdown_sig.emit()

    def __getattr__(self, nombre):
        # Cualquier otra cosa que el Motor o una herramienta pida a la interfaz: se reenvía; si no existe, no hace nada.
        if nombre.startswith("__"):
            raise AttributeError(nombre)
        ui = self.__dict__.get("ui")
        return getattr(ui, nombre, lambda *a, **k: None)

    def _seguro(self, fn, *a) -> None:
        try:
            fn(*a)
        except Exception:
            pass


def _plan_incluye(feature: str) -> bool:
    """Sin planes de pago: todas las funciones están incluidas."""
    return True


def _sin_plan(feature: str) -> str:
    """Texto para el panel: «La domótica inteligente viene desde el plan Premium Plus.»"""
    try:
        from config.plans import FEATURE_DISPLAY, PLAN_DISPLAY, PLAN_LIFETIME, minimum_plan
        nombre = FEATURE_DISPLAY.get(feature, "Esta función")
        desde = minimum_plan(feature)
        cola = "solo viene con el plan de por vida" if desde == PLAN_LIFETIME else f"viene desde el plan {PLAN_DISPLAY.get(desde, '')}"
        return f"{nombre[:1].upper() + nombre[1:]} {cola}. Puedes mejorar tu plan en Configuración › Cuenta."
    except Exception:
        return "Tu plan no incluye esta función."


def _clase_ui():
    """`JarvisUI` de V3 + dos cambios: `muted` notifica al motor, y Ajustes muestra la voz que usa el motor V4."""
    from ui.ui import JarvisUI, _Api

    class _ApiV4(_Api):
        def get_settings(self):
            """La voz real es `voz` de config/motor.json; `jarvis_voice` (V3) no la usa nadie en V4."""
            cfg = super().get_settings()
            try:
                m = config.cargar()
                cfg["jarvis_voice"] = m.get("voz") or cfg.get("jarvis_voice")
                cfg["confirmaciones_voz"] = (m.get("relleno") or {}).get("activo", True)
            except Exception:
                pass
            return cfg

        def set_confirmaciones_voz(self, activo):
            """«Confirmaciones de voz durante tareas» = `relleno.activo` (frases WAV locales; no gastan tokens al sonar)."""
            activo = bool(activo)
            config.guardar_cambios({"relleno": {"activo": activo}})
            m = self._motor()
            r = getattr(m, "relleno", None)
            if r is not None:
                r.activo = activo                    # en caliente
                return {"ok": True}
            # si arrancó apagado no existe el relleno: encenderlo pide reiniciar
            return {"ok": True, "reiniciar": activo}

        # ---- Sesión local: aquí solo se avisa al motor (no hay cuentas ni planes) ----
        def _aviso_sesion(self, iniciada: bool) -> None:
            g = getattr(self.ui, "_gancho_sesion", None)
            if g is not None:
                try:
                    g(iniciada)
                except Exception as e:
                    print(f"[LOGIN] aviso de sesión al motor falló: {e}")

        def on_login_success(self, user):
            r = super().on_login_success(user)
            if isinstance(r, dict) and r.get("ok"):
                print("[LOGIN] Sesión iniciada.")
                self._aviso_sesion(True)
            return r

        def logout(self):
            self._aviso_sesion(False)           # primero se calla VIERNES; después se borra la sesión
            print("[LOGIN] Sesión cerrada.")
            return super().logout()

        # ---- Restablecer VIERNES: lo de V3 (llaves, ubicación, Google…) + lo de la V4 si se pide borrar todo ----
        def _reset_extra(self) -> list[str]:
            """Lo de la V4 que borra el interruptor «Borrar también memoria y cuentas vinculadas»."""
            items = []
            mem = self._memoria()
            if mem is not None:
                items.append("Memoria de VIERNES (recuerdos y conversaciones)")
            try:
                from .whatsapp import WhatsApp
                if WhatsApp.vinculado():
                    items.append("Sesión de WhatsApp vinculada")
            except Exception:
                pass
            t = self._tel()
            if t is not None and t.disp:
                items.append(f"Teléfonos conectados ({len(t.disp)})")
            try:
                from .telefono import TS_ESTADO
                if TS_ESTADO.exists() and any(TS_ESTADO.iterdir()):
                    items.append("Cuenta de Tailscale (acceso al teléfono desde internet)")
            except Exception:
                pass
            return items

        def get_reset_preview(self, borrar_todo=False):
            r = super().get_reset_preview()
            if r.get("ok") and borrar_todo:
                r["items"] = list(r.get("items") or []) + self._reset_extra()
            return r

        def reset_jarvis(self, borrar_conversaciones=False):
            """Con el interruptor encendido, además de lo de V3 borra la memoria V4 (datos/memoria.db y sus copias), la
            sesión de WhatsApp (cierra sesión en el teléfono), los teléfonos emparejados y la cuenta de Tailscale."""
            r = super().reset_jarvis(borrar_conversaciones)
            if not (r.get("ok") and borrar_conversaciones):
                return r
            hecho, errores = [], []
            mem = self._memoria()
            if mem is not None:
                try:
                    m = mem.limpiar("todo")
                    hecho.append("memoria") if m.get("ok") else errores.append(f"memoria: {m.get('error')}")
                except Exception as e:
                    errores.append(f"memoria: {e}")
            try:
                w = (getattr(self.ui, "_gancho_whatsapp", None) or (lambda: None))()
                if w is not None:
                    w.desconectar(olvidar=True)          # cierra sesión en WhatsApp y borra el perfil del navegador
                else:
                    from .whatsapp import MARCA, PERFIL
                    MARCA.unlink(missing_ok=True)
                    import shutil
                    shutil.rmtree(PERFIL, ignore_errors=True)
                hecho.append("WhatsApp")
            except Exception as e:
                errores.append(f"WhatsApp: {e}")
            t = self._tel()
            try:
                if t is not None:
                    for d in list(t.disp):
                        t.quitar(d["id"])                 # también corta su conexión al instante
                else:
                    from .telefono import DISPOSITIVOS
                    DISPOSITIVOS.unlink(missing_ok=True)
                hecho.append("teléfonos")
            except Exception as e:
                errores.append(f"teléfonos: {e}")
            try:
                import shutil
                from .telefono import TS_ESTADO
                if t is not None:
                    t.cerrar_procesos()                   # tailscaled tiene abiertos los archivos de la cuenta
                if TS_ESTADO.exists():
                    shutil.rmtree(TS_ESTADO, ignore_errors=True)
                hecho.append("Tailscale")
            except Exception as e:
                errores.append(f"Tailscale: {e}")
            print(f"[RESET] V4 borrado: {', '.join(hecho) or 'nada'}" + (f" · avisos: {errores}" if errores else ""))
            r.setdefault("detalle", {}).setdefault("archivos", []).extend(hecho)
            r["detalle"].setdefault("errores", []).extend(errores)
            return r

        # ---- Cerebro: lectura de la memoria V4 (datos/memoria.db) para la barra lateral y la red neuronal ----
        def _memoria(self):
            g = getattr(self.ui, "_gancho_memoria", None)
            return g() if g is not None else None

        def cerebro_datos(self):
            mem = self._memoria()
            if mem is None:
                return {"ok": False, "error": "La memoria no está disponible."}
            try:
                return {"ok": True, **mem.cerebro_datos()}
            except Exception as e:
                return {"ok": False, "error": str(e)}

        def cerebro_grafo(self):
            mem = self._memoria()
            if mem is None:
                return {"ok": False, "error": "La memoria no está disponible."}
            try:
                return {"ok": True, **mem.cerebro_grafo()}
            except Exception as e:
                return {"ok": False, "error": str(e)}

        def cerebro_borrar_dato(self, hecho_id):
            mem = self._memoria()
            if mem is None:
                return {"ok": False, "error": "La memoria no está disponible."}
            try:
                return {"ok": mem.borrar_dato(int(hecho_id))}
            except Exception as e:
                return {"ok": False, "error": str(e)}

        def cerebro_limpiar(self, que):
            """«conversaciones» = borra el historial antiguo; «todo» = deja el cerebro vacío. Siempre lo pide el usuario."""
            mem = self._memoria()
            if mem is None:
                return {"ok": False, "error": "La memoria no está disponible."}
            try:
                r = mem.limpiar(str(que))
                print(f"[MEMORIA] Limpieza «{que}» desde la interfaz: {r}")
                return r
            except Exception as e:
                return {"ok": False, "error": str(e)}

        # ---- Chats de la red neuronal (memoria/chats.py): carpetas «general» y «diario» ----
        def chats_lista(self):
            mem = self._memoria()
            if mem is None:
                return {"ok": False, "error": "La memoria no está disponible."}
            try:
                return {"ok": True, "chats": mem.chats.listar()}
            except Exception as e:
                return {"ok": False, "error": str(e)}

        def chat_abrir(self, chat_id):
            mem = self._memoria()
            if mem is None:
                return {"ok": False, "error": "La memoria no está disponible."}
            try:
                return {"ok": True, "mensajes": mem.chats.leer(int(chat_id))}
            except Exception as e:
                return {"ok": False, "error": str(e)}

        def chat_borrar(self, chat_id):
            mem = self._memoria()
            if mem is None:
                return {"ok": False, "error": "La memoria no está disponible."}
            try:
                mem.chats.borrar(int(chat_id))
                return {"ok": True}
            except Exception as e:
                return {"ok": False, "error": str(e)}

        def chat_externo(self, chat_id):
            """Abre en su app (terminal) la sesión de Claude Code/Codex de un chat del puente."""
            mem = self._memoria()
            try:
                e = mem.chats.enlace(int(chat_id)) if mem else None
                if not e:
                    return {"ok": False, "error": "Este chat no tiene una sesión enlazada."}
                from motor import puente_ia
                puente_ia.abrir_en_terminal(e["herr"], e["cwd"], e.get("sesion"))
                return {"ok": True}
            except Exception as ex:
                return {"ok": False, "error": str(ex)}

        def abrir_enlace(self, destino):
            """Abre un link de un chat: localhost en el navegador, o un archivo/carpeta local que exista."""
            import re, webbrowser
            from pathlib import Path
            d = str(destino or "").strip()
            try:
                if re.match(r"^https?://(localhost|127\.0\.0\.1)(:\d+)?(/|$)", d):
                    webbrowser.open(d)
                    return {"ok": True}
                p = Path(d)
                if not p.is_absolute() or not p.exists():
                    return {"ok": False, "error": "Ese archivo ya no existe."}
                if p.is_file() and p.suffix.lower() in {".exe", ".bat", ".cmd", ".ps1", ".vbs", ".msi", ".lnk", ".scr", ".js"}:
                    p = p.parent             # nunca ejecutar programas desde un chat: abre su carpeta
                os.startfile(str(p))
                return {"ok": True}
            except Exception as ex:
                return {"ok": False, "error": str(ex)}

        def herramientas_locales(self, forzar=False):
            try:
                from motor import ia_locales
                return {"ok": True, "lista": ia_locales.detectar(bool(forzar))}
            except Exception as e:
                return {"ok": False, "error": str(e)}

        # ---- Sismos: vigilancia en tiempo real (actions/sismos_panel.py) y prueba de la alerta con voz ----
        def _motor(self):
            g = getattr(self.ui, "_gancho_motor", None)
            return g() if g is not None else None

        def sismos_probar(self, nivel="moderado"):
            """La prueba pasa por el mismo camino que una alerta real: tono, aviso visual y voz de VIERNES."""
            try:
                from actions.sismos_panel import probar_alerta
                m = self._motor()
                jugador = getattr(m, "jugador", None) if m is not None else None
                inject = getattr(m, "inyectar_prioridad", None) if m is not None else None
                return probar_alerta(nivel=nivel, inject_fn=inject, player=jugador or self.ui, jarvis=None)
            except Exception as e:
                return {"ok": False, "error": str(e)}

        def sismos_vigilancia_get(self):
            try:
                from actions.sismos_panel import estado_vigilancia
                m = self._motor()
                encendida = bool(((getattr(m, "cfg", None) or {}).get("procesos_fondo") or {}).get("sismos", False))
                return {"ok": True, "configurada": encendida, **estado_vigilancia()}
            except Exception as e:
                return {"ok": False, "error": str(e)}

        def sismos_vigilancia_set(self, activar=True):
            """Enciende o pausa el vigilante de fondo y lo deja guardado en config/motor.json (procesos_fondo.sismos)."""
            try:
                from actions import sismos_panel as sp
                activar = bool(activar)
                config.guardar_cambios({"procesos_fondo": {"sismos": activar}})
                m = self._motor()
                if m is not None:
                    m.cfg.setdefault("procesos_fondo", {})["sismos"] = activar
                if activar:
                    if m is not None and not sp._runner_started:
                        sp.start_runner(inject_fn=m.inyectar_prioridad, player=m.jugador, jarvis=m.fachada)
                    sp.pausar_runner(False)
                    # El aviso por voz también tiene que estar encendido, si no la vigilancia no anuncia nada.
                    sp.guardar_config(alertas=True)
                else:
                    sp.pausar_runner(True)
                print(f"[SISMOS] Vigilancia en tiempo real {'encendida' if activar else 'pausada'} desde el panel.")
                return {"ok": True, "configurada": activar, **sp.estado_vigilancia(), "config": sp.obtener_config()}
            except Exception as e:
                return {"ok": False, "error": str(e)}

        # ---- Teléfono: emparejar por QR, túnel y dispositivos (motor/telefono.py) ----
        def _tel(self):
            g = getattr(self.ui, "_gancho_telefono", None)
            return g() if g is not None else None

        def telefono_estado(self):
            t = self._tel()
            if t is None:
                return {"ok": False, "error": "El acceso desde el teléfono está apagado (telefono.activo)."}
            return t.estado_panel()

        def telefono_nuevo_codigo(self):
            t = self._tel()
            if t is None:
                return {"ok": False}
            t.nuevo_codigo()
            return t.estado_panel()

        def telefono_publicar(self):
            """Prepara el acceso por internet: instala Tailscale si falta, inicia sesión y publica el Funnel.
            No espera a que termine (instalar tarda minutos): el panel se va enterando por telefono_estado."""
            t = self._tel()
            if t is None or t.loop is None:
                return {"ok": False, "error": "El servidor del teléfono no está listo."}
            import asyncio
            try:
                asyncio.run_coroutine_threadsafe(t.fijo(True), t.loop)
                return {"ok": True}
            except Exception as e:
                return {"ok": False, "error": str(e)[:200]}

        def telefono_verificar(self):
            """«Probar de nuevo»: comprueba ya la dirección pública (y repara si hace falta). No espera al resultado."""
            t = self._tel()
            if t is None or t.loop is None:
                return {"ok": False, "error": "El servidor del teléfono no está listo."}
            import asyncio
            try:
                return asyncio.run_coroutine_threadsafe(t.verificar_ahora(), t.loop).result(5)
            except Exception as e:
                return {"ok": False, "error": str(e)[:200]}

        def telefono_abrir_enlace(self, fuera=False):
            """Abre el enlace de Tailscale (iniciar sesión o dar permiso) en una ventana DENTRO de VIERNES.

            Solo se abre ese dominio, nunca una dirección cualquiera. Con `fuera=True` se abre en el navegador del
            sistema: es la salida de emergencia si el proveedor de identidad (p. ej. Google) se niega a iniciar
            sesión dentro de una ventana de aplicación. Cerrar esta ventana no cierra VIERNES: pywebview solo apaga
            el programa cuando no queda ninguna ventana, y la principal sigue abierta."""
            t = self._tel()
            url = getattr(t, "fijo_enlace", "") if t is not None else ""
            if not url.startswith("https://login.tailscale.com/"):
                return {"ok": False, "error": "No hay nada que aceptar ahora mismo."}
            if not fuera:
                try:
                    import webview
                    webview.create_window("Conectar VIERNES con Tailscale", url, width=560, height=760)
                    return {"ok": True, "donde": "jarvis"}
                except Exception as e:
                    self.ui.write_log(f"[TELEFONO] no pude abrir la ventana interna ({e}); uso el navegador.")
            import webbrowser
            webbrowser.open(url)
            return {"ok": True, "donde": "navegador"}

        def telefono_quitar(self, disp_id):
            t = self._tel()
            return {"ok": bool(t and t.quitar(str(disp_id)))}

        def telefono_silenciar_pc(self, activo):
            t = self._tel()
            if t is None:
                return {"ok": False}
            t.cfg["silenciar_pc"] = bool(activo)
            config.guardar_cambios({"telefono": {"silenciar_pc": bool(activo)}})
            return {"ok": True}

        # ---- Domótica: enchufes CozyLife por la red local (motor/domotica.py) ----
        def _dom(self):
            g = getattr(self.ui, "_gancho_domotica", None)
            return g() if g is not None else None

        def _dom_llamar(self, fn):
            if not _plan_incluye("smart_home"):
                return {"ok": False, "error": _sin_plan("smart_home")}
            d = self._dom()
            if d is None:
                return {"ok": False, "error": "La domótica está apagada (domotica.activa en config/motor.json)."}
            try:
                r = fn(d)
                return {"ok": True, **(r if isinstance(r, dict) else {"resultado": r})}
            except Exception as e:
                return {"ok": False, "error": str(e)[:200]}

        def domotica_listar(self):
            return self._dom_llamar(lambda d: d.panel_listar())

        def domotica_buscar(self):
            return self._dom_llamar(lambda d: d.panel_buscar())

        def domotica_agregar(self, did="", ip="", nombre="", tipo="enchufe", sitio=""):
            return self._dom_llamar(lambda d: {"dispositivo": d.panel_agregar(str(did or ""), str(ip or ""), str(nombre or ""),
                                                                              str(tipo or "enchufe"), str(sitio or ""))})

        def domotica_editar(self, did, nombre=None, tipo=None, sitio=None):
            return self._dom_llamar(lambda d: {"dispositivo": d.panel_editar(str(did), nombre, tipo, sitio)})

        def domotica_borrar(self, did):
            return self._dom_llamar(lambda d: {"borrado": d.panel_borrar(str(did))})

        def domotica_poner(self, did, encender):
            return self._dom_llamar(lambda d: {"encendido": d.panel_poner(str(did), bool(encender))})

        # ---- WhatsApp: WhatsApp Web vinculado por QR (motor/whatsapp.py) ----
        def _wa(self):
            """WhatsApp de la V4, o None si no está o si el plan no lo incluye (todas las whatsapp_* pasan por aquí)."""
            if not _plan_incluye("whatsapp"):
                return None
            g = getattr(self.ui, "_gancho_whatsapp", None)
            return g() if g is not None else None

        def whatsapp_estado(self):
            if not _plan_incluye("whatsapp"):
                return {"ok": False, "error": _sin_plan("whatsapp")}
            w = self._wa()
            return {"ok": True, **w.estado()} if w else {"ok": False, "error": "WhatsApp no está disponible."}

        def whatsapp_conectar(self):
            w = self._wa()
            return {"ok": True, **w.conectar()} if w else {"ok": False, "error": "WhatsApp no está disponible."}

        def whatsapp_mensajes(self, chat, n=40):
            w = self._wa()
            if w is None:
                return {"ok": False, "error": "WhatsApp no está disponible."}
            try:
                return {"ok": True, **w.mensajes(str(chat), max(10, min(400, int(n or 40))))}
            except Exception as e:
                return {"ok": False, "error": str(e)}

        def whatsapp_enviar(self, chat, texto, cita=""):
            """Lo escribió el usuario en el panel: se envía directo (la confirmación es solo para lo que dicta por voz)."""
            w = self._wa()
            if w is None:
                return {"ok": False, "error": "WhatsApp no está disponible."}
            try:
                return {"ok": True, "chat": w.enviar(str(chat), str(texto), str(cita or ""))}
            except Exception as e:
                return {"ok": False, "error": str(e)}

        def whatsapp_desvincular(self):
            w = self._wa()
            return {"ok": True, **w.desconectar(olvidar=True)} if w else {"ok": False}

        def whatsapp_fotos(self, ids):
            """Fotos de perfil (data URL) de varios chats de una vez, desde la caché en disco."""
            w = self._wa()
            if w is None:
                return {"ok": False}
            return {"ok": True, "fotos": {str(i): w.foto(str(i)) for i in list(ids or [])[:100]}}

        def whatsapp_estados(self):
            w = self._wa()
            if w is None:
                return {"ok": False, "error": "WhatsApp no está disponible."}
            try:
                return {"ok": True, "estados": w.estados()}
            except Exception as e:
                return {"ok": False, "error": str(e)[:200]}

        def whatsapp_comunidades(self):
            w = self._wa()
            if w is None:
                return {"ok": False, "error": "WhatsApp no está disponible."}
            try:
                return {"ok": True, "comunidades": w.comunidades()}
            except Exception as e:
                return {"ok": False, "error": str(e)[:200]}

        def whatsapp_reaccionar(self, msg_id, emoji):
            w = self._wa()
            try:
                return {"ok": bool(w and w.reaccionar(str(msg_id), str(emoji or "")))}
            except Exception as e:
                return {"ok": False, "error": str(e)[:200]}

        def whatsapp_marcar_leido(self, chat_id):
            w = self._wa()
            try:
                return {"ok": bool(w and w.marcar_leido(str(chat_id)))}
            except Exception as e:
                return {"ok": False, "error": str(e)[:200]}

        def whatsapp_canales(self):
            w = self._wa()
            if w is None:
                return {"ok": False, "error": "WhatsApp no está disponible."}
            try:
                return {"ok": True, "canales": w.canales()}
            except Exception as e:
                return {"ok": False, "error": str(e)[:200]}

        def whatsapp_media_estado(self, msg_id):
            w = self._wa()
            if w is None:
                return {"ok": False, "error": "WhatsApp no está disponible."}
            try:
                return {"ok": True, "datos": w.media_estado(str(msg_id))}
            except Exception as e:
                return {"ok": False, "error": str(e)[:200]}

        def whatsapp_ver_estado(self, contacto, msg_id):
            w = self._wa()
            try:
                return {"ok": bool(w and w.ver_estado(str(contacto), str(msg_id)))}
            except Exception as e:
                return {"ok": False, "error": str(e)[:200]}

        def whatsapp_media(self, msg_id):
            """Foto / audio / video / sticker / documento de un mensaje (data URL), bajo demanda."""
            w = self._wa()
            if w is None:
                return {"ok": False, "error": "WhatsApp no está disponible."}
            try:
                return {"ok": True, "datos": w.media(str(msg_id))}
            except Exception as e:
                return {"ok": False, "error": str(e)[:200]}

        def whatsapp_enviar_archivo(self, chat, data_url, nombre="", texto="", nota_voz=False, documento=False, cita=""):
            w = self._wa()
            if w is None:
                return {"ok": False, "error": "WhatsApp no está disponible."}
            try:
                return {"ok": True, "chat": w.enviar_archivo(str(chat), str(data_url), str(nombre or ""),
                                                             str(texto or ""), bool(nota_voz), bool(documento),
                                                             str(cita or ""))}
            except Exception as e:
                return {"ok": False, "error": str(e)[:200]}

        def whatsapp_enviar_voz(self, chat, texto):
            """El texto escrito en el panel se envía como nota de voz con la voz de VIERNES."""
            w = self._wa()
            if w is None:
                return {"ok": False, "error": "WhatsApp no está disponible."}
            try:
                return {"ok": True, "chat": w.enviar_voz(str(chat), str(texto))}
            except Exception as e:
                return {"ok": False, "error": str(e)[:200]}

        def whatsapp_guardar_archivo(self, msg_id, nombre):
            """Documento recibido: se guarda en Descargas y se abre."""
            w = self._wa()
            if w is None:
                return {"ok": False, "error": "WhatsApp no está disponible."}
            try:
                import base64
                import re as _re
                from pathlib import Path
                datos = w.media(str(msg_id))
                limpio = _re.sub(r'[\\/:*?"<>|]+', "_", str(nombre or "archivo")).strip() or "archivo"
                carpeta = Path.home() / "Downloads"
                carpeta.mkdir(exist_ok=True)
                ruta = carpeta / limpio
                i = 1
                while ruta.exists():
                    ruta = carpeta / f"{Path(limpio).stem} ({i}){Path(limpio).suffix}"
                    i += 1
                ruta.write_bytes(base64.b64decode(datos.split(",", 1)[1]))
                os.startfile(str(ruta))
                return {"ok": True, "ruta": str(ruta)}
            except Exception as e:
                return {"ok": False, "error": str(e)[:200]}

        def _wa_guardar(self, cambios: dict):
            """Guarda ajustes de WhatsApp en config/motor.json y los aplica en caliente."""
            w = self._wa()
            config.guardar_cambios({"whatsapp": cambios})
            g = getattr(self.ui, "_gancho_cfg_motor", None)
            if g is not None:
                g().setdefault("whatsapp", {}).update(cambios)
            if w is not None:
                w.cfg.update(cambios)

        def whatsapp_avisos(self, modo):
            """«todos» | «seleccionados» | «nadie» (también acepta true/false del interruptor antiguo)."""
            if isinstance(modo, bool):
                modo = "todos" if modo else "nadie"
            modo = str(modo or "").lower()
            if modo not in ("todos", "seleccionados", "nadie"):
                return {"ok": False, "error": "Modo desconocido."}
            try:
                self._wa_guardar({"avisos": modo, "anunciar_mensajes": modo != "nadie"})
                return {"ok": True, "avisos": modo}
            except Exception as e:
                return {"ok": False, "error": str(e)}

        # Ajustes del panel de WhatsApp (botón del engranaje). Solo interruptores sí/no de esta lista: nada más se
        # puede escribir desde la interfaz.
        _WA_AJUSTES = ("confirmar_envio", "confirmar_audio", "leer_contenido", "anunciar_grupos", "tono_aviso",
                       "avisar_en_reposo", "marcar_leido_al_abrir", "marcar_estados_vistos", "autoconectar")

        def whatsapp_ajustes(self):
            try:
                c = config.cargar().get("whatsapp") or {}
                w = self._wa()
                if w is not None:
                    c = {**c, **w.cfg}                  # lo vigente en caliente manda
                return {"ok": True, "ajustes": {k: bool(c.get(k, True)) for k in self._WA_AJUSTES},
                        "avisos": str(c.get("avisos") or "todos")}
            except Exception as e:
                return {"ok": False, "error": str(e)}

        def whatsapp_ajuste(self, clave, valor):
            clave = str(clave or "")
            if clave not in self._WA_AJUSTES:
                return {"ok": False, "error": "Ajuste desconocido."}
            try:
                self._wa_guardar({clave: bool(valor)})
                return {"ok": True, "clave": clave, "valor": bool(valor)}
            except Exception as e:
                return {"ok": False, "error": str(e)}

        def whatsapp_elegir_chat(self, chat_id, activo):
            """Campanita de un chat: añadirlo o quitarlo de los que se anuncian por voz."""
            w = self._wa()
            try:
                actual = list((w.cfg.get("chats_anunciados") if w else None) or [])
                cid = str(chat_id)
                if activo and cid not in actual:
                    actual.append(cid)
                if not activo and cid in actual:
                    actual.remove(cid)
                self._wa_guardar({"chats_anunciados": actual})
                return {"ok": True, "elegidos": actual}
            except Exception as e:
                return {"ok": False, "error": str(e)}

        # ---- Diseño del widget del segundo plano ----
        def get_widget_design(self):
            from ui.widget import DISENOS
            from ui.ui import _leer_cfg
            d = str(_leer_cfg().get("widget_design") or "clasico")
            return {"ok": True, "design": d if d in DISENOS else "clasico", "designs": DISENOS}

        def set_widget_design(self, design):
            from ui.widget import DISENOS
            from ui.ui import _leer_cfg, _guardar_cfg
            d = str(design or "")
            if d not in DISENOS:
                return {"ok": False, "error": "Diseño desconocido."}
            try:
                cfg = _leer_cfg()
                cfg["widget_design"] = d
                _guardar_cfg(cfg)
                w = getattr(self.ui, "_widget", None)
                if w is not None:
                    w.set_design(d)                     # en caliente, si el widget está a la vista
                return {"ok": True}
            except Exception as e:
                return {"ok": False, "error": str(e)}

        def cerebro_abrir_carpeta(self):
            """Abre en el Explorador la carpeta donde vive la memoria (datos/)."""
            mem = self._memoria()
            try:
                carpeta = mem.ruta.parent if mem is not None else None
                if carpeta and carpeta.exists():
                    os.startfile(str(carpeta))
                    return {"ok": True}
                return {"ok": False, "error": "No encuentro la carpeta."}
            except Exception as e:
                return {"ok": False, "error": str(e)}

        def probar_voz(self, voz):
            """Botón «Escuchar» del selector de voz."""
            g = getattr(self.ui, "_gancho_probar_voz", None)
            if g is not None and voz in config.VOCES:
                g(voz)
                return {"ok": True}
            return {"ok": False}

        def save_settings(self, gemini_key, openrouter_key, voice, *a, **k):
            """Además de lo de V3, la voz elegida pasa al motor V4 (config/motor.json + reconexión)."""
            if voice != config.cargar().get("voz") and voice not in config.VOCES:   # no se cambia en silencio
                return {"ok": False, "error": f"La voz «{voice}» no está disponible. No se guardó nada."}
            res = super().save_settings(gemini_key, openrouter_key, voice, *a, **k)
            g = getattr(self.ui, "_gancho_voz", None)
            if g is not None:
                try:
                    g(voice)
                except Exception as e:
                    print(f"[CONFIG] no pude aplicar la voz: {e}")
            return res

    class JarvisUIV4(JarvisUI):
        _gancho_muted = None
        _gancho_cierre = None
        _gancho_voz = None
        _gancho_probar_voz = None
        _gancho_memoria = None
        _gancho_whatsapp = None
        _gancho_telefono = None
        _gancho_domotica = None
        _gancho_sesion = None
        _gancho_cfg_motor = None
        _gancho_motor = None

        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self._api = _ApiV4(self)       # antes de crear la ventana (mainloop), que es cuando pywebview la expone
            self._cierre_iniciado = False

        def _marcar_apagado(self) -> None:
            """Impide nuevas llamadas a WebView2 antes de ocultar o destruir su control."""
            try:
                from ui import ui as ui_mod
                ui_mod._shutting_down = True
            except Exception:
                pass
            try:
                self._js_queue.put_nowait(None)
            except Exception:
                pass

        @staticmethod
        def _matar_proceso() -> None:
            """Finaliza sin pasar por FormClosed, que compite con callbacks de pythonnet."""
            # Ojo: sin restype/argtypes, ctypes trunca el pseudo-handle de GetCurrentProcess() a un int de 32 bits;
            # Windows responde ERROR_INVALID_HANDLE, TerminateProcess devuelve 0 SIN excepción y el proceso
            # quedaba vivo (oculto). Se usan prototipos propios (no los compartidos de windll) y, si aun así
            # vuelve, os._exit como respaldo.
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

        def _cerrar_oculto(self) -> None:
            """Da un margen corto al motor mientras el control WinForms sigue vivo y oculto."""
            g = self._gancho_cierre
            hilo = None
            if g is not None:
                hilo = threading.Thread(target=g, name="cierre-motor", daemon=True)
                hilo.start()
                hilo.join(timeout=0.6)
            metricas.traza_cierre(
                f"fin del margen de cierre (motor vivo={bool(hilo and hilo.is_alive())}) → terminar proceso"
            )
            try:
                from ui import screen_glow
                screen_glow.cerrar()
            except Exception:
                pass
            self._matar_proceso()

        def _on_closing(self):
            """Oculta de inmediato y termina en segundo plano sin destruir WebView2 antes de tiempo."""
            r = super()._on_closing()
            if r is False:                    # el modo segundo plano convirtió la X en widget
                return False
            if self._cierre_iniciado:
                return False
            self._cierre_iniciado = True
            self._marcar_apagado()

            # Se cancela el cierre nativo devolviendo False: destruir el Form mientras
            # `jarvis-js` está dentro de Control.Invoke provoca InvalidAsynchronousStateException.
            # El formulario permanece válido pero invisible hasta TerminateProcess.
            for ocultar in (lambda: self._window.hide(),
                            lambda: self._window.native.Hide()):
                try:
                    ocultar()
                    break
                except Exception:
                    pass
            try:
                from ui import screen_glow
                screen_glow.ocultar()
            except Exception:
                pass
            metricas.traza_cierre("INICIO")
            metricas.traza_cierre("X pulsada: ventanas ocultas; cierre nativo cancelado")
            threading.Thread(target=self._cerrar_oculto, name="finalizar-jarvis", daemon=True).start()
            return False

        def _on_closed(self):
            """Respaldo para cierres que no pasaron por `_on_closing` (por ejemplo, Windows)."""
            self._marcar_apagado()
            self._matar_proceso()

        @property
        def muted(self):
            return getattr(self, "_muted_valor", True)

        @muted.setter
        def muted(self, valor):
            valor = bool(valor)
            cambio = valor != getattr(self, "_muted_valor", None)
            self._muted_valor = valor
            g = self._gancho_muted
            if cambio and g is not None:
                try:
                    g(valor)
                except Exception:
                    pass

    return JarvisUIV4


def ejecutar() -> None:
    """Equivalente a `main()` de V3: la ventana vive en el hilo principal; el motor, en el suyo."""
    cfg = config.cargar()
    legado.preparar(cfg)
    if sys.platform == "win32":
        import ctypes
        try:                                            # la ventana se crea en el escritorio interactivo del usuario
            h = ctypes.windll.user32.OpenDesktopW("Default", 0, False, 0x01FF)
            if h:
                ctypes.windll.user32.SetThreadDesktop(h)
        except Exception:
            pass
        global _mutex
        _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "JARVIS_V4_SINGLE_INSTANCE_MUTEX")
        if ctypes.windll.kernel32.GetLastError() == 183:
            print("[VIERNES] Ya hay una instancia en ejecución. Cerrando.")
            sys.exit(0)

    from .nucleo import Motor
    JarvisUIV4 = _clase_ui()
    ui = JarvisUIV4("face.png")
    adaptador = AdaptadorUI(ui)
    ui.set_arranque("Iniciando VIERNES…", 1)
    motor = Motor(ui=adaptador, cfg=cfg)
    adaptador.motor = motor
    if hasattr(motor, "jugador") and hasattr(motor.jugador, "set_ui"):
        motor.jugador.set_ui(adaptador)

    # --- de la interfaz hacia el motor
    ui._gancho_muted = lambda v: motor.silenciar(v) if v != motor.silenciado else None
    ui._gancho_cierre = motor.detener
    ui._gancho_voz = motor.cambiar_voz
    ui._gancho_probar_voz = motor.probar_voz
    ui._gancho_memoria = lambda: motor.memoria
    ui._gancho_whatsapp = lambda: getattr(motor, "whatsapp", None)
    ui._gancho_telefono = lambda: getattr(motor, "telefono", None)
    ui._gancho_domotica = lambda: getattr(motor, "domotica", None)
    ui._gancho_cfg_motor = lambda: motor.cfg
    ui._gancho_motor = lambda: motor
    ui.on_text_command = motor.escribir
    ui.on_stop_command = motor.interrumpir
    ui.on_vista_cerrar = motor.cerrar_vista
    ui.on_config_saved = lambda c: motor.recargar_config(c)
    ui.on_image_command = motor.escribir_imagen
    ui._jarvis_instance = motor.fachada

    # --- atajos globales (los mismos de V3: silenciar micrófono / interrumpir)
    def _tono(activar: bool):
        try:
            import winsound
            for f in ((800, 1200) if activar else (1200, 600)):
                winsound.Beep(f, 80)
        except Exception:
            pass

    # --- login: sin sesión VIERNES no arranca (ni micrófono, ni Gemini, ni WhatsApp); al cerrar sesión se calla
    sesion_ok = threading.Event()
    try:
        from config.session import is_logged_in
        if is_logged_in():
            sesion_ok.set()
    except Exception as e:
        adaptador.log(f"[LOGIN] no pude leer la sesión ({e}); se pedirá iniciar sesión.")
    silenciado_por_logout = [False]

    def _sesion(iniciada: bool):
        if iniciada:
            sesion_ok.set()
            if silenciado_por_logout[0]:            # volvió a entrar: VIERNES escucha como antes de cerrar sesión
                silenciado_por_logout[0] = False
                ui.muted = False
        else:
            sesion_ok.clear()
            if motor._hilo is not None and not ui.muted:
                silenciado_por_logout[0] = True
                motor.interrumpir()
                ui.muted = True                     # -> motor.silenciar(True) por _gancho_muted
    ui._gancho_sesion = _sesion

    def _alternar_mic():
        if not sesion_ok.is_set():
            return
        estaba = ui.muted
        ui._toggle_mute()
        if estaba:
            motor.despertar("atajo de teclado")
        threading.Thread(target=_tono, args=(estaba,), daemon=True).start()

    def _interrumpir():
        if not sesion_ok.is_set():
            return
        ui.on_stop_command()
    try:
        from config import hotkeys
        hotkeys.init({"hotkey_toggle_mic": _alternar_mic, "hotkey_interrupt": _interrumpir})
    except Exception as e:
        adaptador.log(f"[HOTKEY] no se pudieron registrar los atajos: {e}")

    # --- el motor, en su hilo; cuando conecta, la interfaz sale del «iniciando»
    def _arrancar():
        if not sesion_ok.is_set():
            adaptador.log("[LOGIN] Sin sesión: VIERNES espera a que inicies sesión.")
            sesion_ok.wait()
            time.sleep(1.5)                         # a que cargue interfaz.html tras el login
            ui.set_arranque("Iniciando VIERNES…", 1)  # repinta el «iniciando» en la página nueva
        motor.arrancar()
        listo = motor.listo.wait(timeout=60)
        ui.fin_arranque(listo=listo)
        ui.set_state(motor.estado_ui() if listo else "MUTED")
    threading.Thread(target=_arrancar, name="arranque", daemon=True).start()

    def _vigilar_ventana():
        """Si la ventana desaparece, se cierra el motor (memoria incluida) y se sale. Evita procesos huérfanos."""
        import ctypes
        time.sleep(3)
        user32 = ctypes.windll.user32
        while True:
            time.sleep(0.3)
            hwnd = None
            try:
                if ui._window is None:
                    break
                hwnd = getattr(ui._window, "_hwnd", None) or getattr(ui._window, "hwnd", None)
                if hwnd and not user32.IsWindow(hwnd):
                    break
                from ui.ui import _shutting_down
                if _shutting_down:
                    # La X ya lanzó `_cerrar_oculto`, que posee el margen de limpieza
                    # y la terminación. No compitas con ella llamando os._exit desde aquí.
                    return
            except Exception:
                pass
        try:
            motor.detener()
        finally:
            os._exit(0)
    threading.Thread(target=_vigilar_ventana, name="vigilante-ventana", daemon=True).start()

    ui.root.mainloop()


_mutex = None
