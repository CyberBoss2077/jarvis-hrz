"""Conector de Spotify para la interfaz: estado y botones sobre actions/spotify_control (SMTC). Sin cuenta ni claves."""
from actions import spotify_control as sp

ORDENES = ("play", "pause", "next", "prev")


def _proceso_abierto() -> bool:
    try:
        import psutil
        return any((p.info["name"] or "").lower() == "spotify.exe" for p in psutil.process_iter(["name"]))
    except Exception:
        return False


def estado(abierto=_proceso_abierto) -> dict:
    sesion = sp._sesion(True)
    sonando, titulo, artista, _ = sp._sonando(sesion) if sesion is not None else (False, "", "", "")
    return {"ok": True, "abierto": sesion is not None or abierto(), "sesion": sesion is not None,
            "sonando": sonando, "titulo": titulo or "", "artista": artista or ""}


def orden(accion: str) -> dict:
    if accion not in ORDENES:
        return {"ok": False, "error": "Orden no reconocida."}
    # Sin sesión de Spotify no se manda nada: _transporte caería en otro reproductor.
    if sp._sesion(True) is None:
        return {"ok": False, "error": "Spotify no tiene nada cargado. Ábrelo y pon algo."}
    return {"ok": True, "mensaje": sp._transporte(accion)}


def abrir() -> dict:
    try:
        import os
        os.startfile("spotify:")
        return {"ok": True}
    except Exception:
        return {"ok": False, "error": "No pude abrir Spotify. ¿Está instalado?"}


if __name__ == "__main__":
    mandadas = []
    sp._sesion = lambda solo=False: None
    sp._transporte = lambda a: mandadas.append(a) or "Listo."
    assert estado(lambda: False)["abierto"] is False and estado(lambda: True)["abierto"] is True
    assert orden("play")["ok"] is False and orden("borrar")["ok"] is False and not mandadas
    sp._sesion = lambda solo=False: object()
    sp._sonando = lambda s: (True, "Canción", "Artista", "")
    assert estado(lambda: False) == {"ok": True, "abierto": True, "sesion": True, "sonando": True,
                                     "titulo": "Canción", "artista": "Artista"}
    assert orden("next")["ok"] and mandadas == ["next"]
    print("ok")
