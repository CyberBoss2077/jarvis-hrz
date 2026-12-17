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
- Pausa, sigue, siguiente, anterior y «qué suena»: API de medios de Windows (SMTC), y se comprueba el resultado.
- Poner algo: abre `spotify:search:`, elige la pestaña que corresponde (canciones, playlists, álbumes, artistas)
  y activa el play con UI Automation, sin mover el ratón. Así una playlist no acaba siendo una canción.

No usa la API web de Spotify: necesitaría una cuenta de desarrollador. SMTC da título y artista, no el nombre
de la playlist que está sonando.
"""
import re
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


# ── Sesión de medios de Windows (SMTC) ──────────────────────────────────────

_SONANDO = 4      # GlobalSystemMediaTransportControlsSessionPlaybackStatus.PLAYING


def _sesion(solo_spotify: bool = False):
    """La sesión de Spotify; si no hay y se permite, la que Windows considere actual. None si no hay ninguna."""
    try:
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Gestor
        gestor = Gestor.request_async().get()
        for s in gestor.get_sessions():
            if "spotify" in s.source_app_user_model_id.lower():
                return s
        return None if solo_spotify else gestor.get_current_session()
    except Exception:
        return None


def _sonando(sesion) -> tuple[bool, str, str, str]:
    """(está sonando, título, artista, álbum). Vacío si no se puede leer."""
    try:
        p = sesion.try_get_media_properties_async().get()
        return int(sesion.get_playback_info().playback_status) == _SONANDO, p.title, p.artist, p.album_title
    except Exception:
        return False, "", "", ""


def _esperar(leer, listo, segundos: float):
    fin = time.monotonic() + segundos
    while True:
        valor = leer()
        if listo(valor) or time.monotonic() >= fin:
            return valor
        time.sleep(0.3)


def _cancion(info) -> str:
    return f"«{info[1]}»" + (f" de {info[2]}" if info[2] else "")


def _transporte(accion: str) -> str:
    """play | pause | toggle | next | prev sobre la sesión de medios, comprobando que hizo efecto."""
    s = _sesion()
    if accion == "play" and s is None:
        import os
        os.startfile("spotify:")
        s = _esperar(lambda: _sesion(True), bool, 8.0)
    if s is None:
        return "No hay nada de música abierto que controlar."
    antes = _sonando(s)
    orden = {"play": s.try_play_async, "pause": s.try_pause_async, "toggle": s.try_toggle_play_pause_async,
             "next": s.try_skip_next_async, "prev": s.try_skip_previous_async}[accion]
    if not orden().get():
        return "El reproductor no aceptó la orden."
    listo = {"play": lambda i: i[0], "pause": lambda i: not i[0], "toggle": lambda i: i[0] != antes[0],
             "next": lambda i: i[1] != antes[1], "prev": lambda i: i[1] != antes[1]}[accion]
    ahora = _esperar(lambda: _sonando(s), listo, 3.0)
    if not listo(ahora):
        if accion == "prev":          # «anterior» a media canción solo la reinicia
            return f"Di la orden; sigue {_cancion(ahora)}."
        return "Di la orden, pero no veo que haya cambiado nada."
    if accion == "pause" or not ahora[0]:
        return "Pausé la música desde el reproductor."
    return f"Hecho desde el reproductor. Sonando {_cancion(ahora)}." if ahora[1] else "Hecho desde el reproductor."


# ── Elegir y reproducir un resultado ────────────────────────────────────────

_PLAY = ("reproducir ", "play ")          # Spotify en español o en inglés
_PESTANAS = {
    "track": ("Canciones", "Songs"),
    "playlist": ("Playlists", "Listas"),
    "album": ("Álbumes", "Albums"),
    "artist": ("Artistas", "Artists"),
}
_TODO = ("Todo", "All")
_PREFIJO = re.compile(r"^(?:(?:la|el|una|un|mi) )?(playlist|lista de reproducci[oó]n|[aá]lbum|disco|artista)(?: de)? +",
                      re.IGNORECASE)
_TIPOS = {"track": "track", "song": "track", "cancion": "track", "playlist": "playlist", "lista": "playlist",
          "album": "album", "disco": "album", "artist": "artist", "artista": "artist"}


def _clasificar(action: str, tipo: str, query: str) -> tuple[str, str]:
    """(track | playlist | album | artist, búsqueda). Manda `type`; si falta, la acción o cómo empieza lo pedido."""
    m = _PREFIJO.match(query)
    dicho = ""
    if m:
        palabra = _normal(m.group(1))
        dicho = "playlist" if palabra.startswith("lista") else _TIPOS[palabra]
        query = query[m.end():].strip() or query
    tipo = _TIPOS.get(_normal(tipo)) or ("playlist" if action == "playlist" else dicho) or "track"
    return tipo, query


def _elegir(nombres: list[str], query: str) -> int:
    """Índice del botón «Reproducir X» que mejor encaja; -1 si no hay ninguno.

    `nombres` ya viene de la pestaña del tipo pedido, así que ante la duda vale el primero (el orden de Spotify).
    """
    q = _normal(query)
    titulos = [(i, _normal(n).split(" ", 1)[1]) for i, n in enumerate(nombres) if _normal(n).startswith(_PLAY)]
    palabras = [p for p in q.split() if p not in ("de", "by", "la", "el")]
    for encaja in (lambda t: t == q,
                   lambda t: re.split(r" (?:de|by) ", t)[0] == q,
                   lambda t: q in t,
                   lambda t: all(p in t.split() for p in palabras)):
        for i, t in titulos:
            if encaja(t):
                return i
    return titulos[0][0] if titulos else -1


def _buscar_en_arbol(ventana, propiedad: int, valor) -> list:
    """FindAll nativo: una sola llamada a Spotify en vez de recorrer su árbol control por control."""
    import uiautomation as auto
    uia = auto.uiautomation._AutomationClient.instance().IUIAutomation
    hallados = ventana.Element.FindAll(4, uia.CreatePropertyCondition(propiedad, valor))     # 4 = descendientes
    res = []
    for i in range(hallados.Length):
        try:
            e = hallados.GetElement(i)
            r = e.CurrentBoundingRectangle
            if r.right > r.left and r.bottom > r.top:       # los ocultos miden 0
                res.append((e, e.CurrentName or "", r))
        except Exception:
            pass
    return res


def _ventana_spotify(segundos: float = 8.0):
    import psutil
    import uiautomation as auto

    def ver():
        for c in auto.GetRootControl().GetChildren():
            try:
                if c.ClassName == "Chrome_WidgetWin_1" and psutil.Process(c.ProcessId).name().lower() == "spotify.exe":
                    return c
            except Exception:
                pass
        return None

    return _esperar(ver, bool, segundos)


def _activar(elemento) -> None:
    import uiautomation as auto
    c = auto.Control.CreateControlFromElement(elemento)
    patron = c.GetPattern(auto.PatternId.InvokePattern)
    if patron:
        patron.Invoke()
        return
    patron = c.GetPattern(auto.PatternId.SelectionItemPattern)
    if patron:
        patron.Select()
        return
    c.GetPattern(auto.PatternId.LegacyIAccessiblePattern).DoDefaultAction()


def _pestanas(ventana, tipo: str):
    """(pestaña del tipo, borde izquierdo de los resultados). Se anclan a «Canciones», que solo existe en la búsqueda:
    la biblioteca lateral también tiene «Playlists», «Artistas» y «Álbumes»."""
    import uiautomation as auto

    def con(nombres):
        return [h for n in nombres for h in _buscar_en_arbol(ventana, auto.PropertyId.NameProperty, n)]

    anclas = con(_PESTANAS["track"])
    if not anclas:
        return None
    ancla = anclas[0]
    fila = lambda h: abs(h[2].top - ancla[2].top) <= 8
    pedida = [h for h in con(_PESTANAS[tipo]) if fila(h)]
    if not pedida:
        return None
    izquierda = min(h[2].left for h in [ancla, *pedida, *filter(fila, con(_TODO))])
    return pedida[0], izquierda


def _reproducir(query: str, tipo: str) -> tuple[bool, str]:
    """Busca `query`, filtra por tipo, activa el play y comprueba qué quedó sonando. (ok, nota)."""
    try:
        import uiautomation as auto
        with auto.UIAutomationInitializerInThread():
            antes = _sonando(_sesion(True))
            if not _abrir_en_spotify(query):
                return False, "no pude abrir Spotify"
            ventana = _ventana_spotify()
            if ventana is None:
                return False, "no apareció la ventana de Spotify"
            try:
                ventana.SetActive()         # minimizada, Spotify no dibuja los resultados
            except Exception:
                pass
            time.sleep(1.5)                 # que la búsqueda nueva reemplace a la anterior
            pestana = _esperar(lambda: _pestanas(ventana, tipo), bool, 8.0)
            if pestana is None:
                return False, "no encontré las pestañas de resultados"
            chip, izquierda = pestana
            _activar(chip[0])
            time.sleep(1.5)

            def botones():
                todos = _buscar_en_arbol(ventana, auto.PropertyId.ControlTypeProperty, auto.ControlType.ButtonControl)
                dentro = [h for h in todos if h[2].left >= izquierda - 8 and h[2].top >= chip[2].bottom]
                return sorted((h for h in dentro if _normal(h[1]).startswith(_PLAY)), key=lambda h: (h[2].top, h[2].left))

            hallados = _esperar(botones, bool, 5.0)
            i = _elegir([h[1] for h in hallados], query)
            if i < 0:
                return False, "no encontré el botón de play de los resultados"
            boton = hallados[i]
            _activar(boton[0])

        def cambio(info):
            coincide = _normal(query) in _normal(" ".join(info[1:]))
            return info[0] and (coincide or info[1] != antes[1] or not antes[0])

        ahora = _esperar(lambda: _sonando(_sesion(True)), cambio, 6.0)
        if not cambio(ahora):
            return False, f"activé «{boton[1]}», pero Windows no muestra que haya empezado a sonar"
        return True, f"activé «{boton[1]}»; ahora suena {_cancion(ahora)}"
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
        if action == "search" and query:      # buscar NO reproduce: antes caía en la rama de play
            if _abrir_en_spotify(query):
                return f"Abrí la búsqueda de «{query}» en Spotify, sin reproducir nada."
            return "No pude abrir Spotify en este equipo."
        if action in ("play", "playlist") and query:
            tipo, busqueda = _clasificar(action, parameters.get("type") or "", query)
            _recordar_musica(query if tipo == "track" or _PREFIJO.match(query) else f"{tipo} {query}")
            ok, nota = _reproducir(busqueda, tipo)
            if ok:
                msg = f"Puse «{busqueda}» en Spotify ({nota})."
            else:
                msg = (f"No pude confirmar que sonara «{busqueda}» ({nota}). La búsqueda queda abierta en Spotify: "
                       f"dale clic al resultado o dime y lo intento otra vez.")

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

            # Reanudar lo que ya estuviera cargado: es instantáneo y es lo que se espera si venía escuchando algo.
            msg = _transporte("play" if action == "resume" else action)

        elif action in ("next", "skip"):
            msg = _transporte("next")

        elif action in ("prev", "previous", "back"):
            msg = _transporte("prev")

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
            info = _sonando(_sesion(True))
            if not info[1]:
                info = _sonando(_sesion())
            if info[1]:
                msg = f"{'Suena' if info[0] else 'Está en pausa'} {_cancion(info)}."
            else:
                ultimo = _ultima_musica()
                msg = "Ahora mismo no hay nada sonando." + (f" Lo último que te puse fue «{ultimo}»." if ultimo else "")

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


if __name__ == "__main__":
    assert _clasificar("play", "", "la playlist de rock en español") == ("playlist", "rock en español")
    assert _clasificar("playlist", "", "Focus") == ("playlist", "Focus")
    assert _clasificar("play", "album", "Thriller") == ("album", "Thriller")
    assert _clasificar("play", "", "canción de cuna") == ("track", "canción de cuna")
    r = ["Reproducir Despacito (Remix) de Luis Fonsi", "Reproducir Despacito de Luis Fonsi"]
    assert _elegir(r, "despacito") == 1 and _elegir(r, "Despacito Luis Fonsi") == 0
    assert _elegir(["Reproducir", "Play Today's Top Hits"], "éxitos") == 1
    assert _elegir(["Guardar"], "x") == -1

    class _Op:
        def __init__(self, v): self.v = v
        def get(self): return self.v

    class _Falsa:                      # sesión de medios de mentira: nada toca la real
        estado, titulo = 4, "A"
        def get_playback_info(self): return type("I", (), {"playback_status": self.estado})
        def try_get_media_properties_async(self):
            return _Op(type("P", (), {"title": self.titulo, "artist": "B", "album_title": ""}))
        def try_pause_async(self):
            self.estado = 5
            return _Op(True)
        def try_play_async(self): return _Op(True)        # acepta pero no hace nada
        try_toggle_play_pause_async = try_skip_next_async = try_skip_previous_async = try_play_async

    falsa = _Falsa()
    _sesion = lambda solo_spotify=False: falsa
    assert _transporte("pause") == "Pausado."
    assert "no veo" in _transporte("play")
    print("spotify ok")
