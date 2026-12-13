"""
core/vision_vivo.py — VIERNES ve la pantalla o la cámara EN VIVO (modo profesor).

Antes: "¿qué hay en mi pantalla?" tomaba UNA captura, la mandaba a otro modelo, esperaba
y contaba el resultado (lento, y ciego entre pregunta y pregunta). La cámara no existía.

Ahora: se le manda a la MISMA conversación en vivo una imagen cuando algo cambia en la
pantalla/cámara (máximo 1 por segundo; si nada cambia, una de control cada 8 s). El modelo
ve lo que usted hace mientras le habla y puede guiarlo paso a paso como un profesor.

Uso por voz (herramienta `vista_en_vivo`): "mira mi pantalla", "prende la cámara",
"deja de mirar". Consume cupo mientras está activa, por eso se apaga sola a los 20 min.
"""

import io
import threading
import time
from typing import Callable, Optional

# [AUDITORÍA] Valores recalibrados por latencia. Cada imagen que llega al modelo
# son cientos de tokens que debe procesar ANTES de contestar; a 1 imagen/s (y con
# la esfera animada de VIERNES "cambiando" la pantalla sin parar) el contexto
# crecía ~15.000 tokens por minuto y las respuestas pasaban de 2 s a 13 s.
MAX_LADO_PANTALLA = 1024   # sigue siendo legible; "detalle" manda 1920 cuando hace falta
MAX_LADO_CAMARA = 640
CALIDAD_JPEG = 65
MIN_INTERVALO = 2.5        # como mucho 1 imagen cada 2,5 s por cambios
PREVIA_LADO = 320          # [MEJORA] ventanita en pantalla: fotograma pequeño
PREVIA_CADA = 0.25         # ~4 fotogramas/s en la ventanita (no va al modelo)
CONTROL_CADA = 20.0        # si nada cambia, una imagen de control cada 20 s
UMBRAL_CAMBIO = 3.0        # diferencia media (0-255) en miniatura para considerar "cambió"
CAMBIO_GRANDE = 7.0        # cambio claro (abrió una ventana, cambió de página, salió un error…)
MAX_LADO_DETALLE = 1920    # "mira de cerca": una sola imagen con más detalle para leer letra pequeña
APAGADO_AUTO = 20 * 60     # se apaga sola a los 20 min (cupo)


PREGUNTA_PANTALLA = "PREGUNTA_PANTALLA"

_WDA_NONE = 0x0
_WDA_EXCLUDEFROMCAPTURE = 0x11     # Windows 10 2004+: el usuario la ve, la captura NO


def _ventanas_propias() -> list[int]:
    """Ventanas visibles de nivel superior de ESTE proceso (VIERNES: ventana principal, widget…)."""
    try:
        import ctypes
        import os
        from ctypes import wintypes
        u = ctypes.windll.user32
        pid, found = os.getpid(), []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _cb(hwnd, _):
            p = wintypes.DWORD()
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
            if p.value == pid and u.IsWindowVisible(hwnd):
                found.append(int(hwnd))
            return True
        u.EnumWindows(_cb, 0)
        return found
    except Exception:
        return []


def _afinidad(hwnds, valor: int) -> None:
    try:
        import ctypes
        for h in hwnds:
            ctypes.windll.user32.SetWindowDisplayAffinity(h, valor)
    except Exception:
        pass


def listar_monitores() -> list[dict]:
    """Pantallas reales (sin la virtual 'todas'): índice 1..N como en mss, con su posición
    respecto a la principal en palabras ("a la izquierda de la principal")."""
    try:
        import mss
        with mss.mss() as sct:
            mons = list(sct.monitors)[1:]
    except Exception:
        return []
    if not mons:
        return []
    ip = next((i for i, m in enumerate(mons) if m.get("is_primary")), 0)
    cx = lambda m: m["left"] + m["width"] / 2
    cy = lambda m: m["top"] + m["height"] / 2
    out = []
    for i, m in enumerate(mons):
        if i == ip:
            pos = "la principal"
        else:
            dx, dy = cx(m) - cx(mons[ip]), cy(m) - cy(mons[ip])
            if abs(dx) >= abs(dy):
                pos = "la que está a la izquierda de la principal" if dx < 0 else "la que está a la derecha de la principal"
            else:
                pos = "la que está arriba de la principal" if dy < 0 else "la que está debajo de la principal"
        out.append({"n": i + 1, "principal": i == ip, "pos": pos, "w": m["width"], "h": m["height"],
                    "left": m["left"], "top": m["top"]})
    return out


def describir_monitores(mons: list[dict] | None = None) -> str:
    mons = listar_monitores() if mons is None else mons
    if not mons:
        return "No pude leer las pantallas."
    if len(mons) == 1:
        return "Hay 1 pantalla."
    return (f"Hay {len(mons)} pantallas: " +
            "; ".join(f"{m['n']} = {m['pos']} ({m['w']}x{m['h']})" for m in mons) + ".")


def _monitor_en_punto(mons: list[dict], x: int, y: int) -> int | None:
    for m in mons:
        if m["left"] <= x < m["left"] + m["w"] and m["top"] <= y < m["top"] + m["h"]:
            return m["n"]
    return None


def monitor_bajo_mouse(mons: list[dict]) -> int | None:
    try:
        import ctypes

        class _P(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
        p = _P()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(p)):
            return _monitor_en_punto(mons, p.x, p.y)
    except Exception:
        pass
    return None


def monitor_ventana_activa(mons: list[dict]) -> int | None:
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        r = wintypes.RECT()
        if u.GetWindowRect(u.GetForegroundWindow(), ctypes.byref(r)):
            return _monitor_en_punto(mons, (r.left + r.right) // 2, (r.top + r.bottom) // 2)
    except Exception:
        pass
    return None


class VisionEnVivo:
    def __init__(self, enviar: Callable[[bytes, str], None], avisar: Callable[[str], None] = print,
                 al_cambio_grande: Optional[Callable[[], None]] = None,
                 previa: Optional[Callable[..., None]] = None,
                 ignorar: Optional[Callable[[], bool]] = None):
        """enviar(jpeg_bytes, mime) debe ser seguro de llamar desde otro hilo.
        al_cambio_grande(): se llama (desde el hilo de captura) cuando la imagen cambia claramente;
        lo usa el modo profesor para comentar el paso sin esperar a que le pregunten."""
        self._enviar = enviar
        self._avisar = avisar
        self._al_cambio_grande = al_cambio_grande
        # [MEJORA] previa(tipo, modo, profesor, b64): tipo = "mostrar" | "frame" | "ocultar".
        # Alimenta la ventanita flotante de la interfaz; no afecta lo que ve el modelo.
        self._previa = previa
        # ignorar(): True cuando los cambios de pantalla no significan nada (la
        # ventana activa es la del propio VIERNES, con su esfera animada).
        self._ignorar = ignorar
        self.guiando = False        # modo profesor: comenta los cambios por su cuenta
        self._pedir_detalle = threading.Event()
        self._pedir_fresca = threading.Event()   # [AUDITORÍA] imagen de ya (el usuario preguntó)
        self._ultima = None                      # [FIX CÁMARA] último cuadro bueno (para mandarlo como mensaje)
        self.modo: Optional[str] = None      # "pantalla" | "camara" | None
        self.monitor = 1
        self._monitor_recordado: Optional[int] = None   # la pantalla que el usuario eligió en esta sesión
        self._reiniciar_previa = False
        self._ventanas_ocultas: set = set()     # ventanas de VIERNES excluidas de la captura
        self._hilo: Optional[threading.Thread] = None
        self._parar = threading.Event()
        self._inicio = 0.0
        self.enviadas = 0

    # ---------- control ----------
    def _resolver_monitor(self, monitor, donde: str, mons: list[dict]):
        """-> (número | None, mensaje_de_error). None sin error = hay que preguntar."""
        n = len(mons)
        donde = (donde or "").lower().strip()
        if donde in ("mouse", "raton", "ratón", "puntero", "cursor"):
            m = monitor_bajo_mouse(mons)
            if m:
                return m, ""
        if donde in ("ventana_activa", "ventana", "activa", "donde_trabajo", "foco"):
            m = monitor_ventana_activa(mons)
            if m:
                return m, ""
        if monitor is not None and str(monitor).strip() != "":
            try:
                v = int(monitor)
            except Exception:
                return None, "Número de pantalla no válido."
            if v == 0 and n > 1:
                return 0, ""                 # todas juntas
            if 1 <= v <= n:
                return v, ""
            if v == 0:
                return 1, ""
            return None, f"No existe la pantalla {v}. {describir_monitores(mons)}"
        if n <= 1:
            return 1, ""
        if self._monitor_recordado is not None:
            return self._monitor_recordado, ""
        return None, ""

    def _nombre_pantalla(self, v: int, mons: list[dict]) -> str:
        if v == 0:
            return "todas las pantallas juntas (menos nítido)"
        m = next((x for x in mons if x["n"] == v), None)
        return f"la pantalla {v} ({m['pos']})" if m and len(mons) > 1 else f"la pantalla {v}"

    def activar(self, modo: str, monitor=None, guiar: bool = False, donde: str = "") -> str:
        modo = (modo or "").lower().strip()
        if modo in ("apagar", "parar", "off", "detener", "ninguno"):
            return self.apagar()
        if modo in ("detalle", "zoom", "de cerca"):
            if not self.modo:
                r = self.activar("pantalla", monitor, donde=donde)
                if str(r).startswith(PREGUNTA_PANTALLA) or "No existe la pantalla" in str(r):
                    return r
            self._pedir_detalle.set()
            return ("Te mando ahora una imagen con MÁS DETALLE de la pantalla para leer letra pequeña. "
                    "Mírala y responde.")
        _guiar = bool(guiar)
        if modo not in ("pantalla", "camara", "cámara"):
            return "Modo no reconocido. Use: pantalla, camara o apagar."
        modo = "camara" if modo.startswith("c") else "pantalla"
        _mons = listar_monitores() if modo == "pantalla" else []
        _mon = 1
        if modo == "pantalla":
            _mon, _err = self._resolver_monitor(monitor, donde, _mons)
            if _err:
                return _err
            if _mon is None:
                return (f"{PREGUNTA_PANTALLA}: aún NO he encendido nada. {describir_monitores(_mons)} "
                        "Pregúntale al usuario cuál quiere que veas, en una frase corta y con tu tono de "
                        "siempre, ofreciendo las opciones reales (p. ej. «¿Cuál pantalla, señor: la principal "
                        "o la de su izquierda?»; también puede elegir «todas» o «donde estoy trabajando»). "
                        "Cuando conteste, llama de nuevo a vista_en_vivo con monitor=N (o donde). "
                        "No digas «PREGUNTA_PANTALLA» ni números de índice si no hace falta.")
            self._monitor_recordado = _mon
        if self.modo == modo and self._hilo and self._hilo.is_alive():
            self.guiando = _guiar or self.guiando
            if modo == "pantalla" and _mon != self.monitor:
                self.monitor = _mon                 # cambio EN CALIENTE, sin apagar el hilo
                self._reiniciar_previa = True
                return (f"Cambié: ahora ves {self._nombre_pantalla(_mon, _mons)}. Te llega una imagen nueva "
                        "en un instante; confírmaselo al usuario en una frase corta.")
            return f"Ya estoy viendo su {modo} en vivo." + (" Modo profesor activo: guía paso a paso." if self.guiando else "")
        # [ESTABILIDAD] Si el hilo de la cámara anterior sigue atascado dentro de
        # cap.read() (pasa con DirectShow), abrir OTRA captura de la misma cámara
        # cuelga los dos. Se avisa en vez de intentarlo.
        _viejo = getattr(self, "_hilo_viejo", None)
        if modo == "camara" and _viejo is not None and _viejo.is_alive():
            return ("La cámara todavía se está cerrando. Dile al usuario que espere unos segundos "
                    "y vuelva a pedirla.")
        self.apagar(silencioso=True)
        self.guiando = _guiar           # después de apagar (apagar lo reinicia)
        self.modo, self.monitor = modo, _mon
        self._parar.clear()
        self._inicio = time.time()
        self.enviadas = 0
        self._hilo = threading.Thread(target=self._bucle, name=f"vision-{modo}", daemon=True)
        self._hilo.start()
        base = (f"Vista en vivo de la {modo} ACTIVADA. Ahora ves en tiempo real lo que muestra "
                f"(llega una imagen cada vez que algo cambia). Responde mirando lo que ves; "
                f"no uses screen_vision mientras esto esté activo. Se apaga sola en 20 minutos.")
        if modo == "pantalla":
            base += f" Estás viendo {self._nombre_pantalla(_mon, _mons)}."
            base += (" El puntero del mouse aparece marcado con un círculo rojo: úsalo para orientar "
                     "(\"mueva el mouse un poco a la derecha\", \"ahí donde tiene el puntero\").")
        if self.guiando:
            base += (" MODO PROFESOR: guía UN paso a la vez, diciendo exactamente dónde está cada cosa "
                     "(\"arriba a la derecha, el botón azul que dice Guardar\"); espera a que lo haga, "
                     "confirma mirando la pantalla y da el siguiente. Si ves un error o una ventana de aviso, "
                     "díselo enseguida. Frases cortas; nada de listas largas. Si no alcanzas a leer algo, "
                     "usa vista_en_vivo con modo=detalle.")
        return base

    def apagar(self, silencioso: bool = False) -> str:
        estaba = self.modo
        self._parar.set()
        h = self._hilo
        if h and h.is_alive() and h is not threading.current_thread():
            # [ESTABILIDAD] Antes 2 s de espera bloqueante: apagar desde la interfaz o
            # desde el bucle de voz congelaba TODO si la cámara no soltaba. Ahora se
            # espera poco y, si el hilo sigue vivo, se deja terminar solo (es daemon).
            h.join(timeout=0.4)
            self._hilo_viejo = h if h.is_alive() else None
        self._hilo, self.modo = None, None
        self._ultima = None
        self.guiando = False
        if silencioso:
            return ""
        return f"Vista en vivo de la {estaba} apagada." if estaba else "La vista en vivo ya estaba apagada."

    def foto_actual(self):
        """JPEG del último cuadro bueno (o None si aún no hay)."""
        img = self._ultima
        return self._a_jpeg(img) if img is not None else None

    def pedir_fresca(self):
        """Manda en la próxima vuelta una imagen de AHORA aunque nada haya cambiado."""
        if self.modo:
            self._pedir_fresca.set()

    def estado(self) -> str:
        if not self.modo:
            return "Vista en vivo apagada."
        mins = int((time.time() - self._inicio) // 60)
        extra = f" [{self._nombre_pantalla(self.monitor, listar_monitores())}]" if self.modo == "pantalla" else ""
        return f"Viendo la {self.modo}{extra} en vivo hace {mins} min ({self.enviadas} imágenes enviadas)."

    # ---------- captura ----------
    def _aviso_previa(self, tipo: str, img=None):
        if not self._previa:
            return
        try:
            b64 = None
            if img is not None:
                import base64
                p = img.copy()
                p.thumbnail((PREVIA_LADO, PREVIA_LADO))
                if self.modo == "camara":
                    from PIL import ImageOps
                    p = ImageOps.mirror(p)   # como un espejo, igual que en una videollamada
                b64 = base64.b64encode(self._a_jpeg(p, calidad=60)).decode("ascii")
            self._previa(tipo, self.modo or "", bool(self.guiando), b64)
        except Exception:
            pass

    def _bucle(self):
        cap = None
        sct = None
        previa = None
        ultimo_envio = 0.0
        try:
            from PIL import Image
            if self.modo == "camara":
                import cv2
                cap = cv2.VideoCapture(0, cv2.CAP_DSHOW) if hasattr(cv2, "CAP_DSHOW") else cv2.VideoCapture(0)
                if not cap or not cap.isOpened():
                    self._avisar("[VISION] No pude abrir la cámara.")
                    self.modo = None
                    return
                try:
                    # Búfer de 1 cuadro: sin esto OpenCV entrega cuadros viejos
                    # (retraso visible) cuando el bucle lee más lento que la cámara.
                    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
                    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
                except Exception:
                    pass
            else:
                import mss
                sct = mss.mss()
            self._aviso_previa("mostrar")
            while not self._parar.is_set():
                if time.time() - self._inicio > APAGADO_AUTO:
                    self._avisar("[VISION] Vista en vivo apagada automáticamente (20 min).")
                    self.modo = None
                    return
                # [ESPEJO] Al mirar la pantalla, las ventanas de VIERNES (con la ventanita "VIERNES
                # está viendo") se marcan como NO capturables: el usuario las sigue viendo, pero la
                # captura no las incluye. Sin esto, si la ventanita cae en la pantalla que se mira,
                # la imagen contiene la ventanita, que contiene la imagen, que…: túnel infinito.
                # Se repite cada 3 s por si se abre otra ventana de VIERNES (widget, avisos).
                if sct is not None and time.time() - getattr(self, "_t_afinidad", 0.0) > 3.0:
                    self._t_afinidad = time.time()
                    _nuevas = set(_ventanas_propias()) - self._ventanas_ocultas
                    if _nuevas:
                        _afinidad(_nuevas, _WDA_EXCLUDEFROMCAPTURE)
                        self._ventanas_ocultas |= _nuevas
                img = self._capturar(cap, sct)
                if img is None:
                    time.sleep(0.5)
                    continue
                mini = img.convert("L").resize((64, 36))
                ahora = time.time()
                self._aviso_previa("frame", img)
                # [AUDITORÍA] La cámara al encender da cuadros negros/oscuros: no se mandan al modelo
                # (si no, lo primero que "ve" es negro y dice que no ve nada).
                if cap is not None and (ahora - self._inicio < 1.0 or
                                        sum(mini.getdata()) / (64 * 36) < 12):
                    self._parar.wait(0.1)
                    continue
                self._ultima = img
                if self._pedir_fresca.is_set():
                    self._pedir_fresca.clear()
                    self._enviar(self._a_jpeg(img), "image/jpeg")
                    self.enviadas += 1
                    ultimo_envio, previa = ahora, mini
                    self._parar.wait(PREVIA_CADA if self._previa else 0.35)
                    continue
                if self._pedir_detalle.is_set() and self.modo == "pantalla":
                    self._pedir_detalle.clear()
                    grande = self._capturar(cap, sct, max_lado=MAX_LADO_DETALLE)
                    if grande is not None:
                        self._enviar(self._a_jpeg(grande, calidad=85), "image/jpeg")
                        self.enviadas += 1
                        ultimo_envio, previa = ahora, mini
                        continue
                if self._reiniciar_previa:
                    self._reiniciar_previa = False
                    previa = None                  # cambio de pantalla: mandar imagen nueva ya
                cambio = self._diferencia(previa, mini)
                if sct is not None and self._ignorar is not None and previa is not None:
                    try:
                        if self._ignorar():
                            self._parar.wait(PREVIA_CADA if self._previa else 0.35)
                            continue
                    except Exception:
                        pass
                if (cambio >= UMBRAL_CAMBIO and ahora - ultimo_envio >= MIN_INTERVALO) or \
                        ahora - ultimo_envio >= CONTROL_CADA:
                    self._enviar(self._a_jpeg(img), "image/jpeg")
                    self.enviadas += 1
                    ultimo_envio = ahora
                    previa = mini
                    if cambio >= CAMBIO_GRANDE and cambio < 900 and self.guiando and self._al_cambio_grande:
                        try:
                            self._al_cambio_grande()
                        except Exception:
                            pass
                self._parar.wait(PREVIA_CADA if self._previa else 0.35)
        except Exception as e:
            self._avisar(f"[VISION] Se detuvo la vista en vivo: {e}")
            self.modo = None
        finally:
            # [ESPEJO] Al dejar de mirar, las ventanas de VIERNES vuelven a poder capturarse
            # (grabadores de pantalla, capturas del propio usuario).
            try:
                _afinidad(self._ventanas_ocultas, _WDA_NONE)
                self._ventanas_ocultas = set()
            except Exception:
                pass
            if self._previa:
                try:
                    self._previa("ocultar", "", False, None)
                except Exception:
                    pass
            try:
                if cap is not None:
                    cap.release()
            except Exception:
                pass
            try:
                if sct is not None:
                    sct.close()
            except Exception:
                pass

    def _capturar(self, cap, sct, max_lado: int = MAX_LADO_PANTALLA):
        from PIL import Image
        if cap is not None:
            ok, frame = cap.read()
            if not ok:
                return None
            import cv2
            img = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            img.thumbnail((MAX_LADO_CAMARA, MAX_LADO_CAMARA))
            return img
        mons = sct.monitors
        mon = mons[self.monitor] if self.monitor < len(mons) else mons[1 if len(mons) > 1 else 0]
        if self.monitor == 0:
            max_lado = int(max_lado * 1.6)         # dos pantallas juntas: más ancho para no perder nitidez
        shot = sct.grab(mon)
        img = Image.frombytes("RGB", shot.size, shot.rgb)
        self._marcar_puntero(img, mon)
        img.thumbnail((max_lado, max_lado))   # conserva la proporción
        return img

    @staticmethod
    def _marcar_puntero(img, mon):
        """Dibuja el puntero del mouse (las capturas no lo traen) para poder guiar con él."""
        try:
            import ctypes

            class _P(ctypes.Structure):
                _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
            p = _P()
            if not ctypes.windll.user32.GetCursorPos(ctypes.byref(p)):
                return
            x, y = p.x - mon["left"], p.y - mon["top"]
            if not (0 <= x < img.width and 0 <= y < img.height):
                return
            from PIL import ImageDraw
            d = ImageDraw.Draw(img)
            r = max(10, img.width // 120)
            d.ellipse((x - r, y - r, x + r, y + r), outline=(255, 40, 40), width=max(3, r // 3))
        except Exception:
            pass  # fuera de Windows o sin permisos: se omite

    @staticmethod
    def _diferencia(a, b) -> float:
        if a is None:
            return 999.0
        pa, pb = a.tobytes(), b.tobytes()
        return sum(abs(x - y) for x, y in zip(pa, pb)) / max(1, len(pa))

    @staticmethod
    def _a_jpeg(img, calidad: int = CALIDAD_JPEG) -> bytes:
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=calidad, optimize=True)
        return buf.getvalue()


DECLARACION = {
    "name": "vista_en_vivo",
    "description": (
        "Ver la PANTALLA o la CÁMARA del usuario EN VIVO, de forma continua, para guiarlo como un "
        "profesor mientras trabaja. Usar cuando diga: 'mira mi pantalla', 'fíjate en lo que hago', "
        "'guíame paso a paso', 'enséñame a usar esto', 'prende la cámara', 'mírame', 'mira esto' "
        "(mostrando algo a la cámara), y con modo=apagar cuando diga 'deja de mirar', 'apaga la cámara', 'cierra la pantalla', "
        "'cierra eso', 'quita la vista', 'ya no mires' (mientras la vista en vivo está activa, «cerrar la "
        "pantalla» significa dejar de mirarla: NUNCA lo hagas con Alt+F4 ni cerrando ventanas). "
        "Mientras esté activa, responde sobre lo que ves directamente, sin usar screen_vision. "
        "Con guiar=true actúas como profesor: un paso a la vez, diciendo dónde está cada cosa."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "modo": {"type": "STRING", "description": "pantalla | camara | detalle (una imagen más nítida para leer letra pequeña) | apagar | estado"},
            "guiar": {"type": "BOOLEAN", "description": "true cuando el usuario pide que lo guíes, le enseñes o lo acompañes paso a paso (modo profesor: comentas lo que ves sin esperar a que pregunte)"},
            "monitor": {"type": "INTEGER", "description": "Solo pantalla, número de pantalla (la línea PANTALLAS del prompt dice cuál es cuál). 0 = todas juntas. OMÍTELO si el usuario no dijo cuál y hay varias: la herramienta te dirá que le preguntes. Si ya está viendo una y pide otra, llámala de nuevo con el número nuevo."},
            "donde": {"type": "STRING", "description": "Alternativa a monitor: 'mouse' (la pantalla donde está el puntero) o 'ventana_activa' (donde está trabajando ahora)."},
            "pregunta": {"type": "STRING", "description": "Si el usuario además preguntó algo sobre lo que se ve ('prende la cámara y dime qué tengo en la mano'), la pregunta tal cual. Vacío si solo pidió encenderla."},
        },
        "required": ["modo"],
    },
}
