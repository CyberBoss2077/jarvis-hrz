"""sonidos.py — Tonos de aviso configurables de VIERNES.

El usuario elige en Configuración cómo quiere que suene cada tipo de aviso
(recordatorio, alarma, tarea, notificación) o si prefiere silencio.

Los tonos se GENERAN con winsound.Beep en vez de reproducir archivos .wav:
así suenan aunque el usuario tenga los sonidos del sistema desactivados, no
hace falta empaquetar audio y una alarma nunca queda muda por un mixer mal
configurado.

Config (api_keys.json):
    "sound_reminder": "repique"   | ... | "ninguno"
    "sound_alarm":    "arpegio"   | ... | "ninguno"
    "sound_task":     "doble"     | ... | "ninguno"
    "sound_sleep":    "descenso"  | ... | "ninguno"
    "sound_wake":     "doble"     | ... | "ninguno"

Solo hay eventos para lo que REALMENTE suena. Los avisos flotantes de la
interfaz (guardar config, borrar una key) son visuales y no tienen tono, así
que no aparecen acá: un selector que no hace nada solo confunde.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

_BASE_DIR = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
#  Catálogo de tonos
#  Cada uno es una lista de pasos: (frecuencia_hz, duración_ms) y, para las
#  pausas, (0, ms). `repeticiones` sirve para los tonos largos de alarma.
# ---------------------------------------------------------------------------

TONOS = {
    "ninguno": {
        "nombre": "Sin sonido",
        "descripcion": "Silencio total",
        "pasos": [],
        "repeticiones": 0,
    },
    "clic": {
        "nombre": "Clic",
        "descripcion": "Un toque muy corto",
        "pasos": [(1180, 55)],
        "repeticiones": 1,
    },
    "doble": {
        "nombre": "Doble toque",
        "descripcion": "Dos notas ascendentes",
        "pasos": [(988, 90), (1319, 110)],
        "repeticiones": 1,
    },
    "repique": {
        "nombre": "Repique",
        "descripcion": "Cuatro notas alternadas",
        "pasos": [(988, 200), (1319, 200), (988, 200), (1319, 200)],
        "repeticiones": 1,
    },
    "campana": {
        "nombre": "Campana",
        "descripcion": "Tres notas que bajan, suave",
        "pasos": [(1568, 180), (1319, 180), (1047, 320)],
        "repeticiones": 1,
    },
    "arpegio": {
        "nombre": "Arpegio",
        "descripcion": "Sube y baja, insistente",
        "pasos": [
            (880, 150), (1047, 150), (1319, 150), (1047, 150),
            (880, 150), (1047, 150), (1319, 150), (1568, 150),
            (0, 200),
        ],
        "repeticiones": 8,
    },
    "sirena": {
        "nombre": "Sirena",
        "descripcion": "Dos tonos que alternan, imposible ignorar",
        "pasos": [(700, 300), (1100, 300)],
        "repeticiones": 12,
    },
    "pulso": {
        "nombre": "Pulso",
        "descripcion": "Latido grave y constante",
        "pasos": [(520, 140), (0, 120), (520, 140), (0, 400)],
        "repeticiones": 8,
    },
    "ascenso": {
        "nombre": "Ascenso",
        "descripcion": "Escala que sube, tipo despertador",
        "pasos": [
            (659, 130), (784, 130), (988, 130), (1175, 130), (1568, 220),
            (0, 260),
        ],
        "repeticiones": 6,
    },
    "digital": {
        "nombre": "Digital",
        "descripcion": "Pitidos secos de consola",
        "pasos": [(1500, 70), (0, 70), (1500, 70), (0, 70), (1500, 70), (0, 420)],
        "repeticiones": 6,
    },
    "suave": {
        "nombre": "Suave",
        "descripcion": "Dos notas graves, discreto",
        "pasos": [(587, 220), (784, 260)],
        "repeticiones": 1,
    },
    # Espejo de "doble": las mismas notas al revés. Se usa por defecto al entrar
    # en reposo, para que bajar y volver se distingan de oído sin pensarlo.
    "descenso": {
        "nombre": "Descenso",
        "descripcion": "Dos notas que bajan, para irse a dormir",
        "pasos": [(1319, 90), (988, 110)],
        "repeticiones": 1,
    },
    # ── Tonos de emergencia (sismos) ──────────────────────────────────────
    # Imitan el patrón de las alertas sísmicas oficiales: pitidos rápidos,
    # agudos y repetidos. No son musicales a propósito: tienen que leerse como
    # advertencia y no como notificación.
    "alerta_sismica": {
        "nombre": "Alerta sísmica",
        "descripcion": "Aviso de emergencia, urgente y repetido",
        "pasos": [
            (1800, 120), (0, 60), (1800, 120), (0, 60), (1800, 120), (0, 300),
        ],
        "repeticiones": 5,
    },
    "alerta_sismica_fuerte": {
        "nombre": "Alerta sísmica intensa",
        "descripcion": "Barrido tipo sirena de emergencia, para sismos graves",
        "pasos": [
            (1000, 90), (1300, 90), (1600, 90), (1900, 90), (2200, 130),
            (0, 90),
            (1000, 90), (1300, 90), (1600, 90), (1900, 90), (2200, 130),
            (0, 260),
        ],
        "repeticiones": 6,
    },
}

# Tonos pensados para avisos largos (alarmas). El resto son cortos.
_LARGOS = ("arpegio", "sirena", "pulso", "ascenso", "digital",
           "alerta_sismica", "alerta_sismica_fuerte")

# Qué tono usa cada evento si el usuario no eligió nada. Se mantienen los que
# ya tenía VIERNES para que nada cambie de golpe al actualizar.
DEFECTOS = {
    "reminder": "repique",
    "alarm": "arpegio",
    "task": "doble",
    "quake": "alerta_sismica",
    "quake_strong": "alerta_sismica_fuerte",
    # Entrar y salir del reposo. Son la ÚNICA confirmación de esos dos momentos:
    # VIERNES no habla al suspenderse ni al despertar, así que el tono importa.
    "sleep": "descenso",
    "wake": "doble",
}

# Clave de configuración por evento.
_CLAVES = {
    "reminder": "sound_reminder",
    "alarm": "sound_alarm",
    "task": "sound_task",
    "quake": "sound_quake",
    "quake_strong": "sound_quake_strong",
    "sleep": "sound_sleep",
    "wake": "sound_wake",
}

# Etiquetas legibles, para la interfaz.
EVENTOS = {
    "reminder": "Recordatorios",
    "alarm": "Alarmas",
    "task": "Tareas",
    "quake": "Alerta de sismo",
    "quake_strong": "Alerta de sismo fuerte",
    "sleep": "Entrar en suspensión",
    "wake": "Volver de la suspensión",
}

# Qué dispara cada uno, para explicarlo en la interfaz.
CUANDO_SUENA = {
    "reminder": "Cuando vence un recordatorio que programaste",
    "alarm": "Cuando suena una alarma (tono largo, para que la escuches)",
    "task": "Al crear una tarea o marcarla como completada",
    "quake": "Cuando se detecta un sismo que supera tu umbral",
    "quake_strong": "Cuando el sismo es de magnitud 6 o mayor",
    "sleep": "Cuando le pedís silencio. VIERNES no dice nada: este tono lo confirma",
    "wake": "Cuando decís «VIERNES» y vuelve del reposo",
}


def _config_path() -> Path:
    """Ruta canónica de api_keys.json (válida también empaquetado)."""
    try:
        from config.paths import api_keys_path
        return api_keys_path()
    except Exception:
        return _BASE_DIR / "config" / "api_keys.json"


def _leer_cfg() -> dict:
    try:
        return json.loads(_config_path().read_text(encoding="utf-8"))
    except Exception:
        return {}


def tono_de(evento: str, cfg: dict | None = None) -> str:
    """Clave del tono configurado para un evento."""
    if evento not in _CLAVES:
        return "ninguno"
    if cfg is None:
        cfg = _leer_cfg()
    valor = str(cfg.get(_CLAVES[evento], "") or "").strip().lower()
    if valor in TONOS:
        return valor
    return DEFECTOS.get(evento, "ninguno")


def es_largo(clave: str) -> bool:
    """True si el tono está pensado para sonar varios segundos."""
    return clave in _LARGOS


def _reproducir_pasos(pasos, repeticiones) -> bool:
    """Toca la secuencia. Devuelve False si no se pudo emitir sonido."""
    try:
        import winsound
    except Exception:
        return False
    try:
        for _ in range(max(1, repeticiones)):
            for freq, dur in pasos:
                if freq <= 0:
                    time.sleep(dur / 1000.0)
                else:
                    # winsound.Beep solo acepta 37..32767 Hz.
                    winsound.Beep(max(37, min(32767, int(freq))), int(dur))
        return True
    except Exception:
        return False


def reproducir(clave: str, bloqueante: bool = False) -> bool:
    """Reproduce un tono por su clave. Devuelve False si no sonó nada.

    Por defecto va en un hilo aparte: una alarma larga no debe bloquear al
    runner que la disparó.
    """
    tono = TONOS.get(clave)
    if not tono or not tono["pasos"]:
        return False   # "ninguno" o clave desconocida: silencio

    if bloqueante:
        return _reproducir_pasos(tono["pasos"], tono["repeticiones"])

    threading.Thread(
        target=_reproducir_pasos,
        args=(tono["pasos"], tono["repeticiones"]),
        daemon=True,
        name=f"jarvis-tono-{clave}",
    ).start()
    return True


def reproducir_evento(evento: str, cfg: dict | None = None) -> str:
    """Suena el tono que el usuario eligió para ese evento.

    Devuelve la clave usada ("ninguno" si eligió silencio), útil para logs.
    """
    clave = tono_de(evento, cfg)
    if clave == "ninguno":
        return "ninguno"
    if not reproducir(clave):
        # Último recurso: el aviso del sistema. Mejor eso que quedarse mudo
        # cuando el usuario SÍ pidió un sonido.
        try:
            import winsound
            winsound.PlaySound("SystemExclamation", winsound.SND_ALIAS | winsound.SND_ASYNC)
        except Exception:
            pass
    return clave


def probar(clave: str) -> bool:
    """Suena una muestra corta, para el botón de escuchar en Configuración.

    Los tonos largos se recortan a una sola pasada: nadie quiere esperar
    quince segundos de sirena para saber cómo suena.
    """
    tono = TONOS.get(clave)
    if not tono or not tono["pasos"]:
        return False
    threading.Thread(
        target=_reproducir_pasos,
        args=(tono["pasos"], 1),
        daemon=True,
        name="jarvis-tono-prueba",
    ).start()
    return True


def catalogo() -> list:
    """Lista de tonos para la interfaz, en orden de intensidad."""
    orden = [
        "ninguno", "clic", "doble", "descenso", "suave", "campana", "repique",
        "digital", "pulso", "ascenso", "arpegio", "sirena",
    ]
    salida = []
    for clave in orden:
        t = TONOS.get(clave)
        if not t:
            continue
        salida.append({
            "key": clave,
            "name": t["nombre"],
            "description": t["descripcion"],
            "long": clave in _LARGOS,
            "silent": not t["pasos"],
        })
    return salida


def ajustes() -> dict:
    """Estado actual de todos los eventos, para la interfaz."""
    cfg = _leer_cfg()
    return {evento: tono_de(evento, cfg) for evento in _CLAVES}
