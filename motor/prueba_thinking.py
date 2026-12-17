"""thinking_config solo viaja a los modelos que lo admiten. Uso: python -m motor.prueba_thinking"""
from motor.config import cargar
from motor.sesion import Sesion


def _config(modelo):
    return Sesion({"modelo": modelo}, None, lambda: "x", list, lambda *a, **k: None)._config()


assert _config("models/gemini-3.8-live").thinking_config is None
assert _config(cargar()["modelo"]).thinking_config is None or "2.5" in cargar()["modelo"]
assert _config("models/gemini-2.5-flash-native-audio-latest").thinking_config.thinking_budget == 0
print("OK")
