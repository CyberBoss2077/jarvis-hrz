"""Métricas locales de la voz de VIERNES (Fase 0: solo medir, no cambia nada).

Guarda un evento por línea en `datos/metricas_voz.jsonl` (JSON Lines) para poder
responder con NÚMEROS a «¿tarda?», «¿se pega?», «¿se le puede interrumpir?».
Nada sale del equipo (constitución: cero telemetría externa) y no se inventa
ningún valor: lo que no se pudo medir se guarda como null.

Eventos:
  primer_audio   seg = de la última palabra transcrita del usuario al primer audio (M1)
  cuelgue        tipo = sin_respuesta_3s | timeout_8s                               (M2)
  barge_local    el detector local creyó oír al usuario encima
  barge_confirmado seg = del detector local a la confirmación del servidor          (M3)
  barge_falso    el servidor no confirmó: era eco o ruido                           (M4)
  interrumpido_servidor  la nube cortó el turno
  herramienta    nombre, seg
  turno_completo

Apagar: "metricas_voz": false en config/api_keys.json.
Resumen:  python -m core.metricas_voz
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

_lock = threading.Lock()
_TOPE_BYTES = 2_000_000          # al pasarse, se conserva solo la mitad más reciente
_activo: bool | None = None
_ruta: Path | None = None


def _ruta_archivo() -> Path:
    global _ruta
    if _ruta is None:
        from config.paths import data_dir
        carpeta = data_dir() / "datos"
        carpeta.mkdir(parents=True, exist_ok=True)
        _ruta = carpeta / "metricas_voz.jsonl"
    return _ruta


def _habilitado() -> bool:
    global _activo
    if _activo is None:
        try:
            from config.paths import read_config
            _activo = bool(read_config().get("metricas_voz", True))
        except Exception:
            _activo = True
    return _activo


def _recortar(ruta: Path) -> None:
    try:
        if ruta.stat().st_size <= _TOPE_BYTES:
            return
        lineas = ruta.read_text(encoding="utf-8").splitlines()
        ruta.write_text("\n".join(lineas[len(lineas) // 2:]) + "\n", encoding="utf-8")
    except Exception:
        pass


def registrar(evento: str, **datos) -> None:
    """Anota un evento. Nunca lanza: medir no puede romper la voz."""
    try:
        if not _habilitado():
            return
        fila = {"t": round(time.time(), 3), "ev": evento}
        for k, v in datos.items():
            fila[k] = round(v, 3) if isinstance(v, float) else v
        with _lock:
            ruta = _ruta_archivo()
            with ruta.open("a", encoding="utf-8") as f:
                f.write(json.dumps(fila, ensure_ascii=False) + "\n")
            _recortar(ruta)
    except Exception:
        pass


_f_colgado = None


def latido(segundos: float = 10.0) -> None:
    """Vigilante de cuelgues: si nadie lo vuelve a llamar en `segundos`, vuelca la
    pila de TODOS los hilos a `datos/jarvis_colgado.log`. Así, la próxima vez que
    VIERNES se congele, queda escrito dónde estaba atascado en vez de suponerlo."""
    global _f_colgado
    try:
        import faulthandler
        if _f_colgado is None:
            _f_colgado = open(_ruta_archivo().with_name("jarvis_colgado.log"),
                              "a", encoding="utf-8", buffering=1)
        faulthandler.dump_traceback_later(segundos, repeat=False, file=_f_colgado)
    except Exception:
        pass


def _pct(valores: list[float], p: float):
    if not valores:
        return None
    v = sorted(valores)
    return v[min(len(v) - 1, int(round((len(v) - 1) * p)))]


def resumen(ruta: Path | None = None) -> dict:
    """p50/p95 y conteos a partir del archivo. Sin datos -> null."""
    ruta = ruta or _ruta_archivo()
    filas = []
    if ruta.exists():
        for linea in ruta.read_text(encoding="utf-8").splitlines():
            try:
                filas.append(json.loads(linea))
            except Exception:
                continue
    def seg(ev):
        return [f["seg"] for f in filas if f.get("ev") == ev and isinstance(f.get("seg"), (int, float))]
    def n(ev, **f):
        return sum(1 for x in filas if x.get("ev") == ev and all(x.get(k) == v for k, v in f.items()))
    turnos = n("turno_completo")
    pa, bc = seg("primer_audio"), seg("barge_confirmado")
    por100 = lambda c: round(c * 100 / turnos, 1) if turnos else None
    return {
        "turnos": turnos,
        "M1_primer_audio_s": {"n": len(pa), "p50": _pct(pa, .5), "p95": _pct(pa, .95)},
        "M2_cuelgues_por_100_turnos": {
            "sin_respuesta_3s": por100(n("cuelgue", tipo="sin_respuesta_3s")),
            "timeout_8s": por100(n("cuelgue", tipo="timeout_8s"))},
        "M3_interrupcion_s": {"n": len(bc), "p50": _pct(bc, .5), "p95": _pct(bc, .95)},
        "M4_barge_falsos_por_100_turnos": por100(n("barge_falso")),
        "interrumpidos_por_servidor_por_100_turnos": por100(n("interrumpido_servidor")),
    }


if __name__ == "__main__":
    print(json.dumps(resumen(), ensure_ascii=False, indent=2))
