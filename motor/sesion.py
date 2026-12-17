"""motor/sesion.py — conexión con Gemini Live (gemini-3.8-live): un solo lugar para hablar con el servidor.

Problema que resuelve: en V3 la sesión, el audio, los vigilantes y la interfaz vivían mezclados en `main.py`.
Aquí solo hay: conectar, enviar (audio, imagen, texto, respuestas de herramientas), recibir y traducir lo recibido
a EVENTOS simples. Qué hacer con esos eventos lo decide `nucleo`/`turnos`, nunca este módulo.

Requisitos de gemini-3.8-live aprendidos en V3 (no romper):
  · `send_client_content` SIEMPRE con `role: "user"` (sin él el servidor cierra con 1007).
  · NO enviar ningún turno sintético al abrir la sesión (provoca un saludo fantasma y desfasa el turno).
  · Audio por `send_realtime_input(audio=Blob(..., "audio/pcm;rate=16000"))`; imágenes por `video=`.
  · Imágenes solo entre turnos (durante una herramienta o mientras el modelo habla lo dejan mudo).
  · Una sesión con conversación muere a los ~8 min sin recibir nada (VIERNES en espera) y NO se puede reanudar:
    hay que abrir una nueva (ver _SESION_PERDIDA).
"""
from __future__ import annotations

import asyncio
import time
from typing import Callable, Optional

from google import genai
from google.genai import errors, types

from . import metricas

# El servidor ya no tiene la sesión: reanudarla con ese handle falla SIEMPRE. Medido en la app instalada
# (registro.log y metricas.jsonl, 21-28 oct): unos 8 min (458-480 s) después de que VIERNES dejara de enviar audio
# (en espera), el servidor cortó con «1008 Requested entity was not found» y rechazó cada reanudación con «1008
# BidiGenerateContent session not found or expired». Como el handle no se soltaba: 1.845 reintentos fallidos en 14
# rachas, y VIERNES sin conexión de 5 a 140 min (hasta que un 1011 soltaba el handle) o hasta cerrar la app (5 veces).
# Sin handle, la sesión nueva conectó a la primera las 13 veces.
_SESION_PERDIDA = ("not found", "expired", "already exists", "invalid session handle")
# Cuota agotada o llave inválida/sin permiso: lo único que se arregla cambiando de llave. El código 1008 por sí
# solo no lo indica: el servidor también lo usa para la sesión perdida, y ahí rotar de llave no sirve.
_CUOTA_O_LLAVE = ("quota", "429", "resource_exhausted", "api key", "api_key", "permission", "403")



def _codigo_api(code) -> str:
    """Código de idioma que la API de audio acepta de verdad.

    Devuelve el español soportado si el valor guardado no se reconoce, y el
    idioma del sistema cuando el modo es "automático".
    """
    try:
        from config.idiomas import normalizar_idioma, IDIOMA_AUTO, IDIOMA_DEFAULT
    except Exception:
        return "es-US"
    code = normalizar_idioma(code)
    if code and code != IDIOMA_AUTO:
        return code
    if code == IDIOMA_AUTO:
        # Punto de partida del reconocimiento: el idioma del sistema, si está
        # soportado. El modelo cambia de idioma solo, por prompt.
        try:
            import locale
            base = normalizar_idioma((locale.getdefaultlocale()[0] or "").replace("_", "-"))
            if base and base != IDIOMA_AUTO:
                return base
        except Exception:
            pass
    return IDIOMA_DEFAULT


def _cfg_vad(cfg: dict) -> dict:
    silencio = max(200, min(2000, int(cfg.get("vad_silencio_ms", 750))))
    ini = "START_SENSITIVITY_" + ("HIGH" if str(cfg.get("vad_inicio", "LOW")).upper() == "HIGH" else "LOW")
    fin = "END_SENSITIVITY_" + ("HIGH" if str(cfg.get("vad_fin", "LOW")).upper() == "HIGH" else "LOW")
    padding = 120 if ini.endswith("LOW") else 40
    return dict(start_of_speech_sensitivity=ini, end_of_speech_sensitivity=fin,
                prefix_padding_ms=padding, silence_duration_ms=silencio)


class Sesion:
    def __init__(self, cfg: dict, llaves, construir_prompt: Callable[[], str],
                 declaraciones: Callable[[], list], on_evento: Callable[..., None], log: Callable[[str], None] = print):
        self.cfg, self.llaves = cfg, llaves
        self._prompt, self._decl = construir_prompt, declaraciones
        self.on_evento = on_evento
        self.log = log
        self.s = None
        self.conectada = asyncio.Event()
        self._reconectar = asyncio.Event()
        self._audio_q: asyncio.Queue = asyncio.Queue(maxsize=400)
        self._handle: Optional[str] = None
        self.perdidos = 0
        self.conexiones = 0
        self._fallos_1011 = 0
        self._con_thinking = bool(cfg.get("thinking_budget_cero", True))

    # ------------------------------------------------------------------ configuración
    def _config(self) -> types.LiveConnectConfig:
        c = self.cfg
        kw: dict = dict(
            response_modalities=["AUDIO"],
            output_audio_transcription=types.AudioTranscriptionConfig(),
            input_audio_transcription=types.AudioTranscriptionConfig(),
            system_instruction=self._prompt(),
            temperature=float(c.get("temperatura", 0.6)),
        )
        decl = self._decl()
        if decl:
            kw["tools"] = [{"function_declarations": decl}]
        try:
            sp = types.SpeechConfig(voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=c.get("voz", "Algenib"))))
            try:
                # El código se NORMALIZA antes de mandarlo. La API solo acepta
                # su propia lista: "es-ES" (el valor por defecto que traía este
                # archivo) y "auto" no están en ella, y un código que no acepta
                # cierra la sesión con un 1007 que la deja reintentando en
                # bucle. "auto" además no es un idioma, es una regla de
                # conducta: para el reconocimiento se usa un idioma concreto y
                # del cambio en caliente se encarga el modelo por prompt.
                sp.language_code = _codigo_api(c.get("idioma"))
            except Exception:
                pass
            kw["speech_config"] = sp
        except Exception as e:
            self.log(f"[SESION] voz no aplicada: {e}")
        try:
            kw["realtime_input_config"] = types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(**_cfg_vad(c)),
                activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS,
            )
        except Exception:
            kw["realtime_input_config"] = {"automatic_activity_detection": {
                k: v for k, v in _cfg_vad(c).items()}}
        if hasattr(types, "SessionResumptionConfig"):
            try:
                kw["session_resumption"] = types.SessionResumptionConfig(handle=self._handle or None)
            except Exception:
                pass
        # 4-nov-2026: el servidor empezó a cerrar con «1007 Thinking budget is not supported for this model» en
        # cada conexión (VIERNES oía «Viernes» pero nunca conectaba). Solo los 2.5 admiten presupuesto; si aun así
        # lo rechaza una vez, no se vuelve a enviar.
        if self._con_thinking and "2.5" in str(c.get("modelo", "")):
            try:
                kw["thinking_config"] = types.ThinkingConfig(thinking_budget=0)
            except Exception:
                pass
        try:
            fijo = int(len(kw["system_instruction"]) / 3.6) + 2500
            kw["context_window_compression"] = types.ContextWindowCompressionConfig(
                trigger_tokens=fijo + 32000, sliding_window=types.SlidingWindow(target_tokens=fijo + 10000))
        except Exception:
            pass
        return types.LiveConnectConfig(**kw)

    # ------------------------------------------------------------------ envío (seguro desde el bucle)
    def enviar_audio(self, pcm: bytes) -> None:
        try:
            self._audio_q.put_nowait(pcm)
        except asyncio.QueueFull:
            self.perdidos += 1

    async def enviar_imagen(self, jpeg: bytes) -> None:
        if self.s is not None:
            await self.s.send_realtime_input(video=types.Blob(data=jpeg, mime_type="image/jpeg"))

    async def enviar_texto(self, texto: str, turno_completo: bool = True) -> None:
        if self.s is not None:
            await self.s.send_client_content(
                turns=[types.Content(role="user", parts=[types.Part(text=texto)])], turn_complete=turno_completo)

    async def enviar_imagen_con_texto(self, jpeg: bytes, texto: str, turno_completo: bool) -> None:
        if self.s is not None:
            await self.s.send_client_content(
                turns=[types.Content(role="user", parts=[
                    types.Part(inline_data=types.Blob(data=jpeg, mime_type="image/jpeg")), types.Part(text=texto)])],
                turn_complete=turno_completo)

    async def enviar_respuestas_herramienta(self, respuestas: list) -> None:
        if self.s is not None:
            await self.s.send_tool_response(function_responses=respuestas)

    def reconectar(self, borrar_handle: bool = False) -> None:
        """Pide reconectar en cuanto se pueda (lo llama el supervisor)."""
        if borrar_handle:
            self._handle = None
        while not self._audio_q.empty():
            try:
                self._audio_q.get_nowait()
            except asyncio.QueueEmpty:
                break
        self._reconectar.set()

    # ------------------------------------------------------------------ bucles
    async def _bucle_envio(self):
        while True:
            trozo = await self._audio_q.get()
            partes = [trozo]
            while len(partes) < 6:
                try:
                    partes.append(self._audio_q.get_nowait())
                except asyncio.QueueEmpty:
                    break
            if self.s is not None:
                await self.s.send_realtime_input(
                    audio=types.Blob(data=b"".join(partes), mime_type="audio/pcm;rate=16000"))

    async def _bucle_recepcion(self):
        while True:
            r = await self.s._receive()
            if not r:
                break
            sru = getattr(r, "session_resumption_update", None)
            if sru is not None and getattr(sru, "resumable", False) and getattr(sru, "new_handle", None):
                self._handle = sru.new_handle
            if getattr(r, "go_away", None) is not None:
                self.on_evento("go_away", resta=str(getattr(r.go_away, "time_left", "")))
                self._reconectar.set()
            um = getattr(r, "usage_metadata", None)
            if um is not None and getattr(um, "total_token_count", None):
                self._registrar_uso(um)
            if r.data:
                self.on_evento("modelo_audio", pcm=r.data)
            sc = r.server_content
            if sc is not None:
                if getattr(sc, "interrupted", False):
                    self.on_evento("interrumpido")
                if sc.input_transcription and sc.input_transcription.text:
                    self.on_evento("usuario_texto", texto=sc.input_transcription.text)
                if sc.output_transcription and sc.output_transcription.text:
                    self.on_evento("modelo_texto", texto=sc.output_transcription.text)
                if sc.turn_complete:
                    self.on_evento("turno_completo")
            if r.tool_call:
                self.on_evento("herramienta", fcs=list(r.tool_call.function_calls))
        # Fin limpio del stream del servidor (cierre sin excepción): pedir reconexión ordenada
        self._reconectar.set()

    def _registrar_uso(self, um) -> None:
        try:
            from core import uso_modelos
            uso_modelos.registrar("gemini", str(self.cfg.get("modelo", "gemini-live")).replace("models/", ""),
                                  "conversacion", getattr(um, "prompt_token_count", 0) or 0,
                                  getattr(um, "response_token_count", 0) or 0)
        except Exception:
            pass

    async def _esperar_reconexion(self):
        await self._reconectar.wait()
        raise RuntimeError("reconexión solicitada")

    # ------------------------------------------------------------------ ciclo de vida
    async def ejecutar(self):
        """Conecta, sirve y reconecta para siempre (reanudando la sesión con el handle guardado mientras el servidor la tenga)."""
        espera, fallos = 1.0, 0
        while True:
            self._reconectar.clear()
            self.conectada.clear()
            while not self._audio_q.empty():
                try:
                    self._audio_q.get_nowait()
                except asyncio.QueueEmpty:
                    break
            llave = self.llaves.activa()
            if not llave:
                self.log("[SESION] No hay llave de Gemini. Revisa `llaves_desde` en config/motor.json.")
                await asyncio.sleep(5)
                continue
            t0 = time.monotonic()
            reanudando = bool(self._handle)
            abierta = False
            try:
                # v1beta explícito: con google-genai 3.9 la versión por defecto da HTTP 404 en Live.
                cli = genai.Client(api_key=llave, http_options={"api_version": "v1beta"})
                async with cli.aio.live.connect(model=self.cfg.get("modelo", "models/gemini-3.8-live"),
                                                config=self._config()) as s:
                    abierta = True
                    self.s = s
                    self.conexiones += 1
                    self.conectada.set()
                    self.log(f"[SESION] Conectada (llave #{self.llaves.indice()}, conexión {self.conexiones}).")
                    metricas.registrar("sesion", tipo="conectada", n=self.conexiones, reanudada=reanudando)
                    self.on_evento("conectada", n=self.conexiones)
                    async with asyncio.TaskGroup() as tg:
                        tg.create_task(self._bucle_envio())
                        tg.create_task(self._bucle_recepcion())
                        tg.create_task(self._esperar_reconexion())
            except* Exception as eg:
                msg = " | ".join(str(e)[:160] for e in eg.exceptions)
                pedida = "reconexión solicitada" in msg
                if not pedida:
                    self.log(f"[SESION] Caída: {msg}")
                    bajo = msg.lower()
                    tenia_handle = bool(self._handle)
                    if "thinking" in bajo and self._con_thinking:
                        self._con_thinking = False
                        self.log("[SESION] El modelo no acepta thinking_budget: reconecto sin él.")
                    if any(k in bajo for k in _CUOTA_O_LLAVE):
                        self.llaves.rotar("cuota/llave")
                    # Con ese handle no se vuelve a conectar si el servidor dice que la sesión ya no existe, o si
                    # rechazó reanudarla al abrir (cualquier error suyo antes de abrir). Un corte de red (1006: se
                    # cerró sin respuesta del servidor) o un fallo al conectar conservan el handle: ahí la
                    # reanudación sí funciona y VIERNES no pierde el hilo de la conversación.
                    rechazada = reanudando and not abierta and any(
                        isinstance(e, errors.APIError) and getattr(e, "code", None) != 1006 for e in eg.exceptions)
                    if any(k in bajo for k in _SESION_PERDIDA) or rechazada or "1007" in msg:
                        self._handle = None
                    if "1011" in msg or "internal error" in bajo:
                        # Error interno del servidor al (re)conectar: un handle de reanudación en mal estado lo
                        # repite sin fin (visto en la prueba real). Se suelta el handle y, si insiste, se rota de llave.
                        self._handle = None
                        self._fallos_1011 += 1
                        if self._fallos_1011 >= 2:
                            self._fallos_1011 = 0
                            self.llaves.rotar("1011 repetido")
                    descartado = tenia_handle and not self._handle
                    if descartado:
                        self.log("[SESION] Suelto la sesión anterior: la próxima conexión abre una nueva.")
                    metricas.registrar("sesion", tipo="caida", motivo=msg[:160], abierta=abierta, reanudando=reanudando,
                                       seg=time.monotonic() - t0, handle_descartado=descartado)
            finally:
                self.s = None
                self.conectada.clear()
                self.on_evento("desconectada")
            if time.monotonic() - t0 > 20:
                fallos, espera = 0, 1.0
                self._fallos_1011 = 0
            else:
                fallos += 1
                espera = min(12.0, espera * 2) if fallos > 1 else 1.0
            await asyncio.sleep(0.2 if self._reconectar.is_set() else espera)
