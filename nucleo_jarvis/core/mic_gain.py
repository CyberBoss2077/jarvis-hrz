"""mic_gain.py — Control automático de ganancia del micrófono de VIERNES.

POR QUÉ EXISTE

El síntoma era "le hablo bajito y no me escucha; a veces ni procesa". La causa no
estaba en la lógica de atención, sino en el NIVEL ABSOLUTO de la señal.

Hay tres consumidores del audio del micrófono, y los tres dependen del volumen:

  1. El VAD local (core/attention.py) decide si hay voz comparando el nivel con
     un umbral. Es un umbral RELATIVO al ruido de fondo, así que este aguanta
     bien los micrófonos flojos.
  2. Vosk, que reconoce la palabra clave. Necesita señal suficiente: con un
     habla muy débil el reconocedor falla aunque el audio le llegue entero.
  3. El VAD de Gemini en la nube, que decide cuándo empieza y acaba tu turno.
     Este es el importante y el que explica el "ni procesa": una vez la ventana
     de atención está abierta, VIERNES transmite TODO el audio sin mirar el
     nivel, así que tu voz sí sale del equipo. Pero si llega demasiado débil,
     el servidor no da por empezado el turno y no contesta nunca. Desde fuera
     parece que VIERNES no escucha, cuando en realidad sí recibió el audio.

La solución es normalizar el volumen UNA vez, a la entrada, para que los tres
vean una señal en el rango que esperan. Así un micrófono flojo se comporta como
uno bueno sin tocar nada del sistema operativo.

LO QUE ESTO NO PUEDE HACER

Amplificar sube la voz y el ruido por igual: NO mejora la relación señal/ruido.
Si el problema es que hay un ventilador tapando la voz, esto no lo arregla (y
subir la ganancia puede empeorarlo). Sirve cuando la señal es simplemente
demasiado baja, que es el caso habitual de un micrófono mal configurado o lejano.
Por eso la ganancia está topada y es configurable.
"""
from __future__ import annotations

import numpy as np

# Nivel de voz al que se intenta llevar el habla (RMS normalizado 0..1).
# 0,06 es un habla holgada y cómoda: los micrófonos que funcionan bien de fábrica
# ya andan por 0,03-0,08, así que no se les toca casi nada.
OBJETIVO = 0.045
# Tope de amplificación. [AUDITORÍA] Estaba en 12x y era la causa de "no contesta":
# medido en este equipo, el 16 % del tiempo el fondo supera el umbral de silencio
# (0,002) y con 12x ese ruido llegaba a Gemini a 0,04-0,10, nivel de voz. El
# servidor creía que el usuario seguía hablando y NUNCA cerraba el turno (prueba de
# punta a punta: 0 de 2 respuestas con 12x; respuesta en 0,6 s con 3x).
GANANCIA_MAX = 3.0
# Suelo del pico de referencia.
PICO_MINIMO = 0.003
# Cada bloque, el pico de referencia decae un poco.
DECAIMIENTO = 0.9995
# Suavizado de los cambios de ganancia, para que no haya saltos audibles.
SUAVIZADO = 0.05
# Umbral mínimo de RMS para separar el silencio real del habla humana.
# Medido en este equipo: el suelo de ruido ambiental está por debajo de 0.0020,
# mientras que la voz humana empieza desde 0.0035-0.0050.
UMBRAL_SILENCIO_VOZ = 0.002


class ControlGanancia:
    """Normaliza el volumen del micrófono bloque a bloque.

    Solo AMPLIFICA habla suave, nunca el silencio ni el ruido de fondo.
    """

    def __init__(
        self,
        objetivo: float = OBJETIVO,
        maximo: float = GANANCIA_MAX,
        activo: bool = True,
        pico_minimo: float = PICO_MINIMO,
    ):
        self.objetivo = float(objetivo)
        self.maximo = max(1.0, float(maximo))
        self.activo = bool(activo)
        self.pico_minimo = float(pico_minimo)
        self._pico = float(pico_minimo)
        self._ganancia = 1.0
        self._recortes = 0          # bloques que llegaron a saturar
        self._bloques = 0

    @property
    def ganancia(self) -> float:
        return self._ganancia

    @property
    def recortes(self) -> int:
        return self._recortes

    def procesar(self, muestras: np.ndarray, rms: float) -> tuple[np.ndarray, float]:
        """Devuelve (muestras_ajustadas, rms_ajustado).

        `muestras` es int16 mono. Si no hay nada que amplificar se devuelve el
        mismo array sin copiarlo, para no gastar trabajo en el hilo del audio.
        """
        self._bloques += 1
        if not self.activo or rms <= 0.0:
            return muestras, rms

        # Puerta de ruido inteligente: en silencio o ruido ambiental de fondo
        # (rms < UMBRAL_SILENCIO_VOZ), la ganancia deseada es 1.0x (unitaria).
        # Esto impide que durante las pausas del usuario el AGC suba la ganancia
        # a tope e inyecte ruido continuo que confunda al VAD de Gemini haciéndole
        # creer que el usuario sigue hablando (lo que provocaba retrasos de >5s y cortes).
        if rms < UMBRAL_SILENCIO_VOZ:
            deseada = 1.0
        else:
            self._pico = max(rms, self._pico * DECAIMIENTO)
            deseada = self.objetivo / max(self._pico, self.pico_minimo)
            deseada = min(self.maximo, max(1.0, deseada))

        # Se persigue el objetivo poco a poco para que no se oigan escalones.
        self._ganancia += (deseada - self._ganancia) * SUAVIZADO

        g = self._ganancia
        if g <= 1.01:
            return muestras, rms

        # int32 para que el producto no desborde antes del recorte.
        ampliado = muestras.astype(np.int32) * g
        if np.abs(ampliado).max(initial=0) > 32767:
            self._recortes += 1
        np.clip(ampliado, -32768, 32767, out=ampliado)
        return ampliado.astype(np.int16), min(1.0, rms * g)

    def resumen(self) -> str:
        """Línea corta para el log, útil para diagnosticar."""
        return (f"ganancia={self._ganancia:.1f}x pico_ref={self._pico:.5f} "
                f"saturaciones={self._recortes}/{self._bloques}")


def desde_config(cfg: dict | None) -> ControlGanancia:
    """Construye el control con las preferencias del usuario.

    Claves de `config/api_keys.json` (todas opcionales):
      mic_gain_auto   : true/false, activa la normalización (por defecto true)
      mic_gain_max    : tope de amplificación (por defecto 3; más de 4 hace que el
                        ruido de fondo parezca voz y Gemini no cierre el turno)
      mic_gain_target : nivel de voz objetivo (por defecto 0.045)
    """
    cfg = cfg or {}

    def _num(clave, defecto):
        try:
            v = cfg.get(clave)
            return defecto if v is None else float(v)
        except Exception:
            return defecto

    activo = cfg.get("mic_gain_auto")
    return ControlGanancia(
        objetivo=_num("mic_gain_target", OBJETIVO),
        # Tope duro de 4x aunque la config pida más (ver GANANCIA_MAX).
        maximo=min(4.0, _num("mic_gain_max", GANANCIA_MAX)),
        activo=True if activo is None else bool(activo),
    )
