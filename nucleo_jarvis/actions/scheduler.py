"""scheduler.py — AÚN NO IMPLEMENTADO.

[AUDITORÍA] Antes devolvía un texto de éxito fijo sin hacer nada, y VIERNES le
decía al usuario que la tarea estaba hecha. Ahora lo dice claramente. La
herramienta además se excluye de las declaraciones (ver _SIN_IMPLEMENTAR en
main.py), así que el modelo no debería llamarla.
"""

_AVISO = ("[NO IMPLEMENTADO] Las automatizaciones programadas todavía no está disponible en VIERNES. "
          "Dile al usuario, en una frase, que esa función aún no existe y ofrece "
          "una alternativa (buscar en internet, abrir la web correspondiente...). "
          "No digas que se hizo.")


def scheduler(parameters: dict = None, player=None, **_kw) -> str:
    return _AVISO


def start_runner(player=None, speak=None) -> None:
    """No hay automatizaciones programadas que vigilar todavía."""
    return None
