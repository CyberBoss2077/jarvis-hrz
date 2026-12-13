"""config_manager.py — API key configuration manager."""
import sys
import json
from pathlib import Path

def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent

BASE_DIR = get_base_dir()


def _config_dir() -> Path:
    """Carpeta config escribible (canónica para toda la app)."""
    try:
        from config.paths import config_dir
        return config_dir()
    except Exception:
        return BASE_DIR / "config"


def _config_file() -> Path:
    """Ruta canónica de api_keys.json."""
    try:
        from config.paths import api_keys_path
        return api_keys_path()
    except Exception:
        return _config_dir() / "api_keys.json"

def ensure_config_dir() -> None:
    """Ensure that the config directory exists."""
    _config_dir().mkdir(parents=True, exist_ok=True)

def config_exists() -> bool:
    """Return True if the api_keys.json configuration file exists."""
    return _config_file().exists()

def is_configured() -> bool:
    """Return True if the keys are set up correctly."""
    try:
        return bool(get_gemini_key())
    except Exception:
        return False

def load_api_keys() -> dict[str, str]:
    """Load configuration keys from JSON file."""
    try:
        from config.paths import read_config
        return read_config()
    except Exception:
        pass
    try:
        ruta = _config_file()
        if ruta.exists():
            return json.loads(ruta.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}

def save_api_keys(keys: dict[str, str]) -> None:
    """Save configuration keys atomically."""
    try:
        from config.paths import write_config
        write_config(keys)
        return
    except Exception:
        pass
    ensure_config_dir()
    _config_file().write_text(json.dumps(keys, indent=2), encoding="utf-8")

def get_gemini_key() -> str:
    """Get the active Gemini API key (from the multi-key pool)."""
    try:
        from config.api_pool import get_active_key
        key = get_active_key("gemini")
        if key:
            return key
    except Exception:
        pass
    return load_api_keys().get("gemini_api_key", "")
