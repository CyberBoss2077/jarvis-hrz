"""conversation_manager.py — Gestión de historial de conversaciones."""
import sys
import json
import time
import uuid
import threading
from pathlib import Path
from datetime import datetime


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = get_base_dir()
CONVERSATIONS_DIR = BASE_DIR / "conversations"
_lock = threading.Lock()


def _ensure_dir():
    CONVERSATIONS_DIR.mkdir(parents=True, exist_ok=True)


def _next_conv_number() -> int:
    """Devuelve el siguiente numero disponible para la conversacion."""
    _ensure_dir()
    max_num = 0
    for f in CONVERSATIONS_DIR.glob("*_conversacion.json"):
        try:
            num = int(f.stem.split("_")[0])
            if num > max_num:
                max_num = num
        except (ValueError, IndexError):
            continue
    return max_num + 1


def create_conversation(mode: str = "chat", title: str = "") -> dict:
    """Crea una nueva conversación y devuelve su metadata."""
    _ensure_dir()
    num = _next_conv_number()
    conv_id = f"{num:02d}_conversacion"
    now = datetime.now().isoformat()
    conv = {
        "id": conv_id,
        "title": title or f"Conversación {now[:10]}",
        "mode": mode,  # "chat" o "voice"
        "created_at": now,
        "updated_at": now,
        "messages": []
    }
    _save_conversation(conv)
    return conv


def add_message(conv_id: str, role: str, content: str) -> None:
    """Agrega un mensaje a una conversación existente."""
    conv = load_conversation(conv_id)
    if conv is None:
        return
    msg = {
        "role": role,  # "user" o "assistant"
        "content": content,
        "timestamp": datetime.now().isoformat()
    }
    conv["messages"].append(msg)
    conv["updated_at"] = msg["timestamp"]
    # Auto-título con el primer mensaje del usuario
    if role == "user" and len(conv["messages"]) == 1:
        conv["title"] = content[:50] + ("..." if len(content) > 50 else "")
    _save_conversation(conv)


def load_conversation(conv_id: str) -> dict | None:
    """Carga una conversación por ID."""
    path = CONVERSATIONS_DIR / f"{conv_id}.json"
    with _lock:
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None


def list_conversations(mode: str | None = None) -> list[dict]:
    """Lista todas las conversaciones (metadata sin mensajes). Filtrar por mode opcional."""
    _ensure_dir()
    convs = []
    with _lock:
        for f in CONVERSATIONS_DIR.glob("*.json"):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                if mode and data.get("mode") != mode:
                    continue
                convs.append({
                    "id": data["id"],
                    "title": data["title"],
                    "mode": data.get("mode", "chat"),
                    "created_at": data["created_at"],
                    "updated_at": data["updated_at"],
                    "message_count": len(data.get("messages", []))
                })
            except Exception:
                continue
    convs.sort(key=lambda c: c["updated_at"], reverse=True)
    return convs


def delete_conversation(conv_id: str) -> bool:
    """Elimina una conversación."""
    path = CONVERSATIONS_DIR / f"{conv_id}.json"
    with _lock:
        if path.exists():
            path.unlink()
            return True
    return False


def delete_all_conversations() -> int:
    """Elimina todas las conversaciones. Devuelve cantidad eliminada."""
    _ensure_dir()
    count = 0
    with _lock:
        for f in CONVERSATIONS_DIR.glob("*.json"):
            f.unlink()
            count += 1
    return count


def _save_conversation(conv: dict) -> None:
    """Guarda una conversación a disco."""
    _ensure_dir()
    path = CONVERSATIONS_DIR / f"{conv['id']}.json"
    with _lock:
        escribir_atomico(path, json.dumps(conv, indent=2, ensure_ascii=False), encoding="utf-8")


# ── Guardado en segundo plano ──────────────────────────────────────────────
# `add_message` lee el archivo entero, lo vuelve a serializar y lo reescribe.
# Se llamaba de forma SÍNCRONA al cerrar cada turno (una vez para lo que dijo el
# usuario y otra para lo que contestó VIERNES), dentro del bucle de asyncio que
# atiende el audio. Es decir: dos ciclos completos de disco justo en el instante
# en que el usuario espera oír la respuesta, y el coste crece con el largo de la
# conversación.
#
# El historial es un registro, no algo que el turno siguiente necesite leer, así
# que se escribe en un hilo aparte con una cola. El orden se conserva porque hay
# un único trabajador.
import queue as _queue
from core.archivos import escribir_atomico

_cola_escritura: "_queue.Queue[tuple]" = _queue.Queue()
_trabajador = None
_trabajador_lock = threading.Lock()


# Marca que se encola para saber que todo lo anterior ya está EN DISCO. No basta
# con esperar a que la cola se vacíe: el trabajador saca el elemento antes de
# escribirlo, así que una cola vacía no significa un archivo escrito.
_FLUSH = "__flush__"


def _bucle_escritura() -> None:
    while True:
        conv_id, role, content = _cola_escritura.get()
        try:
            if conv_id is _FLUSH:
                role.set()          # role es el threading.Event de la marca
            else:
                add_message(conv_id, role, content)
        except Exception:
            pass
        finally:
            _cola_escritura.task_done()


def _asegurar_trabajador() -> None:
    global _trabajador
    if _trabajador is not None and _trabajador.is_alive():
        return
    with _trabajador_lock:
        if _trabajador is not None and _trabajador.is_alive():
            return
        _trabajador = threading.Thread(
            target=_bucle_escritura, daemon=True, name="conv-writer"
        )
        _trabajador.start()


def add_message_bg(conv_id: str, role: str, content: str) -> None:
    """Igual que `add_message`, pero sin bloquear a quien llama.

    Para usar en el camino crítico de la respuesta. Si hace falta leer el
    historial justo después de escribir, usa `add_message` o espera con
    `flush_messages()`.
    """
    _asegurar_trabajador()
    _cola_escritura.put((conv_id, role, content))


def flush_messages(timeout: float | None = None) -> bool:
    """Espera a que los mensajes ya encolados estén escritos en disco.

    Devuelve True si se completaron, False si se agotó el tiempo.
    """
    _asegurar_trabajador()
    listo = threading.Event()
    _cola_escritura.put((_FLUSH, listo, None))
    return listo.wait(timeout)
