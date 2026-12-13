"""youtube_video.py — Clean YouTube video launching action."""
import webbrowser
import urllib.parse
import urllib.request
import json
import re


def _get_first_video_id(query):
    """Obtiene el ID del primer video de YouTube para un query dado."""
    try:
        # Buscar en YouTube y extraer el primer video ID del HTML
        encoded = urllib.parse.quote(query)
        url = f"https://www.youtube.com/results?search_query={encoded}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            html = resp.read().decode("utf-8", errors="replace")
        # Buscar el primer videoId en el HTML
        match = re.search(r'"videoId":"([a-zA-Z0-9_-]{11})"', html)
        if match:
            return match.group(1)
    except Exception:
        pass
    return None


def youtube_video(parameters: dict, response=None, player=None) -> str:
    """Search for and play a YouTube video in the default browser."""
    action = parameters.get("action", "play")
    query = parameters.get("query", "").strip()

    if action == "play":
        if not query:
            return ("ERROR: falta el parámetro 'query'. Vuelve a llamar a youtube_video con "
                    "action='play' y 'query' indicando exactamente qué reproducir "
                    "(por ejemplo el nombre de la canción o video que pidió el usuario).")
        try:
            video_id = _get_first_video_id(query)
            if video_id:
                url = f"https://www.youtube.com/watch?v={video_id}"
            else:
                # Fallback: abrir búsqueda
                encoded = urllib.parse.quote(query)
                url = f"https://www.youtube.com/results?search_query={encoded}"
            webbrowser.open(url)
            msg = f"Reproduciendo '{query}' en YouTube."
            if player:
                player.write_log(f"YT: {msg}")
            return msg
        except Exception as e:
            return f"Error al reproducir: {e}"

    elif action == "trending":
        region = parameters.get("region", "CO")
        url = f"https://www.youtube.com/feed/trending?gl={region}"
        webbrowser.open(url)
        return "Mostrando tendencias de YouTube."

    elif action in ("summarize", "resumir", "resumen", "get_info", "info"):
        # [AUDITORÍA] Antes estas acciones solo abrían una búsqueda y respondían
        # "Buscando…": el modelo creía tener el resumen. Ahora se descargan los
        # subtítulos del video y se le pasan para que lo resuma él.
        video_id = _video_id_de(parameters.get("url") or "") or (_get_first_video_id(query) if query else None)
        if not video_id:
            return "No encontré el video. Pídele al usuario el enlace o un título más exacto."
        titulo = _titulo_video(video_id)
        texto = _transcripcion(video_id)
        if not texto:
            return (f"El video «{titulo or video_id}» (https://youtu.be/{video_id}) no tiene "
                    "subtítulos disponibles, así que no puedo resumirlo. Díselo al usuario.")
        if len(texto) > 12000:
            texto = texto[:12000] + " […]"
        return (f"Video: {titulo or video_id} — https://youtu.be/{video_id}\n"
                f"[INSTRUCCIÓN: resume en voz alta y en pocas frases lo esencial de esta "
                f"transcripción; no la leas entera]\nTranscripción:\n{texto}")

    else:
        if not query:
            return "Necesito saber qué quieres buscar."
        encoded = urllib.parse.quote(query)
        url = f"https://www.youtube.com/results?search_query={encoded}"
        webbrowser.open(url)
        return f"Abrí la búsqueda de '{query}' en YouTube."


def _video_id_de(url: str) -> str | None:
    m = re.search(r"(?:v=|youtu\.be/|shorts/|embed/)([a-zA-Z0-9_-]{11})", url or "")
    return m.group(1) if m else None


def _titulo_video(video_id: str) -> str:
    try:
        u = ("https://www.youtube.com/oembed?format=json&url="
             + urllib.parse.quote(f"https://www.youtube.com/watch?v={video_id}"))
        with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=8) as r:
            return json.loads(r.read().decode("utf-8")).get("title", "")
    except Exception:
        return ""


def _transcripcion(video_id: str) -> str:
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
    except Exception:
        return ""
    idiomas = ["es", "es-419", "es-ES", "en"]
    try:
        api = YouTubeTranscriptApi()
        if hasattr(api, "fetch"):          # youtube-transcript-api >= 1.0
            partes = api.fetch(video_id, languages=idiomas)
            return " ".join(getattr(p, "text", "") for p in partes).strip()
        partes = YouTubeTranscriptApi.get_transcript(video_id, languages=idiomas)  # < 1.0
        return " ".join(p.get("text", "") for p in partes).strip()
    except Exception:
        # Sin subtítulos en esos idiomas: cualquiera disponible.
        try:
            lista = YouTubeTranscriptApi().list(video_id)
            t = next(iter(lista)).fetch()
            return " ".join(getattr(p, "text", "") for p in t).strip()
        except Exception:
            return ""
