"""motor/config.py — configuración del motor y pool de llaves de Gemini.

Problema que resuelve: V3 tenía cada ajuste enterrado en el código. Aquí todo comportamiento ajustable vive
en `config/motor.json` con un valor por defecto documentado (constitución, regla 9).

Las llaves NO se copian a V4 (regla 11): se leen, solo lectura, del `api_keys.json` de V3 (o del archivo que
indique `llaves_desde`), así el pool es el mismo que ya usas. Nunca se imprime el valor de una llave.
"""
from __future__ import annotations

import copy
import json
import threading
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
RUTA_CONFIG = RAIZ / "config" / "motor.json"

# Las 30 voces prediseñadas de Gemini Live: las mismas del selector de interfaz.html (#cfgVoice). Una fuera de aquí se avisa, no se cambia.
VOCES = ("Achird", "Algenib", "Algieba", "Alnilam", "Charon", "Enceladus", "Fenrir", "Iapetus", "Orus", "Puck", "Rasalgethi",
         "Sadachbia", "Sadaltager", "Schedar", "Umbriel", "Zubenelgenubi", "Achernar", "Aoede", "Autonoe", "Callirrhoe",
         "Despina", "Erinome", "Gacrux", "Kore", "Laomedeia", "Leda", "Pulcherrima", "Sulafat", "Vindemiatrix", "Zephyr")

DEFECTOS: dict = {
    # Llaves: se leen de aquí (V3). Formato V3: "gemini_api_keys": [...] y/o "gemini_api_key".
    "llaves_desde": str(Path(__file__).resolve().parent.parent / "config" / "llaves.json"),
    # Llaves propias (p. ej. una de pago) que van PRIMERO en el pool. Se escriben a mano en config/motor.json
    # (archivo ignorado por git); nunca en el chat ni en el código.
    "llaves_extra": [],
    "modelo": "models/gemini-3.8-live",
    "voz": "Zephyr",
    "idioma": "es-ES",
    "temperatura": 0.7,                     # 0,2 hacía que contestara SIEMPRE lo mismo ("Buenos días, señor. Operativo y…")
    "tratamientos": ["señor", "jefe"],
    # VAD del servidor: 500 ms para respuesta ágil sin retrasar el cierre de turno.
    # Sensibilidad de inicio HIGH para interrumpir sin esfuerzo; fin HIGH para cerrar turno de inmediato.
    "vad_silencio_ms": 500,
    "vad_inicio": "HIGH",
    "vad_fin": "HIGH",
    "audio": {
        "api_audio": "WASAPI",              # WASAPI (moderna, baja latencia) | MME | AUTO. El predeterminado de Windows
                                            # era MME (latencia 0,2 s y buffers de driver que se atascan)
        "dispositivo_entrada": None,        # índice de sounddevice o None = predeterminado de esa API
        "dispositivo_salida": None,
        "eco_activo": True,                 # cancelación de eco WebRTC (necesaria con altavoz)
        "retardo_ms": None,                 # None = latencia de entrada + salida medida
        "mic_mientras_habla": False,        # False (altavoz): mientras VIERNES habla el servidor NO recibe el micrófono, para que
                                            # su propio eco no dispare `interrupted` (visto: media frase y mudo). True = audífonos.
        "preroll_ms": 400,                  # audio recordado para no perder el inicio de lo que dice el usuario al interrumpir
        "jitter_ms": 80,                    # pre-buffer de 80 ms para absorber ráfagas de red y erradicar audio entrecortado
        "ganancia_max": 1.0,                # 1 = SIN ganancia. Con 12 (medido 30/09 13:00) subía el ruido entre palabras x12:
                                            # el servidor oía "voz" continua, no cerraba el turno y VIERNES no contestaba.
                                            # Solo subir (máx. 3) si el micrófono de otro equipo es muy bajo.
        "ganancia_objetivo": 0.045,
        "fade_corte_ms": 50,                # desvanecido cosenoidal suave al cortar (evita clics y cortes secos)
    },
    "interrupcion": {
        "activa": True,
        "nivel_min": 0.022,                 # RMS del micrófono limpio: por encima del eco residual de altavoz (pico 0.019)
        "factor_residuo": 2.0,              # el usuario debe superar 2x el residuo de eco dinámico
        "ms": 80,                           # tiempo sostenido (80 ms = 8 bloques de 10 ms) antes de pausar la voz
        "confirmar_ms": 1200,               # ventana con el micrófono abierto al servidor esperando confirmación
        "calentamiento_s": 0.35,            # adaptación inicial del cancelador de eco WebRTC
    },
    "supervisor": {
        "mudez_empujon_s": 6.0,             # sin audio tras hablar el usuario -> un empujón
        "mudez_post_herramienta_s": 15.0,   # tiempo tras terminar una herramienta antes del empujón (da margen de síntesis)
        "mudez_reconexion_s": 8.0,          # tras el empujón, si sigue mudo -> reconecta
        "estancado_s": 10.0,                # turno abierto sin audio ni reproducción -> empujón
        "herramienta_tope_s": 45.0,
    },
    "vision": {
        "camara_indice": 0,
    },
    "relleno": {                            # frases de espera mientras una herramienta trabaja (motor/relleno.py; medido en V3)
        "activo": True,
        "demora_lenta_s": 0.35,             # herramientas de red/disco: confirmación a los 0,35 s («Buscando en internet, señor.»)
        "demora_s": 0.7,                    # las demás: a los 0,7 s y solo si siguen trabajando
        "avances_s": [7.0, 16.0],           # «Sigue en curso, señor. Unos segundos más.»
        "tonos_s": [2.5, 11.0],             # tono suave de «procesando»
        "tope_s": 22.0,                     # pasado esto no se rellena más
        "volumen_tono": 0.10,
        "grabar_si_faltan": True,           # si no hay frases de ESTA voz+modelo, las graba una vez en segundo plano (llamadas a Gemini)
    },
    "procesos_fondo": {                     # procesos de V3 que corren solos (ver motor/nucleo.py `_arrancar_runners`)
        "recordatorios": True,              # locales: disparan tus recordatorios y alarmas a su hora
        "sismos": False,                    # CONSULTA INTERNET (USGS/EMSC) cada pocos minutos: apagado por defecto (constitución, regla 5)
        "programador": True,                # locales
        "reglas": True,                     # locales
    },
    "atencion": {                           # reposo y palabra de despertar «Viernes» (motor/atencion.py; gestor heredado de V3)
        "activa": True,
        "escucha_continua": True,           # True: en espera local de «Viernes»; False: micrófono abierto como en el modo clásico
        "ventana_s": 10.0,                  # cuánto dura la atención tras la última interacción
        "gracia_voz_s": 2.5,                # prórroga mientras se detecta voz
        "techo_voz_s": 45.0,                # máximo que la voz sola puede sostener la ventana
        "filtro_ruido": 2,                  # voz de fondo (tele, otros): 0 apagado, 1 bajo, 2 medio, 3 alto (ver umbral_cercano)
        "umbral_voz": 0.012,                # TECHO del umbral de voz (el real se adapta al ruido del micrófono)
        "modelo_vosk": None,                # None = nucleo_jarvis/config/vosk_model
        "descargar_modelo": True,           # si falta, lo descarga una vez (modelos oficiales de Vosk, ~39 MB)
    },
    "herramientas_v3": {                    # herramientas heredadas de V3 (docs/integracion_v3.md)
        "activa": True,
        "precalentar": True,                # importa las directas en segundo plano al arrancar
        # Las que se declaran COMPLETAS al modelo (una sola llamada). Elegidas por uso real en V3 (web_search 27, gmail 15,
        # app_control 8, noticias 4…) + lo que pidió el dueño. Las demás van por `usar_herramienta` (catálogo).
        "desactivadas": [],                 # herramientas a apagar del todo, p. ej. ["terminal_agent", "self_edit", "tool_creator", "auto_programmer"]
        "directas": ["web_search", "noticias", "gmail_control", "weather_report", "spotify_control", "youtube_video",
                     "open_app", "recordatorios", "app_control",
                     # Directa a propósito: por el catálogo el modelo tenía que meter TODO el documento como JSON dentro
                     # de un string (`argumentos_json`) y casi siempre llegaba roto; así `content` va como argumento nativo.
                     "document_creator",
                     "sleep_mode",       # «silencio» → reposo; directa para que el modelo no tenga que buscarla.
                     "google_calendar"], # con la contraseña de aplicación de Gmail (CalDAV) ya funciona sin Google Cloud
    },
    "memoria": {                            # el cerebro (docs/memoria.md). Todo se guarda localmente en datos/memoria.db
        "activa": True,
        "ruta_db": None,                    # None = datos/memoria.db
        "ficha_tokens": 900,               # tope de lo que se le inyecta al prompt sobre el usuario (parte de M7)
        # Qué se guarda: por defecto SOLO los datos importantes que VIERNES anota (guardar_dato).
        "guardar_conversaciones": False,    # True = además guarda cada conversación palabra por palabra
        "guardar_acciones": False,          # True = además registra cada herramienta que usó
        "importar_v3": True,                # trae UNA vez las conversaciones de V3 (solo si guardar_conversaciones)
        "v3_conversaciones": None,          # carpeta `conversations` de una instalación de V3 a importar (opcional)
    },
    "whatsapp": {                           # WhatsApp Web dentro de VIERNES (docs/whatsapp.md)
        "activa": True,
        "autoconectar": True,               # si ya vinculaste el teléfono, se conecta solo al arrancar
        "anunciar_mensajes": True,          # (antiguo) false = no avisar; lo reemplaza «avisos»
        "avisos": "todos",                  # avisos por voz: «todos» | «seleccionados» (solo chats_anunciados) | «nadie»
        "chats_anunciados": [],             # ids de chats elegidos con la campanita del panel (siempre se anuncian)
        "chats_silenciados": [],            # nombres de chats que nunca se anuncian (p. ej. grupos ruidosos)
        "anunciar_grupos": False,           # los grupos no se anuncian por voz (sí salen en «no leídos»); silenciados nunca
        "confirmar_envio": True,            # VIERNES lee destinatario y texto y pide tu «sí» antes de enviar
        "confirmar_audio": True,            # igual, para las notas de voz con la voz de VIERNES
        "leer_contenido": True,             # en el aviso por voz dice de qué trata el mensaje (False = solo quién escribió)
        "prefijo_pais": "57",               # se antepone a números de 10 dígitos sin indicativo
        "intervalo_s": 1.5,                 # cada cuánto revisa si hay mensajes nuevos (antes 4 s)
        "marcar_leido_al_abrir": True,      # abrir un chat en el panel lo marca como leído (como WhatsApp); por voz no
        "marcar_estados_vistos": True,      # al ver un estado en el panel, tu contacto lo ve en «Vistas» (como en el teléfono)
        "tono_aviso": True,                 # dos notas cortas al llegar un mensaje que se anuncia
        "avisar_en_reposo": True,           # el aviso despierta a VIERNES aunque esté en reposo
    },
    "domotica": {                           # enchufes CozyLife por la red local (motor/domotica.py, config/dispositivos.json)
        "activa": True,
    },
    "telefono": {                           # VIERNES en el teléfono (docs/telefono.md)
        "activo": True,
        "puerto": 8765,                     # servidor local que publica Tailscale Funnel (no se reparte tal cual)
        "silenciar_pc": True,               # mientras usas el teléfono, VIERNES habla allí y no por los parlantes del PC
        "ventana_s": 120,                   # cuánto dura el «modo teléfono» tras tu último mensaje desde allí
    },
    "metricas": True,
}


def _fusionar(base: dict, extra: dict) -> dict:
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _fusionar(base[k], v)
        else:
            base[k] = v
    return base


def cargar() -> dict:
    cfg = copy.deepcopy(DEFECTOS)
    try:
        if RUTA_CONFIG.exists():
            _fusionar(cfg, json.loads(RUTA_CONFIG.read_text(encoding="utf-8-sig")))
    except Exception as e:  # config dañada: se sigue con los valores por defecto
        print(f"[CONFIG] motor.json ilegible ({e}); uso los valores por defecto.")
    return cfg


# Nivel limpio (rms 0..1) que cuenta como voz cercana por cada nivel de `atencion.filtro_ruido`. Medido con datos
# reales: la voz del usuario da picos de 0.06-0.15 y el fondo con la ventana abierta se queda en unos 0.003-0.03.
FILTRO_RUIDO = (0.0, 0.008, 0.015, 0.025)


def umbral_cercano(atencion: dict | None) -> float:
    try:
        n = int((atencion or {}).get("filtro_ruido", 2))
    except (TypeError, ValueError):
        n = 2
    return FILTRO_RUIDO[max(0, min(n, len(FILTRO_RUIDO) - 1))]


def guardar_cambios(cambios: dict) -> None:
    """Escritura atómica con copia .bak (regla de datos)."""
    actual = {}
    try:
        if RUTA_CONFIG.exists():
            actual = json.loads(RUTA_CONFIG.read_text(encoding="utf-8-sig"))
    except Exception:
        actual = {}
    _fusionar(actual, cambios)
    RUTA_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    tmp = RUTA_CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(actual, ensure_ascii=False, indent=2), encoding="utf-8")
    if RUTA_CONFIG.exists():
        RUTA_CONFIG.with_suffix(".bak").write_bytes(RUTA_CONFIG.read_bytes())
    tmp.replace(RUTA_CONFIG)


def crear_llaves(cfg: dict) -> "Llaves":
    return Llaves(cfg["llaves_desde"], cfg.get("llaves_extra"))


class Llaves:
    """Pool de llaves de Gemini (solo lectura del archivo de V3) con rotación en memoria."""

    def __init__(self, ruta: str, extra: list | None = None):
        self._ruta = Path(ruta)
        self._lock = threading.Lock()
        self._i = 0
        propias = [k.strip() for k in (extra or []) if isinstance(k, str) and k.strip()]
        self._llaves = propias + [k for k in self._leer() if k not in propias]

    def _leer(self) -> list[str]:
        try:
            d = json.loads(self._ruta.read_text(encoding="utf-8-sig"))
        except Exception as e:
            print(f"[LLAVES] No pude leer el archivo de llaves ({type(e).__name__}).")
            return []
        out: list[str] = []
        for k in [d.get("gemini_api_key")] + list(d.get("gemini_api_keys") or []):
            k = (k or "").strip()
            if k and k not in out:
                out.append(k)
        return out

    def __len__(self) -> int:
        return len(self._llaves)

    def todas(self) -> list[str]:
        """Copia de las llaves del pool, solo para entregárselas a quien graba voz. Nunca se imprimen (regla 11)."""
        return list(self._llaves)

    def activa(self) -> str:
        with self._lock:
            return self._llaves[self._i % len(self._llaves)] if self._llaves else ""

    def indice(self) -> int:
        return (self._i % len(self._llaves)) + 1 if self._llaves else 0

    def rotar(self, motivo: str = "") -> int:
        """Pasa a la siguiente llave. Devuelve su número (1..N). No imprime el valor de ninguna llave."""
        with self._lock:
            if len(self._llaves) > 1:
                self._i = (self._i + 1) % len(self._llaves)
            print(f"[LLAVES] Rotación por «{motivo}»: ahora la llave #{self.indice()} de {len(self._llaves)}.")
            return self.indice()
