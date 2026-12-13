"""motor/metricas.py — métricas locales de la voz (constitución: cero telemetría externa, `null` si no se midió).

Cada evento es una línea JSON en `datos/metricas.jsonl`. El informe (`python -m motor.metricas`) calcula las
metas de spec.md (M1–M5, M8). Nada sale del equipo.

Eventos usados por el motor:
  primer_audio      seg = del último texto del usuario al primer audio · seg_local = de su última voz local
  estado            de, a, motivo
  mudez             paso = empujon | reconexion  (+ banderas internas)
  corte             causa = usuario | servidor | eco_local, a_mitad
  barge_local       seg_a_silencio (cuánto tardó en callar)
  barge_falso       el servidor no confirmó voz del usuario
  herramienta       nombre, seg, dedupe
  eco               nivel_crudo, nivel_limpio, erle_db  (muestreo mientras VIERNES habla)
  turno_completo
  hueco             seg (silencio entre fin de audio y siguiente audio dentro de un turno de herramienta)
  sesion            tipo = conectada (n, reanudada) | caida (motivo, abierta, reanudando, seg, handle_descartado)
"""
from __future__ import annotations

import json
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
import os
import threading
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
RUTA = RAIZ / "datos" / "metricas.jsonl"
CIERRE = RAIZ / "datos" / "cierre.log"
_lock = threading.Lock()
_TOPE_BYTES = 4_000_000
activo = True


def traza_cierre(que: str) -> None:
    """Hora exacta de cada paso del cierre, en datos/cierre.log (solo el último cierre).

    Hace falta un archivo: al cerrar, la ventana ya no puede pintar nada y el proceso muere con TerminateProcess,
    que no espera a que la consola termine de imprimir. Sin esto, medir el cierre es adivinar."""
    try:
        CIERRE.parent.mkdir(parents=True, exist_ok=True)
        with _lock:
            modo = "w" if que == "INICIO" else "a"
            with open(CIERRE, modo, encoding="utf-8") as f:
                f.write(f"{time.strftime('%H:%M:%S')}.{int(time.time() % 1 * 1000):03d}  {que}\n")
                # `flush` basta para que otras operaciones locales vean la traza. Un fsync por
                # línea llegaba a congelar el callback gráfico cientos de milisegundos en Windows.
                f.flush()
    except Exception:
        pass


def registrar(evento: str, **datos) -> None:
    """Anota un evento. Nunca lanza: medir no puede romper la voz."""
    if not activo:
        return
    try:
        fila = {"t": round(time.time(), 3), "ev": evento}
        for k, v in datos.items():
            fila[k] = round(v, 3) if isinstance(v, float) else v
        with _lock:
            RUTA.parent.mkdir(parents=True, exist_ok=True)
            with RUTA.open("a", encoding="utf-8") as f:
                f.write(json.dumps(fila, ensure_ascii=False) + "\n")
            if RUTA.stat().st_size > _TOPE_BYTES:
                lineas = RUTA.read_text(encoding="utf-8").splitlines()
                RUTA.write_text("\n".join(lineas[len(lineas) // 2:]) + "\n", encoding="utf-8")
    except Exception:
        pass


def _pct(vals: list[float], p: float):
    if not vals:
        return None
    v = sorted(vals)
    return v[min(len(v) - 1, int(round((len(v) - 1) * p)))]


def leer(desde: float = 0.0) -> list[dict]:
    filas = []
    if RUTA.exists():
        for l in RUTA.read_text(encoding="utf-8").splitlines():
            try:
                f = json.loads(l)
                if f.get("t", 0) >= desde:
                    filas.append(f)
            except Exception:
                continue
    return filas


def informe(desde: float = 0.0) -> dict:
    filas = leer(desde)

    def seg(ev, campo="seg"):
        return [f[campo] for f in filas if f.get("ev") == ev and isinstance(f.get(campo), (int, float))]

    def n(ev, **c):
        return sum(1 for f in filas if f.get("ev") == ev and all(f.get(k) == v for k, v in c.items()))

    turnos = n("turno_completo")
    por100 = lambda c: round(c * 100 / turnos, 1) if turnos else None
    pa, pl, bs = seg("primer_audio"), seg("primer_audio", "seg_local"), seg("barge_local", "seg_a_silencio")
    tools = seg("herramienta")
    return {
        "turnos": turnos,
        "M1_primer_audio_desde_texto_s": {"n": len(pa), "p50": _pct(pa, .5), "p95": _pct(pa, .95)},
        "M1_primer_audio_desde_voz_local_s": {"n": len(pl), "p50": _pct(pl, .5), "p95": _pct(pl, .95)},
        "M2_mudez_por_100_turnos": {"empujon": por100(n("mudez", paso="empujon")),
                                    "reconexion": por100(n("mudez", paso="reconexion"))},
        "M3_interrupcion_s": {"n": len(bs), "p50": _pct(bs, .5), "p95": _pct(bs, .95)},
        "M4_falsos_por_eco_por_100_turnos": por100(n("barge_falso")),
        "M5_cortes_por_servidor_por_100_turnos": por100(n("corte", causa="servidor")),
        "M8_herramienta_s": {"n": len(tools), "p50": _pct(tools, .5), "p95": _pct(tools, .95)},
    }


if __name__ == "__main__":
    desde = 0.0
    if "--ultima-hora" in sys.argv:
        desde = time.time() - 3600
    print(json.dumps(informe(desde), ensure_ascii=False, indent=2))
