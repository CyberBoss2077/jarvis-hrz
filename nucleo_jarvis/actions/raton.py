"""raton.py — VIERNES usa el ratón y el teclado a la vista, primero con lo que da Windows y gratis.

Orden de costo, del más barato al más caro:
  1. UI Automation: nombres y posiciones exactas de botones, campos y resultados que da la propia app.
  2. Teclado: Ctrl+L para la barra de direcciones, Win para el menú Inicio, Enter…
  3. Visión con la llave de Gemini (actions/visual_click.tarea_raton), solo si lo anterior no encuentra nada.

Cada acción devuelve lo que ve después (ventana activa y nombres de controles), así el modelo de voz encadena
el siguiente paso con nombres reales sin mandar capturas. Lo delicado (borrar, mandar, pagar, mover fuera de
la carpeta del usuario) no se hace sin `confirmado=true`, que el modelo solo manda si el usuario dijo que sí.
"""

from __future__ import annotations

import os
import re
import time
import unicodedata
from collections import deque

_TIPOS = {"ButtonControl", "EditControl", "ComboBoxControl", "ListItemControl", "MenuItemControl",
          "HyperlinkControl", "TabItemControl", "TreeItemControl", "CheckBoxControl", "RadioButtonControl",
          "SplitButtonControl", "DataItemControl", "DocumentControl"}
_NAVEGADORES = {"firefox", "chrome", "msedge", "brave", "opera", "vivaldi", "librewolf", "waterfox", "zen"}
_DELICADO = re.compile(r"borr|elimin|papelera|suprim|\bsupr\b|\bdelete|\benvi[ae]r?\b|\benvialo|\bmand(a|ar|alo)\b|\bsend\b"
                       r"|\bpag(a|ar|alo|o)\b|\bpay\b|\bcompr(a|ar|alo|ame)\b|\bbuy\b|transfer", re.I)
_MOVER = re.compile(r"\bmov|\bmueve|\bmove|\bcort(a|ar)\b", re.I)
_RUTA = re.compile(r"[a-zA-Z]:[\\/][^\"'«»,;]*")
_TECLAS = {"supr": "delete", "suprimir": "delete", "intro": "enter", "entrar": "enter", "escape": "esc",
           "retroceso": "backspace", "borrar": "backspace", "espacio": "space", "arriba": "up", "abajo": "down",
           "izquierda": "left", "derecha": "right", "control": "ctrl", "mayus": "shift", "mayús": "shift",
           "inicio": "home", "fin": "end", "windows": "win", "tabulador": "tab"}


def _normal(t: str) -> str:
    t = unicodedata.normalize("NFD", (t or "").lower())
    return " ".join("".join(c for c in t if unicodedata.category(c) != "Mn").split())


def necesita_permiso(texto: str) -> bool:
    """Borrar, mandar, pagar, comprar o mover a una ruta fuera de la carpeta del usuario."""
    t = _normal(texto)
    if _DELICADO.search(t):
        return True
    if _MOVER.search(t):
        casa = os.path.expanduser("~").lower().replace("/", "\\")
        return any(not r.lower().replace("/", "\\").startswith(casa) for r in _RUTA.findall(texto))
    return False


def _cursor():
    try:
        from ui.cursor_viernes import a_la_vista
        return a_la_vista()
    except Exception:
        from contextlib import nullcontext
        return nullcontext()


# ── Lo que hay en pantalla ──────────────────────────────────────────────────

def _ventana_activa():
    import uiautomation as auto
    c = auto.GetForegroundControl()
    try:
        return c.GetTopLevelControl() or c
    except Exception:
        return c


def _proceso(c) -> str:
    try:
        import psutil
        return psutil.Process(c.ProcessId).name().lower().removesuffix(".exe")
    except Exception:
        return ""


def _visibles(raiz, limite: int = 3000, segundos: float = 2.5, web: bool = True) -> list:
    """Controles con nombre y en pantalla, a lo ancho (lo de arriba del árbol primero) y con tope de tiempo.

    web=False no baja al contenido de las páginas (DocumentControl): es enorme y lento de recorrer.
    """
    out, cola, n, fin = [], deque([raiz]), 0, time.monotonic() + segundos
    while cola and n < limite and time.monotonic() < fin:
        try:
            hijos = cola.popleft().GetChildren()
        except Exception:
            continue
        for h in hijos:
            n += 1
            if web or h.ControlTypeName != "DocumentControl":
                cola.append(h)
            try:
                r = h.BoundingRectangle
                if h.ControlTypeName in _TIPOS and h.Name and r.width() > 0 and r.height() > 0:
                    out.append(h)
            except Exception:
                pass
    return out


def _puntaje(nombre: str, q: str) -> float:
    n = _normal(nombre)
    if not n or not q:
        return 0
    if n == q:
        return 100
    if n.startswith(q):
        return 80
    if q in n:
        return 60
    if q.replace(" ", "") in n.replace(" ", ""):      # «fire fox» → «Firefox»
        return 50
    from collections import Counter
    return 40 if not Counter(q.split()) - Counter(n.split()) else 0   # todas las palabras (y repetidas), en otro orden


def _buscar(raiz, objetivo: str):
    q = _normal(objetivo)
    mejor, mejor_p = None, 0
    for c in _visibles(raiz):
        p = _puntaje(c.Name, q)
        if p > mejor_p or (p == mejor_p and p and len(c.Name) < len(mejor.Name)):
            mejor, mejor_p = c, p
    return mejor


def _gemelos(raiz, objetivo: str) -> list:
    """Controles con el mismo nombre que el mejor (p.ej. dos «Nuevo»), de arriba a abajo y de izquierda a derecha."""
    c = _buscar(raiz, objetivo)
    if c is None:
        return []
    n = _normal(c.Name)
    out = [h for h in _visibles(raiz) if _normal(h.Name) == n]
    out.sort(key=lambda h: (h.BoundingRectangle.top // 20, h.BoundingRectangle.left))
    return out or [c]


def _donde(c) -> str:
    """«arriba a la izquierda», etc., respecto a la pantalla, para preguntarle al usuario cuál."""
    import ctypes
    r, u = c.BoundingRectangle, ctypes.windll.user32
    x, y = (r.left + r.width() // 2) / u.GetSystemMetrics(0), (r.top + r.height() // 2) / u.GetSystemMetrics(1)
    v = "arriba" if y < 0.34 else "abajo" if y > 0.66 else "al centro"
    h = "a la izquierda" if x < 0.34 else "a la derecha" if x > 0.66 else "en medio"
    return f"{v} {h}"


def que_hay() -> str:
    """Ventana activa y nombres de sus controles, para que el modelo elija el siguiente paso con nombres reales."""
    try:
        v = _ventana_activa()
        vistos, nombres = set(), []
        for c in _visibles(v, segundos=0.8, web=False):
            n = " ".join(c.Name.split())[:60]
            if any(ch.isalnum() for ch in n) and n.lower() not in vistos:     # sin íconos sueltos (glifos sin letras)
                vistos.add(n.lower())
                nombres.append(n)
            if len(nombres) >= 40:
                break
        return f"Ventana activa: «{v.Name}» ({_proceso(v)}). Controles a la vista: " + " | ".join(nombres)
    except Exception as e:
        return f"(no pude leer la pantalla: {type(e).__name__})"


# ── Ratón y teclado a la vista ──────────────────────────────────────────────

def _mover_y(x: int, y: int, accion: str = "clic") -> None:
    import pyautogui
    sw, sh = pyautogui.size()
    x, y = max(1, min(int(x), sw - 2)), max(1, min(int(y), sh - 2))   # nunca en la esquina: dispara el FailSafe
    pyautogui.moveTo(x, y, duration=0.3, tween=pyautogui.easeInOutQuad)
    {"clic": pyautogui.click, "doble_clic": pyautogui.doubleClick, "clic_derecho": pyautogui.rightClick}[accion]()


def clic_en(control, accion: str = "clic") -> None:
    r = control.BoundingRectangle
    if r.width() <= 0 or r.height() <= 0:
        raise RuntimeError(f"«{control.Name}» no está en pantalla")
    _mover_y(r.left + r.width() // 2, r.top + r.height() // 2, accion)


def tecla(combo: str) -> str:
    import pyautogui
    partes = [_TECLAS.get(p.strip().lower(), p.strip().lower()) for p in re.split(r"[+ ]+", combo) if p.strip()]
    if not partes:
        raise ValueError("falta la tecla")
    if "delete" in partes and "shift" in partes:
        raise ValueError("Shift+Supr borra sin pasar por la papelera; no lo uso")
    pyautogui.hotkey(*partes)
    return "+".join(partes)


def escribir(texto: str) -> None:
    try:
        from actions.text_input import escribir as _esc
        _esc(texto)
    except Exception:
        import pyautogui
        pyautogui.write(texto, interval=0.03)


def abrir_app(nombre: str, espera: float = 12.0) -> tuple[bool, str]:
    """Como una persona: tecla Windows, escribe el nombre y da clic en la app que Windows encontró.

    Si Windows no encuentra ninguna APP con ese nombre, cierra el menú: Enter abriría una búsqueda web en Edge.
    """
    import pyautogui
    import uiautomation as auto
    q = _normal(nombre)
    if not q:
        return False, "falta el nombre de la app"
    def _apps_del_menu():
        out = []
        for c in _visibles(_ventana_activa(), segundos=1.0):
            n = _normal(c.Name)
            if c.ControlTypeName == "ListItemControl" and (", aplicacion" in n or ", app," in n):
                titulo = n.split(",")[0].strip()
                p = max(_puntaje(titulo, q), 45 if titulo.replace(" ", "") in q.replace(" ", "") else 0)
                if p:
                    out.append((p, c))
        return out

    with _cursor():
        pyautogui.press("win")
        fin = time.monotonic() + 2.0                        # en vez de esperas fijas: en cuanto el menú está al frente
        while time.monotonic() < fin:
            try:
                if _proceso(auto.GetForegroundControl()) in ("searchhost", "startmenuexperiencehost"):
                    break
            except Exception:                               # COMError mientras el menú se está abriendo
                pass
            time.sleep(0.1)
        escribir(nombre)
        candidatos, fin = [], time.monotonic() + 3.0        # y en cuanto Windows muestra la app
        while not candidatos and time.monotonic() < fin:
            time.sleep(0.25)
            try:
                candidatos = _apps_del_menu()
            except Exception:
                pass
        if candidatos:                                      # la lista se reacomoda mientras Windows termina de buscar
            time.sleep(0.35)
            try:
                candidatos = _apps_del_menu() or candidatos
            except Exception:
                pass
        if not candidatos:
            pyautogui.press("esc")
            return False, f"Windows no encontró ninguna app que se llame «{nombre}»"
        candidatos.sort(key=lambda pc: -pc[0])
        app = candidatos[0][1]
        titulo = app.Name.split(",")[0].strip()
        clic_en(app)
        fin = time.monotonic() + espera
        t = _normal(titulo)
        while time.monotonic() < fin:                       # que aparezca SU ventana al frente (no la que quedó atrás)
            time.sleep(0.4)
            try:
                v = auto.GetForegroundControl()
                pr = _proceso(v)
                es_ella = t in _normal(v.Name) or t.replace(" ", "") in pr or (len(pr) > 3 and pr in t.replace(" ", ""))
                if es_ella and pr not in ("searchhost", "startmenuexperiencehost"):
                    return True, f"abrí {titulo} desde el menú Inicio"
            except Exception:
                pass
        return True, f"di clic en {titulo} en el menú Inicio; su ventana todavía no sale al frente"


def _foco_texto():
    try:
        import uiautomation as auto
        c = auto.GetFocusedControl()
        return c if c and c.ControlTypeName in ("EditControl", "ComboBoxControl", "DocumentControl") else None
    except Exception:
        return None


def _quedo(texto: str) -> bool:
    """¿El campo con el foco tiene el texto? Si el campo no deja leerse, se da por bueno."""
    c = _foco_texto()
    if c is None:
        return False
    try:
        return _normal(texto)[:20] in _normal(c.GetValuePattern().Value)
    except Exception:
        return True


# ── Entrada de la herramienta ───────────────────────────────────────────────

_FALTA = ("[FALTA CONFIRMAR] Esto borra, manda, paga o mueve algo fuera de la carpeta del usuario. Pregúntale por voz "
          "qué vas a hacer exactamente y si está seguro; si dice que sí, vuelve a llamar con confirmado=true.")

def ejecutar(args: dict, log=None, cancelado=None) -> str:
    """Una acción (abrir | clic | doble_clic | clic_derecho | escribir | tecla | zoom | desplazar | tarea), o
    varias seguidas en `pasos`: cada llamada al modelo de voz cuesta segundos, así que se encadenan aquí."""
    pasos = args.get("pasos") or [args]
    if not isinstance(pasos, list):
        return "[ERROR] «pasos» debe ser una lista."
    hechas = []
    for i, paso in enumerate(pasos):
        if cancelado is not None and cancelado.is_set():
            return f"Me detuviste. Hecho antes: {'; '.join(hechas) or 'nada'}."
        paso = dict(paso or {})
        paso.setdefault("confirmado", args.get("confirmado"))
        ok, nota = _uno(paso, log, cancelado)
        if nota == _FALTA or nota.startswith("[ELEGIR]"):     # no es un fallo: falta que el usuario decida
            return (f"Hecho antes: {'; '.join(hechas)}. " if hechas else "") + nota
        if not ok:
            pedido = f"{paso.get('accion')}: {paso.get('objetivo') or paso.get('tarea')}"
            _avisar_fallo(pedido, nota)
            return (f"[NO PUDE] paso {i + 1} ({pedido}): {nota}. Hecho antes: {'; '.join(hechas) or 'nada'}. "
                    f"{que_hay()}. Dile al usuario en una frase qué falló; no digas que quedó hecho.")
        hechas.append(nota)
        time.sleep(0.35 if i < len(pasos) - 1 else 0.3)     # que la app reaccione antes del siguiente paso
    return f"Hecho: {'; '.join(hechas)}. {que_hay()}"


def _uno(args: dict, log, cancelado) -> tuple[bool, str]:
    accion = str(args.get("accion") or "tarea").strip().lower()
    objetivo = str(args.get("objetivo") or args.get("tarea") or "").strip()
    en = str(args.get("en") or "").strip()
    if not objetivo:
        return False, "falta el objetivo"
    revisar = en if accion == "escribir" else f"{objetivo} {en}"     # escribir texto no borra ni manda nada
    if necesita_permiso(revisar) and not args.get("confirmado"):
        return False, _FALTA
    try:
        return _hacer(accion, objetivo, en, args, log, cancelado)
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


# Niveles de zoom de cada navegador: Ctrl+0 deja 100 % y cada Ctrl+- / Ctrl++ salta al siguiente.
_ZOOM_FIREFOX = [30, 50, 67, 80, 90, 100, 110, 120, 133, 150, 170, 200, 240, 300, 400, 500]
_ZOOM_CHROMIUM = [25, 33, 50, 67, 75, 80, 90, 100, 110, 125, 150, 175, 200, 250, 300, 400, 500]


def zoom(objetivo: str) -> str:
    import pyautogui
    t = _normal(objetivo)
    m = re.search(r"\d+", t)
    if not m:
        if re.search(r"normal|restable|100|original", t):
            pyautogui.hotkey("ctrl", "0")
            return "zoom normal (100 %)"
        menos = bool(re.search(r"menos|reduc|alej|achic|baj|chiqu", t))     # «reduce más» también es menos
        if not menos and not re.search(r"mas|aument|acerc|agrand|sub", t):
            raise ValueError("di un porcentaje, «más», «menos» o «normal»")
        veces = 1 + len(re.findall(r"\bmucho\b", t))
        for _ in range(veces):
            pyautogui.hotkey("ctrl", "-" if menos else "+")
        return f"zoom {'menos' if menos else 'más'} ({veces} paso{'s' if veces > 1 else ''})"
    pedido = int(m.group(0))
    niveles = _ZOOM_FIREFOX if _proceso(_ventana_activa()) in ("firefox", "librewolf", "waterfox", "zen") else _ZOOM_CHROMIUM
    nivel = min(niveles, key=lambda z: abs(z - pedido))
    pasos = niveles.index(nivel) - niveles.index(100)
    pyautogui.hotkey("ctrl", "0")
    for _ in range(abs(pasos)):
        pyautogui.hotkey("ctrl", "+" if pasos > 0 else "-")
    return f"zoom al {nivel} %"


def desplazar(objetivo: str) -> str:
    import pyautogui
    t = _normal(objetivo)
    if re.search(r"inicio|principio|arriba del todo|hasta arriba", t):
        pyautogui.hotkey("ctrl", "home")
        return "fui al inicio"
    if re.search(r"final|fin\b|hasta abajo|abajo del todo", t):
        pyautogui.hotkey("ctrl", "end")
        return "fui al final"
    m = re.search(r"\d+", t)
    n = min(int(m.group(0)) if m else 1, 20)
    arriba = bool(re.search(r"arriba|sub", t))
    pyautogui.scroll((1 if arriba else -1) * 600 * n)      # 600 = unas 5 muescas de la rueda
    return f"desplacé {'arriba' if arriba else 'abajo'}" + (f" x{n}" if n > 1 else "")


def _hacer(accion, objetivo, en, args, log, cancelado) -> tuple[bool, str]:
    if accion == "abrir":
        return abrir_app(objetivo)
    if accion == "tecla":
        combo = tecla(objetivo)
        return True, f"pulsé {combo}"
    if accion == "zoom":
        return True, zoom(objetivo)
    if accion == "desplazar":
        return True, desplazar(objetivo)
    if accion == "escribir":
        with _cursor():
            if en:
                v = _ventana_activa()
                if _proceso(v) in _NAVEGADORES and re.search(r"direcci|url|address|barra|buscador del nav", _normal(en)):
                    # Ctrl+L es la ruta más directa, pero un navegador recién abierto la ignora: insistir hasta que
                    # el foco esté en un campo, y comprobar que el texto quedó.
                    for _ in range(2):
                        fin = time.monotonic() + 4.0
                        tecla("ctrl+l")
                        while _foco_texto() is None and time.monotonic() < fin:
                            time.sleep(0.25)
                            tecla("ctrl+l")
                        escribir(objetivo)
                        time.sleep(0.15)
                        if _quedo(objetivo):
                            return True, f"escribí «{objetivo}» en {en}"
                    return False, f"escribí «{objetivo}» pero no quedó en la barra de direcciones"
                else:
                    c = _buscar(v, en)
                    if c is None:
                        return False, f"no encontré «{en}» en la ventana activa"
                    clic_en(c)
                    from actions.text_input import campo_corto
                    if campo_corto(c=c):     # campo de una línea (Fuente, Tamaño…): si el foco se fue, la 1.ª tecla caía en el doc («omic Sans MS»)
                        time.sleep(0.25)
                        if not campo_corto():
                            return False, f"no escribí: el foco no quedó en «{en}» (menú cerrado u otra ventana)"
                time.sleep(0.15)
            if args.get("reemplazar"):
                from actions.text_input import campo_corto, _pegar
                time.sleep(0.25)         # Docs abre su desplegable tarde: sin esto se comía las primeras letras («orgia»)
                if not campo_corto():    # Ctrl+A fuera de un campo de una línea selecciona TODO el documento
                    return False, f"no reemplacé: el foco no quedó en un campo de una línea{f' ({en})' if en else ''}"
                tecla("ctrl+a")          # campos con valor (tamaño de fuente «11» → «10», no «1110»)
                if not _pegar(objetivo):  # de golpe: teclear letra a letra perdía caracteres en Docs
                    escribir(objetivo)
                time.sleep(0.15)
                if not _quedo(objetivo):
                    return False, f"escribí «{objetivo}» pero el campo no lo muestra; revisa antes de seguir"
                return True, f"puse «{objetivo}»" + (f" en {en}" if en else "")
            escribir(objetivo)
        return True, f"escribí «{objetivo}»" + (f" en {en}" if en else "")
    if accion in ("clic", "doble_clic", "clic_derecho"):
        gem = _gemelos(_ventana_activa(), objetivo)
        cual = args.get("cual")
        if len(gem) > 1 and not cual:     # no pulsar uno al azar: que el usuario diga cuál
            lista = "; ".join(f"{i}) {_donde(g)}" for i, g in enumerate(gem[:6], 1))
            return False, (f"[ELEGIR] hay {len(gem)} controles «{gem[0].Name}»: {lista}. Pregúntale al usuario cuál y "
                           f"vuelve a llamar con cual=<número>.")
        c = gem[min(max(int(cual or 1), 1), len(gem)) - 1] if gem else None
        if c is not None:
            if necesita_permiso(c.Name) and not args.get("confirmado"):
                return False, _FALTA
            with _cursor():
                clic_en(c, accion)
            return True, f"{accion.replace('_', ' ')} en «{c.Name}»"
        return _con_vision(f"Da {accion.replace('_', ' ')} en «{objetivo}» y luego responde 'listo'.", 3, log, cancelado)
    # accion == "tarea" (o cualquier otra): que la visión decida paso a paso, el último respaldo
    return _con_vision(objetivo, 12, log, cancelado)


def _con_vision(objetivo: str, pasos: int, log, cancelado) -> tuple[bool, str]:
    from actions import visual_click as vc
    al_fallar, vc.AL_FALLAR = vc.AL_FALLAR, None           # el fallo lo guarda ejecutar(), una sola vez
    try:
        ok, resumen, hechos = vc.tarea_raton(objetivo, pasos_max=pasos, log=log, cancelado=cancelado, limite_s=75.0)
    finally:
        vc.AL_FALLAR = al_fallar
    pasos_txt = "; ".join(hechos[-5:])
    return ok, f"{resumen} (mirando la pantalla: {pasos_txt or 'sin pasos'})"


def _avisar_fallo(pedido: str, nota: str) -> None:
    try:
        from actions import visual_click as vc
        if vc.AL_FALLAR:
            vc.AL_FALLAR(pedido, nota, [])
    except Exception:
        pass


if __name__ == "__main__":      # autoprueba: python -m actions.raton (desde nucleo_jarvis)
    casa = os.path.expanduser("~")
    for t in ("borra foto.jpg", "Eliminar", "Enviar", "pagar la luz", "Comprar ahora", "supr", "mueve x a D:\\Respaldo"):
        assert necesita_permiso(t), t
    for t in ("Firefox", "Buscar", "comprobar ortografía", "página principal", f"mueve x a {casa}\\Documentos",
              "mueve foto.jpg a Descargas", "barra de direcciones"):
        assert not necesita_permiso(t), t
    assert _puntaje("Firefox", "fire fox") and _puntaje("Reproducir José José", "jose jose") == 60
    assert not _puntaje("José Luis Perales", "jose jose")
    print("ok")
