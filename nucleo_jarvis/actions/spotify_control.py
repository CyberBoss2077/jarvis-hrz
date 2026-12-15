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


def _normal(t: str) -> str:
    import unicodedata
    t = unicodedata.normalize("NFD", (t or "").lower())
    return " ".join("".join(c for c in t if unicodedata.category(c) != "Mn").split())


def _controles(c, prof=0):
    """Recorre el árbol de UI Automation en orden de lectura."""
    for h in c.GetChildren():
        yield h
        if prof < 40:
            yield from _controles(h, prof + 1)


def _esperar_control(raiz, pred, segundos: float):
    fin = time.monotonic() + segundos
    while time.monotonic() < fin:
        try:
            for c in _controles(raiz):
                if pred(c):
                    return c
        except Exception:
            pass
        time.sleep(0.5)
    return None


def _ventana_spotify(segundos: float = 12.0):
    import psutil
    import uiautomation as auto
    fin = time.monotonic() + segundos
    while time.monotonic() < fin:
        for c in auto.GetRootControl().GetChildren():
            try:
                if c.ClassName == "Chrome_WidgetWin_1" and psutil.Process(c.ProcessId).name().lower() == "spotify.exe":
                    return c
            except Exception:
                pass
        time.sleep(0.5)
    return None


def _en_pantalla(c) -> bool:
    """Spotify tiene controles ocultos con rectángulo (0,0,0,0); darles clic manda el ratón a la esquina."""
    try:
        r = c.BoundingRectangle
        return r.width() > 0 and r.height() > 0
    except Exception:
        return False


def _clic_visible(control, doble: bool = False) -> None:
    import pyautogui
    r = control.BoundingRectangle
    if r.width() <= 0 or r.height() <= 0:
        raise RuntimeError(f"«{control.Name}» no está en pantalla")
    pyautogui.moveTo(r.left + r.width() // 2, r.top + r.height() // 2, duration=0.5, tween=pyautogui.easeInOutQuad)
    (pyautogui.doubleClick if doble else pyautogui.click)()


_PLAY = ("reproducir ", "play ")          # Spotify en español o en inglés
_PAUSA = ("pausar", "pausa", "pause")


def _poner_con_uia(query: str, player=None) -> tuple[bool, str]:
    """Como una persona, con el ratón a la vista: abre Spotify, clic en Buscar, escribe, clic en el play del resultado.

    Usa UI Automation (posiciones exactas que da la propia app, sin mandar capturas a ningún modelo). (ok, nota).
    """
    try:
        import os
        os.startfile("spotify:")
        w = _ventana_spotify()
        if w is None:
            return False, "no apareció la ventana de Spotify"
        try:
            w.SetActive()
        except Exception:
            pass
        caja = _esperar_control(w, lambda c: c.ControlTypeName in ("EditControl", "ComboBoxControl") and _en_pantalla(c), 8.0)
        if caja is not None:
            _clic_visible(caja)
            import pyautogui
            pyautogui.hotkey("ctrl", "a")
            try:
                from actions.text_input import escribir
                escribir(query)
            except Exception:
                pyautogui.write(query, interval=0.03)
            pyautogui.press("enter")
        else:            # sin buscador visible, la búsqueda llega escrita por el URI
            _abrir_en_spotify(query)
        q = _normal(query)

        def es_play(c):
            n = _normal(c.Name)
            return c.ControlTypeName == "ButtonControl" and n.startswith(_PLAY) and q in n and _en_pantalla(c)

        time.sleep(1.5)
        exacto = _esperar_control(w, lambda c: es_play(c) and _normal(c.Name).split(" ", 1)[1] == q, 6.0)
        boton = exacto or _esperar_control(w, es_play, 3.0)
        if boton is None:
            return False, "no encontré el botón de play de los resultados"
        nombre = boton.Name
        _clic_visible(boton)
        pausa = _esperar_control(w, lambda c: c.ControlTypeName == "ButtonControl" and _normal(c.Name) in _PAUSA, 5.0)
        return (pausa is not None), f"clic en «{nombre}»" + ("" if pausa else ", pero no veo que esté sonando")
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


def _poner_con_raton(query: str, player=None, limite_s: float = 34.0) -> tuple[bool, str]:
    """Abre Spotify con la búsqueda de `query` y da clic en el play del resultado con el ratón. (ok, nota)."""
    try:
        from actions.visual_click import tarea_raton
        if limite_s < 12:
            return False, "no quedó tiempo para intentarlo mirando la pantalla"
        if not _abrir_en_spotify(query):
            return False, "no pude abrir Spotify"
        time.sleep(2.0)          # que cargue la búsqueda antes de la primera captura
        # shortcut: la búsqueda llega escrita por el URI (cada mirada tarda ~10 s y la herramienta tiene 45 s);
        # si la visión se vuelve más rápida, que el ratón también dé clic en Buscar y escriba.
        ok, nota, _ = tarea_raton(
            f"Spotify está abierto con la búsqueda «{query}». Reproduce la canción que mejor coincida: doble clic "
            f"en su fila de la lista 'Canciones' (o clic en el botón verde de play de 'Resultado principal'). Si la búsqueda no "
            f"aparece, da clic en el buscador de arriba, escribe «{query}» y pulsa Enter. Termina en 'listo' cuando "
            f"la barra de abajo muestre una canción de esa búsqueda sonando (botón de pausa).",
            pasos_max=5, log=getattr(player, "write_log", None), limite_s=limite_s)
        return ok, nota
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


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
            # Primero, como lo haría una persona: abrir Spotify, buscar y dar clic en el resultado, con el ratón a la
            # vista. Antes solo se abría la búsqueda y se pulsaba play/pause, que reanudaba lo que ya estuviera cargado.
            t0 = time.monotonic()
            from actions.raton import _cursor
            with _cursor():                     # la bolita de VIERNES junto al puntero mientras mueve el ratón
                ok, nota = _poner_con_uia(query, player)
            if not ok:          # respaldo: el ciclo de visión, con lo que quede del tope de 45 s
                ok, nota = _poner_con_raton(query, player, limite_s=40.0 - (time.monotonic() - t0))
            if ok:
                if player:
                    try:
                        player.write_log(f"🎵 Sonando «{query}» en Spotify.")
                    except Exception:
                        pass
                return f"Puse «{query}» en Spotify: lo busqué y le di clic al resultado ({nota})."
            if not _abrir_en_spotify(query):
                return ("No pude abrir Spotify en este equipo. "
                        "¿Está instalado?")
            # Sin play/pause a ciegas: si el ratón ya había dejado algo sonando, la tecla lo pausaba.
            msg = (f"Abrí la búsqueda de «{query}» en Spotify, pero no logré darle play yo solo ({nota}). "
                   f"Dale clic al primer resultado o dime y lo intento otra vez.")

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
