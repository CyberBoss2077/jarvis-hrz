"""api_pool.py — Pool de API keys con rotación automática.

Permite guardar MÁS DE UNA clave de Gemini y de OpenRouter. Si una clave falla
(cuota agotada, clave inválida, error 429/403), VIERNES pasa automáticamente a la
siguiente sin que el usuario tenga que hacer nada.

Formato en config/api_keys.json (retrocompatible con el formato antiguo de una
sola clave):

    {
      "gemini_api_keys":     ["AIza...1", "AIza...2"],
      "openrouter_api_keys": ["sk-or-...1", "sk-or-...2"],

      # Legado: si existen, se tratan como la primera clave del pool.
      "gemini_api_key":     "AIza...1",
      "openrouter_api_key": "sk-or-...1"
    }
"""
from __future__ import annotations

import json
import sys
import threading
from pathlib import Path


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


def _config_path() -> Path:
    """Ruta canónica de api_keys.json (misma para toda la app, frozen o no)."""
    try:
        from config.paths import api_keys_path
        return api_keys_path()
    except Exception:
        return _base_dir() / "config" / "api_keys.json"

# Nombres de los campos por proveedor: (lista nueva, clave legada única).
_FIELDS = {
    "gemini":     ("gemini_api_keys", "gemini_api_key"),
    "openrouter": ("openrouter_api_keys", "openrouter_api_key"),
    # Proveedores con API compatible con OpenAI (core/proveedores.py).
    # En "local" cada entrada es la dirección del servidor, no una clave.
    **{p: (f"{p}_api_keys", f"{p}_api_key")
       for p in ("openai", "xai", "deepseek", "groq", "mistral", "anthropic", "cohere", "nvidia", "local")},
}

# Índice de la clave activa por proveedor. Avanza al rotar.
_active: dict[str, int] = {p: 0 for p in _FIELDS}
_lock = threading.Lock()


def _load_cfg() -> dict:
    try:
        from config.paths import read_config
        return read_config()
    except Exception:
        pass
    try:
        ruta = _config_path()
        if ruta.exists():
            return json.loads(ruta.read_text(encoding="utf-8")) or {}
    except Exception:
        pass
    return {}


def _dedupe(keys: list[str]) -> list[str]:
    """Limpia, quita vacíos y duplicados conservando el orden."""
    vistos: set[str] = set()
    salida: list[str] = []
    for k in keys:
        k = str(k or "").strip()
        if k and k not in vistos:
            vistos.add(k)
            salida.append(k)
    return salida


def get_keys(provider: str, cfg: dict | None = None) -> list[str]:
    """Devuelve todas las claves configuradas del proveedor, en orden.

    Une la lista nueva (`*_api_keys`) con la clave legada (`*_api_key`) para
    que las configuraciones viejas sigan funcionando sin migración manual.
    """
    campo_lista, campo_legado = _FIELDS.get(provider, (None, None))
    if not campo_lista:
        return []

    cfg = cfg if cfg is not None else _load_cfg()

    crudas = cfg.get(campo_lista) or []
    if isinstance(crudas, str):
        crudas = [crudas]
    elif not isinstance(crudas, list):
        crudas = []

    legada = cfg.get(campo_legado)
    if legada:
        crudas = list(crudas) + [legada]

    return _dedupe(list(crudas))


def set_keys(cfg: dict, provider: str, keys: list[str]) -> dict:
    """Escribe la lista de claves en el dict de config (sin guardar en disco).

    Mantiene `*_api_key` sincronizada con la primera clave del pool, para que
    cualquier código o herramienta externa que aún lea el campo antiguo siga
    funcionando. Devuelve el mismo dict, mutado.
    """
    campo_lista, campo_legado = _FIELDS.get(provider, (None, None))
    if not campo_lista:
        return cfg

    limpias = _dedupe(keys or [])
    if limpias:
        cfg[campo_lista] = limpias
        cfg[campo_legado] = limpias[0]
    else:
        cfg.pop(campo_lista, None)
        cfg.pop(campo_legado, None)

    # La clave activa vuelve a la primera del pool.
    with _lock:
        _active[provider] = 0
    return cfg


def get_active_key(provider: str) -> str:
    """Devuelve la clave que se debe usar ahora mismo. "" si no hay ninguna."""
    keys = get_keys(provider)
    if not keys:
        return ""
    with _lock:
        idx = _active.get(provider, 0) % len(keys)
        _active[provider] = idx
    return keys[idx]


def rotate_key(provider: str, reason: str = "") -> str:
    """Marca la clave actual como fallida y pasa a la siguiente del pool.

    Devuelve la nueva clave activa, o "" si no hay claves. Si solo hay una
    clave, se devuelve esa misma (no hay a dónde rotar).
    """
    keys = get_keys(provider)
    if not keys:
        return ""
    with _lock:
        anterior = _active.get(provider, 0) % len(keys)
        nuevo = (anterior + 1) % len(keys)
        _active[provider] = nuevo
    if len(keys) > 1:
        motivo = f" ({reason})" if reason else ""
        print(
            f"[API POOL] {provider}: clave #{anterior + 1} falló{motivo}. "
            f"Rotando a la #{nuevo + 1} de {len(keys)}."
        )
    return keys[nuevo]


def reset(provider: str | None = None) -> None:
    """Vuelve a la primera clave del pool (tras guardar config, por ejemplo)."""
    with _lock:
        if provider:
            _active[provider] = 0
        else:
            for p in _active:
                _active[p] = 0


def key_count(provider: str) -> int:
    """Cuántas claves hay configuradas para el proveedor."""
    return len(get_keys(provider))


# Errores que indican "esta clave no sirve, prueba con otra".
_ROTATE_HINTS = (
    "api key not valid", "api_key_invalid", "invalid api key",
    "quota", "exceeded", "resource_exhausted", "rate limit",
    "permission denied", "permission_denied", "unauthorized",
    "429", "403", "401",
)


def should_rotate(error: object) -> bool:
    """Indica si un error amerita rotar a la siguiente clave."""
    msg = str(error or "").lower()
    return any(h in msg for h in _ROTATE_HINTS)
