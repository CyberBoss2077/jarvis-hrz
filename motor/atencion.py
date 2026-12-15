"""motor/atencion.py — reposo y palabra de despertar («Viernes», como una Alexa): conecta el gestor de atención de V3 al motor V4.

Problema que resuelve: sin esto el micrófono estaría abierto hacia la nube todo el tiempo, que además de gastar red y cuota deja
al asistente «escuchando» conversaciones ajenas. El gestor de V3 (`nucleo_jarvis/core/attention.py`, ya probado con micrófonos
reales) decide bloque a bloque si el audio debe salir, con tres estados:
  ARMADO  — espera la palabra clave EN LOCAL (Vosk). Nada sale del equipo.
  ACTIVO  — hay conversación: el audio sale a la nube. Es una ventana de tiempo que se renueva con cada interacción.
  DORMIDO — reposo profundo a petición del usuario: solo la palabra clave lo despierta.
Este módulo no reescribe esa lógica (constitución, regla 6: sin parche sin métrica): solo traduce la configuración de V4 y
expone lo que el Motor necesita. Qué hacer ante cada estado (sonidos, interfaz, callar al modelo) lo decide `nucleo`.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable, Iterable, Optional

from . import config, legado

ACTIVO, ARMADO, DORMIDO = "ACTIVE", "ARMED", "ASLEEP"       # mismos nombres que los estados de la esfera de V3


class Atencion:
    def __init__(self, cfg: dict, on_estado: Callable[[str, str], None], on_wake: Callable[[bool], None],
                 ocupado: Callable[[], bool], log: Callable[[str], None] = print):
        legado.preparar(cfg)
        from core.attention import AttentionManager        # noqa: WPS433 (se importa tras preparar el legado)
        a = cfg.get("atencion") or {}
        modelo = a.get("modelo_vosk") or str(legado.CARPETA / "config" / "vosk_model")
        self._log = log
        self.g = AttentionManager(
            vosk_model_dir=modelo if Path(modelo).exists() else None,
            sample_rate=16000, on_estado=on_estado, on_wake=on_wake, ocupado=ocupado, log=log,
            config=self.config_v3(a))
        self.palabra_clave = self.g.wake_disponible
        if not self.palabra_clave:
            # Sin modelo local no hay palabra clave: modo clásico (micrófono abierto), y se dice claro.
            log("[ATENCION] No hay modelo de voz local: sin palabra de despertar; el micrófono queda abierto (modo clásico).")
            self.g.continua = False
            self.g.activar("sin palabra clave")

    @staticmethod
    def config_v3(a: dict) -> dict:
        """Nombres de V4 (`config/motor.json`) -> nombres que entiende el gestor de V3."""
        return {"attention_window_sec": a.get("ventana_s", 10.0), "attention_voice_grace_sec": a.get("gracia_voz_s", 2.5),
                "attention_voice_cap_sec": a.get("techo_voz_s", 45.0), "attention_vad_threshold": a.get("umbral_voz", 0.012),
                "continuous_listening": bool(a.get("escucha_continua", True)),
                "attention_near_threshold": config.umbral_cercano(a)}

    def cargar_modelo(self, ruta) -> bool:
        """El modelo de voz local llegó (descarga del primer arranque): se activa la palabra clave en caliente."""
        ok = bool(self.g.cargar_modelo(str(ruta)))
        self.palabra_clave = self.g.wake_disponible
        return ok

    # -- lo que el Motor usa
    @property
    def estado(self) -> str:
        return self.g.estado

    @property
    def dormido(self) -> bool:
        return bool(self.g.dormido)

    def procesar(self, pcm: bytes, rms: float) -> bool:
        """True si este bloque debe salir hacia la nube."""
        return bool(self.g.procesar(pcm, rms))

    def tomar_prebuffer(self) -> Iterable[bytes]:
        return self.g.tomar_prebuffer()

    def microfono_en_pausa(self, motivo: str = "") -> None:
        self.g.microfono_en_pausa(motivo)

    def renovar(self, motivo: str = "interacción") -> None:
        self.g.renovar(motivo)

    def despertar(self, motivo: str = "aviso") -> None:
        self.g.activar(motivo)

    def dormir(self, motivo: str = "orden") -> None:
        self.g.dormir(motivo)

    def aplicar_config(self, a: dict) -> None:
        self.g.aplicar_config(self.config_v3(a or {}))

    def detener(self) -> None:
        try:
            self.g.detener()
        except Exception:
            pass
