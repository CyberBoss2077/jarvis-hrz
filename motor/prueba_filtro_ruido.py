"""Prueba sintética del filtro de ruido de fondo. Uso: .venv/Scripts/python.exe -X utf8 -m motor.prueba_filtro_ruido

Simula bloques de 10 ms: tele a media distancia (rms 0.008) y la voz del usuario cerca del micrófono (rms 0.05).
Comprueba que con el filtro en «medio» la tele ni sale a la nube ni corta a VIERNES, y que la voz cercana sí.
"""
from __future__ import annotations

import time

from motor import config, legado, turnos

BLOQUE = b"\0\0" * 160          # 10 ms a 16 kHz
TELE, VOZ = 0.008, 0.05


def _gestor(filtro: int):
    legado.preparar({})
    from core.attention import AttentionManager
    g = AttentionManager(vosk_model_dir=None, sample_rate=16000, on_estado=None, on_wake=None,
                         config={"continuous_listening": True,
                                 "attention_near_threshold": config.umbral_cercano({"filtro_ruido": filtro})})
    g.activar("prueba")
    for _ in range(300):                        # 3 s de silencio: aprende el piso de ruido
        g.procesar(BLOQUE, 0.0005)
    g._ultima_cercana = 0.0                    # la gracia de la activación ya pasó
    return g


def enviados(g, rms: float, seg: float) -> int:
    return sum(bool(g.procesar(BLOQUE, rms)) for _ in range(int(seg * 100)))


class _Audio:
    reproduciendo, pausado, pendiente_s = False, True, 0.0
    def umbral_voz(self): return 0.003
    def cortar(self): self.cortado = True
    def pausar(self): pass
    def reanudar(self): pass


def _turnos_pausado(filtro: int):
    cfg = config.cargar()
    cfg = {**cfg, "atencion": {"filtro_ruido": filtro}}
    t = turnos.Turnos(cfg, _Audio(), lambda *_: None, lambda *_: None, lambda *_: None, log=lambda *_: None)
    t._barge_t = time.monotonic()               # VIERNES quedó en pausa por una posible interrupción
    return t


def main() -> None:
    g = _gestor(2)
    assert enviados(g, TELE, 3.0) == 0, "la tele no debe salir a la nube con el filtro en medio"
    assert enviados(g, VOZ, 0.5) > 30, "la voz cercana sí debe salir"
    assert enviados(g, TELE, 1.0) == 100, "tras la voz cercana sigue enviando (no corta la frase)"
    assert enviados(_gestor(0), TELE, 3.0) > 100, "con el filtro apagado se comporta como antes"

    t = _turnos_pausado(2)
    for _ in range(50):
        t.on_bloque_mic(TELE, hablando=False)
    assert t._barge_t, "la tele no debe confirmar la interrupción y cortar la respuesta"
    for _ in range(20):
        t.on_bloque_mic(VOZ, hablando=False)
    assert not t._barge_t, "la voz cercana sí confirma la interrupción"
    t0 = _turnos_pausado(0)
    for _ in range(20):
        t0.on_bloque_mic(TELE, hablando=False)
    assert not t0._barge_t, "con el filtro apagado, como antes"
    print("ok: filtro de ruido")


if __name__ == "__main__":
    main()
