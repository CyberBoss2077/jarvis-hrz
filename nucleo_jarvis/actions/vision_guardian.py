"""vision_guardian.py — AÚN NO IMPLEMENTADO.

[AUDITORÍA] Antes devolvía un texto de éxito fijo sin hacer nada, y VIERNES le
decía al usuario que la tarea estaba hecha. Ahora lo dice claramente. La
herramienta además se excluye de las declaraciones (ver _SIN_IMPLEMENTAR en
main.py), así que el modelo no debería llamarla.
"""

_AVISO = ("[NO IMPLEMENTADO] El guardián de visión ambiental (usa vista_en_vivo para mirar la pantalla) todavía no está disponible en VIERNES. "
          "Dile al usuario, en una frase, que esa función aún no existe y ofrece "
          "una alternativa (buscar en internet, abrir la web correspondiente...). "
          "No digas que se hizo.")


def vision_guardian(parameters: dict = None, player=None, **_kw) -> str:
    return _AVISO


def start(**kwargs) -> None:
    """Nada que arrancar: el guardián no está implementado."""
    return None
