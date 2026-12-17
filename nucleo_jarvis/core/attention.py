# -*- coding: utf-8 -*-
"""attention.py — Gestor de ATENCIÓN de JARVIS.

Antes JARVIS tenía dos estados y nada en medio: o el micrófono estaba abierto y
TODO lo que se oía en la habitación se enviaba a la nube, o estaba silenciado y
había que pulsar Ctrl+Espacio. El "modo suspensión" tampoco era gran cosa: se
dejaba de enviar audio pero el resto de la maquinaria seguía a pleno pulmón.

Este módulo introduce tres estados explícitos y las reglas para pasar de uno a
otro, todo decidido en local (sin gastar red ni cuota):

  ARMADO   — el estado de espera por defecto. El micrófono se escucha EN LOCAL
             con Vosk buscando "JARVIS". Nada sale del ordenador.
  ACTIVO   — hay una conversación en marcha: el audio se transmite a la nube.
             Es una VENTANA de tiempo, no un interruptor: si el usuario deja de
             hablarle, expira y se vuelve solo a ARMADO.
  DORMIDO  — reposo profundo, a petición del usuario. Se callan los avisos de
             fondo (guardián, sugerencias, informes) y se consume lo mínimo.
             OJO: sigue oyendo su nombre en local, igual que ARMADO. La
             diferencia con ARMADO no es el oído, es el silencio.

Salir del reposo es un caso aparte. Decir «JARVIS» para despertarlo no es una
pregunta, es abrirle la puerta: si ese audio se manda a la nube, el modelo lo
recibe como un turno y contesta "de acuerdo, señor", que sobra cuando ya suena
un pitido de confirmación. Por eso, al despertar del reposo, el audio se RETIENE
brevemente (GRACIA_DESPERTAR_SEG) en vez de enviarse: si el usuario no añade
nada, se descarta y JARVIS solo pita; si sigue hablando, se vuelca completo y la
orden llega entera. Despertar desde ARMADO no hace esto, porque ahí no hubo
orden de callarse.

Lo que este módulo NO gestiona es el micrófono APAGADO ("inactivo"). Ese estado
es del usuario y solo se alcanza con el atajo de teclado: cuando `ui.muted` está
activo el audio se descarta antes de llegar aquí. Es deliberado que ninguna orden
de voz pueda llevar a JARVIS ahí, porque entonces se quedaría sordo a su propio
nombre y solo se lo podría recuperar con el teclado.

La ventana de atención se renueva de dos maneras distintas a propósito:

  - Interacción real (un turno cerrado, JARVIS respondió) → ventana completa.
    Es una conversación; sería absurdo cortarla a los 10 segundos.
  - Solo voz detectada (VAD por energía) → prórroga corta con techo máximo.
    Así una frase larga no se corta a medias, pero una charla con otra persona
    en la misma habitación no mantiene el canal abierto para siempre.

El PREBUFFER es importante para que esto se sienta natural: se guardan los
últimos ~1,5 s de audio en un anillo, así al decir "Jarvis, ¿qué hora es?" la
pregunta entera llega a la nube y no solo lo que venga DESPUÉS del nombre.
"""
from __future__ import annotations

import collections
import json
import queue
import threading
import time
from typing import Callable, Iterable

# ── Estados ────────────────────────────────────────────────────────────────
DORMIDO = "ASLEEP"
ARMADO = "ARMED"
ACTIVO = "ACTIVE"

# ── Parámetros por defecto (todos configurables desde api_keys.json) ───────
VENTANA_SEG = 10.0        # duración de la ventana de atención
GRACIA_VOZ_SEG = 2.5      # prórroga mientras se detecta voz
TECHO_VOZ_SEG = 45.0      # máximo que la voz sola puede sostener la ventana
PREBUFFER_SEG = 1.5       # audio previo que se envía al activarse
VAD_UMBRAL = 0.012        # TECHO del umbral de voz (RMS normalizado)

# El umbral de voz se ADAPTA al micrófono en vez de ser fijo.
#
# Por qué: 0,012 estaba calibrado para un micrófono concreto. Con un micro más
# flojo la voz nunca lo alcanza y JARVIS no oye nada; medido en un DGM20 USB, el
# habla llegaba a 0,01224 contra un umbral de 0,012, o sea que cruzaba por un 2 %
# y solo pasaban los instantes más fuertes. Desde fuera eso es "a veces me
# escucha y a veces no".
#
# En su lugar se estima el ruido de fondo y el umbral se pone un múltiplo por
# encima. VAD_UMBRAL pasa a ser el TECHO: en un micrófono normal el resultado es
# el mismo que antes, así que esto no puede empeorar ningún caso que ya funcione.
VAD_FACTOR_RUIDO = 12.0   # cuántas veces el ruido de fondo hay que superar
VAD_PISO_ABSOLUTO = 0.0008  # nunca menos que esto (evita disparar con silencio)
# Cómo sigue el estimador al ruido: baja rápido (para adaptarse al entrar en una
# sala silenciosa) y sube despacio (para que la propia voz no lo arrastre y acabe
# subiendo el umbral por encima del habla).
VAD_RUIDO_BAJA = 0.15
VAD_RUIDO_SUBE = 0.0005
# Puerta que decide si el audio llega al RECONOCEDOR, como fracción del umbral de
# voz. Es más baja a propósito, y esto importa mucho.
#
# Antes se usaba el mismo umbral para las dos decisiones, y son decisiones con
# costes muy distintos. Pasar audio de sobra al reconocedor cuesta un poco de CPU
# en local y nada más. Quedarse corto significa que el buffer se vacía entre los
# picos del habla y la palabra clave llega PARTIDA a Vosk, que entonces no la
# reconoce: el usuario llama a JARVIS y no pasa nada.
#
# Con un micrófono flojo, donde el habla apenas roza el umbral, ese era el fallo
# de fondo: solo cruzaban los instantes más fuertes, así que Vosk recibía "j...
# v..s" en trozos sueltos. Con la puerta a un tercio, la frase entera entra
# seguida.
VAD_FACTOR_ESCUCHA = 0.33
# Cada cuánto audio se consulta al reconocedor. Se mide en SEGUNDOS DE AUDIO
# acumulado, no en tiempo de reloj: así ningún trozo se queda sin mirar aunque el
# micrófono entregue los bloques a un ritmo irregular.
VOSK_LOTE_ARMADO = 0.25
VOSK_LOTE_DORMIDO = 0.50
# Silencio tras el cual se da por cerrada la frase y se reinicia el reconocedor.
SILENCIO_CORTE = 0.9

# Silencio tras el cual se DEJA DE ENVIAR audio a la nube, con la ventana de
# atención todavía abierta.
#
# Lo que pasaba sin esto: con la ventana abierta se transmitía cada bloque,
# hubiera voz o no. Medido en un log real, tandas de 250 bloques (4 segundos)
# seguidas con pico 0,0004 — silencio absoluto, cuando la voz de la usuaria marca
# 0,07. Es decir, se le mandaba a la nube el silencio de la habitación de forma
# continua mientras el modelo pensaba su respuesta.
#
# Eso tiene dos costes. El obvio es tráfico y trabajo de servidor regalados. El
# que de verdad molesta es el otro: el detector de actividad de la nube está en
# sensibilidad ALTA, así que cualquier ruidito de ese silencio puede leerse como
# que la usuaria empezó a hablar, y entonces la nube CANCELA la respuesta que
# estaba generando. En el mismo log aparece «el servidor interrumpió el turno»
# justo después de esas tandas.
#
# 1,5 s es holgado por diseño: la nube solo necesita 250 ms de silencio para dar
# por cerrada la frase (`silence_duration_ms`), así que cuando se corta el envío
# ya cerró el turno hace mucho. Cortar antes sí sería arriesgado.
ENVIO_CORTE_SILENCIO = 1.5

# Filtro de ruido de fondo (ajuste «Filtro de ruido»). Con `umbral_cercano` > 0,
# con la ventana abierta solo sale a la nube, y solo prorroga la ventana, la voz
# que pasa ese nivel durante CERCANA_MIN_SEG seguidos: la del usuario cerca del
# micrófono. La tele o una charla lejana quedan por debajo y no gastan tokens.
# El arranque de la frase, que va antes de la detección, lo recupera el prebuffer.
CERCANA_MIN_SEG = 0.08

# Cuánto audio previo se guarda mientras la ventana está abierta y en silencio,
# medido en bloques de 16 ms. Solo tiene que cubrir el ARRANQUE de la frase
# siguiente (la primera sílaba, que puede quedar por debajo de la puerta de
# sonido), no un contexto largo: eso es cosa de la palabra clave, que usa el
# anillo completo. 20 bloques son unos 320 ms, de sobra para no cortar una sílaba.
BLOQUES_ARRANQUE = 20
# Cada cuánto se resume en el log el estado de la detección de la palabra clave.
# Es LA herramienta para distinguir los tres fallos posibles cuando el usuario
# dice "no me oye", que tienen arreglos completamente distintos:
#
#   · el micrófono no capta        -> pico de habla ~0
#   · el umbral está mal puesto    -> pico por debajo del umbral
#   · Vosk oye, pero otra palabra  -> pico alto y texto reconocido distinto
#   · Vosk no recibe audio         -> lotes=0 aunque haya pico de habla
#
# Eran 30 s y solo se emitía si Vosk había devuelto algún texto: en la práctica,
# cuando la detección se rompía del todo (sin texto ninguno) no se imprimía NADA y
# el fallo quedaba invisible. Ahora basta con que se haya oído hablar.
INFORME_CLAVE_SEG = 6.0
# Al salir del reposo profundo con la palabra clave, el audio se retiene un
# instante en vez de mandarlo a la nube. Si el usuario solo dijo «JARVIS», ese
# audio se descarta y el modelo nunca lo oye: así JARVIS no contesta "de acuerdo,
# señor" a una simple llamada, basta el pitido de confirmación. Si en cambio la
# orden viene en la misma frase ("Jarvis, ¿qué hora es?"), al llenarse este plazo
# se vuelca lo retenido y no se pierde ni una sílaba.
#
# Igual que los lotes de Vosk, se mide en SEGUNDOS DE AUDIO retenido y no en
# tiempo de reloj: así la decisión depende de lo que se oyó, no del ritmo al que
# el micrófono entregue los bloques.
GRACIA_DESPERTAR_SEG = 1.2
# Voz acumulada que hay que oír durante esa gracia para dar por hecho que el
# usuario dijo algo más que el nombre. No vale un pico suelto: el pitido de
# confirmación puede volver por el micrófono y se colaría como si fuera habla.
VOZ_MINIMA_DESPERTAR_SEG = 0.35

# Palabras que cuentan como llamada.
#
# Con "viernes" el problema es el OPUESTO al que había con "jarvis", y conviene
# entenderlo antes de tocar esta lista:
#
#   · "jarvis" no existe en el modelo pequeño de español, así que Vosk devolvía
#     lo más parecido que encontraba ("yarvis", "jarbis", "charvis") y había que
#     aceptar diez variantes fonéticas para no perder llamadas.
#   · "viernes" SÍ está en el vocabulario del modelo. Se transcribe bien y casi
#     no necesita variantes: solo la confusión v/b (que en español son el mismo
#     sonido) y la 's' final que a veces se pierde al cortar el lote de audio.
#
# A cambio, el coste de equivocarse se da vuelta. Antes un falso positivo era
# gratis y un falso negativo era el problema, así que se prefería pasarse de
# generoso. Ahora la palabra es un día de la semana que el usuario dice en
# conversación normal ("el viernes voy al cine"), y cada falso positivo abre el
# micrófono a la nube sin que nadie lo haya llamado. Por eso la lista se queda
# corta y el filtro de abajo (_ANTES_DE_DIA) descarta el uso como fecha.
PALABRAS_CLAVE = (
    "viernes", "biernes",
    # Formas truncadas: la 's' final se pierde a menudo en el corte del lote de
    # audio. Siguen teniendo dos sílabas, así que no colisionan con nada corto.
    "vierne", "bierne",
    # --- El nombre en inglés ---
    # VIERNES y FRIDAY son el mismo nombre, y el usuario puede llamarlo en
    # cualquiera de los dos idiomas.
    #
    # AVISO, porque aquí hay un límite que no depende del código: el modelo
    # local de Vosk es el PEQUEÑO DE ESPAÑOL. Su vocabulario es español, y una
    # palabra que no esté en él Vosk la ignora al armar la gramática, sin dar
    # ningún error. Así que estas formas están puestas para que funcionen si el
    # modelo las conoce, y si no las conoce, no estorban: no cuestan nada ni
    # rompen nada, simplemente no llegan a dispararse.
    #
    # Las grafías son españolas a propósito: lo que escucha Vosk no es cómo se
    # escribe "Friday" sino cómo suena dicho en voz alta, y la transcripción
    # sale con letras españolas.
    #
    # Esto solo afecta a DESPERTAR desde el reposo. Una vez abierta la ventana
    # de escucha, lo que se dice va al modelo de la nube, que entiende los dos
    # nombres en cualquier idioma sin depender de esta lista.
    "friday", "fraidei", "fraide", "fraidi", "fraiday",
)

# Determinantes y preposiciones que delatan que "viernes" es el DÍA y no una
# llamada. Nadie llama al asistente diciendo "el viernes" o "hasta el viernes",
# así que cuando la palabra viene detrás de una de estas se ignora.
#
# Para que esto sirva de algo, estas palabras TIENEN que estar en la gramática
# de Vosk (abajo, en _DISTRACTORES): la gramática limita lo que el modelo puede
# transcribir, y si no puede emitir "el", nunca vería "el viernes" y el filtro
# no se aplicaría nunca.
_ANTES_DE_DIA = frozenset((
    "el", "este", "ese", "aquel", "los", "esos", "del", "al",
    "proximo", "proximos", "pasado", "pasados", "siguiente", "cada",
    "otro", "mismo", "un", "algun", "hasta",
    # Las inglesas, por lo mismo: "on Friday", "this Friday", "by Friday".
    # Con el modelo español rara vez llegarán a transcribirse, pero si algún
    # día se cambia a un modelo multilingüe el filtro ya está puesto.
    "on", "this", "last", "next", "every", "by", "until", "till",
))

# La gramática de Vosk se restringe a un puñado de palabras: el reconocimiento se
# vuelve muchísimo más rápido y ligero que transcribir todo el español.
#
# El detalle importante son los DISTRACTORES. Con una gramática de una sola
# palabra, Vosk fuerza cualquier ruido hacia ella y salta a la mínima. Dándole
# alternativas plausibles (palabras cortas y frecuentes, y algunas que suenan
# parecido a "jarvis") tiene dónde encajar lo que no es una llamada, y los falsos
# positivos caen en picado. Todas están en el vocabulario del modelo pequeño de
# español; las que no lo estén, Vosk las ignora sin avisar.
_DISTRACTORES = (
    # Formas de llamarla: «oye/hey/ey/ok/hola viernes», «hey friday».
    "oye", "hey", "ey", "ei", "ok", "okey", "hola", "che", "escucha", "ya", "para", "gracias", "bueno",
    "claro", "vamos", "dale", "servicio",
    # Determinantes que acompañan a "viernes" cuando es el día. Están aquí para
    # que Vosk PUEDA transcribirlos y _ANTES_DE_DIA tenga algo que mirar.
    "el", "este", "ese", "los", "del", "al", "un", "cada", "hasta",
    "proximo", "pasado", "siguiente", "otro", "mismo",
    # Se suman palabras llanas y muy frecuentes para que la conversación normal
    # tenga dónde encajar. Hacen falta más que antes: al aceptar variantes de
    # "jarvis", la gramática se ha vuelto más permisiva y necesita más contrapeso.
    "sabes", "verdad", "entonces", "porque", "nada", "vale", "mira", "pues",
)
_GRAMATICA = json.dumps(
    sorted(set(PALABRAS_CLAVE) | set(_DISTRACTORES)) + ["[unk]"]
)


class AttentionManager:
    """Decide, muestra a muestra, si el audio del micrófono debe salir a la nube.

    No toca la red ni la interfaz: solo mantiene el estado y avisa mediante
    callbacks. Quien lo usa (JarvisLive) decide qué hacer con esos avisos.
    """

    def __init__(
        self,
        vosk_model_dir=None,
        *,
        sample_rate: int = 16000,
        on_estado: Callable[[str, str], None] | None = None,
        # Recibe True si la llamada sacó a JARVIS del reposo profundo.
        on_wake: Callable[[bool], None] | None = None,
        ocupado: Callable[[], bool] | None = None,
        log: Callable[[str], None] | None = None,
        config: dict | None = None,
    ):
        cfg = config or {}
        self.sample_rate = sample_rate
        self.ventana_seg = float(cfg.get("attention_window_sec", VENTANA_SEG))
        self.gracia_voz = float(cfg.get("attention_voice_grace_sec", GRACIA_VOZ_SEG))
        self.techo_voz = float(cfg.get("attention_voice_cap_sec", TECHO_VOZ_SEG))
        self.vad_umbral = float(cfg.get("attention_vad_threshold", VAD_UMBRAL))
        self.umbral_cercano = float(cfg.get("attention_near_threshold", 0.0))   # 0 = filtro apagado
        # Escucha continua activada: si se desactiva, JARVIS se comporta como
        # antes (micrófono abierto de par en par mientras no esté silenciado).
        self.continua = bool(cfg.get("continuous_listening", True))

        self._on_estado = on_estado
        self._on_wake = on_wake
        # ¿Está JARVIS a media faena? Mientras devuelva True, la ventana NO expira.
        # Sin esto, el reloj corría en paralelo a lo que JARVIS estuviera haciendo:
        # si tardaba más que la ventana en hablar o en terminar una acción larga
        # (teclear código, generar una presentación), pasaba a "Di JARVIS" en
        # medio del trabajo y volvía a activarse al hablar. Nada dejaba de
        # funcionar, pero el estado que se veía era falso y desconcertante.
        self._ocupado = ocupado
        self._log = log or (lambda _m: None)

        self._estado = ARMADO if self.continua else ACTIVO
        self._hasta = 0.0          # instante en que expira la ventana
        self._techo = 0.0          # tope absoluto que la voz puede sostener
        self._ultima_voz = 0.0
        self._motivo = "inicio"
        # Estimación del ruido de fondo, para el umbral adaptativo. Empieza en
        # None y se fija con el primer bloque de audio.
        self._piso_ruido = None
        self._umbral_vivo = self.vad_umbral
        # Último instante con sonido por encima de la puerta del reconocedor
        # (más baja que la de voz). Ver VAD_FACTOR_ESCUCHA.
        self._ultimo_sonido = 0.0
        # Último instante con voz CERCANA sostenida (filtro de ruido) y cuánto lleva seguida.
        self._ultima_cercana = 0.0
        self._cercana_seg = 0.0
        # Diagnóstico de la palabra clave: qué oyó Vosk cuando NO era una llamada,
        # y cuál fue el nivel máximo de habla visto. Sin esto, "no me escucha" no
        # se puede depurar: no queda ni rastro de si el problema es el micrófono,
        # el umbral o el reconocedor.
        self._pico_habla = 0.0
        self._fallos_clave = 0
        self._ultimo_informe = 0.0
        self._ultimo_texto_vosk = ""
        # Lotes entregados al reconocedor desde el último informe. Distingue "Vosk
        # oye otra cosa" de "a Vosk no le llega nada", que no se parecen en nada.
        self._lotes_vosk = 0

        # Anillo de prebuffer: bytes de audio crudo de los últimos PREBUFFER_SEG.
        bytes_por_seg = sample_rate * 2  # int16 mono
        self._prebuffer: collections.deque = collections.deque(
            maxlen=max(1, int(bytes_por_seg * PREBUFFER_SEG / 512))
        )
        self._volcar_prebuffer = False

        # Retención al salir del reposo: mientras esté activa, el audio no sale
        # a la nube y se acumula aquí. Si el usuario solo llamó a JARVIS y se
        # calló, se tira; si siguió hablando, se vuelca entero.
        self._reteniendo = False
        self._retenido: list[bytes] = []
        self._audio_retenido = 0.0       # segundos de audio acumulados
        self._voz_tras_despertar = 0.0   # de esos, cuántos llevan voz

        # Vosk: reconocedor local para la palabra clave.
        #
        # La inferencia NO corre en el hilo del micrófono. `procesar()` se llama
        # desde el callback de PortAudio, que tiene un presupuesto de 16 ms por
        # bloque (256 muestras a 16 kHz); medido en esta máquina,
        # `AcceptWaveform` sobre un lote de 0,25 s tarda 7,7 ms de mediana, 16,7
        # en p90 y hasta 37 en el peor caso. O sea que uno de cada dieciséis
        # bloques se comía el presupuesto ENTERO del callback y PortAudio
        # descartaba muestras de entrada.
        #
        # Eso es lo que hacía que hablarle fuera mucho peor que escribirle: el
        # audio que llegaba a la nube tenía huecos, y el VAD del servidor decide
        # sobre ESE audio cuándo empiezas y cuándo terminas de hablar. Con
        # huecos, o no daba por empezado el turno (JARVIS no contesta) o lo
        # cerraba tarde (contesta con retraso).
        #
        # Ahora el callback solo deja el lote en una cola y vuelve al audio de
        # inmediato; un hilo aparte hace el reconocimiento. El retraso que añade
        # (los mismos 8-37 ms, pero fuera del camino del audio) es irrelevante
        # frente al lote de 250 ms, y el prebuffer de 1,5 s garantiza que no se
        # pierde ni una sílaba del arranque de la frase.
        self._vosk = None
        self._buf_vosk = bytearray()
        self._ultimo_vosk = 0.0
        self._reconocedor_limpio = True
        # Cola de lotes hacia el hilo de reconocimiento. Pequeña a propósito: si
        # el reconocedor se atrasa, interesa DESCARTAR lotes viejos y seguir con
        # el audio reciente, no acumular una cola que detectaría el nombre varios
        # segundos tarde. `_RESET` es el sentinela para reiniciar el reconocedor
        # desde el propio hilo (no se puede tocar `self._vosk` desde fuera).
        self._cola_vosk: queue.Queue = queue.Queue(maxsize=4)
        self._lock_vosk = threading.Lock()
        self._clave_vista = False      # lo pone el hilo, lo consume `procesar`
        self._hilo_vosk: threading.Thread | None = None
        self._parar_vosk = threading.Event()
        self._cargar_vosk(vosk_model_dir)

    # ── Reconocimiento en segundo plano ────────────────────────────────────
    _RESET = b"__reset__"

    def _arrancar_hilo_vosk(self):
        """Levanta el hilo de reconocimiento (idempotente)."""
        if self._vosk is None:
            return
        if self._hilo_vosk is not None and self._hilo_vosk.is_alive():
            return
        self._parar_vosk.clear()
        self._hilo_vosk = threading.Thread(
            target=self._bucle_vosk, name="jarvis-wakeword", daemon=True
        )
        self._hilo_vosk.start()

    def _bucle_vosk(self):
        """Consume lotes de audio y busca la palabra clave, fuera del hilo del mic."""
        while not self._parar_vosk.is_set():
            try:
                audio = self._cola_vosk.get(timeout=0.25)
            except queue.Empty:
                continue
            if audio is None:
                break
            try:
                if audio is self._RESET or audio == self._RESET:
                    # Reinicio del reconocedor: se hace AQUÍ porque `self._vosk`
                    # solo lo toca este hilo. Llamar a Reset() desde el callback
                    # del micrófono mientras este hilo está dentro de
                    # AcceptWaveform es una carrera sobre el objeto de Kaldi.
                    try:
                        self._vosk.Reset()
                    except Exception:
                        pass
                    continue
                if self._detectar_clave(audio):
                    with self._lock_vosk:
                        self._clave_vista = True
            except Exception as e:
                self._log(f"[ATENCIÓN] Reconocedor: {e}")

    def _encolar_vosk(self, audio: bytes):
        """Entrega un lote al hilo de reconocimiento sin bloquear el micrófono."""
        try:
            self._cola_vosk.put_nowait(audio)
        except queue.Full:
            # El reconocedor va con retraso. Se tira el lote MÁS VIEJO y entra el
            # nuevo: para detectar el nombre importa el audio reciente, y dejar
            # que la cola marque el ritmo del micrófono es justo lo que se venía
            # a evitar.
            try:
                self._cola_vosk.get_nowait()
                self._cola_vosk.put_nowait(audio)
            except Exception:
                pass

    def _consumir_clave(self) -> bool:
        """¿El hilo de reconocimiento encontró la palabra clave? (la consume)."""
        with self._lock_vosk:
            if self._clave_vista:
                self._clave_vista = False
                return True
        return False

    def detener(self):
        """Para el hilo de reconocimiento. Para el cierre ordenado de la app."""
        self._parar_vosk.set()
        try:
            self._cola_vosk.put_nowait(None)
        except Exception:
            pass

    # ── Vosk ───────────────────────────────────────────────────────────────
    def _cargar_vosk(self, model_dir):
        if not model_dir:
            return
        try:
            import os

            if not os.path.isdir(str(model_dir)):
                self._log(f"[ATENCIÓN] Modelo Vosk no encontrado en {model_dir}")
                return
            import vosk

            vosk.SetLogLevel(-1)  # sin ruido en el log
            modelo = vosk.Model(str(model_dir))
            try:
                # Gramática restringida: solo interesa la palabra clave.
                self._vosk = vosk.KaldiRecognizer(modelo, self.sample_rate, _GRAMATICA)
            except Exception:
                self._vosk = vosk.KaldiRecognizer(modelo, self.sample_rate)
            self._arrancar_hilo_vosk()
            self._log("[ATENCIÓN] Palabra clave local lista (Vosk).")
        except Exception as e:
            self._log(f"[ATENCIÓN] Vosk no disponible: {e}")
            self._vosk = None

    @property
    def wake_disponible(self) -> bool:
        return self._vosk is not None

    def cargar_modelo(self, model_dir) -> bool:
        """Carga el modelo a posteriori (cuando la descarga inicial termina).

        La primera vez que se usa JARVIS el modelo de voz local puede no estar
        descargado todavía. En vez de dejar la escucha continua inutilizable
        hasta el siguiente arranque, se conecta en caliente en cuanto está.
        """
        if self._vosk is not None:
            return True
        self._cargar_vosk(model_dir)
        if self._vosk is None:
            return False
        self.continua = True
        self.armar("modelo de voz listo")
        return True

    # ── Estado ─────────────────────────────────────────────────────────────
    @property
    def estado(self) -> str:
        return self._estado

    @property
    def activo(self) -> bool:
        return self._estado == ACTIVO

    @property
    def dormido(self) -> bool:
        return self._estado == DORMIDO

    @property
    def restante(self) -> float:
        """Segundos que le quedan a la ventana de atención (0 si no está activa)."""
        if self._estado != ACTIVO:
            return 0.0
        return max(0.0, self._hasta - time.monotonic())

    def _esta_ocupado(self) -> bool:
        """¿JARVIS está a media faena? Nunca lanza: si falla, se asume que no."""
        if self._ocupado is None:
            return False
        try:
            return bool(self._ocupado())
        except Exception:
            return False

    def _cambiar(self, nuevo: str, motivo: str):
        if nuevo == self._estado:
            return
        anterior, self._estado = self._estado, nuevo
        self._motivo = motivo
        if self._vosk is not None:
            # Se limpia el reconocedor en cada cambio de estado para no arrastrar
            # audio viejo y volver a dispararse con un "jarvis" ya atendido.
            #
            # El reinicio va POR LA COLA, nunca llamando a `self._vosk.Reset()`
            # desde aquí. `_cambiar` se ejecuta en el hilo de quien pide la
            # transición —al entrar en reposo, el executor de herramientas— y el
            # reconocedor es propiedad del hilo `jarvis-wakeword`, que en ese
            # momento puede estar dentro de `AcceptWaveform`. Tocar el objeto de
            # Kaldi desde fuera mientras trabaja es una carrera, y su resultado no
            # es una excepción que se vea en el log: el reconocedor queda en un
            # estado inservible y NO vuelve a reconocer la palabra clave nunca
            # más. Síntoma exacto: JARVIS entra en reposo y ya no despierta al
            # llamarlo, hasta reiniciar.
            #
            # `_bucle_vosk` ya avisaba de esto y por eso existe el sentinela
            # `_RESET`; era `_cambiar` quien se lo saltaba.
            self._encolar_vosk(self._RESET)
            self._reconocedor_limpio = True
        self._buf_vosk.clear()
        if self._on_estado:
            try:
                self._on_estado(nuevo, motivo)
            except Exception:
                pass

    # ── Transiciones públicas ──────────────────────────────────────────────
    def activar(self, motivo: str = "manual", *, con_prebuffer: bool = False,
                retener: bool = False):
        """Abre la ventana de atención (equivale a haber dicho «JARVIS»).

        Con `retener`, el audio no sale a la nube de inmediato: se guarda hasta
        confirmar que el usuario dijo algo más que el nombre. Se usa al salir del
        reposo, para que una llamada a secas no genere una respuesta hablada.
        """
        ahora = time.monotonic()
        self._hasta = ahora + self.ventana_seg
        self._techo = ahora + max(self.ventana_seg, self.techo_voz)
        self._ultima_cercana = ahora
        if con_prebuffer:
            self._volcar_prebuffer = True
        if retener:
            self._reteniendo = True
            self._retenido = []
            self._audio_retenido = 0.0
            self._voz_tras_despertar = 0.0
        self._cambiar(ACTIVO, motivo)

    def armar(self, motivo: str = "expiró"):
        """Vuelve a la espera de la palabra clave."""
        self._hasta = 0.0
        self._techo = 0.0
        self._prebuffer.clear()
        self._volcar_prebuffer = False
        self._descartar_retenido()
        self._cambiar(ARMADO, motivo)

    def dormir(self, motivo: str = "orden"):
        """Reposo profundo: solo la palabra clave lo saca de aquí."""
        self._hasta = 0.0
        self._techo = 0.0
        self._prebuffer.clear()
        self._volcar_prebuffer = False
        self._descartar_retenido()
        self._cambiar(DORMIDO, motivo)

    def _descartar_retenido(self):
        """Tira el audio retenido y cierra la ventana de gracia del despertar."""
        self._reteniendo = False
        self._retenido = []
        self._audio_retenido = 0.0
        self._voz_tras_despertar = 0.0

    def renovar(self, motivo: str = "interacción"):
        """Interacción real: la ventana se reinicia entera.

        Se llama al cerrarse un turno o cuando JARVIS habla. Estando dormido no
        hace nada: de eso se trata el reposo.
        """
        if self._estado == DORMIDO:
            return
        ahora = time.monotonic()
        self._hasta = ahora + self.ventana_seg
        self._techo = ahora + max(self.ventana_seg, self.techo_voz)
        self._ultima_cercana = ahora     # tras una interacción, la respuesta del usuario sale aunque empiece suave
        if self._estado != ACTIVO:
            self._cambiar(ACTIVO, motivo)

    def _actualizar_umbral(self, rms: float) -> float:
        """Sigue el ruido de fondo y devuelve el umbral de voz a aplicar.

        Es barato a propósito: se llama por cada bloque de 16 ms, así que son unas
        pocas operaciones sobre dos flotantes, sin listas ni historial.

        El estimador baja rápido y sube despacio. Esa asimetría es lo que impide
        que la propia voz del usuario arrastre el ruido de fondo hacia arriba y
        acabe dejando el umbral por encima del habla, que sería justo el fallo que
        se quiere evitar.
        """
        if self._piso_ruido is None:
            self._piso_ruido = rms

        # El umbral se calcula con el piso ANTERIOR, y solo después se actualiza
        # el piso. Así se sabe si este bloque es voz antes de decidir si cuenta
        # como ruido, sin caer en la pescadilla que se muerde la cola.
        # `vad_umbral` (0,012 por defecto, configurable) es el TECHO: con un
        # micrófono normal el umbral efectivo queda igual que antes, así que
        # ningún equipo que ya funcionaba se vuelve más sensible.
        umbral = min(self.vad_umbral,
                     max(VAD_PISO_ABSOLUTO, self._piso_ruido * VAD_FACTOR_RUIDO))

        if rms < self._piso_ruido:
            # Más silencioso que la estimación: baja rápido. Bajar siempre es
            # seguro, solo hace el detector más sensible.
            self._piso_ruido += (rms - self._piso_ruido) * VAD_RUIDO_BAJA
        elif rms < umbral:
            # Sube despacio, y SOLO con bloques que no son voz. Esta condición es
            # la clave: sin ella, hablar seguido unos segundos arrastraba el piso
            # hacia arriba hasta topar con el techo, y el umbral acababa por
            # encima del habla. O sea, cuanto más hablabas, menos te oía: justo
            # el fallo que esto venía a arreglar.
            self._piso_ruido += (rms - self._piso_ruido) * VAD_RUIDO_SUBE

        self._umbral_vivo = umbral
        return umbral

    @property
    def umbral_vivo(self) -> float:
        """Umbral de voz que se está aplicando ahora (para diagnóstico)."""
        return self._umbral_vivo

    # ── Bucle de audio ─────────────────────────────────────────────────────
    def procesar(self, pcm: bytes, rms: float) -> bool:
        """Procesa un bloque de audio del micrófono.

        Devuelve True si ese bloque debe transmitirse a la nube. `rms` es el
        nivel normalizado (0..1) que ya calcula el callback del micrófono, así
        se evita recalcularlo aquí.
        """
        ahora = time.monotonic()

        # Escucha continua APAGADA: el micrófono va abierto de par en par, así
        # que no hay nada que decidir... salvo en reposo.
        #
        # Aquí estaba el fallo de "entra en suspensión y ya no despierta". Este
        # atajo devolvía False en reposo y se volvía SIN pasar por el detector
        # local, así que la palabra clave no se evaluaba nunca. Y la palabra
        # clave es la ÚNICA salida por voz del reposo: JARVIS quedaba sordo a su
        # propio nombre y solo se lo podía recuperar con Ctrl+Espacio o
        # escribiéndole. Desde fuera, "le digo JARVIS y no se activa".
        #
        # El ajuste de escucha continua decide si hace falta llamarlo por su
        # nombre para hablarle, no si puede oír su nombre estando dormido. Son
        # dos cosas distintas y se estaban tratando como una. Con la escucha
        # continua encendida este atajo no se ejecuta, así que el camino que ya
        # funciona no se toca.
        if not self.continua and self._estado != DORMIDO:
            return True

        umbral = self._actualizar_umbral(rms)
        hay_voz = rms >= umbral
        if hay_voz:
            self._ultima_voz = ahora
        # Puerta separada, y más baja, para alimentar al reconocedor. Ver
        # VAD_FACTOR_ESCUCHA: no vale reutilizar `hay_voz` aquí.
        if rms >= umbral * VAD_FACTOR_ESCUCHA:
            self._ultimo_sonido = ahora

        if self._estado == ACTIVO:
            # Gracia tras despertar del reposo: el audio se guarda en vez de
            # enviarse, hasta saber si el usuario dijo algo más que «JARVIS».
            if self._reteniendo:
                # Duración real del bloque: no todos miden lo mismo.
                dur = len(pcm) / (self.sample_rate * 2)
                self._audio_retenido += dur
                # Aquí se usa la puerta BAJA, no `hay_voz`, y es deliberado.
                # De esta medida depende si se conserva o se TIRA lo que dijo el
                # usuario, y los dos errores no cuestan igual: pasarse de
                # generoso hace que JARVIS conteste a un "JARVIS" a secas
                # (molesto y nada más); quedarse corto BORRA la orden que el
                # usuario acababa de dar y se queda callado sin explicación.
                # Ante la duda, se conserva el audio.
                if rms >= self._umbral_vivo * VAD_FACTOR_ESCUCHA:
                    self._voz_tras_despertar += dur
                if self._audio_retenido < GRACIA_DESPERTAR_SEG:
                    self._retenido.append(pcm)
                    # Prórroga normal de la ventana mientras se retiene, para no
                    # perder el turno por estar esperando.
                    if hay_voz and self._hasta < self._techo:
                        self._hasta = min(
                            self._techo, max(self._hasta, ahora + self.gracia_voz)
                        )
                    return False
                # Se llenó la gracia: si se oyó habla de verdad, se vuelca todo
                # lo retenido; si no, se descarta y JARVIS se queda callado tras
                # el pitido, que es toda la confirmación que hace falta.
                self._reteniendo = False
                if self._voz_tras_despertar < VOZ_MINIMA_DESPERTAR_SEG:
                    # Solo se dijo el nombre: se tira ese audio para que el
                    # modelo no lo reciba como turno. La ventana SIGUE abierta,
                    # así el usuario da la orden a continuación sin repetir
                    # «JARVIS»: es justo para eso que lo llamó.
                    self._retenido = []
                    self._volcar_prebuffer = False
                    self._prebuffer.clear()

            voz_ok = hay_voz
            if self.umbral_cercano > 0:
                if rms >= max(umbral, self.umbral_cercano):
                    self._cercana_seg += len(pcm) / (self.sample_rate * 2)
                    if self._cercana_seg >= CERCANA_MIN_SEG:
                        self._ultima_cercana = ahora
                else:
                    self._cercana_seg = 0.0
                voz_ok = self._ultima_cercana == ahora
            # Prórroga corta mientras se oiga voz, con techo para que una
            # conversación ajena no mantenga el canal abierto indefinidamente.
            if voz_ok and self._hasta < self._techo:
                self._hasta = min(self._techo, max(self._hasta, ahora + self.gracia_voz))
            if ahora >= self._hasta:
                # Mientras JARVIS esté ocupado (hablando, pensando o ejecutando
                # una acción) la ventana no expira: la conversación sigue viva,
                # aunque el usuario esté callado esperando la respuesta. El techo
                # de voz NO se aplica aquí a propósito, porque no es el ruido de
                # la habitación lo que sostiene la ventana, es el propio trabajo
                # de JARVIS, que termina solo.
                if self._esta_ocupado():
                    self._hasta = ahora + self.gracia_voz
                    return True
                self.armar("silencio")
                return False

            # ── Silencio con la ventana abierta: no se manda nada ─────────────
            # La ventana sigue ABIERTA (no se llama a `armar`): la usuaria puede
            # seguir hablando cuando quiera sin repetir el nombre. Lo único que se
            # corta es el envío de silencio, que no aporta nada y puede hacer que
            # la nube cancele la respuesta que está generando. Ver
            # ENVIO_CORTE_SILENCIO.
            #
            # El audio se sigue guardando en el anillo para no perder el arranque
            # de la frase siguiente: si la primera sílaba queda justo por debajo
            # de la puerta, se recupera con el volcado.
            ultimo = self._ultima_cercana if self.umbral_cercano > 0 else self._ultimo_sonido
            if (ahora - ultimo) > ENVIO_CORTE_SILENCIO:
                self._prebuffer.append(pcm)
                # Se guarda SOLO el arranque, no un segundo y medio.
                #
                # El anillo mide 1,5 s porque eso es lo que hace falta en el otro
                # caso: al despertar con la palabra clave hay que recuperar el
                # «JARVIS» y lo que vino antes. Aquí el problema es distinto y
                # mucho más pequeño: la ventana ya está abierta y lo único que
                # puede perderse es la primera sílaba, si queda justo por debajo
                # de la puerta de sonido.
                #
                # Dejarlo en 1,5 s tenía un efecto contraproducente: se dejaba de
                # enviar silencio de forma continua, pero luego se soltaba un
                # golpe de 1,5 s de ese mismo silencio justo delante de la frase.
                # Eso es lo que llenaba el log de volcados grandes, y un golpe así
                # es justo lo que puede desconcertar al detector de la nube.
                while len(self._prebuffer) > BLOQUES_ARRANQUE:
                    self._prebuffer.popleft()
                self._volcar_prebuffer = True
                return False

            # Hay sonido: si veníamos de un silencio, lo guardado se vuelca junto
            # a este bloque (lo hace `tomar_prebuffer` desde el callback).
            if not self._volcar_prebuffer:
                self._prebuffer.clear()
            return True

        # ARMADO o DORMIDO: nada sale del equipo. Solo se busca la palabra clave.
        if self._estado == ARMADO:
            self._prebuffer.append(pcm)

        # Nivel máximo de habla visto desde el último informe, para diagnóstico.
        if hay_voz and rms > self._pico_habla:
            self._pico_habla = rms
        self._informar_diagnostico(ahora)

        # ¿Llegó una detección del hilo de reconocimiento? Se mira ANTES de la
        # puerta de energía: el resultado llega unos ms después del lote, y si
        # justo en ese momento el nivel ha caído, la puerta haría `return False`
        # y la llamada se quedaría sin atender hasta la frase siguiente.
        if self._consumir_clave():
            return self._activar_por_clave(pcm)

        # Puerta de energía: en silencio prolongado no se molesta al reconocedor.
        # Es lo que hace que el reposo sea de verdad barato en CPU. El margen tras
        # el último sonido evita cortar la frase en las pausas naturales del habla.
        en_habla = (ahora - self._ultimo_sonido) < SILENCIO_CORTE
        if not en_habla:
            if self._buf_vosk:
                self._buf_vosk.clear()
            if self._vosk is not None and not self._reconocedor_limpio:
                # Frase terminada sin llamada: se reinicia para que el audio viejo
                # no se mezcle con la frase siguiente. Va por la cola porque el
                # reconocedor es propiedad del hilo de reconocimiento.
                self._encolar_vosk(self._RESET)
                self._reconocedor_limpio = True
            return False

        self._buf_vosk.extend(pcm)
        self._reconocedor_limpio = False

        lote = VOSK_LOTE_DORMIDO if self._estado == DORMIDO else VOSK_LOTE_ARMADO
        minimo = int(self.sample_rate * 2 * lote)   # int16 mono
        if len(self._buf_vosk) >= minimo:
            audio = bytes(self._buf_vosk)
            self._buf_vosk.clear()
            self._ultimo_vosk = ahora
            self._lotes_vosk += 1
            # Solo se ENTREGA el lote: la inferencia ocurre en otro hilo y su
            # resultado se recoge en esta misma vuelta o en una de las
            # siguientes (unas pocas decenas de ms después, sobre un lote de
            # 250 ms). El callback del micrófono no espera a nadie.
            self._encolar_vosk(audio)

        # Segunda oportunidad en la misma vuelta: si el lote que se acaba de
        # entregar ya venía resuelto (cola vacía y hilo libre), se atiende aquí
        # sin esperar al bloque siguiente.
        if self._consumir_clave():
            return self._activar_por_clave(pcm)
        return False

    def _activar_por_clave(self, pcm: bytes) -> bool:
        """Abre la ventana de atención porque se reconoció la palabra clave."""
        # Venía del reposo: se retiene el audio para no contestarle a una
        # llamada a secas. Desde ARMADO se transmite ya, como siempre.
        venia_dormido = self._estado == DORMIDO
        # La retención solo tiene sentido con la escucha continua encendida: es
        # el camino ACTIVO de `procesar` quien decide si se vuelca o se tira, y
        # ese camino no se recorre con la escucha continua apagada. Retener ahí
        # dejaría el audio guardado para siempre sin que nadie lo suelte.
        self.activar("palabra clave", con_prebuffer=True,
                     retener=venia_dormido and self.continua)
        if self._on_wake:
            try:
                self._on_wake(venia_dormido)
            except Exception:
                pass
        # Al retener, este bloque tampoco sale: entra en la cola de espera.
        if self._reteniendo:
            self._retenido.append(pcm)
            return False
        return True

    def _detectar_clave(self, audio: bytes) -> bool:
        if self._vosk is None or not audio:
            return False
        try:
            if self._vosk.AcceptWaveform(audio):
                texto = json.loads(self._vosk.Result()).get("text", "")
            else:
                texto = json.loads(self._vosk.PartialResult()).get("partial", "")
        except Exception:
            return False

        if _contiene_clave(texto):
            self._fallos_clave = 0
            return True

        # No era una llamada. Se anota para el informe: si el usuario dice que no
        # le oye, el log muestra si Vosk estaba oyendo "javier" en lugar de
        # "jarvis" (problema de gramática) o si no oía absolutamente nada
        # (problema de micrófono o de umbral). Son arreglos muy distintos.
        texto = (texto or "").strip()
        if texto and texto != self._ultimo_texto_vosk:
            self._ultimo_texto_vosk = texto
            self._fallos_clave += 1
        return False

    def _informar_diagnostico(self, ahora: float):
        """Deja una línea en el log cada INFORME_CLAVE_SEG, si hubo actividad.

        Solo se emite cuando de verdad se oyó hablar y no se reconoció ninguna
        llamada, que es justo el caso que hay que poder depurar. En uso normal no
        aparece nada y el log no se llena.
        """
        if ahora - self._ultimo_informe < INFORME_CLAVE_SEG:
            return
        self._ultimo_informe = ahora
        # La condición es solo "se oyó hablar y no se reconoció ninguna llamada".
        # Ya NO se exige que Vosk haya devuelto texto: el caso en que no devuelve
        # nada es justamente el más grave (reconocedor muerto o sin audio) y era el
        # único que no se informaba.
        if self._pico_habla <= 0:
            self._lotes_vosk = 0
            return
        self._log(
            f"[ATENCIÓN] {self._estado}: se oyó habla pero ninguna llamada en "
            f"{INFORME_CLAVE_SEG:.0f}s. pico={self._pico_habla:.5f} "
            f"umbral={self._umbral_vivo:.5f} ruido={(self._piso_ruido or 0):.5f} "
            f"lotes a Vosk={self._lotes_vosk} "
            f"reconocedor={'ok' if self._vosk is not None else 'NO CARGADO'} "
            f"último texto={self._ultimo_texto_vosk!r}"
        )
        if self._lotes_vosk == 0:
            self._log("[ATENCIÓN] ⚠ Vosk no recibió NI UN lote de audio pese a "
                      "haber habla: el fallo está antes del reconocedor.")

        # Autocuración del hilo reconocedor. Si murió, la palabra clave deja de
        # funcionar para siempre y sin una sola línea en el log: los lotes se
        # encolan, nadie los consume, la cola se llena y se van descartando. Es
        # indistinguible de "no me oye" desde fuera, así que se comprueba y se
        # levanta de nuevo en vez de esperar a que el usuario reinicie.
        if self._vosk is not None:
            vivo = self._hilo_vosk is not None and self._hilo_vosk.is_alive()
            if not vivo:
                self._log("[ATENCIÓN] ⚠ El hilo de la palabra clave estaba "
                          "muerto. Lo reinicio.")
                self._arrancar_hilo_vosk()
        self._pico_habla = 0.0
        self._fallos_clave = 0
        self._lotes_vosk = 0

    def tomar_prebuffer(self) -> Iterable[bytes]:
        """Devuelve (una sola vez) el audio previo a la palabra clave.

        Sin esto se perdería el arranque de la frase y JARVIS oiría preguntas a
        medias, que es justo lo que hace que un asistente parezca torpe.

        Incluye también el audio retenido durante la gracia del despertar, en
        orden: primero lo anterior al nombre, después lo que se dijo mientras se
        esperaba. Si la llamada fue a secas, ese retenido ya se descartó.
        """
        bloques: list[bytes] = []
        if self._volcar_prebuffer:
            self._volcar_prebuffer = False
            bloques.extend(self._prebuffer)
            self._prebuffer.clear()
        if self._retenido and not self._reteniendo:
            bloques.extend(self._retenido)
            self._retenido = []
        return bloques

    def microfono_en_pausa(self, motivo: str = ""):
        """El audio del micrófono ha dejado de llegar a `procesar`.

        La llama el callback cuando se cierra la puerta antes del gestor: mientras
        JARVIS habla, o con el micrófono silenciado. Hay que avisar porque el
        prebuffer se queda CONGELADO con lo último que entró, y ese audio envejece
        sin que nada lo tire.

        El fallo que esto arregla: JARVIS habla (o la usuaria silencia un rato),
        el anillo conserva 1,5 s de audio de ANTES, y al volcarse más tarde se
        entrega pegado al bloque actual. La nube recibe entonces un flujo continuo
        con dos frases de momentos distintos y resuelve el turno alrededor de la
        vieja: JARVIS contesta a la pregunta anterior. Audio de hace rato nunca es
        el arranque de la frase de ahora, así que se descarta.

        SOLO se toca el prebuffer, y eso es deliberado. La primera versión también
        limpiaba el buffer del reconocedor y ponía `_ultimo_sonido` a cero, y eso
        rompió la palabra clave: en un log real apareció «Vosk no recibió NI UN
        lote de audio pese a haber habla» con lotes=0. El motivo es que JARVIS
        habla a ráfagas, así que la puerta se cierra y se abre muchas veces por
        turno; en cada cierre se borraba el audio que el reconocedor llevaba
        acumulado y se reiniciaba su puerta de energía, de modo que la palabra
        clave llegaba partida y no se reconocía nunca.

        El prebuffer y el reconocedor resuelven problemas distintos: uno es lo que
        se manda a la nube y el otro es la detección LOCAL del nombre. La pausa
        solo invalida el primero. El reconocedor ya se limpia solo por dos vías —el
        centinela `_RESET` de los cambios de estado y el corte por silencio de
        `SILENCIO_CORTE`— y no necesita ayuda de aquí.
        """
        if self._prebuffer:
            self._prebuffer.clear()
        self._volcar_prebuffer = False

    def aplicar_config(self, cfg: dict):
        """Recarga los parámetros cuando el usuario guarda los ajustes."""
        cfg = cfg or {}
        self.ventana_seg = float(cfg.get("attention_window_sec", self.ventana_seg))
        self.gracia_voz = float(cfg.get("attention_voice_grace_sec", self.gracia_voz))
        self.techo_voz = float(cfg.get("attention_voice_cap_sec", self.techo_voz))
        self.vad_umbral = float(cfg.get("attention_vad_threshold", self.vad_umbral))
        self.umbral_cercano = float(cfg.get("attention_near_threshold", self.umbral_cercano))
        nueva = bool(cfg.get("continuous_listening", self.continua))
        if nueva != self.continua:
            self.continua = nueva
            if nueva:
                self.armar("ajustes")
            else:
                self.activar("ajustes")


_TILDES = str.maketrans("áéíóúü", "aeiouu")


def _contiene_clave(texto: str) -> bool:
    """¿Aparece la llamada en lo que transcribió Vosk?

    Se normalizan tildes porque el modelo español las emite a veces y
    una comparación literal las dejaría fuera.

    Las apariciones precedidas por un determinante (_ANTES_DE_DIA) se descartan:
    ahí "viernes" es el día de la semana, no el nombre del asistente.
    """
    t = (texto or "").lower().translate(_TILDES)
    if not t:
        return False
    palabras = t.split()
    for i, w in enumerate(palabras):
        if not any(p in w for p in PALABRAS_CLAVE):
            continue
        # "el viernes", "hasta el viernes", "los viernes por la tarde": es la
        # fecha, no una llamada. Se mira solo la palabra inmediatamente
        # anterior; con eso alcanza, porque el determinante siempre va pegado.
        if i and palabras[i - 1] in _ANTES_DE_DIA:
            continue
        return True
    return False
