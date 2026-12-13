"""motor/pestanas.py — las pestañas de los navegadores (Chrome, Edge, Brave, Opera, Vivaldi, Firefox).

Antes VIERNES solo conocía el TÍTULO de la ventana del navegador (= la pestaña activa) y para cambiar o cerrar
pestañas mandaba atajos de teclado a ciegas a la primera ventana que encontraba. Aquí se leen de verdad con
UI Automation (la misma vía que usan los lectores de pantalla): cada pestaña es un `TabItemControl` con su nombre
y si está seleccionada. Así la visión sabe qué hay abierto y la herramienta `pestanas` cambia o cierra la pestaña
exacta, comprobando antes que la ventana correcta está delante.

No hace falta abrir el navegador con depuración remota ni instalar extensiones.
"""
from __future__ import annotations

import re
import time
import unicodedata

NAVEGADORES = {"chrome", "msedge", "brave", "opera", "vivaldi", "firefox", "arc", "chromium", "browser"}
_MAX_NODOS = 3000          # tope de elementos revisados por ventana (la página web NO se recorre)
_MAX_PROF = 14


def es_navegador(app: str) -> bool:
    return (app or "").lower().removesuffix(".exe") in NAVEGADORES


def _norm(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", (s or "").lower()) if unicodedata.category(c) != "Mn")


def _tabs_de(ventana) -> list:
    """TabItemControl de la tira de pestañas. No baja al contenido web (DocumentControl): es enorme y lento."""
    import uiautomation as auto
    encontrados, cola, vistos = [], [(ventana, 0)], 0
    while cola and vistos < _MAX_NODOS:
        c, prof = cola.pop(0)
        vistos += 1
        try:
            hijos = c.GetChildren()
        except Exception:
            continue
        for h in hijos:
            try:
                tipo = h.ControlType
            except Exception:
                continue
            if tipo == auto.ControlType.TabItemControl:
                encontrados.append(h)
            elif tipo != auto.ControlType.DocumentControl and prof < _MAX_PROF:
                cola.append((h, prof + 1))
    return encontrados


_RE_MEMORIA = re.compile(r"^(uso de memoria de|memory usage\s*[-–]|memory usage of)\s+", re.I)
_RE_MB = re.compile(r":\s*[\d.,]+\s*(kb|mb|gb)\s*$", re.I)
_RE_AUDIO = re.compile(r"\s*[-–]\s*(reproduciendo audio|audio playing|audio is playing|pestaña silenciada|tab muted|"
                       r"sonido silenciado|grabando|usando la cámara|using camera|recording)\s*$", re.I)


def limpiar(nombre: str) -> str:
    """Nombre de la pestaña tal como lo ve el usuario (Chromium añade «Uso de memoria de …: 718 MB» y avisos)."""
    n = _RE_MB.sub("", _RE_MEMORIA.sub("", (nombre or "").strip()))
    return _RE_AUDIO.sub("", n).strip()


def _seleccionada(tab) -> bool:
    try:
        return bool(tab.GetSelectionItemPattern().IsSelected)
    except Exception:
        return False


def listar_pestanas(hwnd: int) -> list[dict]:
    """[{n, nombre, activa}] de la ventana del navegador `hwnd` (n empieza en 1, de izquierda a derecha)."""
    try:
        import uiautomation as auto
    except ImportError:
        return []
    with auto.UIAutomationInitializerInThread(debug=False):
        try:
            w = auto.ControlFromHandle(hwnd)
            if w is None:
                return []
            tabs = _tabs_de(w)
            out = []
            for i, t in enumerate(tabs, 1):
                crudo = (t.Name or "").strip()
                if crudo:
                    out.append({"n": i, "nombre": limpiar(crudo)[:120], "crudo": crudo, "activa": _seleccionada(t)})
            return out
        except Exception:
            return []


def _navegadores(nombre: str = "") -> list[dict]:
    """Ventanas de navegador abiertas (la activa primero). `nombre` filtra por programa: «chrome», «edge»…"""
    from .vision import listar_ventanas
    q = _norm(nombre).replace("google", "").replace("microsoft", "").strip()
    alias = {"edge": "msedge"}
    q = alias.get(q, q)
    vs = [v for v in listar_ventanas() if es_navegador(v.get("app", ""))]
    if q:
        vs = [v for v in vs if q in _norm(v.get("app", "")) or q in _norm(v.get("titulo", ""))] or vs
    return vs


def _elegir(tabs: list, pestana: str):
    """Pestaña pedida: número («3», «la última»), o texto que coincida con su nombre («gmail», «el de youtube»)."""
    p = _norm(str(pestana or "")).strip()
    if not p:
        return None
    if p in ("ultima", "la ultima", "final"):
        return tabs[-1] if tabs else None
    if p in ("primera", "la primera"):
        return tabs[0] if tabs else None
    num = "".join(ch for ch in p if ch.isdigit())
    if num and len(num) == len(p.replace(" ", "")):
        k = int(num)
        return tabs[k - 1] if 1 <= k <= len(tabs) else None
    palabras = [w for w in p.replace("pestana", " ").split() if len(w) > 1 and w not in
                ("la", "el", "de", "del", "en", "que", "una", "un", "los", "las", "con")]
    mejor, puntos = None, 0.0
    for t in tabs:
        heno = _norm(t["nombre"])
        s = sum(1 for w in palabras if w in heno) / max(1, len(palabras))
        if p in heno:
            s += 1
        if s > puntos:
            mejor, puntos = t, s
    return mejor if puntos >= 0.5 else None


def _traer(hwnd: int) -> bool:
    """Pone delante la ventana del navegador y comprueba que de verdad quedó delante."""
    import ctypes
    u = ctypes.windll.user32
    if u.IsIconic(hwnd):
        u.ShowWindow(hwnd, 9)                               # SW_RESTORE
    for _ in range(3):
        if u.GetForegroundWindow() == hwnd:
            return True
        # Truco estándar: un Alt «vacío» permite a este proceso cambiar el primer plano.
        u.keybd_event(0x12, 0, 0, 0)
        u.keybd_event(0x12, 0, 2, 0)
        u.SetForegroundWindow(hwnd)
        time.sleep(0.15)
    return u.GetForegroundWindow() == hwnd


def _texto_lista(v: dict, tabs: list) -> str:
    return (f"{v.get('app')} («{v['titulo'][:60]}»): " +
            "; ".join(f"{t['n']}) {t['nombre'][:70]}" + (" [ACTIVA]" if t["activa"] else "") for t in tabs[:25]))


def herramienta(args: dict) -> str:
    """listar | cambiar | cerrar. `pestana`: número o texto. `navegador`: chrome, edge, brave…"""
    try:
        import uiautomation as auto
    except ImportError:
        return "[ERROR] Falta el paquete «uiautomation» (pip install uiautomation)."
    accion = _norm(str(args.get("accion") or "listar")).strip()
    pestana = str(args.get("pestana") or "").strip()
    vs = _navegadores(str(args.get("navegador") or ""))
    if not vs:
        return "No hay ningún navegador abierto."
    listas = [(v, listar_pestanas(v["hwnd"])) for v in vs[:4]]
    listas = [(v, t) for v, t in listas if t]
    if not listas:
        return ("No pude leer las pestañas (el navegador no las expone). Ventanas: " +
                "; ".join(f"«{v['titulo'][:60]}» ({v['app']})" for v in vs[:6]))
    if accion in ("listar", "lista", "ver", "cuales"):
        return "Pestañas abiertas — " + " | ".join(_texto_lista(v, t) for v, t in listas) + \
            ". Dile al usuario lo relevante en una o dos frases, sin leer la lista entera."
    if accion not in ("cambiar", "ir", "abrir", "mostrar", "cerrar", "quitar"):
        return "Acción no reconocida. Usa: listar, cambiar o cerrar."
    # La pestaña pedida (o la activa, si solo dijo «cierra esta pestaña»).
    objetivo = None
    for v, tabs in listas:
        t = _elegir(tabs, pestana) if pestana else next((x for x in tabs if x["activa"]), None)
        if t:
            objetivo = (v, t)
            break
    if objetivo is None:
        return (f"No encuentro una pestaña que coincida con «{pestana}». Abiertas: " +
                " | ".join(_texto_lista(v, t) for v, t in listas) + ". Pregúntale cuál.")
    v, t = objetivo
    with auto.UIAutomationInitializerInThread(debug=False):
        w = auto.ControlFromHandle(v["hwnd"])
        tabs = _tabs_de(w) if w is not None else []
        # Misma pestaña: por su nombre y, si se repite, por su posición.
        ctrl = next((c for k, c in enumerate(tabs, 1) if (c.Name or "").strip() == t["crudo"] and k == t["n"]), None) \
            or next((c for c in tabs if (c.Name or "").strip() == t["crudo"]), None)
        if ctrl is None:
            return "La pestaña cambió mientras la buscaba. Vuelve a intentarlo."
        if not _traer(v["hwnd"]):
            return "No pude poner delante el navegador (Windows no lo dejó). Pídele que haga clic en él una vez."
        try:
            ctrl.GetSelectionItemPattern().Select()
        except Exception:
            try:
                ctrl.Click(simulateMove=False)
            except Exception as e:
                return f"[ERROR] No pude seleccionar la pestaña: {e}"
        time.sleep(0.25)
        if accion in ("cerrar", "quitar"):
            import ctypes
            if ctypes.windll.user32.GetForegroundWindow() != v["hwnd"]:
                return "No cerré nada: el navegador dejó de estar delante. Vuelve a intentarlo."
            auto.SendKeys("{Ctrl}w", waitTime=0.1)
            return f"Cerré la pestaña «{t['nombre'][:70]}». Confírmalo en una frase corta."
    return f"Listo: ahora está delante la pestaña «{t['nombre'][:70]}» ({v.get('app')}). Confírmalo en una frase corta."


DECLARACION = {
    "name": "pestanas",
    "description": (
        "Pestañas de los navegadores del PC (Chrome, Edge, Brave, Opera, Firefox): leer cuáles hay abiertas, "
        "cambiar a una o cerrarla. Usar cuando diga 'qué pestañas tengo', 've a la pestaña de Gmail', "
        "'cambia a YouTube', 'cierra la pestaña de Facebook', 'cierra esta pestaña', 'pásate a la tercera pestaña'. "
        "Lee las pestañas de verdad (no adivina): prefiérela a atajos de teclado."),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "accion": {"type": "STRING", "description": "listar | cambiar | cerrar"},
            "pestana": {"type": "STRING", "description": "Cuál: texto de su título ('gmail', 'youtube', 'factura') o "
                                                         "su número ('3', 'la última'). Vacío al cerrar = la activa."},
            "navegador": {"type": "STRING", "description": "Opcional: chrome, edge, brave, opera, firefox."},
        },
        "required": ["accion"],
    },
}
