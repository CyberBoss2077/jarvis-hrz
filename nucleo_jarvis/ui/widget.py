"""widget.py — Widget flotante de VIERNES para el modo segundo plano.

Cuando el modo segundo plano está activo, cerrar o minimizar la ventana
principal no termina el programa: la ventana se oculta y VIERNES queda como un
widget pequeño, sin marco, translúcido y siempre por encima del resto de
aplicaciones. Se puede arrastrar a cualquier parte de la pantalla y su posición
se recuerda para el siguiente arranque.

Detalles de implementación que importan:
  - Es una ventana pywebview aparte (frameless + transparent + on_top), creada
    en el mismo hilo de webview que la principal, que es la única forma
    soportada de tener dos ventanas.
  - El arrastre es manual (no easy_drag) porque easy_drag mueve la ventana con
    cualquier pulsación y eso impide tener botones clicables dentro.
  - La posición se guarda en api_keys.json junto al resto de la configuración.

ESCALADO DE PANTALLA (por qué el widget "desaparecía" en portátiles)
-------------------------------------------------------------------
Los portátiles suelen venir con el escalado de Windows al 125 % o 150 %. El
backend WinForms de pywebview MULTIPLICA por ese factor las coordenadas que se
le pasan (`Location = x * scale_factor`), pero al LEER la posición devuelve el
valor físico sin dividir. Esa asimetría tenía dos consecuencias:

  1. Al abrir el widget se pedía la esquina inferior derecha calculada en
     píxeles físicos (p. ej. x=1590 en una pantalla de 1920) y pywebview lo
     colocaba en 1590 * 1,5 = 2385: fuera de la pantalla. El widget existía,
     pero no había forma de verlo ni de arrastrarlo de vuelta.
  2. Al arrastrarlo y guardar la posición, el valor leído se volvía a
     multiplicar en el siguiente arranque, así que el widget se iba cada vez
     más lejos hasta salirse.

La solución está en `_escala()` y `_a_logico()`: todas las coordenadas se
convierten a "unidades lógicas" (las que espera pywebview) antes de pasarlas, y
`_encajar_en_pantalla()` garantiza que el widget quede siempre dentro del área
visible, incluso si la config traía una posición heredada de otro monitor.

EL TAMAÑO NO SE ESCALA IGUAL QUE LA POSICIÓN (por qué se cortaba la barra)
-------------------------------------------------------------------------
Y aquí está la trampa: pywebview trata la POSICIÓN y el TAMAÑO de forma distinta.
En su backend WinForms (`platforms/winforms.py`):

    self.Size = Size(window.initial_width, window.initial_height)   # SIN escalar
    self.Location = Point(int(window.initial_x * self.scale_factor), ...)  # escalado

y su `resize()` llama a `SetWindowPos(..., width, height, 64)` también sin
escalar. O sea: lo que se pasa como tamaño son píxeles FÍSICOS, mientras que lo
que se pasa como posición son unidades lógicas.

Consecuencia, y era el síntoma real: al pedir 300 de ancho en un portátil al
150 %, la ventana medía 300 px físicos. Pero WebView2 sí respeta el DPI, así que
dentro solo quedaban 300 / 1,5 = 200 px CSS para un diseño pensado para 300: la
barra salía CORTADA. En un monitor al 100 % coincidían y se veía entera, que es
justo la diferencia que se notaba entre un portátil y un monitor grande.

CONVENIO QUE SE SIGUE EN ESTE MÓDULO
------------------------------------
  · `_ANCHO`, `_ALTO_BARRA`, `_ALTO_EXPANDIDO` y `_alto_actual` están en píxeles
    de DISEÑO (px CSS), que es en lo que está maquetado widget.html.
  · Todo lo geométrico (posiciones, área visible, encaje) está en píxeles FÍSICOS.
  · Para pasar de diseño a físico se usa `_fis()` / `_tam_fisico()`.
  · Para pasar una posición física a lo que espera pywebview se usa `_a_logico()`.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import webview

# El diseño ocupa TODA la ventana (va a sangre). Motivo: WebView2 pinta un fondo
# opaco #202020 que ignora `transparent=True`, así que cualquier margen dejaría
# ver un rectángulo gris alrededor. Las esquinas redondeadas las aplica el
# compositor de Windows (DWM), no el CSS.
# Medidas de DISEÑO, en px CSS: es la unidad en la que está maquetado
# widget.html. Para dárselas a pywebview hay que convertirlas a físicos con
# `_tam_fisico()` (ver la nota sobre el escalado en la cabecera del módulo).
_ANCHO = 300                # barra corta: solo estado + esfera + botón
_ALTO_BARRA = 56            # solo la barra (estado compacto)
_ALTO_EXPANDIDO = 132       # con el panel de respuesta abierto (bajo a propósito)
_ALTO_VISTA_CAB = 34        # cabecera de la vista en vivo (estado + selector + cerrar)
# Diseños del widget (Configuración > Segundo plano). El primero es el de siempre.
DISENOS = {"clasico": "Clásico", "minimal": "Minimal", "hud": "HUD táctico",
           "holograma": "Holograma", "orbe": "Orbe flotante"}

# Diseño "orbe": la ventana es un cuadrado transparente con la esfera dentro y
# nada más. Al desplegarse (panel de respuesta o vista en vivo) recupera la
# barra de 300x56 y se comporta como el resto, así que esto es una medida
# ALTERNATIVA, no un segundo juego de medidas que haya que mantener.
_LADO_ORBE = 104            # ventana cuadrada: esfera de 92 px + holgura del halo
_LADO_ORBE_MIN = 76         # suelo al compensar el escalado de pantalla

# Verdadero cuando el widget está en modo orbe Y recogido. Lo mantiene al día
# `_sincronizar_orbe()`, porque `_ancho_css()` es una función de módulo y no
# tiene forma de preguntarle su estado a la ventana.
_orbe_recogido = False


def _alto_vista() -> int:
    """Alto de diseño de la vista en vivo integrada: cabecera + imagen 16:9 al ancho del widget."""
    return _ALTO_VISTA_CAB + int(round(_ancho_css() * 9 / 16))

# Ancho mínimo de diseño con el que la barra sigue siendo legible. Por debajo, el
# rótulo se queda sin sitio y la onda desaparece.
_ANCHO_CSS_MIN = 196


def _ancho_css() -> int:
    """Ancho de DISEÑO a usar, según el escalado de la pantalla.

    Por qué no es siempre 300: si se escala el ancho de diseño por el factor de
    la pantalla, en un portátil al 150 % la ventana pasa a medir 450 px reales,
    o sea que la barra se ve MUCHO más larga que en un monitor al 100 %. Es lo
    "correcto" según las reglas del escalado, pero para una barra flotante que
    solo tiene que estorbar lo mínimo es justo lo contrario de lo que se quiere.

    Así que se hace al revés: se fija el tamaño FÍSICO (los 300 px reales de
    siempre) y se reduce el ancho de diseño para compensar el escalado. La barra
    ocupa lo mismo en cualquier pantalla, y la maqueta se adapta al hueco porque
    la onda es elástica y el rótulo se recorta.

    Con un suelo de `_ANCHO_CSS_MIN`: a partir de cierto escalado la barra crece
    un poco, porque antes que apretar el diseño hasta romperlo es mejor ceder
    unos píxeles.
    """
    f = _escala()
    if _orbe_recogido:
        # Mismo criterio que la barra: se fija el tamaño FÍSICO y se encoge la
        # medida de diseño, para que el orbe se vea igual de grande en una
        # pantalla al 100 % que en una al 150 %.
        return _LADO_ORBE if f <= 1.0 else max(_LADO_ORBE_MIN, int(round(_LADO_ORBE / f)))
    if f <= 1.0:
        return _ANCHO
    return max(_ANCHO_CSS_MIN, int(round(_ANCHO / f)))

# OJO: pywebview usa min_size=(200, 100) por defecto y eso AGRANDA la ventana
# por encima del tamaño pedido (era la causa de la caja gris de 100px de alto).
# Hay que pasar min_size explícitamente, y en físicos como el resto del tamaño;
# se calcula al crear la ventana, así que ya no hay una constante fija.


def _config_path() -> Path:
    try:
        from config.paths import api_keys_path
        return api_keys_path()
    except Exception:
        return Path(__file__).parent.parent / "config" / "api_keys.json"


def _leer_cfg() -> dict:
    try:
        from config.paths import read_config
        return read_config()
    except Exception:
        pass
    try:
        return json.loads(_config_path().read_text(encoding="utf-8"))
    except Exception:
        return {}


def _guardar_pos(x: int, y: int) -> None:
    """Recuerda dónde dejó el usuario el widget (solo esos dos campos)."""
    try:
        from config.paths import update_config
        update_config({"widget_pos_x": int(x), "widget_pos_y": int(y)})
    except Exception:
        pass


def _escala() -> float:
    """Factor de escalado de la pantalla (1.0 = 100 %, 1.5 = 150 %).

    Es el MISMO valor que usa el backend WinForms de pywebview para multiplicar
    las coordenadas, así que dividiendo por él se obtiene lo que hay que pasarle
    para que la ventana acabe donde queremos.
    """
    try:
        import ctypes
        ctypes.windll.shcore.GetScaleFactorForDevice.restype = ctypes.c_int
        pct = int(ctypes.windll.shcore.GetScaleFactorForDevice(0))
        if 100 <= pct <= 400:
            return pct / 100.0
    except Exception:
        pass
    return 1.0


def _a_logico(x: int, y: int) -> tuple:
    """Pasa coordenadas físicas (las que reporta Windows) a las que espera
    pywebview, que luego las multiplica por el factor de escala."""
    f = _escala()
    if f == 1.0:
        return int(x), int(y)
    return int(round(x / f)), int(round(y / f))


def _fis(v: float) -> int:
    """Pasa una medida de DISEÑO (px CSS) a píxeles FÍSICOS.

    Es lo que hay que darle a pywebview cuando se habla de TAMAÑO (que no escala),
    a diferencia de la posición (que sí escala, ver `_a_logico`).
    """
    return int(round(v * _escala()))


def _tam_fisico(alto: int = _ALTO_BARRA) -> tuple:
    """Tamaño en píxeles FÍSICOS de la ventana, para un alto de diseño dado.

    El ancho no se pasa: lo decide `_ancho_css()` en función del escalado, para
    que la barra ocupe lo mismo en pantalla en cualquier equipo.

    Además acota el ancho para que el widget nunca ocupe más de la mitad del área
    de trabajo. En una pantalla pequeña con escalado alto (un portátil de 1366 px
    al 150 %, por ejemplo) el widget llegaría a ocupar un tercio largo de la
    pantalla y estorbaría más que ayudar.
    """
    ancho_fis, alto_fis = _fis(_ancho_css()), _fis(alto)
    try:
        izq, arr, der, aba = _area_visible()
        tope = int((der - izq) * 0.5)
        if tope > 120 and ancho_fis > tope:
            ancho_fis = tope
    except Exception:
        pass
    return ancho_fis, alto_fis


def _area_visible() -> tuple:
    """Área de trabajo del monitor PRINCIPAL: (left, top, right, bottom), física.

    Se usa el área de TRABAJO y no la pantalla completa para no dejar el widget
    debajo de la barra de tareas, donde queda tapado y no se puede arrastrar.
    """
    try:
        import ctypes
        from ctypes import wintypes

        class RECT(ctypes.Structure):
            _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                        ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

        r = RECT()
        # SPI_GETWORKAREA = 0x0030
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0):
            if r.right > r.left and r.bottom > r.top:
                return r.left, r.top, r.right, r.bottom
        u = ctypes.windll.user32
        return 0, 0, u.GetSystemMetrics(0), u.GetSystemMetrics(1)
    except Exception:
        return 0, 0, 1920, 1080


def _area_visible_en(x: int, y: int) -> tuple:
    """Área de trabajo del monitor donde cae (x, y), en píxeles físicos.

    Por qué hace falta: `_area_visible()` devuelve SIEMPRE el monitor principal,
    y `_encajar_en_pantalla` lo usaba para decidir si el widget estaba "fuera de
    la pantalla". Con dos monitores eso significaba que arrastrar el widget al
    segundo monitor se consideraba una posición inválida y el rescate lo devolvía
    de un tirón al principal: no había forma de dejarlo en la otra pantalla.

    Con MONITOR_DEFAULTTONEAREST, un punto que no caiga en ningún monitor (por
    ejemplo una posición guardada de un monitor ya desconectado) resuelve al más
    cercano, que es justo el comportamiento que se quiere para el rescate.
    """
    try:
        import ctypes
        from ctypes import wintypes

        class RECT(ctypes.Structure):
            _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                        ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT),
                        ("rcWork", RECT), ("dwFlags", wintypes.DWORD)]

        u = ctypes.windll.user32
        MONITOR_DEFAULTTONEAREST = 2
        punto = wintypes.POINT(int(x), int(y))
        u.MonitorFromPoint.restype = ctypes.c_void_p
        u.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
        hmon = u.MonitorFromPoint(punto, MONITOR_DEFAULTTONEAREST)
        if hmon:
            info = MONITORINFO()
            info.cbSize = ctypes.sizeof(MONITORINFO)
            u.GetMonitorInfoW.argtypes = [ctypes.c_void_p,
                                          ctypes.POINTER(MONITORINFO)]
            if u.GetMonitorInfoW(ctypes.c_void_p(hmon), ctypes.byref(info)):
                w = info.rcWork
                if w.right > w.left and w.bottom > w.top:
                    return w.left, w.top, w.right, w.bottom
    except Exception:
        pass
    # Respaldo: el monitor principal, que es como se comportaba antes.
    return _area_visible()


def _encajar_en_pantalla(x: int, y: int, alto: int = _ALTO_BARRA,
                         completo: bool = False) -> tuple:
    """Corrige una posición física para que el widget quede SIEMPRE visible.

    Cubre los casos que dejaban el widget inalcanzable: una posición guardada de
    un monitor que ya no está conectado, un cambio de resolución, o el widget
    arrastrado casi fuera del borde. Se exige que quede a la vista un trozo
    suficiente para poder agarrarlo y traerlo de vuelta.
    """
    # Se encaja contra el monitor donde el usuario dejó el widget, NO contra el
    # principal. Con varios monitores, medir siempre contra el principal hacía
    # que una posición perfectamente válida del segundo monitor se considerara
    # "fuera de la pantalla" y el widget volviera solo al primero.
    #
    # Se toma el centro del widget como referencia y no su esquina: con la
    # esquina, un widget mayormente visible en el monitor de la derecha se
    # atribuía al de la izquierda y el encaje lo empujaba de vuelta.
    # `alto` llega en px de DISEÑO; aquí se trabaja en FÍSICOS, que es el espacio
    # en el que están las coordenadas y el área de trabajo. Sin esta conversión,
    # en un portátil al 150 % se creía que el widget medía 300x56 cuando en
    # realidad ocupaba otra cosa, y el encaje lo dejaba sobresaliendo del borde.
    ancho_fis, alto_fis = _tam_fisico(alto)

    izq, arr, der, aba = _area_visible_en(int(x) + ancho_fis // 2,
                                          int(y) + alto_fis // 2)
    if completo:
        # Tiene que caber ENTERO. Se usa al colocarlo por primera vez, al
        # rescatarlo y al desplegar el panel. Importa sobre todo al cambiar de
        # escalado o de monitor: una posición guardada con la barra de 56 px de
        # diseño se queda corta cuando en ese equipo la ventana mide 84 px
        # reales, y el widget aparecía colgando por debajo del área de trabajo.
        x = max(izq, min(int(x), der - ancho_fis))
        y = max(arr, min(int(y), aba - alto_fis))
        return int(x), int(y)

    # Margen mínimo que debe quedar dentro para poder agarrarlo con el ratón.
    # Aquí se PERMITE que sobresalga: si el usuario lo arrastró a medias fuera a
    # propósito, no hay que pelearse con él.
    visible_x = min(ancho_fis, _fis(80))
    visible_y = min(alto_fis, _fis(30))

    x = max(izq - (ancho_fis - visible_x), min(int(x), der - visible_x))
    y = max(arr, min(int(y), aba - visible_y))
    return int(x), int(y)


def _pos_inicial(alto: int = _ALTO_BARRA) -> tuple:
    """Posición inicial YA en unidades lógicas, lista para pywebview.

    Si hay una guardada se reutiliza, pero siempre pasando por
    `_encajar_en_pantalla`: una posición heredada de otra resolución o de un
    segundo monitor desconectado dejaría el widget fuera de la vista.
    """
    cfg = _leer_cfg()
    x = cfg.get("widget_pos_x")
    y = cfg.get("widget_pos_y")

    if not (isinstance(x, int) and isinstance(y, int)):
        # Por defecto, esquina inferior derecha del área de trabajo. Todo en
        # físicos, incluido el margen: con escalado alto, 24 px de diseño son 36
        # reales y el widget quedaba más pegado al borde de lo previsto.
        izq, arr, der, aba = _area_visible()
        ancho_fis, alto_fis = _tam_fisico(alto)
        x = der - ancho_fis - _fis(24)
        y = aba - alto_fis - _fis(24)

    # `completo=True`: al abrirlo tiene que verse entero, sin sobresalir.
    x, y = _encajar_en_pantalla(x, y, alto, completo=True)
    return _a_logico(x, y)


def _hwnd_widget(titulo: str = "VIERNES"):
    """Handle nativo de la ventana del widget, o None si no está creada.

    Se busca por título exacto ("VIERNES"; la ventana principal es "VIERNES AI"),
    pero además se exige que pertenezca a ESTE proceso. Sin ese filtro, una
    instancia anterior de VIERNES que quedara colgada devolvería su ventana y el
    arrastre movería la del proceso equivocado.
    """
    try:
        import ctypes
        import os
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        propio = os.getpid()
        encontrado = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _cb(hwnd, _):
            largo = user32.GetWindowTextLengthW(hwnd)
            if largo:
                buf = ctypes.create_unicode_buffer(largo + 1)
                user32.GetWindowTextW(hwnd, buf, largo + 1)
                if buf.value == titulo:
                    pid = wintypes.DWORD()
                    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    if pid.value == propio:
                        encontrado.append(hwnd)
                        return False   # basta con la primera
            return True

        user32.EnumWindows(_cb, 0)
        return encontrado[0] if encontrado else None
    except Exception:
        return None


def _redondear_ventana(titulo: str = "VIERNES") -> bool:
    """Pide a Windows (DWM) que redondee las esquinas de la ventana del widget.

    Se hace a nivel de compositor porque el contenido de WebView2 no admite
    transparencia real: recortar con SetWindowRgn no funciona (el navegador
    compone su superficie por encima), pero DWM sí redondea la ventana entera.
    Requiere Windows 11; en Windows 10 simplemente no hace nada y el widget se
    ve con esquinas rectas, que sigue siendo usable.
    """
    try:
        import ctypes

        hwnd = _hwnd_widget(titulo)
        if not hwnd:
            return False

        dwmapi = ctypes.windll.dwmapi
        DWMWA_WINDOW_CORNER_PREFERENCE = 33
        DWMWCP_ROUND = 2
        pref = ctypes.c_int(DWMWCP_ROUND)
        hr = dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_WINDOW_CORNER_PREFERENCE,
            ctypes.byref(pref), ctypes.sizeof(pref),
        )
        return hr == 0
    except Exception:
        return False


class WidgetApi:
    """API que el HTML del widget llama vía window.pywebview.api."""

    def __init__(self, widget: "JarvisWidget"):
        self._w = widget

    # ---- Arrastre manual ----
    def drag_start(self):
        """El usuario empezó a arrastrar: guardamos el origen de la ventana.

        En píxeles FÍSICOS, el mismo espacio en que llegan los deltas del ratón.
        """
        try:
            self._w._drag_origen = self._w._pos_fisica()
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def drag_move(self, dx, dy):
        """Mueve la ventana según el desplazamiento acumulado del ratón.

        `dx`/`dy` llegan ya en píxeles FÍSICOS (el JS los multiplica por
        devicePixelRatio), igual que el origen guardado. Se suma en ese espacio y
        solo al final se convierte a lógicas, que es lo que espera `move()`.
        """
        try:
            origen = self._w._drag_origen or self._w._pos_fisica()
            nx = int(round(origen[0] + float(dx)))
            ny = int(round(origen[1] + float(dy)))
            # Sin encajar aquí: durante el arrastre el usuario manda. El encaje se
            # aplica al soltar, para no "frenar" el widget contra los bordes.
            self._w.window.move(*_a_logico(nx, ny))
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def drag_end(self):
        """Fin del arrastre: se persiste la posición.

        Se guarda en píxeles FÍSICOS y referida al BORDE INFERIOR (normalizada al
        alto de la barra). Lo primero, porque `window.x` devuelve físicos mientras
        `move()` espera lógicos: guardar lo leído sin convertir hacía que el
        widget se alejara un poco más en cada arranque hasta salirse de la
        pantalla. Lo segundo, porque el panel crece hacia arriba y si se guardara
        la Y con el panel abierto reaparecería más alto de donde se dejó.
        """
        try:
            self._w._drag_origen = None
            x, y = self._w._pos_fisica()

            # Si quedó medio fuera, se devuelve al área visible. Se mueve la
            # ventana además de corregir el valor guardado: si solo se guardara,
            # el widget seguiría fuera hasta el siguiente arranque.
            nx, ny = _encajar_en_pantalla(x, y, self._w._alto_actual)
            if (nx, ny) != (x, y):
                self._w.window.move(*_a_logico(nx, ny))

            y_barra = ny + _fis(self._w._alto_actual - _ALTO_BARRA)
            _guardar_pos(nx, y_barra)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---- Acciones ----
    def toggle_mic(self):
        """Activa o silencia el micrófono (mismo comportamiento que la esfera)."""
        try:
            self._w.ui._api.toggle_mute()
            return {"ok": True, "muted": bool(self._w.ui.muted)}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def abrir_ventana(self):
        """Vuelve a la ventana principal de VIERNES y esconde el widget."""
        try:
            self._w.ui.restaurar_desde_widget()
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def expandir(self, abierto):
        """Abre o cierra el panel de respuesta creciendo HACIA ARRIBA.

        La ventana tiene que crecer de verdad (el panel es contenido web y no
        puede pintarse fuera de sus límites), pero además hay que SUBIR la
        ventana la misma cantidad que crece. Si solo se redimensionara, el panel
        aparecería hacia abajo y el widget se desplazaría; anclando el borde
        inferior, la barra se queda quieta y el panel se despliega encima.
        """
        try:
            self._w._expandido = bool(abierto)
            self._w._redimensionar()
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---- Vista en vivo integrada (la pide el HTML del widget) ----
    def vista_objetivos(self):
        v = self._w.vision_api
        return v.objetivos() if v else {"actual": {}, "pantallas": [], "ventanas": []}

    def vista_elegir(self, tipo, valor):
        v = self._w.vision_api
        return v.elegir(tipo, valor) if v else {"ok": False}

    def vista_cerrar(self):
        v = self._w.vision_api
        if v:
            v.cerrar()
        return {"ok": True}

    def get_design(self):
        try:
            d = str(_leer_cfg().get("widget_design") or "clasico")
            return {"ok": True, "design": d if d in DISENOS else "clasico"}
        except Exception:
            return {"ok": True, "design": "clasico"}

    def get_sphere_theme(self):
        """Color de la esfera elegido en Configuración.

        El widget lo pide al abrirse para pintarse ya con el color correcto,
        en vez de arrancar en cian y virar a la vista.
        """
        try:
            cfg = _leer_cfg()
            tema = str(cfg.get("sphere_theme") or "").strip().lower()
            return {"ok": True, "theme": tema or "cyan"}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def estado(self):
        """Estado actual, para que el widget se pinte bien al aparecer."""
        try:
            return {
                "ok": True,
                "muted": bool(self._w.ui.muted),
                "estado": self._w._estado,
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}


class JarvisWidget:
    """Gestiona el ciclo de vida de la ventana flotante."""

    def __init__(self, ui):
        self.ui = ui
        self.window: webview.Window | None = None
        self._visible = False
        self._estado = "MUTED"
        self._drag_origen = None
        # Alto actual de la ventana: se necesita para crecer hacia arriba
        # manteniendo fijo el borde inferior.
        self._alto_actual = _ALTO_BARRA
        self._ancho_actual = _ANCHO      # para detectar el cambio de ancho del orbe
        # Diseño elegido en Configuración. Se lee ya aquí (y no solo al crear la
        # ventana) porque de él depende la GEOMETRÍA, no solo el aspecto.
        try:
            _d = str(_leer_cfg().get("widget_design") or "clasico")
        except Exception:
            _d = "clasico"
        self._diseno = _d if _d in DISENOS else "clasico"
        self._expandido = False          # panel de respuesta abierto
        self._vista = False              # vista en vivo integrada (VIERNES mirando la pantalla)
        # Quien sabe qué hay para mirar y cómo cambiarlo (lo pone el motor): objetivos(), elegir(), cerrar().
        self.vision_api = None
        # Fotogramas de la vista: el hilo de captura deja el último y vuelve; un hilo propio lo pinta.
        self._frame = None
        self._hay_frame = threading.Event()
        threading.Thread(target=self._pintor_vista, name="widget-vista", daemon=True).start()
        # Imagen y título de la respuesta en curso (se buscan mientras habla).
        self._imagen_actual = ""
        self._titulo_actual = ""
        self._api = WidgetApi(self)

    # ---- Alto total: barra + vista en vivo + panel de respuesta, creciendo HACIA ARRIBA ----
    def _alto_objetivo(self) -> int:
        # El orbe recogido es cuadrado: mismo alto que ancho.
        if self._diseno == "orbe" and not self._expandido and not self._vista:
            return _ancho_css()
        return (_ALTO_BARRA + (_alto_vista() if self._vista else 0)
                + ((_ALTO_EXPANDIDO - _ALTO_BARRA) if self._expandido else 0))

    def _sincronizar_orbe(self) -> None:
        """Pone al día el estado del orbe ANTES de calcular ninguna medida.

        Hace dos cosas que tienen que ocurrir en este orden: actualizar la
        bandera de módulo que lee `_ancho_css()`, y avisar al HTML de si está
        recogido o desplegado. Si se hiciera al revés, el ancho se calcularía
        con el estado anterior y la ventana saldría del tamaño equivocado.
        """
        global _orbe_recogido
        recogido = (self._diseno == "orbe" and not self._expandido and not self._vista)
        _orbe_recogido = recogido
        if self.visible:
            self._eval("if(window.wSetAbierto) wSetAbierto(%s);"
                       % ("false" if recogido else "true"))

    def _redimensionar(self) -> None:
        win = self.window
        self._sincronizar_orbe()
        alto, actual = self._alto_objetivo(), self._alto_actual
        # Con el orbe el ANCHO también cambia, así que no vale salirse solo
        # porque el alto coincida: entrando y saliendo del orbe el alto puede
        # ser el mismo y el ancho no.
        if win is None or (alto == actual and self._ancho_actual == _ancho_css()):
            return
        try:
            x, y = self._pos_fisica()
        except Exception:
            x = y = None
        # resize() de pywebview NO escala: píxeles físicos. Borde inferior fijo: sube lo mismo que crece.
        win.resize(*_tam_fisico(alto))
        if x is not None:
            fx, fy = _encajar_en_pantalla(x, y + _fis(actual - alto), alto, completo=True)
            win.move(*_a_logico(fx, fy))
        self._alto_actual = alto
        self._ancho_actual = _ancho_css()

    # ---- Vista en vivo integrada ----
    def vista_mostrar(self):
        self._vista = True
        if not self.visible:
            return
        self._redimensionar()
        self._eval("if(window.wVista) wVista(true);")

    def vista_ocultar(self):
        self._vista = False
        self._frame = None
        if self.window is None:
            return
        self._eval("if(window.wVista) wVista(false);")
        self._redimensionar()

    def vista_frame(self, b64: str):
        if not self._vista or not b64:
            return
        self._frame = b64
        self._hay_frame.set()

    def _pintor_vista(self):
        while True:
            self._hay_frame.wait()
            self._hay_frame.clear()
            f, self._frame = self._frame, None
            if f and self._vista and self.visible:
                self._eval("if(window.wVistaFrame) wVistaFrame(" + json.dumps("data:image/jpeg;base64," + f) + ");")

    def vista_recargar(self):
        if self._vista and self.visible:
            self._eval("if(window.wVistaRecargar) wVistaRecargar();")

    def set_design(self, d: str):
        d = d if d in DISENOS else "clasico"
        self._diseno = d
        if self.visible:
            self._eval(f"if(window.wSetDiseno) wSetDiseno('{d}');")
            # Entrar o salir del orbe cambia el TAMAÑO de la ventana, no solo
            # su CSS: sin esto quedaba un orbe dentro de una ventana de 300x56.
            self._redimensionar()

    # ---- Posición ----
    def _pos_fisica(self) -> tuple:
        """Posición actual de la ventana en píxeles FÍSICOS.

        Se lee del propio Windows en vez de `window.x/y` porque esa propiedad
        espera el evento `shown` y puede bloquear hasta 15 s si la ventana está
        oculta, lo que congelaría el arrastre. El valor nativo ya viene en
        físicos, que es lo que necesitan los cálculos de encaje en pantalla.
        """
        try:
            import ctypes
            from ctypes import wintypes

            hwnd = _hwnd_widget()
            if hwnd:
                class RECT(ctypes.Structure):
                    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]
                r = RECT()
                if ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r)):
                    return int(r.left), int(r.top)
        except Exception:
            pass
        # Respaldo: lo que reporte pywebview.
        try:
            return int(self.window.x), int(self.window.y)
        except Exception:
            return 0, 0

    # ---- Ciclo de vida ----
    def mostrar(self):
        """Crea (o revela) el widget flotante."""
        if self.window is not None:
            try:
                self.window.show()
                self._visible = True
                # El diseño pudo cambiar con el widget oculto, y un resize con la
                # ventana oculta no siempre se aplica: se reenvía y se fuerza el tamaño.
                self._sincronizar_orbe()
                self._eval(f"if(window.wSetDiseno) wSetDiseno('{self._diseno}');")
                alto = self._alto_objetivo()
                self.window.resize(*_tam_fisico(alto))
                self._alto_actual, self._ancho_actual = alto, _ancho_css()
                # Al revelarlo se comprueba que siga dentro de la pantalla: entre
                # una vez y la siguiente el usuario pudo desconectar un monitor,
                # cambiar la resolución o abrir el portátil en otra pantalla.
                self.asegurar_visible()
                self.sincronizar()
                return True
            except Exception:
                # La ventana ya no sirve (fue destruida): se recrea abajo.
                self.window = None

        try:
            from ui.ui import _assets_dir
            html_path = str((_assets_dir() / "widget.html").absolute())
        except Exception:
            html_path = str((Path(__file__).parent.parent / "assets" / "widget.html").absolute())

        self._expandido = False                                     # la ventana nueva nace compacta
        # NO se toca self._vista: la vista en vivo puede haber empezado antes de
        # que existiera la ventana, y más abajo se cuenta con eso.
        # Deja `_orbe_recogido` en su sitio ANTES de medir: si el usuario tiene
        # el orbe elegido, la ventana debe nacer cuadrada, no nacer barra y
        # encogerse a la vista.
        global _orbe_recogido
        _orbe_recogido = (self._diseno == "orbe" and not self._vista)
        _alto_inicial = _ancho_css() if _orbe_recogido else _ALTO_BARRA
        self._alto_actual = _alto_inicial
        self._ancho_actual = _ancho_css()
        x, y = _pos_inicial(_alto_inicial)
        # El TAMAÑO va en píxeles FÍSICOS (pywebview no lo escala) mientras la
        # POSICIÓN va en lógicos (sí la escala). Es la asimetría que hacía que la
        # barra saliera cortada en portátiles con escalado al 125/150 %.
        _ancho_fis, _alto_fis = _tam_fisico(_alto_inicial)
        print(f"[WIDGET] Escalado {_escala():.2f} -> ventana "
              f"{_ancho_fis}x{_alto_fis} px físicos "
              f"(diseño {_ancho_css()}x{_alto_inicial} px CSS, {self._diseno})")
        try:
            self.window = webview.create_window(
                "VIERNES",
                url=html_path,
                js_api=self._api,
                width=_ancho_fis,
                height=_alto_fis,
                x=x,
                y=y,
                # sin min_size explícito pywebview fuerza 200x100, y también hay
                # que darlo en físicos para que no agrande la ventana al escalar.
                # Por debajo de cualquier tamaño que el widget llegue a usar
                # (el orbe es más estrecho que la barra, y la barra más baja que
                # el orbe). Si se fija al tamaño inicial, cambiar de diseño en
                # caliente no puede encoger la ventana.
                min_size=(_fis(56), _fis(36)),
                frameless=True,
                easy_drag=False,     # el arrastre se hace a mano (ver módulo)
                on_top=True,
                resizable=False,
                shadow=False,
                text_select=False,
            )
            self._visible = True
            # Redondear esquinas y comprobar que quedó a la vista, en cuanto
            # exista la ventana nativa. Lo segundo cubre el caso de que el
            # backend haya colocado la ventana en otro sitio del pedido.
            try:
                import threading as _th

                def _ajustes_nativos():
                    _redondear_ventana()
                    self.asegurar_visible()
                    if self._vista:                 # la vista en vivo empezó antes de que existiera el widget
                        self.vista_mostrar()

                _th.Timer(0.9, _ajustes_nativos).start()
            except Exception:
                pass
            # Al cerrarse (por cualquier vía), olvidar la referencia.
            try:
                self.window.events.closed += self._al_cerrar
            except Exception:
                pass
            return True
        except Exception as e:
            print(f"[WIDGET] No se pudo crear el widget: {e}")
            self.window = None
            self._visible = False
            return False

    def asegurar_visible(self) -> bool:
        """Trae el widget de vuelta si quedó fuera del área visible.

        Es la red de seguridad para quien ya tenga una posición imposible
        guardada de una versión anterior: en vez de quedarse sin widget, aparece
        dentro de la pantalla. Devuelve True si hubo que moverlo.
        """
        if self.window is None:
            return False
        try:
            x, y = self._pos_fisica()
            # Rescate: se exige que quepa entero, que es lo que se espera al
            # recuperar un widget que quedó mal colocado.
            nx, ny = _encajar_en_pantalla(x, y, self._alto_actual, completo=True)
            if (nx, ny) == (x, y):
                return False
            self.window.move(*_a_logico(nx, ny))
            # Se persiste ya corregida para no repetir el rescate cada vez.
            _guardar_pos(nx, ny + _fis(self._alto_actual - _ALTO_BARRA))
            print(f"[WIDGET] Estaba fuera de la pantalla ({x},{y}); "
                  f"lo traigo a ({nx},{ny}).")
            return True
        except Exception as e:
            print(f"[WIDGET] No se pudo reposicionar: {e}")
            return False

    def _al_cerrar(self):
        """El widget desapareció. Si era la única interfaz visible, se recupera
        la ventana principal para no dejar a VIERNES sin nada en pantalla."""
        self.window = None
        era_la_interfaz = self._visible
        self._visible = False
        if era_la_interfaz and getattr(self.ui, "_en_widget", False):
            try:
                import threading
                threading.Timer(0.05, self.ui.restaurar_desde_widget).start()
            except Exception:
                pass

    def ocultar(self):
        """Esconde el widget sin destruirlo (volver a mostrarlo es instantáneo)."""
        if self.window is None:
            self._visible = False
            return
        try:
            self.window.hide()
        except Exception:
            pass
        self._visible = False

    def destruir(self):
        if self.window is None:
            return
        try:
            self.window.destroy()
        except Exception:
            pass
        self.window = None
        self._visible = False

    @property
    def visible(self) -> bool:
        return self._visible and self.window is not None

    # ---- Comunicación con el HTML ----
    def _eval(self, code: str):
        if self.window is None:
            return
        try:
            self.window.evaluate_js(code)
        except Exception:
            pass

    def set_state(self, estado: str):
        """Refleja el estado de VIERNES (MUTED / LISTENING / THINKING / SPEAKING / WRITING)."""
        self._estado = estado or "MUTED"
        if not self.visible:
            return
        self._eval(f"if(window.wSetEstado) wSetEstado('{self._estado}');")

    def set_tema(self, tema: str):
        """Cambia el color de la esfera en caliente (se elige en Configuración)."""
        limpio = "".join(c for c in str(tema or "") if c.isalnum() or c == "_")[:24]
        if not limpio:
            return
        self._eval(f"if(window.wSetTema) wSetTema('{limpio}');")

    def set_texto(self, texto: str):
        """Muestra en el widget lo que VIERNES está diciendo.

        El texto va al panel, que se despliega hacia arriba. Si ya hay una imagen
        puesta para esta respuesta, se conserva (no se vuelve a cargar).
        """
        if not self.visible:
            return
        t = (texto or "").strip()
        if not t:
            self._eval("if(window.wSetTexto) wSetTexto('');")
            return
        img = json.dumps(self._imagen_actual) if self._imagen_actual else "null"
        tit = json.dumps(self._titulo_actual) if self._titulo_actual else "null"
        self._eval(
            f"if(window.wSetRespuesta) wSetRespuesta({json.dumps(t)}, {img}, {tit});"
        )

    def set_respuesta(self, texto: str, imagen: str = "", titulo: str = ""):
        """Respuesta completa en el panel, con imagen y título opcionales."""
        if not self.visible:
            return
        if imagen:
            self._imagen_actual = imagen
        if titulo:
            self._titulo_actual = titulo
        self._eval(
            "if(window.wSetRespuesta) wSetRespuesta("
            f"{json.dumps(texto or '')}, "
            f"{json.dumps(self._imagen_actual or None)}, "
            f"{json.dumps(self._titulo_actual or None)});"
        )

    def set_imagen(self, imagen: str, titulo: str = ""):
        """Fija la imagen de la respuesta en curso (se busca en paralelo al habla)."""
        self._imagen_actual = imagen or ""
        self._titulo_actual = titulo or ""
        if not self.visible or not imagen:
            return
        self._eval(
            "if(window.wSetRespuesta) wSetRespuesta(null, "
            f"{json.dumps(imagen)}, {json.dumps(titulo or None)});"
        )

    def cerrar_panel(self):
        """Cierra el panel de respuesta y deja el widget compacto."""
        self._imagen_actual = ""
        self._titulo_actual = ""
        if not self.visible:
            return
        self._eval("if(window.wCerrarPanel) wCerrarPanel();")

    def sincronizar(self):
        """Repinta el estado al volver a mostrarse.

        No vale reenviar self._estado: mientras el widget estuvo oculto, set_state
        descartó todos los cambios, así que ese valor es viejo. Se le pregunta a
        la UI cuál es el estado real; si no puede decirlo, se usa el propio como
        último recurso.
        """
        real = None
        if self._vista:
            self.vista_mostrar()
        try:
            forzar = getattr(self.ui, "forzar_repintado_estado", None)
            if callable(forzar):
                forzar()
                return
            real = self.ui._estado_actual()
        except Exception:
            real = None
        self.set_state(real or self._estado)
