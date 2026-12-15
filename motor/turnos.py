"""motor/turnos.py — DUEÑO ÚNICO de las decisiones de tiempo: cuándo callar, cuándo dar por muerto un turno.

Problema que resuelve: en V3 había ~6 vigilantes independientes (mudez, post-herramienta, estancado, "Pensando",
GoAway…) con temporizadores propios que se pisaban (un empujón hacía hablar de nuevo a VIERNES justo después de
que el usuario lo callara). Constitución, regla 7: aquí vive todo, y solo aquí.

Estados: ESCUCHANDO · USUARIO_HABLA · PENSANDO · HABLANDO · HERRAMIENTA   (el nombre para la esfera se traduce en `nombre_ui`).

Interrupción (usuario habla encima de VIERNES):
  1. El micrófono YA está limpio de eco (audio_io). Si su nivel supera max(nivel_min, residuo·factor) durante
     `ms` seguidos -> se PAUSA la voz (con desvanecido, sin borrar lo pendiente).
  2. Si el servidor confirma (transcribe al usuario o manda `interrupted`) -> se CORTA de verdad y se descarta lo que
     quede de ese turno del lado del servidor.
  3. Si en `confirmar_ms` no confirma nada -> era falsa alarma (eco/ruido): se REANUDA donde iba.

Supervisor de mudez (un solo lugar): 1 empujón y, si sigue mudo, reconexión reenviando lo que dijo el usuario.
Nunca se empuja durante el descarte de una interrupción ni en los 25 s siguientes a una.
"""
from __future__ import annotations

import time
from typing import Callable, Optional

from . import config, metricas

ESCUCHANDO, USUARIO_HABLA, PENSANDO, HABLANDO, HERRAMIENTA = (
    "ESCUCHANDO", "USUARIO_HABLA", "PENSANDO", "HABLANDO", "HERRAMIENTA")
_A_UI = {ESCUCHANDO: "LISTENING", USUARIO_HABLA: "LISTENING", PENSANDO: "THINKING",
         HABLANDO: "SPEAKING", HERRAMIENTA: "THINKING"}


def nombre_ui(estado: str) -> str:
    return _A_UI.get(estado, "LISTENING")


class Turnos:
    UMBRAL_VOZ = 0.006          # nivel (limpio, sin ganancia) que cuenta como "voz" para medir M1 local

    def __init__(self, cfg: dict, audio, empujar: Callable[[str], None], reconectar: Callable[[Optional[str]], None],
                 on_estado: Callable[[str, str], None], log: Callable[[str], None] = print):
        self.cfg_i, self.cfg_s = cfg["interrupcion"], cfg["supervisor"]
        # Filtro de ruido: la voz de fondo no pausa ni corta a VIERNES (0 = como antes).
        self.umbral_cercano = config.umbral_cercano(cfg.get("atencion"))
        self.audio = audio
        self._empujar, self._reconectar, self._on_estado, self.log = empujar, reconectar, on_estado, log
        self.estado = ESCUCHANDO
        self.turno_abierto = False           # el servidor sigue generando este turno
        self.descartando = False             # tras cortar: lo que llegue del turno viejo se tira
        self.herramientas = 0
        self.texto_usuario = ""              # lo dicho en este turno (para reenviarlo si hay mudez)
        self._t_texto = 0.0                  # último trozo transcrito del usuario
        self._t_voz_local = 0.0              # última vez que el micrófono oyó voz (sin VIERNES hablando)
        self._t_ult_audio = 0.0              # último audio del modelo
        self._hubo_audio = True              # ¿ya contestó a lo último que se le dijo?
        self._t_barge_ini = 0.0
        self._cont_ms = 0
        self._cont_silencio_voz = 0
        self._residuo = 0.0
        self._barge_t = 0.0                  # >0: posible interrupción ARMADA (micrófono abierto al servidor, voz SIN pausar)
        self._texto_modelo = ""
        self._t_usuario_real = 0.0           # última transcripción del usuario que NO es eco de VIERNES              # lo último que dijo VIERNES (para reconocer su propio eco transcrito)
        self._t_ult_interrupcion = 0.0
        self._paso_mudez = 0
        self._paso_estancado = 0
        self._t_empujon = 0.0
        self._t_voz_encima = 0.0             # última vez que el micrófono (limpio) superó el umbral MIENTRAS VIERNES hablaba
        self._t_usuario_visto = 0.0          # última transcripción del usuario (aunque se ignore para la mudez)
        self._t_inicio_modelo = 0.0          # cuándo empezó a sonar el turno actual del modelo
        self._tool_en_turno = False          # este turno usó herramientas (su latencia se mide aparte: `hueco`)
        self._post_herramienta = False       # devolvimos una herramienta y el modelo aún no ha vuelto a hablar
        self._t_fin_herramienta = 0.0
        self._t_reproduciendo = 0.0          # última vez que sonó voz (base del detector de estancamiento)
        # Detector de «sordera» (4-nov-2026): tras una interrupción el servidor siguió conectado pero dejó de
        # transcribir y de contestar; VIERNES quedó en USUARIO_HABLA para siempre (45 s de voz enviada, 0 respuestas)
        # y el supervisor de mudez no actuaba porque nunca llegó texto del usuario. Aquí se cuenta la voz que SÍ
        # salió hacia el servidor sin que él diera ninguna señal de vida.
        self._sordo_ini = 0.0
        self._sordo_voz_ms = 0
        self._t_sordo_ult = 0.0
        self._t_sordera = 0.0

    def _sordo_reset(self) -> None:
        self._sordo_ini, self._sordo_voz_ms, self._t_sordo_ult = 0.0, 0, 0.0

    def on_audio_enviado(self, nivel: float) -> None:
        """Un bloque de micrófono que salió hacia el servidor (llamado por el Motor tras enviarlo)."""
        ahora = time.monotonic()
        if nivel < float(self.cfg_s.get("sordera_nivel", 0.02)):
            if self._sordo_ini and ahora - self._t_sordo_ult > 4.0:
                self._sordo_reset()             # pausa larga: lo anterior no cuenta
            return
        if not self._sordo_ini:
            self._sordo_ini = ahora
        self._sordo_voz_ms += 10
        self._t_sordo_ult = ahora

    # ------------------------------------------------------------------ estado
    def _ir(self, nuevo: str, motivo: str = "") -> None:
        if nuevo != self.estado:
            metricas.registrar("estado", de=self.estado, a=nuevo, motivo=motivo)
            self.estado = nuevo
            self._on_estado(nuevo, motivo)

    def foto(self) -> dict:
        """Banderas internas para diagnosticar un silencio (se guardan con el evento de mudez)."""
        ahora = time.monotonic()
        edad = lambda t: round(ahora - t, 1) if t else None
        return {"estado": self.estado, "turno_abierto": self.turno_abierto, "descartando": self.descartando,
                "herramientas": self.herramientas, "s_desde_audio": edad(self._t_ult_audio),
                "s_desde_texto_usuario": edad(self._t_texto), "cola_audio_s": round(self.audio.pendiente_s, 2),
                "pausado": self.audio.pausado, "barge_pendiente": bool(self._barge_t)}

    # ------------------------------------------------------------------ eventos del servidor
    def on_usuario_texto(self, texto: str) -> None:
        # Transcripción del usuario MIENTRAS VIERNES habla y sin pausa local pendiente: es alguien hablando encima
        # (o eco): el servidor decidirá si corta (`interrupted`). No es una frase nueva ni se le debe tratar como
        # "sin respuesta": antes esto reiniciaba el contador de mudez a media respuesta y disparaba un empujón y
        # hasta una reconexión con 24 s de voz aún pendientes (visto en la prueba real).
        self._t_usuario_visto = time.monotonic()
        self._sordo_reset()
        if not self._es_eco_propio(texto):
            self._t_usuario_real = self._t_usuario_visto
        # Si el audio estaba sonando o pausado por sospecha:
        sonando_o_pausado = self.audio.reproduciendo or getattr(self.audio, "pausado", False) or self.audio.pendiente_s > 0.2
        if sonando_o_pausado or self._barge_t:
            if self._es_eco_propio(texto):
                metricas.registrar("barge_falso", via="eco_transcrito", texto=texto[:40])
                if getattr(self.audio, "pausado", False):
                    self.audio.reanudar()
                self._barge_t = 0.0
                return
            self._confirmar_barge("usuario_texto")
        if self.estado in (ESCUCHANDO, PENSANDO, USUARIO_HABLA):
            self._ir(USUARIO_HABLA, "transcripcion")
        if self._hubo_audio:                 # empieza una frase nueva del usuario
            self.texto_usuario = ""
            self._hubo_audio = False
            self._tool_en_turno = False
            self._post_herramienta = False
            self._paso_mudez = 0
        self.texto_usuario = (self.texto_usuario + " " + texto).strip()
        self._t_texto = time.monotonic()

    def on_modelo_audio(self) -> bool:
        """True = reproducir este trozo. False = descartarlo (turno viejo tras una interrupción)."""
        if self.descartando:
            return False
        ahora = time.monotonic()
        if not self._hubo_audio and self.herramientas == 0:
            if self._t_texto and not self._tool_en_turno:      # con herramienta: se mide como `hueco`
                metricas.registrar("primer_audio", seg=ahora - self._t_texto,
                                   seg_local=(ahora - self._t_voz_local) if self._t_voz_local else None,
                                   con_herramienta=self._tool_en_turno)
        if not self.turno_abierto:
            self._t_inicio_modelo = ahora
        self._hubo_audio = True
        self._post_herramienta = False
        self._sordo_reset()
        self.turno_abierto = True
        self._t_ult_audio = ahora
        self._paso_mudez = self._paso_estancado = 0
        if self.estado != HABLANDO:
            self._ir(HABLANDO, "audio_modelo")
        return True

    def on_turno_completo(self) -> None:
        self.turno_abierto = False
        self.descartando = False
        if self._post_herramienta:
            self._post_herramienta = False
            self._hubo_audio = True
            if self.estado == PENSANDO and self.herramientas == 0:
                self._ir(ESCUCHANDO, "sin_pendientes_post_herramienta")
        else:
            self._hubo_audio = True
        metricas.registrar("turno_completo")

    def on_interrumpido(self) -> None:
        """El servidor canceló el turno (oyó al usuario o ruido)."""
        ahora = time.monotonic()
        # Evidencia de voz del usuario:
        # 1. El micrófono local detectó voz por encima del umbral (barge armado o audio pausado)
        # 2. Hubo nivel de voz por encima del umbral durante la respuesta actual
        # 3. Llegó transcripción de texto del usuario reciente
        habia_pausa = (self._barge_t > 0) or getattr(self.audio, "pausado", False)
        reciente_voz = (self._t_voz_encima > self._t_inicio_modelo and (ahora - self._t_voz_encima) < 2.5)
        reciente_texto = (self._t_usuario_real > self._t_inicio_modelo and (ahora - self._t_usuario_real) < 2.5)
        con_evidencia = habia_pausa or reciente_voz or reciente_texto
        if not con_evidencia and (self.audio.reproduciendo or self.audio.pendiente_s > 0.3):
            # Corte espurio sin ninguna señal de voz en el micrófono local ni texto del usuario.
            metricas.registrar("corte", causa="espurio", a_mitad=True, pendiente_s=self.audio.pendiente_s)
            self.turno_abierto = False
            self.descartando = False
            self._hubo_audio = True
            return
        self._confirmar_barge("servidor_interrumpido")
        causa = "usuario" if con_evidencia else "servidor"
        metricas.registrar("corte", causa=causa, a_mitad=self.audio.reproduciendo or self.audio.pendiente_s > 0)
        self.audio.cortar()
        self.turno_abierto = False
        self.descartando = True
        self._hubo_audio = True
        if not con_evidencia:
            self._ir(ESCUCHANDO, "interrumpido")

    def on_herramienta(self, delta: int) -> None:
        self.herramientas = max(0, self.herramientas + delta)
        self._sordo_reset()
        if delta > 0:
            self._tool_en_turno = True
        if self.herramientas > 0:
            self._ir(HERRAMIENTA, "herramienta")
        elif self.estado == HERRAMIENTA:
            self._ir(PENSANDO, "herramienta_fin")
        if delta < 0 and self.herramientas == 0:
            self._post_herramienta = True
            self._hubo_audio = False
            self._t_fin_herramienta = time.monotonic()
        self._t_ult_audio = time.monotonic()

    # ------------------------------------------------------------------ micrófono (llamado en el bucle asyncio)
    def on_bloque_mic(self, nivel_limpio: float, hablando: bool, nivel_crudo: float | None = None) -> None:
        ahora = time.monotonic()
        if not hablando:
            umbral = getattr(self.audio, "umbral_voz", lambda: self.UMBRAL_VOZ)()
            if nivel_limpio > umbral:
                self._t_voz_local = ahora
            self._cont_ms = 0
            # Si estábamos en pausa por sospecha y el usuario sigue hablando en el silencio del cuarto:
            if self._barge_t and getattr(self.audio, "pausado", False):
                # Antes bastaba el umbral de sala (~0.003): la tele confirmaba la pausa y cortaba la respuesta.
                if nivel_limpio > max(umbral, self.umbral_cercano):
                    self._cont_silencio_voz += 10
                    # 150 ms de voz sostenida en silencio confirman que es el usuario: corte definitivo
                    if self._cont_silencio_voz >= 150:
                        self._confirmar_barge("voz_confirmada_en_silencio")
                else:
                    self._cont_silencio_voz = 0
            return

        self._cont_silencio_voz = 0
        if self._residuo == 0.0:
            self._residuo = min(0.008, nivel_limpio)
        umbral = max(float(self.cfg_i["nivel_min"]), self._residuo * float(self.cfg_i["factor_residuo"]), self.umbral_cercano)

        # Calentamiento inicial (~350 ms): el cancelador de eco WebRTC se adapta.
        if ahora - self._t_inicio_modelo < float(self.cfg_i.get("calentamiento_s", 0.35)):
            self._residuo = min(0.018, 0.9 * self._residuo + 0.1 * nivel_limpio)
            self._cont_ms = 0
            return

        if nivel_limpio > umbral:
            self._t_voz_encima = ahora

        if not self.cfg_i.get("activa", True) or self._barge_t:
            return

        if nivel_limpio > umbral:
            if self._cont_ms == 0:
                self._t_barge_ini = ahora
            self._cont_ms += 10
            if self._cont_ms >= int(self.cfg_i["ms"]):
                self._cont_ms = 0
                self._pausar_por_voz(ahora)
        else:
            self._cont_ms = 0
            if nivel_limpio < 0.015:
                self._residuo = 0.98 * self._residuo + 0.02 * nivel_limpio     # el residuo de eco se aprende

    def on_modelo_texto(self, texto: str) -> None:
        self._texto_modelo = (self._texto_modelo + " " + texto)[-600:]

    @staticmethod
    def _palabras(t: str) -> list[str]:
        import re
        return re.findall(r"[a-záéíóúñü]+", t.lower())

    COMANDOS_INTERACCION = frozenset({"si", "sí", "no", "para", "detente", "cancela", "espera", "ok", "vale", "dale", "hecho"})

    def _es_eco_propio(self, texto: str) -> bool:
        """¿La «voz del usuario» transcrita son palabras que acaba de decir VIERNES? (su eco por el altavoz)"""
        p = self._palabras(texto)
        if not p:
            return True
        if any(w in self.COMANDOS_INTERACCION for w in p):
            return False
        suyas = set(self._palabras(self._texto_modelo))
        return sum(1 for w in p if w in suyas) / len(p) >= 0.75

    def _pausar_por_voz(self, ahora: float) -> None:
        self._barge_t = ahora
        self._t_ult_interrupcion = ahora
        self.audio.pausar()
        metricas.registrar("barge_local", seg_a_silencio=(ahora - self._t_barge_ini) + 0.03)

    def _confirmar_barge(self, via: str) -> None:
        self._barge_t = 0.0
        self._cont_silencio_voz = 0
        self.audio.cortar()
        if self.turno_abierto:
            self.descartando = True          # lo que siga llegando de ese turno se tira
        self._residuo = 0.0
        self._ir(USUARIO_HABLA, "interrupcion_" + via)

    def interrumpir_manual(self) -> None:
        """Botón/tecla de detener: corta ya, sin esperar confirmación."""
        self._barge_t = time.monotonic()
        self._confirmar_barge("manual")

    # ------------------------------------------------------------------ supervisor (cada 100 ms)
    def tick(self) -> None:
        ahora = time.monotonic()
        if self.audio.reproduciendo:
            self._t_reproduciendo = ahora
        # 1) pausa por interrupción sin confirmar -> falsa alarma
        if self._barge_t and (ahora - self._barge_t) * 1000 > int(self.cfg_i["confirmar_ms"]):
            self._barge_t = 0.0
            self._residuo = max(self._residuo * 1.3, 0.008)             # aprende: eso era eco/ruido
            if getattr(self.audio, "pausado", False):
                self.audio.reanudar()
            metricas.registrar("barge_falso", via="sin_confirmacion")
        # 2) fin de la voz: turno completo y audio ya sonado
        if (self.estado == HABLANDO and not self.turno_abierto and not self.audio.reproduciendo
                and self.audio.pendiente_s <= 0.0):
            self._ir(ESCUCHANDO, "fin_de_voz")
        if self.estado == PENSANDO and self._hubo_audio and self.herramientas == 0 and not self.turno_abierto:
            self._ir(ESCUCHANDO, "sin_pendientes")
        # 2b) sordera: el servidor recibe voz pero no da ninguna señal (ni transcripción ni audio)
        if (self._sordo_ini and not self.turno_abierto and self.herramientas == 0 and not self.audio.reproduciendo
                and ahora - self._sordo_ini >= float(self.cfg_s.get("sordera_s", 12.0))
                and self._sordo_voz_ms >= int(self.cfg_s.get("sordera_voz_ms", 3000))):
            self._sordo_reset()
            if ahora - self._t_sordera >= 60.0:
                self._t_sordera = ahora
                metricas.registrar("mudez", paso="sordera", **self.foto())
                self.log("[TURNOS] El servidor no reacciona a la voz: reconecto con una sesión nueva.")
                self._paso_mudez = 2
                self._ir(ESCUCHANDO, "sordera")
                self._reconectar(None, True)
                return
        # 3) supervisor de mudez / estancamiento
        # Si hubo interrupción, no se empuja sobre lo interrumpido durante 25 s, a menos que el usuario haya dicho
        # una frase nueva después de la interrupción (_t_texto > _t_ult_interrupcion)
        bloqueado_por_interrupcion = (ahora - self._t_ult_interrupcion < 25.0) and (self._t_texto <= self._t_ult_interrupcion)
        if (self.descartando or self._barge_t or self.herramientas > 0
                or self.audio.reproduciendo or self.audio.pendiente_s > 0.05      # si suena, NO está mudo
                or bloqueado_por_interrupcion):
            return
        s = self.cfg_s
        if not self._hubo_audio and self._t_texto and bool(self.texto_usuario.strip()):
            espera = ahora - max(self._t_texto, self._t_fin_herramienta)
            if self.estado == USUARIO_HABLA and espera > 1.0:
                self._ir(PENSANDO, "usuario_callo")
            tope = float(s.get("mudez_post_herramienta_s", 15.0) if self._post_herramienta else s["mudez_empujon_s"])
            if self._paso_mudez == 0 and espera >= tope:
                self._paso_mudez = 1
                self._t_empujon = ahora
                metricas.registrar("mudez", paso="empujon", **self.foto())
                self.log("[TURNOS] Sin respuesta: un empujón.")
                if self._post_herramienta:
                    msg = ("[SISTEMA] El resultado de la herramienta ya fue entregado. "
                           "Respóndele al usuario con esa información ahora, breve, sin mencionar este aviso.")
                else:
                    msg = (f"[SISTEMA] No respondiste a lo último que dijo el usuario («{self.texto_usuario[:200]}»). "
                           "Respóndele ahora, breve, sin mencionar este aviso.")
                self._empujar(msg)
            elif self._paso_mudez == 1 and ahora - self._t_empujon >= float(s["mudez_reconexion_s"]):
                self._paso_mudez = 2
                metricas.registrar("mudez", paso="reconexion", **self.foto())
                self.log("[TURNOS] Sigue mudo: reconecto y le devuelvo lo que dijo el usuario.")
                self._reconectar(self.texto_usuario)
        elif self.turno_abierto and self.estado == HABLANDO and not self.audio.reproduciendo:
            # El modelo manda el audio MUCHO más rápido de lo que suena y cierra el turno cuando termina de sonar:
            # medido en V4, último trozo a los 3 s y `turn_complete` a los 13 s con la voz aún sonando. Por eso el
            # reloj de "quieto" cuenta desde que DEJÓ DE SONAR, no desde el último trozo recibido.
            quieto = ahora - max(self._t_ult_audio, self._t_reproduciendo)
            if self._paso_estancado == 0 and quieto >= float(s["estancado_s"]):
                self._paso_estancado = 1
                self._t_empujon = ahora
                metricas.registrar("mudez", paso="empujon", tipo="estancado", **self.foto())
                self._empujar("[SISTEMA] Te quedaste a mitad de la respuesta. Termina la idea en una frase corta, "
                              "sin repetir lo dicho y sin mencionar este aviso.")
            elif self._paso_estancado == 1 and ahora - self._t_empujon >= float(s["mudez_reconexion_s"]):
                self._paso_estancado = 2
                metricas.registrar("mudez", paso="reconexion", tipo="estancado", **self.foto())
                self._reconectar(None)
