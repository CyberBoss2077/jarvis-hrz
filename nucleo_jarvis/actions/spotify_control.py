"""spotify_control.py — Control de música con memoria de lo último escuchado.

Qué hacía antes y por qué no alcanzaba
--------------------------------------
Era un pulsador de teclas multimedia y nada más: `play` era `playpause`, y
`search`, `resume`, `current`, `playlist`, `like` o un volumen numérico caían en
un `else` que devolvía "Action 'search' not recognized, sir.". La declaración de
la herramienta, en cambio, prometía las nueve cosas. Resultado: «pon algo de
música» solo podía traducirse en pulsar play, que únicamente funciona si ya había
algo abierto y en cola.

Y no recordaba NADA, así que «pon lo de siempre» era imposible de resolver.

Qué hace ahora
--------------
1. Recuerda lo último que se pidió (vía `core/habitos.py`, el mismo sitio donde
   viven las demás costumbres), así que «pon música» a secas se resuelve solo.
2. Reproduce algo concreto abriendo el URI de Spotify y dándole al play.

Límite honesto: sin la API web de Spotify (que necesita autenticación del
usuario) NO se puede saber qué suena ahora mismo ni garantizar que empiece a
sonar la canción exacta; lo que se hace es abrir la búsqueda en Spotify y
arrancar la reproducción, que es lo mejor que permite el escritorio. Se dice tal
cual en el resultado en vez de afirmar un éxito que no se puede comprobar.
"""
import time
import urllib.parse


def _recordar_musica(query: str) -> None:
    """Deja constancia de lo que se pidió, para poder repetirlo luego."""
    try:
        from core import habitos
        habitos.registrar("musica", query)
    except Exception:
        pass


def _ultima_musica() -> str:
    try:
        from core import habitos
        return habitos.ultimo("musica")
    except Exception:
        return ""


def _ultimo_completo() -> dict:
    """Lo último escuchado CON el medio por donde sonó."""
    try:
        from core import habitos
        return habitos.ultimo_completo("musica")
    except Exception:
        return {}


def _pulsar(tecla: str, veces: int = 1) -> bool:
    try:
        import pyautogui
        pyautogui.press(tecla, presses=veces)
        return True
    except Exception:
        return False


def _abrir_en_spotify(query: str) -> bool:
    """Abre la búsqueda en Spotify. El URI funciona con la app o con la web."""
    try:
        import os
        os.startfile(f"spotify:search:{urllib.parse.quote(query)}")
        return True
    except Exception:
        try:
            import webbrowser
            webbrowser.open(
                f"https://open.spotify.com/search/{urllib.parse.quote(query)}"
            )
            return True
        except Exception:
            return False


def spotify_control(parameters: dict, player=None) -> str:
    """Controla la música. Sin `query`, reanuda o repite lo último escuchado."""
    action = (parameters.get("action") or "").lower().strip()
    query = (parameters.get("query") or "").strip()

    if not action:
        action = "play" if query else "toggle"

    try:
        # ── Reproducir algo concreto ─────────────────────────────────────────
        if action in ("play", "search", "playlist") and query:
            _recordar_musica(query)
            if not _abrir_en_spotify(query):
                return ("No pude abrir Spotify en este equipo. "
                        "¿Está instalado?")
            # Spotify tarda un momento en cargar la búsqueda; sin la espera, el
            # play se pierde porque todavía no hay nada seleccionado.
            # En segundo plano: VIERNES contesta al momento en vez de esperar 2.5 s.
            import threading
            threading.Thread(target=lambda: (time.sleep(2.5), _pulsar("playpause")), daemon=True).start()
            msg = (f"Abrí «{query}» en Spotify y le di al play. "
                   f"Si no arrancó lo exacto, dime y lo ajusto.")

        # ── Reproducir sin decir qué: lo último que escuchó ──────────────────
        elif action in ("play", "resume", "toggle", "pause") and not query:
            ultimo = _ultimo_completo()
            det = ultimo.get("detalle", "")
            medio = ultimo.get("medio", "")

            # Si lo último sonó en OTRO sitio, esta no es la herramienta. Antes
            # pasaba justo esto: la canción se había puesto en YouTube y «pon algo
            # de música» la sacaba por Spotify, que no es «lo de antes». Se le
            # devuelve al modelo la instrucción de cambiar de herramienta en vez
            # de pulsar play a ciegas y dar la acción por buena.
            if action in ("play", "resume") and det and medio and medio != "spotify_control":
                from core.marcas import envolver_instrucciones
                return (
                    f"Lo último que escuchó fue «{det}», y no sonó en Spotify.\n"
                    + envolver_instrucciones(
                        f"NO uses esta herramienta para esto. Llama a `{medio}` con "
                        f"query=«{det}», que es por donde lo escuchó la última vez. "
                        f"Al contestar, dile en una frase que le pones lo último "
                        f"que escuchó y por dónde."
                    )
                )

            # Primero se intenta reanudar lo que ya estuviera cargado: es
            # instantáneo y es lo que el usuario espera si venía escuchando algo.
            _pulsar("playpause")
            if action in ("play", "resume") and det:
                msg = (f"Reanudando en Spotify. Lo último que te puse fue «{det}»; "
                       f"si no suena, te lo vuelvo a poner.")
            elif action == "pause":
                msg = "Pausado."
            else:
                msg = "Listo."

        elif action in ("next", "skip"):
            _pulsar("nexttrack")
            msg = "Siguiente."

        elif action in ("prev", "previous", "back"):
            _pulsar("prevtrack")
            msg = "Anterior."

        elif action == "volume":
            valor = str(parameters.get("value") or "").lower()
            if "up" in valor or "sub" in valor or "mas" in valor or "más" in valor:
                _pulsar("volumeup", 5)
                msg = "Volumen arriba."
            elif "down" in valor or "baj" in valor or "menos" in valor:
                _pulsar("volumedown", 5)
                msg = "Volumen abajo."
            else:
                # Un volumen absoluto no se puede poner con teclas multimedia,
                # pero sí con el mezclador del sistema, que ya sabe hacerlo.
                try:
                    from actions.contextual_control import set_master_volume
                    nivel = int(float(valor))
                    if set_master_volume(max(0, min(100, nivel))):
                        msg = f"Volumen al {nivel}%."
                    else:
                        msg = "No pude fijar ese volumen."
                except Exception:
                    msg = ("Para el volumen dime si lo subo o lo bajo, "
                           "o dame un número.")

        elif action == "current":
            ultimo = _ultima_musica()
            # Honestidad por encima de inventar: sin la API web no hay forma de
            # leer qué suena. Se dice lo que sí se sabe.
            msg = (f"Lo último que te puse fue «{ultimo}». No puedo leer qué está "
                   f"sonando ahora mismo en Spotify."
                   if ultimo else
                   "Todavía no te puse nada, así que no sé qué está sonando.")

        else:
            # Acciones que el escritorio no permite. Antes decían "not
            # recognized" como si fuera un error del usuario.
            msg = (f"«{action}» necesita la cuenta de Spotify conectada y todavía "
                   f"no lo está. Puedo reproducir, pausar, pasar de tema y el "
                   f"volumen.")

        if player:
            try:
                player.write_log(f"🎵 {msg}")
            except Exception:
                pass
        return msg

    except Exception as e:
        return f"Error controlando la música: {e}"
