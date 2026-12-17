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

from . import aviso_vista

# [AUDITORÍA] Valores recalibrados por latencia. Cada imagen que llega al modelo
# son cientos de tokens que debe procesar ANTES de contestar; a 1 imagen/s (y con
# la esfera animada de VIERNES "cambiando" la pantalla sin parar) el contexto
# crecía ~15.000 tokens por minuto y las respuestas pasaban de 2 s a 13 s.
# 1280 px: una pantalla 16:9 queda en 1280×720, que Gemini parte en los MISMOS 2 mosaicos de 768 px que 1024×576
# (mismo coste en tokens) pero con un 25 % más de resolución: la letra de pestañas y menús se lee mucho mejor.
MAX_LADO_PANTALLA = 1280   # "detalle" manda 1920 cuando hace falta
# Cámara: antes 640 px y JPEG 72 (cara borrosa, sin detalle de lo que se muestra). 1024 px en 16:9 queda en 1024×576,
# los mismos mosaicos de 768 px que ya paga la pantalla, con el triple de píxeles que 640×360.
MAX_LADO_CAMARA = 1024
CALIDAD_CAMARA = 82
CAMARA_ANCHO, CAMARA_ALTO, CAMARA_FPS = 1280, 720, 30   # se piden a la webcam; si no los soporta, da lo que pueda
PREVIA_LADO_CAMARA = 720   # ventanita de la cámara: más grande y nítida (no va al modelo)
PREVIA_CADA_CAMARA = 1 / 15  # ~15 fotogramas/s en la ventanita de la cámara (antes 4: se veía a saltos)
LUZ_BAJA = 85              # brillo medio (0-255) por debajo del cual se realza la imagen que va al modelo
CALIDAD_JPEG = 72
CONTEXTO_MIN_S = 4.0       # como mucho una nota de contexto (ventana activa + pestañas) cada 4 s
CONTEXTO_ESTABLE_S = 1.2   # la ventana activa tiene que quedarse quieta este tiempo antes de contarla
MIN_INTERVALO = 2.5        # como mucho 1 imagen cada 2,5 s por cambios
PREVIA_LADO = 560          # ventanita flotante: nítida también en tamaño grande (no va al modelo)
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


# ---------------------------------------------------------------------------------------------- ventanas
# Ventanas de aplicaciones abiertas, para que el usuario (o VIERNES) elija UNA concreta en vez de la pantalla entera.
_IGNORAR_TITULOS = {"program manager", "configuración", "settings", "microsoft text input application",
                    "windows input experience", "nvidia geforce overlay", "experiencia de entrada de windows"}


def _exe_de(pid: int) -> str:
    try:
        import psutil
        return psutil.Process(pid).name().rsplit(".", 1)[0]
    except Exception:
        return ""


def listar_ventanas() -> list[dict]:
    """Ventanas visibles con título, de otros programas: [{hwnd, titulo, app, minimizada}]. La activa, primero."""
    try:
        import ctypes
        import os
        from ctypes import wintypes
        u, dwm = ctypes.windll.user32, ctypes.windll.dwmapi
        propio, out = os.getpid(), []
        activa = u.GetForegroundWindow()

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _cb(hwnd, _):
            if not u.IsWindowVisible(hwnd) or u.GetWindow(hwnd, 4):          # 4 = GW_OWNER: diálogos/emergentes
                return True
            if u.GetWindowLongW(hwnd, -20) & 0x80:                             # WS_EX_TOOLWINDOW
                return True
            capa = ctypes.c_int(0)                                              # DWMWA_CLOAKED: ventanas «fantasma» de UWP
            dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(capa), ctypes.sizeof(capa))
            if capa.value:
                return True
            n = u.GetWindowTextLengthW(hwnd)
            if not n:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(hwnd, buf, n + 1)
            titulo = buf.value.strip()
            if not titulo or titulo.lower() in _IGNORAR_TITULOS:
                return True
            pid = wintypes.DWORD()
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == propio:
                return True
            out.append({"hwnd": int(hwnd), "titulo": titulo[:90], "app": _exe_de(pid.value),
                        "minimizada": bool(u.IsIconic(hwnd)), "activa": int(hwnd) == int(activa or 0)})
            return True
        u.EnumWindows(_cb, 0)
        out.sort(key=lambda v: (not v["activa"], v["minimizada"]))
        return out[:40]
    except Exception:
        return []


def _sin_tildes(s: str) -> str:
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", (s or "").lower()) if unicodedata.category(c) != "Mn")


def buscar_ventana(texto: str, ventanas: list[dict] | None = None) -> dict | None:
    """«chrome», «el excel», «la de WhatsApp» -> la ventana que mejor coincide por título o programa."""
    vs = listar_ventanas() if ventanas is None else ventanas
    q = [w for w in _sin_tildes(texto).replace("ventana", " ").split() if len(w) > 1 and w not in
         ("la", "el", "de", "del", "mi", "en", "que", "app", "aplicacion", "programa")]
    if not q:
        return None
    mejor, puntos = None, 0
    for v in vs:
        heno = _sin_tildes(v["titulo"] + " " + v["app"])
        p = sum(1 for w in q if w in heno) + (0.5 if v["activa"] else 0) - (0.3 if v["minimizada"] else 0)
        if p > puntos:
            mejor, puntos = v, p
    return mejor if puntos >= 1 else None


def _rect_ventana(hwnd: int):
    import ctypes
    from ctypes import wintypes
    r = wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def capturar_ventana(hwnd: int):
    """Imagen de UNA ventana aunque esté tapada por otras (PrintWindow con PW_RENDERFULLCONTENT).
    Devuelve (imagen, rect) o (None, None) si la ventana ya no existe o está minimizada."""
    import ctypes
    from ctypes import wintypes
    from PIL import Image
    u, g = ctypes.windll.user32, ctypes.windll.gdi32
    if not u.IsWindow(hwnd) or u.IsIconic(hwnd):
        return None, None
    x, y, w, h = _rect_ventana(hwnd)
    if w <= 0 or h <= 0:
        return None, None
    hdc = u.GetWindowDC(hwnd)
    mdc = g.CreateCompatibleDC(hdc)
    bmp = g.CreateCompatibleBitmap(hdc, w, h)
    viejo = g.SelectObject(mdc, bmp)
    try:
        u.PrintWindow(hwnd, mdc, 2)

        class BIH(ctypes.Structure):
            _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]
        bi = BIH(ctypes.sizeof(BIH), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        buf = ctypes.create_string_buffer(w * h * 4)
        g.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bi), 0)
        img = Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", 0, 1).copy()
    finally:
        g.SelectObject(mdc, viejo)
        g.DeleteObject(bmp)
        g.DeleteDC(mdc)
        u.ReleaseDC(hwnd, hdc)
    # Algunas apps con aceleración por GPU devuelven negro con PrintWindow: entonces se captura su rectángulo.
    if max(img.convert("L").resize((32, 18)).getdata()) < 8:
        try:
            import mss
            with mss.mss() as s:
                shot = s.grab({"left": x, "top": y, "width": w, "height": h})
            img = Image.frombytes("RGB", shot.size, shot.rgb)
        except Exception:
            pass
    return img, {"left": x, "top": y, "width": w, "height": h}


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


def ventana_activa_ajena() -> dict | None:
    """La ventana en primer plano si NO es de VIERNES: {hwnd, titulo, app}. None si es la de VIERNES o no hay."""
    try:
        import ctypes
        import os
        from ctypes import wintypes
        u = ctypes.windll.user32
        h = u.GetForegroundWindow()
        if not h or not u.IsWindowVisible(h) or u.IsIconic(h):
            return None
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value == os.getpid():
            return None
        n = u.GetWindowTextLengthW(h)
        buf = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(h, buf, n + 1)
        titulo = buf.value.strip()
        if not titulo or titulo.lower() in _IGNORAR_TITULOS:
            return None
        return {"hwnd": int(h), "titulo": titulo[:120], "app": _exe_de(pid.value)}
    except Exception:
        return None


def describir_contexto(v: dict | None) -> str:
    """Una línea para el modelo: qué ventana está usando y, si es un navegador, sus pestañas (la activa marcada)."""
    if not v:
        return ""
    txt = f"ventana activa «{v['titulo']}» ({v.get('app') or '?'})"
    try:
        from .pestanas import es_navegador, listar_pestanas
        if es_navegador(v.get("app", "")):
            tabs = listar_pestanas(v["hwnd"])
            if tabs:
                txt += f". Pestañas abiertas ({len(tabs)}): " + "; ".join(
                    f"{t['n']}) {t['nombre'][:60]}" + (" [ACTIVA]" if t["activa"] else "") for t in tabs[:14])
                if len(tabs) > 14:
                    txt += f"; … y {len(tabs) - 14} más"
    except Exception:
        pass
    return txt


def captura_para_telefono(monitor=None, max_lado: int = 1600, calidad: int = 72) -> dict | None:
    """Imagen de la pantalla del PC para enseñarla en el teléfono: la pantalla donde está la ventana activa
    (o la pedida), con el puntero marcado. {jpeg, titulo, monitor, monitores, ancho, alto}."""
    try:
        import mss
        from PIL import Image
        mons = listar_monitores()
        n = None
        if monitor is not None and str(monitor).strip() != "":
            try:
                n = int(monitor)
            except (TypeError, ValueError):
                n = None
        if not n or not any(m["n"] == n for m in mons):
            n = monitor_ventana_activa(mons) or 1
        with mss.mss() as sct:
            mon = sct.monitors[n] if n < len(sct.monitors) else sct.monitors[1]
            shot = sct.grab(mon)
        img = Image.frombytes("RGB", shot.size, shot.rgb)
        VisionEnVivo._marcar_puntero(img, mon)
        img.thumbnail((max_lado, max_lado))
        v = ventana_activa_ajena()
        return {"jpeg": VisionEnVivo._a_jpeg(img, calidad=calidad), "titulo": (v or {}).get("titulo", ""),
                "app": (v or {}).get("app", ""), "monitor": n, "monitores": max(1, len(mons)),
                "ancho": img.width, "alto": img.height}
    except Exception:
        return None


class VisionEnVivo:
    def __init__(self, enviar: Callable[..., Optional[bool]], avisar: Callable[[str], None] = print,
                 al_cambio_grande: Optional[Callable[[], None]] = None,
                 previa: Optional[Callable[..., None]] = None,
                 ignorar: Optional[Callable[[], bool]] = None,
                 camara_indice: int = 0, libre: Optional[Callable[[], bool]] = None):
        """enviar(jpeg_bytes, mime, nota=None) debe ser seguro de llamar desde otro hilo. Devuelve False si NO la
        mandó (VIERNES estaba ocupado): entonces la imagen se vuelve a intentar en cuanto quede libre, en vez de
        perderse (antes, el cambio que pasaba mientras VIERNES hablaba no llegaba hasta 20 s después).
        `nota`: texto de contexto que va junto a la imagen (ventana activa y pestañas).
        al_cambio_grande(): se llama (desde el hilo de captura) cuando la imagen cambia claramente;
        lo usa el modo profesor para comentar el paso sin esperar a que le pregunten.
        libre(): True si ahora se puede mandar (evita comprimir imágenes que se van a descartar)."""
        self._enviar = enviar
        self._libre = libre
        self.camara_indice = int(camara_indice or 0)
        self.seguir_activa = False          # mirar SIEMPRE la ventana en la que el usuario está trabajando
        self._seguida: Optional[dict] = None
        self._ctx_visto, self._ctx_desde, self._ctx_t = "", 0.0, 0.0
        self._nota: Optional[str] = None    # contexto pendiente de mandar con la próxima imagen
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
        self.ventana: Optional[dict] = None  # {hwnd, titulo, app}: si está, se ve SOLO esa ventana (no la pantalla)
        # Lo eligió el USUARIO en la ventanita: el modelo no puede cambiarlo por su cuenta (al volver a llamar a la
        # herramienta con un número de pantalla deshacía la elección y miraba el editor en vez del navegador).
        self.fijado_por_usuario = False
        self.al_cambiar_objetivo: Optional[Callable[[str], None]] = None   # avisar al modelo cuando lo cambia el usuario
        self.al_detener: Optional[Callable[[], None]] = None   # botón «Detener» de la franja (si no: apagar)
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

    # ---------- qué se mira: una pantalla o una ventana ----------
    def objetivo(self) -> dict:
        if self.ventana:
            return {"tipo": "ventana", "hwnd": self.ventana["hwnd"], "titulo": self.ventana["titulo"],
                    "app": self.ventana.get("app", "")}
        return {"tipo": "monitor", "n": self.monitor}

    def nombre_objetivo(self) -> str:
        if self.seguir_activa:
            s = self._seguida
            return ("la ventana en la que el usuario esté trabajando" +
                    (f" (ahora «{s['titulo']}», {s.get('app') or '?'})" if s else ""))
        if self.ventana:
            app = self.ventana.get("app") or ""
            return f"la ventana «{self.ventana['titulo']}»" + (f" ({app})" if app else "")
        return self._nombre_pantalla(self.monitor, listar_monitores())

    def _poner_ventana(self, v: dict) -> None:
        import ctypes
        if v.get("minimizada"):
            try:
                ctypes.windll.user32.ShowWindow(v["hwnd"], 4)   # SW_SHOWNOACTIVATE: restaurar sin robar el foco
            except Exception:
                pass
        self.ventana = {"hwnd": v["hwnd"], "titulo": v["titulo"], "app": v.get("app", "")}

    def elegir(self, tipo: str, valor) -> str:
        """Lo pide el usuario desde la ventanita (selector). Cambia en caliente y avisa al modelo."""
        self.seguir_activa = False
        if tipo == "ventana":
            v = next((x for x in listar_ventanas() if x["hwnd"] == int(valor)), None)
            if not v:
                return "Esa ventana ya no está abierta."
            self._poner_ventana(v)
        else:
            mons = listar_monitores()
            n = int(valor)
            if not (n == 0 or any(m["n"] == n for m in mons)):
                return "Esa pantalla no existe."
            self.ventana = None
            self.monitor = self._monitor_recordado = n
        self.fijado_por_usuario = True
        self._ultima = None                        # que nadie use una foto del objetivo anterior
        self._reiniciar_previa = True
        if not (self.modo == "pantalla" and self._hilo and self._hilo.is_alive()):
            self.activar("pantalla", self.monitor if tipo != "ventana" else None, donde="__mantener__")
        if self.al_cambiar_objetivo:
            try:
                self.al_cambiar_objetivo(self.nombre_objetivo())
            except Exception:
                pass
        return "ok"

    def activar(self, modo: str, monitor=None, guiar: bool = False, donde: str = "", ventana: str = "") -> str:
        modo = (modo or "").lower().strip()
        if modo in ("ventanas", "listar", "lista"):
            vs = listar_ventanas()
            return ("Ventanas abiertas: " + "; ".join(f"«{v['titulo']}» ({v['app']})" for v in vs[:15]) + "."
                    if vs else "No encuentro ventanas abiertas.")
        if modo in ("activa", "seguir", "ventana_activa", "donde_trabajo") or \
                _sin_tildes(ventana or "").strip() in ("activa", "la activa", "ventana activa", "la que uso",
                                                       "donde trabajo", "donde estoy"):
            # Sigue sola a la ventana en la que trabaja el usuario: si cambia de programa, cambia lo que se ve.
            # Es lo más preciso para leer: solo esa ventana, a buena resolución, sin el resto del escritorio.
            vivo = self.modo == "pantalla" and self._hilo is not None and self._hilo.is_alive()
            self.seguir_activa, self.ventana, self.fijado_por_usuario = True, None, False
            self._seguida = ventana_activa_ajena()
            self._ultima, self._reiniciar_previa = None, True
            if vivo:
                return (f"Cambié: ahora ves {self.nombre_objetivo()} y te sigo cuando cambie de ventana. Te llega "
                        "una imagen nueva en un instante; confírmaselo en una frase corta.")
            modo, monitor, donde, ventana = "pantalla", None, "__mantener__", ""
        elif modo in ("pantalla", "detalle", "zoom", "de cerca") and ((ventana or "").strip() or monitor is not None
                                                                     or (donde and donde != "__mantener__")):
            self.seguir_activa = False             # pidió algo concreto: deja de seguir a la ventana activa
        activa = self.modo == "pantalla" and self._hilo is not None and self._hilo.is_alive()
        # El usuario fijó qué mirar en la ventanita: mientras siga activa, las llamadas del modelo a «pantalla» o
        # «detalle» con otro número de pantalla NO lo cambian (solo si nombra una app concreta con `ventana`).
        if activa and self.fijado_por_usuario and donde != "__mantener__" and not (ventana or "").strip() \
                and modo in ("pantalla", "detalle", "zoom", "de cerca"):
            if modo != "pantalla":
                self._pedir_detalle.set()
                return f"Te mando una imagen con más detalle de {self.nombre_objetivo()}. Mírala y responde."
            self.pedir_fresca()
            return (f"Ya estás viendo {self.nombre_objetivo()}: lo eligió el usuario. Responde SOLO sobre eso; "
                    "lo que viste antes de otras ventanas ya no cuenta.")
        if (ventana or "").strip() and modo not in ("apagar", "parar", "off", "detener", "ninguno", "camara", "cámara"):
            v = buscar_ventana(ventana)
            if not v:
                vs = listar_ventanas()
                return (f"No encuentro una ventana que coincida con «{ventana}». Abiertas: " +
                        "; ".join(f"«{x['titulo']}» ({x['app']})" for x in vs[:12]) + ". Pregúntale cuál.")
            self._poner_ventana(v)
            self.fijado_por_usuario = False
            self._ultima = None
            self._reiniciar_previa = True
            if self.modo == "pantalla" and self._hilo and self._hilo.is_alive():
                return (f"Cambié: ahora ves SOLO {self.nombre_objetivo()}. Te llega una imagen nueva en un instante; "
                        "confírmaselo en una frase corta.")
            modo, monitor, donde = "pantalla", None, "__mantener__"
        elif modo in ("pantalla", "detalle", "zoom", "de cerca") and (monitor is not None or donde) \
                and donde != "__mantener__":
            self.ventana = None                    # pidió una pantalla concreta: deja de mirar una sola ventana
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
        if modo == "pantalla" and (self.ventana or self.seguir_activa):
            _mon, _err = self.monitor, ""          # se mira una ventana: no hace falta elegir pantalla
        elif modo == "pantalla":
            _mon, _err = self._resolver_monitor(monitor, donde if donde != "__mantener__" else "", _mons)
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
        if modo == "camara":
            base = ("Vista en vivo de la CÁMARA activada. Confírmale de inmediato al usuario en UNA sola frase corta "
                    "con tu tono británico (por ejemplo: «Cámara activada, señor. Lo estoy observando.»). "
                    "A partir de este momento recibes imágenes en tiempo real de lo que la cámara enfoca.")
        else:
            base = (f"Vista en vivo de {self.nombre_objetivo()} ACTIVADA. "
                    "Confírmale de inmediato al usuario en UNA sola frase corta con tu estilo británico. "
                    "A partir de este momento recibes imágenes en tiempo real de lo que muestra la pantalla.")
            base += (" El puntero del mouse aparece marcado con un círculo rojo: úsalo para orientar "
                     "(\"mueva el mouse un poco a la derecha\", \"ahí donde tiene el puntero\").")
        if self.guiando:
            base += ("\nMODO PROFESOR: guía UN paso a la vez, diciendo exactamente dónde está cada cosa "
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
        if not silencioso:
            self.ventana = None
            self.fijado_por_usuario = False
            self.seguir_activa, self._seguida, self._nota, self._ctx_visto = False, None, None, ""
        if silencioso:
            return ""
        return f"Vista en vivo de la {estaba} apagada." if estaba else "La vista en vivo ya estaba apagada."

    def foto_actual(self):
        """JPEG del último cuadro bueno (o None si aún no hay)."""
        img = self._ultima
        if img is None:
            return None
        if self.modo == "camara":
            return self._a_jpeg(self._realzar(img), calidad=CALIDAD_CAMARA)
        return self._a_jpeg(img)

    def _espera(self) -> float:
        """Pausa entre vueltas del bucle: marca la fluidez de la ventanita (el envío al modelo va por su cuenta)."""
        if not self._previa:
            return 0.35
        return PREVIA_CADA_CAMARA if self.modo == "camara" else PREVIA_CADA

    def pedir_fresca(self):
        """Manda en la próxima vuelta una imagen de AHORA aunque nada haya cambiado."""
        if self.modo:
            self._pedir_fresca.set()

    def estado(self) -> str:
        if not self.modo:
            return "Vista en vivo apagada."
        mins = int((time.time() - self._inicio) // 60)
        extra = f" [{self.nombre_objetivo()}]" if self.modo == "pantalla" else ""
        return f"Viendo la {self.modo}{extra} en vivo hace {mins} min ({self.enviadas} imágenes enviadas)."

    # ---------- captura ----------
    def _aviso_previa(self, tipo: str, img=None):
        if not self._previa:
            return
        try:
            b64 = None
            if img is not None:
                import base64
                camara = self.modo == "camara"
                lado = PREVIA_LADO_CAMARA if camara else PREVIA_LADO
                p = img.copy()
                p.thumbnail((lado, lado))
                if camara:
                    from PIL import ImageOps
                    p = ImageOps.mirror(p)   # como un espejo, igual que en una videollamada
                # optimize=False: a 15 fps la pasada extra de optimización cuesta CPU y no se nota en la ventanita.
                buf = io.BytesIO()
                p.save(buf, format="JPEG", quality=75 if camara else 60)
                b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            self._previa(tipo, self.modo or "", bool(self.guiando), b64)
        except Exception:
            pass

    def _bucle(self):
        cap = None
        sct = None
        previa = None
        ultimo_envio = 0.0
        aviso = 0
        try:
            from PIL import Image
            if self.modo == "camara":
                import cv2
                idx = self.camara_indice              # config/motor.json → vision.camara_indice
                cap = cv2.VideoCapture(idx, cv2.CAP_DSHOW) if hasattr(cv2, "CAP_DSHOW") else cv2.VideoCapture(idx)
                if not cap or not cap.isOpened():
                    self._avisar("[VISION] No pude abrir la cámara.")
                    self.modo = None
                    return
                try:
                    # MJPG ANTES del tamaño: con DirectShow, en el formato por defecto (YUY2) casi todas las webcams
                    # USB solo dan 720p a 5-10 fps; en MJPG dan 720p a 30 fps (la imagen deja de ir a saltos).
                    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
                    cap.set(cv2.CAP_PROP_FRAME_WIDTH, CAMARA_ANCHO)
                    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, CAMARA_ALTO)
                    cap.set(cv2.CAP_PROP_FPS, CAMARA_FPS)
                    # Búfer de 1 cuadro: sin esto OpenCV entrega cuadros viejos
                    # (retraso visible) cuando el bucle lee más lento que la cámara.
                    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                    self._avisar(f"[VISION] Cámara {idx}: {int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))}×"
                                 f"{int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))} a {cap.get(cv2.CAP_PROP_FPS):.0f} fps.")
                except Exception:
                    pass
            else:
                import mss
                sct = mss.mss()
            zona = None
            if self.modo != "camara":                 # la franja va en el monitor que se capta (0 = todos: el principal)
                mons = sct.monitors
                zona = mons[self.monitor] if 0 < self.monitor < len(mons) else None
            aviso = aviso_vista.mostrar(self.modo, self.al_detener or self.apagar, zona)   # captura abierta: franja visible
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
                    self._parar.wait(0.5)   # «para» corta al instante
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
                if sct is not None and self._seguir_contexto(ahora):
                    previa = None                  # cambió de ventana o de pestaña: imagen nueva junto con la nota
                if self._pedir_fresca.is_set():
                    if self._mandar(img):
                        self._pedir_fresca.clear()     # si VIERNES estaba ocupado, se reintenta en la próxima vuelta
                        ultimo_envio, previa = ahora, mini
                    self._parar.wait(self._espera())
                    continue
                if self._pedir_detalle.is_set() and self.modo == "pantalla":
                    grande = self._capturar(cap, sct, max_lado=MAX_LADO_DETALLE)
                    if grande is not None and self._mandar(grande, calidad=85):
                        self._pedir_detalle.clear()
                        ultimo_envio, previa = ahora, mini
                        continue
                if self._reiniciar_previa:
                    self._reiniciar_previa = False
                    previa = None                  # cambio de pantalla: mandar imagen nueva ya
                cambio = self._diferencia(previa, mini)
                if sct is not None and self._ignorar is not None and previa is not None:
                    try:
                        if self._ignorar():
                            self._parar.wait(self._espera())
                            continue
                    except Exception:
                        pass
                if ((cambio >= UMBRAL_CAMBIO and ahora - ultimo_envio >= MIN_INTERVALO) or
                        ahora - ultimo_envio >= CONTROL_CADA) and self._mandar(img):
                    # Solo cuenta como enviada si llegó: si VIERNES estaba hablando, el cambio sigue pendiente y
                    # se manda en cuanto quede libre (antes se daba por visto y el modelo miraba una imagen vieja).
                    ultimo_envio = ahora
                    previa = mini
                    if cambio >= CAMBIO_GRANDE and cambio < 900 and self.guiando and self._al_cambio_grande:
                        try:
                            self._al_cambio_grande()
                        except Exception:
                            pass
                self._parar.wait(self._espera())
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
            aviso_vista.ocultar(aviso)        # lo último: la franja no se va antes de cerrar la captura

    def _mandar(self, img, calidad: int = CALIDAD_JPEG) -> bool:
        """Manda la imagen (con la nota de contexto pendiente, si la hay). False si VIERNES estaba ocupado."""
        if self._libre is not None:
            try:
                if not self._libre():
                    return False
            except Exception:
                pass
        nota = self._nota
        if self.modo == "camara":
            img, calidad = self._realzar(img), max(calidad, CALIDAD_CAMARA)
        jpeg = self._a_jpeg(img, calidad=calidad)
        try:
            r = self._enviar(jpeg, "image/jpeg", nota=nota)
        except TypeError:                                  # enviar(jpeg, mime) de antes, sin notas
            r = self._enviar(jpeg, "image/jpeg")
        if r is False:
            return False
        if nota is not None and self._nota is nota:
            self._nota = None
        self.enviadas += 1
        return True

    def _seguir_contexto(self, ahora: float) -> bool:
        """Vigila la ventana activa. Cuando el usuario cambia de ventana o de pestaña (y se queda ahí ~1 s), prepara
        una nota con la ventana y la lista de pestañas para que vaya con la próxima imagen. True = hay nota nueva."""
        if self.ventana:                                   # mira UNA ventana fija: el contexto es el de esa ventana
            try:
                import ctypes
                u = ctypes.windll.user32
                h = self.ventana["hwnd"]
                n = u.GetWindowTextLengthW(h)
                buf = ctypes.create_unicode_buffer(n + 1)
                u.GetWindowTextW(h, buf, n + 1)
                v = {"hwnd": h, "titulo": (buf.value.strip() or self.ventana["titulo"])[:120],
                     "app": self.ventana.get("app", "")}
            except Exception:
                return False
        else:
            v = ventana_activa_ajena()
        if v is None:
            return False                                   # está en VIERNES: no cambia nada
        if self.seguir_activa and (self._seguida is None or self._seguida["hwnd"] != v["hwnd"]):
            self._reiniciar_previa = True
        if self.seguir_activa:
            self._seguida = v
        clave = f"{v['hwnd']}|{v['titulo']}"
        if clave != getattr(self, "_ctx_cand", ""):
            self._ctx_cand, self._ctx_desde = clave, ahora
            return False
        if clave == self._ctx_visto or ahora - self._ctx_desde < CONTEXTO_ESTABLE_S or ahora - self._ctx_t < CONTEXTO_MIN_S:
            return False
        self._ctx_visto, self._ctx_t = clave, ahora
        desc = describir_contexto(v)
        if not desc:
            return False
        self._nota = ("(Contexto de la pantalla, solo para ti, NO lo leas en voz alta: el usuario está ahora en la "
                      f"{desc}. Úsalo para saber exactamente qué mira. Para cambiar, listar o cerrar pestañas usa la "
                      "herramienta «pestanas»; para leer letra pequeña, vista_en_vivo con modo=detalle.)")
        return True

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
        if self.seguir_activa:
            # Solo la ventana en la que trabaja el usuario (aunque haya otras encima o en otra pantalla).
            s = ventana_activa_ajena() or self._seguida
            if s:
                img, rect = capturar_ventana(s["hwnd"])
                if img is not None:
                    self._marcar_puntero(img, rect)
                    img.thumbnail((max_lado, max_lado))
                    return img
        v = self.ventana
        if v:
            img, rect = capturar_ventana(v["hwnd"])
            if img is None:
                import ctypes
                if not ctypes.windll.user32.IsWindow(v["hwnd"]):
                    self._avisar(f"[VISION] La ventana «{v['titulo']}» se cerró: vuelvo a la pantalla.")
                    self.ventana = None
                    if self.al_cambiar_objetivo:
                        try:
                            self.al_cambiar_objetivo(self.nombre_objetivo() + " (la ventana que mirabas se cerró)")
                        except Exception:
                            pass
                return None                          # minimizada: se espera a que vuelva
            self._marcar_puntero(img, rect)
            img.thumbnail((max_lado, max_lado))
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
    def _realzar(img):
        """Solo para lo que ve el MODELO desde la cámara (no la ventanita): con poca luz las webcams dan una imagen
        oscura y lavada en la que no distingue caras ni objetos. Se estira el contraste si está oscura y se aplica un
        enfoque suave, que además resiste mejor la compresión JPEG. Cuesta ~10 ms y solo corre al enviar (cada 2,5 s)."""
        try:
            from PIL import ImageFilter, ImageOps, ImageStat
            brillo = sum(ImageStat.Stat(img.convert("L")).mean)
            if brillo < LUZ_BAJA:
                img = ImageOps.autocontrast(img, cutoff=1)
            return img.filter(ImageFilter.UnsharpMask(radius=1.2, percent=60, threshold=3))
        except Exception:
            return img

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
        "Si nombra una aplicación ('mira mi Excel', 'fíjate en Chrome'), usa ventana=… para ver SOLO esa app. "
        "Si dice 'mira lo que estoy haciendo', 'sígueme', 'mira donde trabajo' o no importa qué pantalla, usa "
        "modo=activa: ves SOLO la ventana en la que trabaja, con más nitidez, y cambia sola cuando él cambia de "
        "ventana. Mientras miras, te llegan notas de contexto con la ventana activa y la lista de pestañas del "
        "navegador: úsalas para saber con precisión qué tiene abierto. "
        "Mientras esté activa, responde sobre lo que ves directamente y entiende de qué se trata (qué programa es, "
        "qué está haciendo, qué error hay) sin que te lo tengan que explicar. "
        "Con guiar=true actúas como profesor: un paso a la vez, diciendo dónde está cada cosa."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "modo": {"type": "STRING", "description": "pantalla | activa (sigue a la ventana en la que trabaja el usuario; la más precisa) | camara | detalle (una imagen más nítida para leer letra pequeña) | ventanas (lista las apps abiertas) | apagar | estado"},
            "ventana": {"type": "STRING", "description": "Para mirar SOLO una aplicación en vez de la pantalla entera: nombre o parte del título ('chrome', 'excel', 'whatsapp', 'visual studio'). Se ve aunque esté tapada por otras ventanas."},
            "guiar": {"type": "BOOLEAN", "description": "true cuando el usuario pide que lo guíes, le enseñes o lo acompañes paso a paso (modo profesor: comentas lo que ves sin esperar a que pregunte)"},
            "monitor": {"type": "INTEGER", "description": "Solo pantalla, número de pantalla (la línea PANTALLAS del prompt dice cuál es cuál). 0 = todas juntas. OMÍTELO si el usuario no dijo cuál y hay varias: la herramienta te dirá que le preguntes. Si ya está viendo una y pide otra, llámala de nuevo con el número nuevo."},
            "donde": {"type": "STRING", "description": "Alternativa a monitor: 'mouse' (la pantalla donde está el puntero) o 'ventana_activa' (donde está trabajando ahora)."},
            "pregunta": {"type": "STRING", "description": "Si el usuario además preguntó algo sobre lo que se ve ('prende la cámara y dime qué tengo en la mano'), la pregunta tal cual. Vacío si solo pidió encenderla."},
        },
        "required": ["modo"],
    },
}
