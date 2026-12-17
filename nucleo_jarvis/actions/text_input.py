"""text_input.py — Escritura de texto fiable, con tildes y ñ.

Por qué existe: pyautogui.write() no escribe texto, escribe *teclas*. Traduce
cada carácter a una pulsación usando una tabla que solo cubre ASCII, y todo lo
que no encuentra lo descarta en silencio. Resultado: "la reunión ha sido
reprogramada para el próximo jueves" llegaba como "la reunin ha sido
reprogramada para el prximo jueves". Sin error, sin aviso: letras que faltan.

Afecta a todo el español (á é í ó ú ü ñ ¿ ¡), a la puntuación tipográfica que
suelen devolver los modelos (— … " " ' ') y a los símbolos (€ ° ½).

Aquí se escribe con SendInput y KEYEVENTF_UNICODE, que envía el *carácter*
(punto de código UTF-16) en vez de la tecla. Ventajas:

- Sale la letra correcta con cualquier distribución de teclado (ES, US, LATAM).
- No le afecta Bloq Mayús ni Shift: 'á' es 'á' y 'Á' es 'Á'.
- No hay que combinar teclas muertas ni Alt+códigos.

Si no es Windows o SendInput falla, se degrada en cascada:
    unicode (SendInput) → portapapeles (Ctrl+V) → pyautogui (solo ASCII)
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
import unicodedata
from contextlib import contextmanager
from ctypes import wintypes

# Anidamiento del estado "escribiendo": solo el nivel más externo apaga el rojo.
_CANDADO = threading.Lock()
_PROFUNDIDAD = 0

_ES_WINDOWS = sys.platform == "win32"

# Ritmo por defecto entre caracteres. 25 ms no es capricho: los campos de texto
# web (WhatsApp Web, Gmail, Slack) procesan cada pulsación en JavaScript y por
# debajo de ~20 ms empiezan a perder letras. Escribir "rápido" a 5 ms produce
# texto incompleto, que es peor que tardar medio segundo más.
INTERVALO_MINIMO = 0.02
INTERVALO_POR_DEFECTO = 0.025

# A partir de este tamaño teclear carácter por carácter es absurdo: son minutos
# de pulsaciones y cualquier tecla que toque el usuario en medio corrompe el
# texto. Se pega de golpe.
UMBRAL_PEGADO = 600

_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004

_VK_RETURN = 0x0D
_VK_TAB = 0x09


# ULONG_PTR: 8 bytes en 64 bits, 4 en 32 bits. Si se declara mal, SendInput
# devuelve 0 con ERROR_INVALID_PARAMETER (87) y no se escribe nada.
_ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _MOUSEINPUT(ctypes.Structure):
    """No se usa para escribir, pero es el miembro más grande de la unión.

    Hay que declararlo para que INPUT mida lo que Windows espera (40 bytes en
    x64). Con la unión más pequeña, SendInput rechaza la llamada entera.
    """
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUTUNION)]


def _enviar_inputs(inputs: list) -> bool:
    """Manda una tanda de eventos de teclado con SendInput."""
    if not inputs:
        return True
    n = len(inputs)
    array = (_INPUT * n)(*inputs)
    enviados = ctypes.windll.user32.SendInput(
        n, ctypes.byref(array), ctypes.sizeof(_INPUT)
    )
    return enviados == n


def _input_unicode(codigo: int, soltar: bool) -> _INPUT:
    """Evento de teclado que representa un carácter, no una tecla."""
    flags = _KEYEVENTF_UNICODE | (_KEYEVENTF_KEYUP if soltar else 0)
    ki = _KEYBDINPUT(wVk=0, wScan=codigo, dwFlags=flags, time=0, dwExtraInfo=0)
    return _INPUT(type=_INPUT_KEYBOARD, union=_INPUTUNION(ki=ki))


def _input_vk(vk: int, soltar: bool) -> _INPUT:
    """Evento de una tecla real (Enter, Tab): esas no son caracteres."""
    flags = _KEYEVENTF_KEYUP if soltar else 0
    ki = _KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)
    return _INPUT(type=_INPUT_KEYBOARD, union=_INPUTUNION(ki=ki))


def _caracter_unicode(ch: str) -> bool:
    """Escribe un carácter cualquiera tal cual, sin pasar por el teclado.

    Los caracteres fuera del BMP (emoji) ocupan dos unidades UTF-16 y hay que
    enviar el par surrogate completo o no aparece nada.
    """
    try:
        unidades = ch.encode("utf-16-le")
        codigos = [
            int.from_bytes(unidades[i:i + 2], "little")
            for i in range(0, len(unidades), 2)
        ]
        eventos = []
        for c in codigos:
            eventos.append(_input_unicode(c, False))
            eventos.append(_input_unicode(c, True))
        return _enviar_inputs(eventos)
    except Exception:
        return False


def _tecla_control(vk: int) -> bool:
    """Pulsa y suelta una tecla física (Enter, Tab)."""
    try:
        return _enviar_inputs([_input_vk(vk, False), _input_vk(vk, True)])
    except Exception:
        return False


# --------------------------------------------------------------------------
# Normalización del texto que llega del modelo
# --------------------------------------------------------------------------

# El modelo devuelve tipografía "bonita" que en un campo de texto normal queda
# mal o directamente no se puede escribir. Se cambia por el equivalente plano.
_SUSTITUCIONES = {
    "\u2018": "'", "\u2019": "'",          # ' '  comillas simples curvas
    "\u201c": '"', "\u201d": '"',          # " "  comillas dobles curvas
    "\u201e": '"', "\u201a": "'",
    "\u2013": "-", "\u2014": "-",          # – —  guiones tipográficos
    "\u2212": "-",                          # −   signo menos
    "\u2026": "...",                        # …   puntos suspensivos
    "\u00a0": " ", "\u202f": " ",           #     espacios no separables
    "\u200b": "", "\u200c": "", "\u200d": "", "\ufeff": "",   # invisibles
    "\u2022": "- ",                         # •   viñeta
    "\t": "    ",
}


def normalizar(texto: str) -> str:
    """Deja el texto listo para escribirse en un campo de entrada.

    Qué arregla:
    - Tildes descompuestas: el modelo puede mandar 'a' + acento combinante en
      vez de 'á'. Visualmente son iguales, pero son dos caracteres y muchos
      campos de texto solo pintan el primero. NFC los une en uno.
    - Tipografía curva y espacios invisibles, que se copian mal o se ven como
      cuadros.
    - Saltos de línea de Windows y Mac, unificados a '\\n'.
    """
    if not texto:
        return ""
    texto = unicodedata.normalize("NFC", str(texto))
    texto = texto.replace("\r\n", "\n").replace("\r", "\n")
    for viejo, nuevo in _SUSTITUCIONES.items():
        texto = texto.replace(viejo, nuevo)
    return texto


def _pegar(texto: str) -> bool:
    """Mete el texto de golpe por el portapapeles. Instantáneo y literal.

    Se devuelve el contenido anterior al usuario: no se le puede robar lo que
    tenía copiado.
    """
    try:
        import pyperclip
    except ImportError:
        return False

    previo = None
    try:
        previo = pyperclip.paste()
    except Exception:
        pass

    try:
        pyperclip.copy(texto)
        time.sleep(0.12)
        # Si el sistema bloquea el portapapeles (otra app lo tiene abierto),
        # pegar insertaría el contenido viejo. Mejor fallar y teclear.
        try:
            if pyperclip.paste() != texto:
                return False
        except Exception:
            pass

        import pyautogui
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.18)
        return True
    except Exception:
        return False
    finally:
        if previo is not None:
            try:
                pyperclip.copy(previo)
            except Exception:
                pass


def campo_corto(max_largo: int = 200, c=None) -> bool:
    """¿El control (por defecto, el que tiene el foco) es un campo de una línea que se puede vaciar sin riesgo?

    Si no se puede comprobar, NO: un Ctrl+A en el cuerpo de un documento lo borra entero al escribir.
    """
    try:
        import re
        import uiautomation as auto
        if c is None:
            c = auto.GetFocusedControl()
        if c is None or c.ControlTypeName not in ("EditControl", "ComboBoxControl"):
            return False
        if re.search(r"document|edici|editing|content|cuerpo|body|mensaje|message", (c.Name or "").lower()):
            return False
        return len(c.GetValuePattern().Value or "") <= max_largo
    except Exception:
        return False


@contextmanager
def _estado_escribiendo(player):
    """Pone la barra en rojo con el rótulo 'Escribiendo' mientras se teclea.

    El usuario necesita verlo: VIERNES tiene el teclado tomado y si escribe encima
    el texto sale mezclado. El estado se suelta siempre al salir, incluso si la
    escritura falla, para que la barra no se quede congelada en rojo.

    Es reentrante a propósito. code_agent ya marca WRITING alrededor de toda la
    sesión de tecleado y por dentro se puede llamar aquí varias veces; si cada
    llamada soltara el estado al acabar, el rojo se apagaría en el primer
    fragmento y quedaría parpadeando. Solo el nivel más externo lo suelta.
    """
    global _PROFUNDIDAD
    avisado = False
    if player is not None:
        try:
            with _CANDADO:
                if _PROFUNDIDAD == 0:
                    player.set_state("WRITING")
                _PROFUNDIDAD += 1
            avisado = True
        except Exception:
            pass
    try:
        yield
    finally:
        if avisado:
            try:
                with _CANDADO:
                    _PROFUNDIDAD = max(0, _PROFUNDIDAD - 1)
                    ultimo = _PROFUNDIDAD == 0
                if ultimo:
                    player.set_state("WRITING_DONE")
            except Exception:
                pass


def escribir(texto: str, interval: float = INTERVALO_POR_DEFECTO,
             enter_como_salto: bool = True, permitir_pegado: bool = True,
             log=None, player=None) -> bool:
    """Escribe 'texto' en el campo que tenga el foco. Devuelve True si se pudo.

    Es el único punto por el que VIERNES debería teclear texto para humanos
    (mensajes, correos, documentos). Garantiza que lo que sale en pantalla es
    exactamente lo que se pidió escribir, tildes incluidas.

    - interval: pausa entre caracteres. No baja de INTERVALO_MINIMO porque los
      campos web pierden pulsaciones si se va más rápido.
    - enter_como_salto: si el texto trae saltos de línea, decide cómo se
      insertan. En un chat, un Enter suelto *envía* el mensaje y el resto se
      queda a medias; por eso se usa Shift+Enter, que hace salto sin enviar.
    - permitir_pegado: para textos largos, pega en vez de teclear.
    - player: la UI. Si se pasa, la barra se pone en rojo mientras se escribe.
    """
    texto = normalizar(texto)
    if not texto:
        return True

    if log:
        log(f"⌨ Escribiendo {len(texto)} caracteres.")

    with _estado_escribiendo(player):
        # Texto largo: teclearlo sería lentísimo y frágil. Se pega.
        if permitir_pegado and len(texto) >= UMBRAL_PEGADO and "\n" not in texto:
            if _pegar(texto):
                return True

        paso = max(float(interval or 0), INTERVALO_MINIMO)

        if _ES_WINDOWS:
            if _escribir_unicode(texto, paso, enter_como_salto):
                return True
            if log:
                log("⚠ SendInput no disponible; uso el portapapeles.")

        # Sin Windows o con SendInput roto: portapapeles, que también respeta
        # los caracteres especiales.
        if permitir_pegado and _pegar(texto):
            return True

        return _escribir_pyautogui(texto, paso, enter_como_salto, log)


def _escribir_unicode(texto: str, interval: float, enter_como_salto: bool) -> bool:
    """Camino bueno: carácter a carácter, cada uno tal cual es."""
    try:
        import pyautogui
    except ImportError:
        pyautogui = None

    try:
        from motor.entrada import revisar      # «para» u orden vencida: SendInput no pasa por pyautogui
    except Exception:
        revisar = lambda: None
    fallos = 0
    for ch in texto:
        revisar()
        if ch == "\n":
            if enter_como_salto and pyautogui is not None:
                # Shift+Enter: salto de línea sin enviar el mensaje.
                pyautogui.hotkey("shift", "enter")
            else:
                _tecla_control(_VK_RETURN)
            time.sleep(max(interval, 0.05))
            continue

        if not _caracter_unicode(ch):
            fallos += 1
            # Un fallo suelto puede ser una ventana que robó el foco. Varios
            # seguidos significan que SendInput no funciona aquí.
            if fallos >= 3:
                return False
        time.sleep(interval)
    return True


def _escribir_pyautogui(texto: str, interval: float, enter_como_salto: bool,
                        log=None) -> bool:
    """Último recurso. Aquí sí se pierden caracteres no-ASCII, así que se avisa."""
    try:
        import pyautogui
    except ImportError:
        return False

    try:
        from actions.keyboard_state import teclado_limpio
    except Exception:
        from contextlib import contextmanager

        @contextmanager
        def teclado_limpio(log=None):
            yield

    perdidos = sorted({c for c in texto if ord(c) > 127})
    if perdidos and log:
        log(f"⚠ Estos caracteres pueden no escribirse bien: {' '.join(perdidos)}")

    with teclado_limpio(log):
        for linea, resto in _por_lineas(texto):
            if linea:
                pyautogui.write(linea, interval=interval)
            if resto:
                if enter_como_salto:
                    pyautogui.hotkey("shift", "enter")
                else:
                    pyautogui.press("enter")
                time.sleep(0.05)
    return True


def _por_lineas(texto: str):
    """Parte el texto en (línea, hay_salto_después) para tratar los Enter."""
    partes = texto.split("\n")
    for i, parte in enumerate(partes):
        yield parte, i < len(partes) - 1
