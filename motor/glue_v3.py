"""motor/glue_v3.py — el «pegamento» de las herramientas de V3 que no se llamaban simplemente `fn(parameters, player)`.

Problema que resuelve: 20 herramientas de V3 hacían cosas extra dentro de `main.py` (resolver sobre qué ventana actuar, no mandar
Alt+F4 a la ventana de VIERNES, encadenar una lectura de pantalla tras abrir un mapa, redirigir `reminder` al sistema persistente…).
Cada manejador de aquí es el equivalente fiel de esa rama, SIN tocar la interfaz de V3: lo que antes era una tarjeta de archivo
o un mensaje de chat de la UI hoy se resuelve con el texto del resultado (la interfaz vuelve en la etapa 5).

Cada manejador recibe (args, ctx, P): los argumentos del modelo, el contexto del motor (ventanas, hablar, visión…) y el puente.
"""
from __future__ import annotations

import os
import time
from typing import Callable

_VENTANA = {
    "minimize": "minimize", "minimizar": "minimize", "window_minimize": "minimize",
    "maximize": "maximize", "maximizar": "maximize", "window_maximize": "maximize",
    "restore": "restore", "restaurar": "restore", "window_restore": "restore",
    "minimize_all": "minimize_all", "minimizar_todo": "minimize_all",
    "show_desktop": "minimize_all", "mostrar_escritorio": "minimize_all",
}


def app_control(a: dict, ctx, P) -> str:
    acc, app = str(a.get("action") or "").lower().strip(), str(a.get("app_name") or "").strip()
    if not app and acc in _VENTANA:
        # Sin nombre de app, las acciones de ventana van a `Ventanas.accion`: es la única que recuerda lo que minimizó y verifica.
        return ctx.ventanas.accion(_VENTANA[acc])
    r = P.fn("actions.app_control", "app_control")(parameters=a, response=None, player=ctx.jugador,
                                                    hint_hwnd=ctx.ventanas.objetivo())
    if app and acc in ("minimize", "minimizar"):
        ctx.ventanas.recordar_por_nombre(app)
    return r or "Hecho."


def computer_control(a: dict, ctx, P) -> str:
    teclas = str(a.get("keys") or a.get("key") or a.get("hotkey") or "")
    if "alt+f4" in teclas.lower().replace(" ", "") and ctx.ventanas.jarvis_en_primer_plano():
        # Salvaguarda (spec §6): jamás Alt+F4 con la ventana de VIERNES delante; se cerraría él mismo.
        if getattr(ctx.vision, "modo", None):
            ap = ctx.vision.apagar()
            return (f"{ap} No mandé Alt+F4 porque la ventana activa es la de VIERNES. "
                    "Confírmale al usuario en una frase corta que dejaste de mirar.")
        return ("No mandé Alt+F4: la ventana activa es la propia de VIERNES y se cerraría él mismo. "
                "Pregúntale al usuario qué ventana quiere cerrar.")
    r = P.fn("actions.computer_control", "computer_control")(parameters=a, player=ctx.jugador, hint_hwnd=ctx.ventanas.objetivo())
    return r or "Hecho."


def computer_settings(a: dict, ctx, P) -> str:
    accion = str(a.get("action", "")).lower().strip()
    if accion in _VENTANA:
        return ctx.ventanas.accion(_VENTANA[accion])
    r = P.fn("actions.computer_settings", "computer_settings")(parameters=a, response=None, player=ctx.jugador)
    return r or "No obtuve respuesta del ajuste solicitado."


def code_agent(a: dict, ctx, P) -> str:
    # `cancelado` permite que «para» corte el tecleado a medias; `hint_hwnd` = la ventana del editor del usuario.
    ctx.cancelado.clear()
    r = P.fn("actions.code_agent", "code_agent")(parameters=a, player=ctx.jugador, hint_hwnd=ctx.ventanas.objetivo(),
                                                  cancelado=ctx.cancelado)
    return r or "Hecho."


def code_helper(a: dict, ctx, P) -> str:
    r = P.fn("actions.code_helper", "code_helper")(parameters=a, player=ctx.jugador, speak=ctx.hablar)
    if r and r.startswith("__FILE_SAVED__"):
        partes = r.split("|")
        ruta = partes[1] if len(partes) > 1 else ""
        nombre = partes[2] if len(partes) > 2 else "archivo"
        aviso = next((e[6:].strip() for e in partes[4:] if e.startswith("AVISO:")), "")
        carpeta = os.path.dirname(ruta) or "(desconocida)"
        if aviso:
            return (f"Archivo guardado en {ruta}, PERO el código NO compila: {aviso}.\n"
                    "[Dile al usuario en UNA frase que el archivo quedó guardado pero tiene ese error, y ofrécele corregirlo. "
                    "NO digas que quedó listo ni lo ejecutes todavía.]")
        return (f"Archivo guardado correctamente.\nRUTA_ABSOLUTA: {ruta}\nCARPETA: {carpeta}\n"
                "[Si el usuario pidió ejecutarlo, usa terminal_agent con esta RUTA_ABSOLUTA entre comillas dobles. "
                "NO uses '~' en el comando.]")
    return r or "Hecho."


def resolver_ejercicio(a: dict, ctx, P) -> str:
    ctx.jugador._ultima_solucion = ""
    ctx.jugador.write_log(" Resolviendo el ejercicio...")
    r = P.fn("actions.resolver_ejercicio", "resolver_ejercicio")(parameters=a, player=ctx.jugador)
    return r or "Ejercicio resuelto."


def google_maps(a: dict, ctx, P) -> str:
    r = P.fn("actions.google_maps", "google_maps")(parameters=a, player=ctx.jugador) or "Hecho."
    if not r.startswith("MAP_OPENED|"):
        return r
    accion = r.split("|")[1] if "|" in r else ""
    time.sleep(2.0)                                    # el mapa tarda en pintarse
    try:
        if accion in ("directions", "directions_nearest"):
            q = ("Lee los datos de la ruta que muestra Google Maps en pantalla: el nombre/dirección del destino, el tiempo "
                 "estimado, la distancia, y el nombre de la vía principal. Responde con esos datos de forma concisa.")
        else:
            q = ("Lee los resultados que muestra Google Maps en pantalla: los nombres de los lugares, sus direcciones, "
                 "calificaciones y distancias. Lista los primeros 3-4 resultados de forma concisa.")
        sv = P.fn("actions.screen_vision", "screen_vision")(parameters={"action": "question", "question": q}, player=ctx.jugador)
        return sv or r
    except Exception:
        return r.split("|")[-1] if "|" in r else r


def openrouter_agent(a: dict, ctx, P) -> str:
    ctx.jugador.write_log(" Delegando tarea a OpenRouter...")
    r = P.fn("actions.openrouter_agent", "openrouter_agent")(query=a.get("query", ""), model=a.get("model", "google/gemini-2.5-flash"))
    return r or "Error al procesar con OpenRouter."


def agent_task(a: dict, ctx, P) -> str:
    from agent.task_queue import get_queue, TaskPriority
    prioridad = {"low": TaskPriority.LOW, "normal": TaskPriority.NORMAL, "high": TaskPriority.HIGH}.get(
        str(a.get("priority", "normal")).lower(), TaskPriority.NORMAL)
    tarea = get_queue().submit(goal=a.get("goal", ""), priority=prioridad, speak=ctx.hablar)
    return f"Task started (ID: {tarea})."


def send_message(a: dict, ctx, P) -> str:
    plat = str(a.get("platform") or "").lower().strip()
    dest = str(a.get("receiver") or a.get("recipient") or "").strip()
    txt = str(a.get("message_text") or a.get("message") or "").strip()
    if "whats" in plat and getattr(ctx, "whatsapp", None) is not None:
        # WhatsApp de la V4 (sesión vinculada por QR). Pasa por la misma confirmación que la herramienta `whatsapp`.
        return ctx.whatsapp.herramienta({"accion": "enviar", "chat": dest, "texto": txt,
                                         "confirmado": a.get("confirmado", False)})
    if "whats" in plat:
        r = P.fn("actions.whatsapp", "whatsapp")(parameters={"action": "send", "receiver": dest, "message": txt}, player=ctx.jugador)
    else:
        r = P.fn("actions.unified_communications", "unified_communications")(
            parameters={"platform": plat, "recipient": dest, "message": txt, "subject": a.get("subject", "")}, player=ctx.jugador)
    return r or f"No pude confirmar el envío a {dest}."


def reminder(a: dict, ctx, P) -> str:
    # `reminder` (retraso relativo, se perdía al reiniciar) se redirige al sistema persistente `recordatorios`, que entiende fecha+hora.
    cuando = " ".join(str(a.get(k) or "").strip() for k in ("date", "time")).strip()
    p = {"action": "add", "message": a.get("message", ""), "when": cuando or str(a.get("when") or "")}
    r = P.fn("actions.recordatorios", "recordatorios")(parameters=p, player=ctx.jugador)
    return r or "No pude programar el recordatorio."


def sleep_mode(a: dict, ctx, P) -> str:
    return ctx.reposo() if ctx.reposo else "El reposo no está disponible en este momento."


def shutdown_jarvis(a: dict, ctx, P) -> str:
    ctx.jugador.write_log("SYS: Apagando VIERNES...")
    if ctx.ui is not None and hasattr(ctx.ui, "apagar"):
        ctx.ui.apagar()
    return "Apagando VIERNES. ¡Hasta luego!"


def ask_user(a: dict, ctx, P) -> str:
    """Cuadro emergente para que el usuario ESCRIBA un dato (una URL, una contraseña…) en vez de dictarlo por voz."""
    pregunta = str(a.get("question") or "").strip() or "¿Qué necesita?"
    if ctx.ui is None or not hasattr(ctx.ui, "pedir_dato"):
        return "No hay interfaz para pedir el dato por escrito. Pídeselo al usuario por voz."
    escrito = ctx.ui.pedir_dato(pregunta, ayuda=str(a.get("hint") or "").strip(),
                                placeholder=str(a.get("placeholder") or "").strip(), multilinea=bool(a.get("multiline")))
    if escrito is None:
        return ("El usuario cerró el cuadro sin escribir nada. Dile en una frase corta que quedó pendiente "
                "y espera a que te lo diga.")
    return (f"El usuario escribió esto: {escrito}\nÚsalo tal cual para la acción que estabas haciendo y sigue. "
            "No lo repitas entero en voz alta ni vuelvas a preguntar.")


def jarvis_ui_control(a: dict, ctx, P) -> str:
    accion, widget = str(a.get("action", "")).lower(), str(a.get("widget", "")).lower()
    ui = ctx.ui
    if ui is None:
        return "No hay interfaz gráfica abierta."
    try:
        if accion == "minimize":
            ui.showMinimized()
            return "Interfaz de usuario minimizada."
        if accion == "restore":
            ui.showNormal()
            return "Interfaz de usuario restaurada."
        if accion == "hide_all":
            ui.write_log("__hide__")
            return "Todos los widgets ocultados."
        if accion in ("show", "hide", "toggle"):
            if widget == "main_window" or not widget:
                if accion == "show":
                    ui.showNormal()
                    return "Interfaz de usuario restaurada."
                ui.write_log("__hide__")
                return "Todos los widgets ocultados."
            cmd = "__widget_show__" if accion in ("show", "toggle") else "__widget_close__"
            ui.write_log(f"{cmd}:{widget}")
            return f"Widget '{widget}' {'mostrado' if 'show' in cmd else 'ocultado'}."
    except Exception as e:
        return f"Error en la interfaz: {e}"
    return f"Acción de UI desconocida: {accion}"


ESPECIALES: dict[str, Callable] = {
    "app_control": app_control, "computer_control": computer_control, "computer_settings": computer_settings,
    "code_agent": code_agent, "code_helper": code_helper, "resolver_ejercicio": resolver_ejercicio,
    "google_maps": google_maps, "openrouter_agent": openrouter_agent, "agent_task": agent_task,
    "send_message": send_message, "reminder": reminder,
    "sleep_mode": sleep_mode, "shutdown_jarvis": shutdown_jarvis, "ask_user": ask_user, "jarvis_ui_control": jarvis_ui_control,
}
# Lentas por naturaleza (mismas que V3, además de las de puente_v3.LENTAS).
LENTAS_ESPECIALES = {"code_agent", "agent_task"}
