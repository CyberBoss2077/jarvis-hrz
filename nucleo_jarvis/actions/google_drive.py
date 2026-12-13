"""google_drive.py — Acciones de Google Drive.

Por ahora soporta 'open' (abrir Drive en el navegador), que cubre el caso común
de "abre Google Drive". El resto de acciones (list, upload, etc.) requieren la
API de Drive configurada; si no está, se informa al usuario.
"""
import webbrowser
import urllib.parse
from actions.tratamiento import trato


def google_drive(parameters: dict, player=None) -> str:
    action = str(parameters.get("action", "open")).lower().strip()

    # Abrir Google Drive (o una búsqueda dentro de Drive) en el navegador.
    if action in ("open", "abrir", "list", "listar", "view", "ver"):
        query = str(parameters.get("query", "")).strip()
        if query:
            url = "https://drive.google.com/drive/search?q=" + urllib.parse.quote(query)
            msg = f"Abriendo Google Drive con la búsqueda '{query}', {trato()}."
        else:
            url = "https://drive.google.com/drive/my-drive"
            msg = f"Abriendo Google Drive, {trato()}."
        try:
            webbrowser.open(url)
        except Exception as e:
            return f"No pude abrir Google Drive: {e}"
        if player:
            try:
                player.write_log(f"Drive: {msg}")
            except Exception:
                pass
        return msg

    if action in ("search", "buscar"):
        query = str(parameters.get("query", "")).strip()
        url = "https://drive.google.com/drive/search?q=" + urllib.parse.quote(query) if query \
            else "https://drive.google.com/drive/my-drive"
        try:
            webbrowser.open(url)
        except Exception as e:
            return f"No pude abrir Google Drive: {e}"
        return (f"Buscando '{query}' en Google Drive, {trato()}." if query
            else f"Abriendo Google Drive, {trato()}.")

    # Acciones que requieren la API de Drive (aún no configurada).
    return (f"Esa acción de Google Drive requiere la API conectada, {trato()}. "
            "Puedo abrir Drive en el navegador si lo desea.")
