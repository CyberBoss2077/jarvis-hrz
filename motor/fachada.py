"""motor/fachada.py — el objeto «jarvis» que las piezas de V3 (interfaz, recordatorios, sismos) esperan, hecho sobre el motor V4.

Problema que resuelve: la interfaz y los procesos de fondo de V3 consultan atributos de `JarvisLive` (`is_sleeping`,
`_stop_requested`, `_despertar`, `_estado_reposo`, `atencion.aplicar_config`, `_is_speaking`…). En vez de copiar esa clase de
9.600 líneas, esta fachada traduce cada uno a una llamada al Motor. Solo contiene lo que esas piezas realmente usan (medido
sobre `nucleo_jarvis/ui/` y `nucleo_jarvis/actions/`).
"""
from __future__ import annotations


class _AtencionV3:
    """`jarvis.atencion.aplicar_config(cfg)`: la interfaz la llama con la config en formato V3 (claves `attention_*`)."""

    def __init__(self, motor):
        self._m = motor

    def aplicar_config(self, cfg: dict) -> None:
        a = self._m.atencion
        if a is not None:
            a.g.aplicar_config(cfg or {})

    def __getattr__(self, nombre):
        a = self._m.atencion
        if a is None:
            raise AttributeError(nombre)
        return getattr(a.g, nombre)


class Fachada:
    def __init__(self, motor):
        self._m = motor
        self.atencion = _AtencionV3(motor)

    # -- estado de reposo (lo leen recordatorios y sismos; ponerlo en False despierta)
    @property
    def is_sleeping(self) -> bool:
        a = self._m.atencion
        return bool(a.dormido) if a is not None else False

    @is_sleeping.setter
    def is_sleeping(self, valor: bool) -> None:
        a = self._m.atencion
        if a is None:
            return
        if valor:
            a.dormir("compatibilidad")
        elif a.dormido:
            self._m.despertar("compatibilidad")

    @property
    def en_reposo_profundo(self) -> bool:
        return self.is_sleeping

    # -- lo que usa la interfaz
    @property
    def _stop_requested(self):
        return self._m._cancelado

    @property
    def _is_speaking(self) -> bool:
        return bool(self._m.audio.reproduciendo)

    def _despertar(self, motivo: str = "aviso") -> None:
        self._m.despertar(motivo)

    def _estado_reposo(self) -> str:
        return self._m.estado_ui()

    def _buscar_imagen_widget(self, *a, **k) -> None:
        """Imagen de la persona/cosa mencionada en el widget: pendiente de portar (no afecta a la voz)."""
        return None
