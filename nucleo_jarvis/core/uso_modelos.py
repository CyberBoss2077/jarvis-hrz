"""uso_modelos.py — Cuántos tokens gasta cada proveedor, con qué modelo y en qué.

Se guarda por día en `uso_modelos.json` (carpeta de datos). Los costos en
dinero no se calculan: los precios cambian y cada cuenta tiene los suyos; se
muestran tokens y llamadas, que es lo que cobra cada proveedor.
"""
from __future__ import annotations

import atexit
import json
import threading
import time
from datetime import date, timedelta

_lock = threading.Lock()
_pendiente: dict[str, dict[str, list[int]]] = {}   # día -> "prov|modelo|tarea" -> [llamadas, entrada, salida]
_ultimo_guardado = 0.0
_GUARDAR_CADA_S = 20.0
_DIAS_GUARDADOS = 90


def _ruta():
    from config.paths import data_dir
    return data_dir() / "uso_modelos.json"


def _leer() -> dict:
    try:
        return json.loads(_ruta().read_text(encoding="utf-8"))
    except Exception:
        return {}


def _volcar() -> None:
    """Suma lo pendiente al archivo. Llamar con _lock tomado."""
    global _ultimo_guardado
    _ultimo_guardado = time.monotonic()
    if not _pendiente:
        return
    datos = _leer()
    for dia, filas in _pendiente.items():
        destino = datos.setdefault(dia, {})
        for clave, (n, ent, sal) in filas.items():
            v = destino.setdefault(clave, [0, 0, 0])
            v[0] += n; v[1] += ent; v[2] += sal
    _pendiente.clear()
    corte = (date.today() - timedelta(days=_DIAS_GUARDADOS)).isoformat()
    datos = {d: f for d, f in datos.items() if d >= corte}
    try:
        from core.archivos import escribir_atomico
        escribir_atomico(_ruta(), json.dumps(datos, ensure_ascii=False))
    except Exception as e:
        print(f"[USO] no pude guardar el uso: {e}")


def registrar(prov: str, modelo: str, tarea: str, entrada: int = 0, salida: int = 0, llamadas: int = 1) -> None:
    """Nunca lanza: medir el uso no puede romper una respuesta."""
    try:
        clave = f"{prov}|{modelo or '?'}|{tarea or 'otro'}"
        with _lock:
            v = _pendiente.setdefault(date.today().isoformat(), {}).setdefault(clave, [0, 0, 0])
            v[0] += int(llamadas); v[1] += int(entrada or 0); v[2] += int(salida or 0)
            if time.monotonic() - _ultimo_guardado > _GUARDAR_CADA_S:
                _volcar()
    except Exception as e:
        print(f"[USO] {e}")


def registrar_respuesta(prov: str, modelo: str, tarea: str, respuesta: dict) -> None:
    """Lee el bloque `usage` del formato OpenAI."""
    u = (respuesta or {}).get("usage") or {}
    registrar(prov, respuesta.get("model") or modelo, tarea,
              u.get("prompt_tokens") or u.get("input_tokens") or 0,
              u.get("completion_tokens") or u.get("output_tokens") or 0)


def resumen(dias: int = 30) -> dict:
    """Totales por proveedor y detalle por modelo y tarea en los últimos `dias`."""
    with _lock:
        _volcar()
        datos = _leer()
    hoy = date.today().isoformat()
    corte = (date.today() - timedelta(days=dias - 1)).isoformat()
    provs: dict[str, dict] = {}
    for dia, filas in datos.items():
        if dia < corte:
            continue
        for clave, (n, ent, sal) in filas.items():
            prov, modelo, tarea = (clave.split("|") + ["?", "?"])[:3]
            p = provs.setdefault(prov, {"proveedor": prov, "llamadas": 0, "entrada": 0, "salida": 0,
                                        "hoy": 0, "detalle": {}})
            p["llamadas"] += n; p["entrada"] += ent; p["salida"] += sal
            if dia == hoy:
                p["hoy"] += ent + sal
            d = p["detalle"].setdefault(f"{modelo}|{tarea}", {"modelo": modelo, "tarea": tarea,
                                                             "llamadas": 0, "tokens": 0})
            d["llamadas"] += n; d["tokens"] += ent + sal
    lista = []
    for p in provs.values():
        p["detalle"] = sorted(p["detalle"].values(), key=lambda d: -d["tokens"])
        lista.append(p)
    lista.sort(key=lambda p: -(p["entrada"] + p["salida"]))
    return {"dias": dias, "proveedores": lista}


def _al_salir() -> None:
    with _lock:
        _volcar()


atexit.register(_al_salir)
