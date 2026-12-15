"""motor/verificar.py — comprueba en Windows que una acción pasó de verdad antes de que VIERNES diga «hecho».

Estados: PENDING -> RUNNING -> SUCCESS | FAILED | CANCELLED | TIMEOUT (UNVERIFIED: sin comprobador para esa herramienta).
Solo LEE el estado de Windows (ventanas, procesos); las acciones en sí siguen en actions/* sin cambios.
"""
from __future__ import annotations

import ctypes
import time

_U = ctypes.windll.user32


def estado_de(resultado: str) -> str:
    s = str(resultado or "").lstrip()
    if s.startswith("[ERROR]"):
        return "TIMEOUT" if "tardó demasiado" in s else "FAILED"
    if s.startswith(("[OCUPADO]", "[NO EJECUTADO]", "[PLAN]", "[CANCELADO]")):
        return "CANCELLED"
    return "UNVERIFIED"


def _al_frente(hwnd: int) -> bool:
    if _U.GetForegroundWindow() == hwnd:
        return True
    from actions.app_control import _bring_to_front
    _bring_to_front(hwnd)
    if _U.GetForegroundWindow() != hwnd:      # Windows bloquea el foco: minimizar y restaurar sí lo cede
        _U.ShowWindow(hwnd, 6)
        _U.ShowWindow(hwnd, 9)
        _U.SetForegroundWindow(hwnd)
        time.sleep(0.2)
    return _U.GetForegroundWindow() == hwnd


def _ventana(app: str) -> int:
    from actions.open_app import _normalize, _ALIASES, _ventana_de
    from actions.app_control import _find_hwnds_for
    n = _normalize(app)
    h = _ventana_de(n, _ALIASES.get(n, n))
    if h:
        return h
    # Por título: carpetas (el Explorador titula la ventana con su nombre) y apps empaquetadas.
    return next((w for w, t in _find_hwnds_for(app) if "viernes" not in t.lower()), 0)


def _abrir(args: dict, resultado: str, espera_s: float = 8.0) -> tuple[str, str]:
    app = str(args.get("app_name") or "").strip()
    if not app:
        return "FAILED", "no se indicó qué abrir"
    if resultado.lstrip().startswith(("No ", "Falta")):    # open_app ya avisó que no pudo: no hay que esperar
        return "FAILED", resultado.strip()[:120]
    fin = time.monotonic() + espera_s
    while True:
        h = _ventana(app)
        if h or time.monotonic() > fin:
            break
        time.sleep(0.4)
    if not h:
        return "FAILED", f"no apareció ninguna ventana de «{app}» en {espera_s:.0f} s"
    if _al_frente(h):
        return "SUCCESS", ""
    return "SUCCESS", "la ventana está abierta pero Windows no la dejó pasar al frente"


def _cerrar(args: dict, resultado: str) -> tuple[str, str]:
    from actions.app_control import _resolve_target, _is_running_by_name
    if "no está abierta" in resultado:
        return "SUCCESS", ""
    app = str(args.get("app_name") or "")
    _n, exe = _resolve_target(app)
    if exe and _is_running_by_name(exe):
        return "FAILED", f"«{app}» sigue en ejecución"
    return "SUCCESS", ""


def verificar(nombre: str, args: dict, resultado: str) -> tuple[str, str]:
    """(estado, motivo). Corre en un hilo: puede esperar unos segundos a que aparezca la ventana."""
    est = estado_de(resultado)
    if est != "UNVERIFIED":
        return est, ""
    try:
        if nombre == "open_app":
            return _abrir(args, resultado)
        if nombre == "app_control" and str(args.get("action", "")).lower() in ("close", "quit", "exit", "kill"):
            return _cerrar(args, resultado)
    except Exception as e:                     # un comprobador roto no debe tumbar la respuesta
        return "UNVERIFIED", f"no pude comprobarlo ({type(e).__name__})"
    return "UNVERIFIED", ""


def texto(estado: str, motivo: str, resultado: str) -> str:
    """Lo que recibe el modelo: con un fallo comprobado no puede decir «hecho»."""
    if estado == "FAILED" and not str(resultado).lstrip().startswith("[ERROR]"):
        return (f"[ERROR] [VERIFICADO: FALLÓ] {motivo}. La herramienta dijo «{str(resultado)[:150]}», pero no ocurrió. "
                "NO digas que está hecho: dile al usuario qué falló.")
    if estado == "SUCCESS" and motivo:
        return f"{resultado}\n[VERIFICADO: {motivo}]"
    if estado == "SUCCESS":
        return f"{resultado}\n[VERIFICADO]"
    return resultado


if __name__ == "__main__":
    assert estado_de("[ERROR] x tardó demasiado y se canceló") == "TIMEOUT"
    assert estado_de("[ERROR] x falló") == "FAILED" and estado_de("[OCUPADO] …") == "CANCELLED"
    assert verificar("weather_report", {}, "Soleado") == ("UNVERIFIED", "")
    assert texto("FAILED", "no apareció", "Abriendo x.").startswith("[ERROR] [VERIFICADO: FALLÓ]")
    print("verificar ok")
