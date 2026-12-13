"""core/habitos.py — Lo que VIERNES aprende de cómo usás el equipo.

Qué es y qué NO es
------------------
Es un modelo ESTADÍSTICO: cuenta qué hacés, a qué hora y qué día, y con eso
responde tres preguntas concretas — qué solés hacer a esta hora, qué usás más, y
qué fue lo último de cada cosa. No es una red neuronal, y es a propósito: con los
datos de una sola persona una red no tendría de dónde aprender, tardaría en
entrenar y, lo peor, no se podría explicar por qué sugiere algo. Un histograma
por franja horaria acierta desde el tercer dato, cuesta microsegundos y siempre
se puede justificar. Para «VIERNES ya sabe que a esta hora abrís el editor» es
exactamente la herramienta correcta.

La regla que lo hace útil en vez de molesto
-------------------------------------------
Solo se afirma un hábito cuando hay EVIDENCIA suficiente (`MIN_EVIDENCIA`). Un
asistente que dice «como siempre a esta hora...» después de verte hacer algo una
vez no parece atento, parece que inventa, y eso destruye la confianza mucho más
rápido de lo que la construye acertar. Preferimos callar que suponer.

Cómo se escribe
---------------
Lo alimenta el despachador de herramientas en CADA acción, así que el coste
importa: los apuntes se acumulan en memoria y el disco se toca como mucho cada
`INTERVALO_GUARDADO` segundos, con escritura atómica. Lo que había antes
reescribía el JSON entero en cada llamada desde un pool de hilos y sin cerrojo:
dos acciones a la vez podían dejar el archivo a medias.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


RUTA = _base_dir() / "config" / "habitos.json"

# Cuántas veces hay que ver algo para darlo por costumbre. Tres es el mínimo que
# distingue una rutina de una casualidad: dos veces puede ser coincidencia.
MIN_EVIDENCIA = 3
# Ventana de tolerancia al comparar la hora: ±1 hora. Nadie hace las cosas
# exactamente a las 9:00 todos los días.
MARGEN_HORAS = 1
# Cada cuánto, como mucho, se baja a disco.
INTERVALO_GUARDADO = 20.0
# Tope de eventos distintos que se guardan. Al pasarse se descartan los de menos
# uso y más viejos, no los primeros que entraron: lo que importa conservar es la
# costumbre, no el orden de llegada.
MAX_EVENTOS = 400

_FRANJAS = (
    (0, 6, "madrugada"),
    (6, 12, "mañana"),
    (12, 19, "tarde"),
    (19, 24, "noche"),
)
_DIAS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")

# Familias en las que el DETALLE es el dato: sin él la entrada no sirve para
# nada. Vive aquí, junto al modelo de datos, y main.py la importa, para que la
# regla de qué se aprende y la de qué se limpia no puedan discrepar.
TIPOS_EXIGEN_DETALLE = frozenset({
    "musica", "buscar", "open_app", "preguntar", "documento",
})

_lock = threading.Lock()
_estado: dict | None = None
_sucio = False
_ultimo_guardado = 0.0


# ── Disco ───────────────────────────────────────────────────────────────────

def _vacio() -> dict:
    return {"version": 3, "eventos": {}, "ultimos": {}, "frases": {}, "sesiones": 0}


def _migrar(datos: dict) -> dict:
    """Sube un archivo v1 a v2 sin perder lo aprendido.

    v1 guardaba `ultimos` como texto plano ("magia álvaro soler") y no anotaba en
    QUÉ se reprodujo. Eso causaba un fallo muy concreto: se pedía una canción y
    sonaba en YouTube, después se pedía «poné algo de música» y salía por
    Spotify, porque el medio no se había guardado en ninguna parte. Al migrar el
    medio queda desconocido —no se puede adivinar hacia atrás—, pero la
    estructura ya lo admite y la próxima reproducción lo anota.
    """
    ultimos = datos.get("ultimos") or {}
    convertidos = {}
    for tipo, valor in ultimos.items():
        if isinstance(valor, dict):
            convertidos[tipo] = valor
        else:
            convertidos[tipo] = {"detalle": str(valor), "medio": "", "cuando": ""}
    datos["ultimos"] = convertidos
    datos.setdefault("frases", {})
    datos["version"] = 2
    return datos


def _sanear(datos: dict) -> dict:
    """Tira lo que las reglas de hoy no habrían aprendido nunca.

    Hace falta porque las reglas se corrigieron DESPUÉS de haber aprendido cosas.
    En una sesión real quedaron guardados un evento `musica` sin canción (de una
    llamada para reanudar, sin query), un `open_app` sin aplicación (venía de
    MINIMIZAR una ventana, que no es abrir nada) y la frase «alguna+cosas+podria»,
    de un «podrías poner algunas cosas» en el que no hay ni una palabra que
    distinga una intención de otra.

    Dejar esa basura no es neutro: un `open_app` vacío puede hacer que VIERNES
    intente abrir algo sin saber qué, y una clave de frase genérica se activaría
    con cualquier frase cortés. Se limpia una sola vez y se marca la versión.
    """
    quitados = []
    eventos = datos.get("eventos", {})
    for clave in list(eventos):
        ev = eventos[clave]
        tipo = ev.get("tipo", "")
        if tipo in TIPOS_EXIGEN_DETALLE and not (ev.get("detalle") or "").strip():
            del eventos[clave]
            quitados.append(clave)

    frases = datos.get("frases", {})
    for clave in list(frases):
        # Se revalida con el ejemplo guardado: si con las reglas actuales esa
        # frase ya no genera clave, la entrada nunca debió existir.
        ejemplo = frases[clave].get("ejemplo", "")
        if ejemplo and not clave_frase(ejemplo):
            del frases[clave]
            quitados.append(f"frase:{clave}")

    if quitados:
        print(f"[HABITOS] Limpieza: descarto {len(quitados)} entrada(s) que las "
              f"reglas actuales no habrian aprendido -> {quitados}")
    datos["version"] = 3
    return datos


def _cargar() -> dict:
    """Carga el historial. Si no se puede leer, NUNCA lo pisa en silencio.

    Esto último es la lección de un incidente real: el archivo apareció vacío de
    golpe, con una sola sesión y sin nada de lo aprendido. No fue la limpieza —esa
    conserva lo bueno y el contador de sesiones—, sino este camino: algo falló al
    leer, se arrancó un estado vacío, y el siguiente guardado escribió ese vacío
    ENCIMA de los datos buenos. Un `except: pass` que acaba borrando el historial.

    Ahora un fallo de lectura no destruye nada: el archivo ilegible se aparta con
    otro nombre para poder mirarlo, y queda dicho en el log. Perder el aprendizaje
    de semanas por un JSON a medio escribir no es aceptable, y el caso de un
    archivo corrupto es justo cuando más importa no empeorarlo.
    """
    global _estado, _sucio
    if _estado is not None:
        return _estado

    if not RUTA.exists():
        _estado = _vacio()
        return _estado

    try:
        datos = json.loads(RUTA.read_text(encoding="utf-8-sig"))
    except Exception as e:
        _estado = _vacio()
        _apartar_ilegible(f"no se pudo leer ({e})")
        return _estado

    if not (isinstance(datos, dict) and isinstance(datos.get("eventos"), dict)):
        _estado = _vacio()
        _apartar_ilegible("el contenido no tiene la forma esperada")
        return _estado

    try:
        if int(datos.get("version", 1)) < 2:
            datos = _migrar(datos)
        if int(datos.get("version", 1)) < 3:
            datos = _sanear(datos)
            # Se marca sucio para que la limpieza quede EN DISCO en el primer
            # guardado; si no, se repetiría en cada arranque.
            _sucio = True
    except Exception as e:
        # La conversión falló, pero los datos están: se usan tal cual en vez de
        # tirarlos. Peor una estructura vieja que ningún historial.
        print(f"[HABITOS] No pude actualizar el formato ({e}); sigo con el "
              f"historial tal como estaba.")

    _estado = datos
    _estado.setdefault("sesiones", 0)
    _estado.setdefault("frases", {})
    _estado.setdefault("ultimos", {})
    _estado.setdefault("eventos", {})
    return _estado


def _apartar_ilegible(motivo: str) -> None:
    """Mueve el archivo que no se pudo leer en vez de dejar que lo sobrescriban."""
    try:
        destino = RUTA.with_name(RUTA.stem + ".ilegible.json")
        os.replace(RUTA, destino)
        print(f"[HABITOS] {motivo}. Lo aparté en {destino.name} y arranco de cero; "
              f"NO se sobrescribió nada.")
    except Exception as e:
        print(f"[HABITOS] {motivo}, y tampoco pude apartarlo ({e}).")


def _guardar_ahora() -> None:
    """Escritura ATÓMICA: se escribe un temporal y se reemplaza de golpe.

    Sin esto, un corte (o dos hilos a la vez) deja un JSON truncado y se pierde
    todo el historial aprendido, que es justo lo que no se puede reconstruir.
    """
    global _sucio, _ultimo_guardado
    datos = _cargar()
    try:
        RUTA.parent.mkdir(parents=True, exist_ok=True)
        tmp = RUTA.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(datos, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        os.replace(tmp, RUTA)
        _sucio = False
        _ultimo_guardado = time.monotonic()
    except Exception as e:
        print(f"[HÁBITOS] No pude guardar: {e}")


def guardar(forzar: bool = False) -> None:
    """Baja a disco si toca. `forzar=True` al cerrar la aplicación."""
    with _lock:
        if not _sucio:
            return
        if forzar or (time.monotonic() - _ultimo_guardado) >= INTERVALO_GUARDADO:
            _guardar_ahora()


def _podar(datos: dict) -> None:
    """Deja solo los eventos que valen: los más frecuentes y recientes."""
    eventos = datos.get("eventos", {})
    if len(eventos) <= MAX_EVENTOS:
        return
    # Se ordena por (veces, recencia) y se conservan los mejores.
    def _peso(par):
        _clave, ev = par
        return (ev.get("total", 0), ev.get("ultimo", ""))
    mejores = sorted(eventos.items(), key=_peso, reverse=True)[:MAX_EVENTOS]
    datos["eventos"] = dict(mejores)


# ── Registro ────────────────────────────────────────────────────────────────

def registrar(tipo: str, detalle: str = "", medio: str = "",
              cuando: datetime | None = None) -> None:
    """Anota que pasó algo. Nunca lanza: es telemetría, no puede romper nada.

    `tipo` es la familia ("open_app", "musica", "buscar"), `detalle` el qué
    concreto ("chrome", "bad bunny") y `medio` POR DÓNDE se hizo ("youtube_video",
    "spotify_control").

    El `medio` es la corrección de un fallo real: se pedía una canción, sonaba en
    YouTube, y al pedir «poné algo de música» salía por Spotify. Repetir «lo de
    antes» no es solo repetir el QUÉ, es repetirlo por el MISMO SITIO; si no, no
    es lo de antes.
    """
    global _sucio
    if not tipo:
        return
    try:
        ahora = cuando or datetime.now()
        detalle = (detalle or "").strip().lower()[:60]
        medio = (medio or "").strip()[:40]
        clave = f"{tipo}|{detalle}" if detalle else tipo
        with _lock:
            datos = _cargar()
            eventos = datos.setdefault("eventos", {})
            ev = eventos.setdefault(clave, {
                "tipo": tipo, "detalle": detalle, "total": 0,
                "horas": {}, "dias": {}, "primero": ahora.isoformat(timespec="seconds"),
            })
            ev["total"] = ev.get("total", 0) + 1
            ev["ultimo"] = ahora.isoformat(timespec="seconds")
            if medio:
                # Se cuenta por medio, no se sobrescribe: alguien puede escuchar
                # lo mismo en dos sitios y lo que interesa es cuál predomina.
                medios = ev.setdefault("medios", {})
                medios[medio] = medios.get(medio, 0) + 1
            h = str(ahora.hour)
            d = str(ahora.weekday())
            ev["horas"][h] = ev["horas"].get(h, 0) + 1
            ev["dias"][d] = ev["dias"].get(d, 0) + 1
            if detalle:
                datos.setdefault("ultimos", {})[tipo] = {
                    "detalle": detalle,
                    "medio": medio,
                    "cuando": ahora.isoformat(timespec="seconds"),
                }
            _podar(datos)
            _sucio = True
            toca = (time.monotonic() - _ultimo_guardado) >= INTERVALO_GUARDADO
            if toca:
                _guardar_ahora()
    except Exception:
        pass


def registrar_arranque() -> None:
    """Una sesión más. Sirve para saber a qué horas suele usar VIERNES."""
    global _sucio
    try:
        with _lock:
            datos = _cargar()
            datos["sesiones"] = int(datos.get("sesiones", 0)) + 1
            _sucio = True
        registrar("sesion")
    except Exception:
        pass


def ultimo_completo(tipo: str) -> dict:
    """Lo último de esa familia, con su medio: {detalle, medio, cuando}."""
    try:
        with _lock:
            val = _cargar().get("ultimos", {}).get(tipo)
        if isinstance(val, dict):
            return dict(val)
        if val:
            return {"detalle": str(val), "medio": "", "cuando": ""}
    except Exception:
        pass
    return {}


def ultimo(tipo: str) -> str:
    """Solo el QUÉ de lo último. Se conserva por compatibilidad."""
    return ultimo_completo(tipo).get("detalle", "")


# ── Frases: qué hace el usuario cuando dice algo parecido ────────────────────
# Esta es la parte que da la sensación de «me entiende»: no aprender solo QUÉ
# hace y a qué hora, sino qué hace DESPUÉS DE DECIR algo. «Vamos a trabajar» no
# significa nada en abstracto; significa lo que ella hizo las veces anteriores
# que lo dijo. Y puede significar cosas distintas según la hora: por la mañana
# CapCut, por la tarde el editor de código. Por eso se guarda por franja.

# Palabras que no distinguen una intención de otra. Se quitan para que «vamos a
# trabajar», «trabajemos» y «quiero trabajar un rato» caigan en la misma casilla
# en vez de crear tres entradas con una sola observación cada una.
_VACIAS = {
    "viernes", "por", "favor", "quiero", "quieres", "puedes", "podes", "podés",
    "vamos", "vamo", "voy", "ir", "dale", "venga", "ahora", "ya", "un", "una",
    "unos", "unas", "poco", "poquito", "algo", "algun", "alguna", "el", "la",
    "los", "las", "de", "del", "al", "a", "y", "o", "que", "qué", "me", "mi",
    "te", "se", "lo", "le", "les", "con", "para", "en", "es", "esta", "este",
    "eso", "esto", "esa", "ese", "tal", "cosa", "hacer", "haz", "hace", "pon",
    "pone", "poné", "ponme", "abrir", "abri", "abrí", "abre", "necesito",
    "gracias", "oye", "sabes", "bueno", "vale", "mas", "más", "muy", "tan",
    "como", "cómo", "si", "sí", "no", "rato", "momento", "sesion", "sesión",
    "señor", "jefe",
    # Añadidas tras ver en un log real que «podrías poner algunas cosas» generó
    # la clave «alguna+cosas+podria»: tres palabras que no distinguen NADA. Una
    # clave así se activaría con cualquier frase cortés y acabaría disparando
    # acciones que no tienen relación con lo que se pidió.
    "podrias", "podrías", "podria", "podría", "podrian", "podrían",
    "cosas", "algunas", "algunos", "poner", "ponerme", "pondrias", "pondrías",
    "quisiera", "gustaria", "gustaría", "seria", "sería", "estaria", "estaría",
    "creo", "pienso", "digo", "dime", "decime", "dale", "oiga", "escucha",
    "ayudame", "ayúdame", "ayuda", "porfa", "acaso", "tambien", "también",
    "entonces", "pues", "osea", "mira", "mirá", "bien", "mejor", "otra", "otro",
    # Cierres y acuses de recibo. No son intenciones: son el final de una. Se
    # detectó probando «gracias, nada más», que generaba la clave «nada» y habría
    # quedado asociada a lo último que se hubiera ejecutado en ese turno.
    "nada", "listo", "ok", "okay", "oka", "dale", "chau", "adios", "adiós",
    "hasta", "luego", "despues", "después", "perfecto", "excelente", "genial",
    "correcto", "exacto", "claro", "eso", "ahi", "ahí", "basta", "para",
    "detente", "silencio", "nunca", "siempre", "todo", "todos", "toda",
}
_TILDES_TBL = str.maketrans("áéíóúüñ", "aeiouun")


def _raiz(palabra: str) -> str:
    """Raíz tosca de una palabra, para agrupar variantes.

    No es un lematizador y no pretende serlo: recortar a seis caracteres hace
    que «trabajar», «trabajemos» y «trabajando» compartan clave, que es lo único
    que hace falta para que la evidencia se acumule en vez de dispersarse.
    """
    p = palabra.translate(_TILDES_TBL)
    return p[:6]


def clave_frase(frase: str) -> str:
    """Firma estable de lo que dijo el usuario. "" si no queda nada aprovechable."""
    try:
        limpio = "".join(
            c if (c.isalnum() or c.isspace()) else " "
            for c in (frase or "").lower()
        )
        palabras = [p for p in limpio.split() if len(p) > 2 and p not in _VACIAS]
        if not palabras:
            return ""
        # Se ordenan para que el orden de las palabras no genere claves distintas
        # («música de ambiente» / «ambiente con música»), y se toman tres como
        # mucho: más que eso vuelve la clave demasiado específica para repetirse.
        raices = sorted({_raiz(p) for p in palabras})[:3]
        return "+".join(raices)
    except Exception:
        return ""


def registrar_frase(frase: str, acciones: list, cuando: datetime | None = None) -> None:
    """Asocia lo que dijo el usuario con lo que se acabó haciendo.

    `acciones` es la lista de (tipo, detalle, medio) que se ejecutó en ese turno.
    Se guarda por FRANJA horaria porque la misma frase puede querer decir cosas
    distintas según el momento del día.
    """
    global _sucio
    clave = clave_frase(frase)
    if not clave or not acciones:
        return
    try:
        ahora = cuando or datetime.now()
        franja = _franja(ahora.hour)
        with _lock:
            datos = _cargar()
            frases = datos.setdefault("frases", {})
            entrada = frases.setdefault(clave, {
                "total": 0, "ejemplo": (frase or "").strip()[:80], "franjas": {},
            })
            entrada["total"] = entrada.get("total", 0) + 1
            entrada["ultimo"] = ahora.isoformat(timespec="seconds")
            # El ejemplo se refresca: interesa la última forma en que lo dijo,
            # que es la que va a volver a usar.
            entrada["ejemplo"] = (frase or "").strip()[:80] or entrada["ejemplo"]
            porfranja = entrada["franjas"].setdefault(franja, {})
            for tipo, detalle, medio in acciones:
                sub = f"{tipo}|{detalle}" if detalle else tipo
                # El medio solo se anota si añade algo: en `open_app` el medio ES
                # el tipo, y "open_app|vs code@open_app" solo gasta tokens.
                if medio and medio != tipo:
                    sub += f" con {medio}"
                porfranja[sub] = porfranja.get(sub, 0) + 1
            # Tope por frase: si una frase acumula demasiadas acciones distintas,
            # deja de ser una intención y pasa a ser ruido.
            if len(porfranja) > 8:
                entrada["franjas"][franja] = dict(
                    sorted(porfranja.items(), key=lambda kv: kv[1], reverse=True)[:8]
                )
            if len(frases) > MAX_EVENTOS:
                datos["frases"] = dict(sorted(
                    frases.items(), key=lambda kv: kv[1].get("total", 0), reverse=True
                )[:MAX_EVENTOS])
            _sucio = True
    except Exception:
        pass


def frases_relevantes(cuando: datetime | None = None, tope: int = 6) -> list[dict]:
    """Frases aprendidas, con lo que suele seguirlas EN ESTA FRANJA.

    A diferencia de las costumbres por hora, aquí basta UNA observación para
    informar: el coste de equivocarse es que VIERNES proponga algo y le digan que
    no, mientras que el beneficio de acertar es que entienda «vamos a trabajar»
    a la primera. Pero la confianza se etiqueta, para que pueda proponer en vez
    de afirmar cuando solo lo vio una vez.
    """
    ahora = cuando or datetime.now()
    franja = _franja(ahora.hour)
    salida = []
    try:
        with _lock:
            frases = dict(_cargar().get("frases", {}))
        for clave, entrada in frases.items():
            porfranja = entrada.get("franjas", {}).get(franja)
            if not porfranja:
                continue
            mejor, veces = max(porfranja.items(), key=lambda kv: kv[1])
            salida.append({
                "clave": clave,
                "ejemplo": entrada.get("ejemplo", clave),
                "accion": mejor,
                "veces": veces,
                "franja": franja,
                "seguro": veces >= MIN_EVIDENCIA,
            })
        salida.sort(key=lambda x: x["veces"], reverse=True)
    except Exception:
        return []
    return salida[:tope]


# ── Consulta ────────────────────────────────────────────────────────────────

def _franja(hora: int) -> str:
    for ini, fin, nombre in _FRANJAS:
        if ini <= hora < fin:
            return nombre
    return "noche"


def _veces_a_esta_hora(ev: dict, hora: int) -> int:
    """Cuántas veces pasó en el entorno de esa hora (±MARGEN_HORAS)."""
    total = 0
    for h in range(hora - MARGEN_HORAS, hora + MARGEN_HORAS + 1):
        total += ev.get("horas", {}).get(str(h % 24), 0)
    return total


def costumbres_ahora(cuando: datetime | None = None, tope: int = 4) -> list[dict]:
    """Qué suele hacer a esta hora, de más a menos probable.

    Solo entran las que superan `MIN_EVIDENCIA` a esta hora: si no, estaríamos
    afirmando una rutina a partir de una casualidad.
    """
    ahora = cuando or datetime.now()
    salida = []
    try:
        with _lock:
            eventos = dict(_cargar().get("eventos", {}))
        for clave, ev in eventos.items():
            if ev.get("tipo") == "sesion":
                continue
            veces = _veces_a_esta_hora(ev, ahora.hour)
            if veces < MIN_EVIDENCIA:
                continue
            salida.append({
                "tipo": ev.get("tipo", ""),
                "detalle": ev.get("detalle", ""),
                "veces_a_esta_hora": veces,
                "total": ev.get("total", 0),
            })
        salida.sort(key=lambda x: (x["veces_a_esta_hora"], x["total"]), reverse=True)
    except Exception:
        return []
    return salida[:tope]


def mas_usado(tope: int = 5) -> list[dict]:
    """Lo que más hace en general, sin mirar la hora."""
    try:
        with _lock:
            eventos = dict(_cargar().get("eventos", {}))
        lista = [
            {"tipo": ev.get("tipo", ""), "detalle": ev.get("detalle", ""),
             "total": ev.get("total", 0)}
            for ev in eventos.values()
            if ev.get("tipo") != "sesion" and ev.get("total", 0) >= MIN_EVIDENCIA
        ]
        lista.sort(key=lambda x: x["total"], reverse=True)
        return lista[:tope]
    except Exception:
        return []


def _frase(ev: dict) -> str:
    """«open_app|code» -> «abrir code». Legible para el modelo y para el usuario."""
    tipo = ev.get("tipo", "")
    det = ev.get("detalle", "")
    verbos = {
        "open_app": "abrir", "musica": "escuchar", "buscar": "buscar en internet",
        "noticias": "pedir las noticias", "tareas": "revisar sus tareas",
        "gmail_control": "revisar el correo", "google_calendar": "mirar la agenda",
        "code_agent": "trabajar en código", "terminal_agent": "usar la terminal",
        "clima": "consultar el clima", "morning_brief": "pedir el informe del día",
    }
    verbo = verbos.get(tipo, tipo.replace("_", " "))
    return f"{verbo} {det}".strip()


def resumen_para_prompt(cuando: datetime | None = None) -> str:
    """Bloque de contexto con lo aprendido, listo para la system instruction.

    Va deliberadamente CORTO (unas pocas líneas): esto se reprocesa en cada turno
    de la conversación, así que cada línea se paga siempre. Y va marcado como
    dato interno, nunca como texto para decir: ver la regla de no recitar
    instrucciones en core/prompt.txt.
    """
    ahora = cuando or datetime.now()
    try:
        with _lock:
            datos = _cargar()
            sesiones = int(datos.get("sesiones", 0))
            ultimos = dict(datos.get("ultimos", {}))
            total_eventos = len(datos.get("eventos", {}))
        if total_eventos == 0:
            return ""

        lineas = ["[COSTUMBRES DEL USUARIO — dato interno, nunca lo leas en voz alta]"]
        lineas.append(
            f"Es {_DIAS[ahora.weekday()]} por la {_franja(ahora.hour)}. "
            f"Sesiones contigo hasta hoy: {sesiones}."
        )

        ahora_lista = costumbres_ahora(ahora)
        if ahora_lista:
            trozos = [f"{_frase(c)} ({c['veces_a_esta_hora']}x)" for c in ahora_lista]
            lineas.append("A esta hora suele: " + "; ".join(trozos) + ".")

        # Lo general, SIN repetir lo que ya se dijo de esta hora. Cuando la rutina
        # es estable las dos listas salían casi idénticas, y esto se reprocesa en
        # cada turno de la conversación: la línea duplicada se pagaba siempre.
        ya = {(c["tipo"], c["detalle"]) for c in ahora_lista}
        top = [t for t in mas_usado() if (t["tipo"], t["detalle"]) not in ya]
        if top:
            lineas.append("Otras cosas que hace a menudo: "
                          + "; ".join(f"{_frase(t)} ({t['total']}x)" for t in top) + ".")

        # Lo último de cada cosa, CON el medio. El medio es la mitad del dato:
        # «lo de antes» tiene que sonar por donde sonó antes.
        if ultimos:
            trozos = []
            for tipo in ("musica", "open_app", "buscar"):
                dato = ultimos.get(tipo)
                if not dato:
                    continue
                if isinstance(dato, str):
                    dato = {"detalle": dato, "medio": ""}
                det = dato.get("detalle", "")
                if not det:
                    continue
                medio = dato.get("medio", "")
                # El medio solo se nombra cuando aporta: para la música es la
                # mitad del dato (YouTube no es Spotify), pero para abrir una app
                # el medio y el tipo son lo mismo y decirlo sobra.
                if medio and medio != tipo:
                    sufijo = f" — con `{medio}`"
                elif tipo == "musica":
                    sufijo = " (no quedó anotado por dónde sonó)"
                else:
                    sufijo = ""
                trozos.append(f"{tipo}: «{det}»{sufijo}")
            if trozos:
                lineas.append("LO ÚLTIMO de cada cosa: " + "; ".join(trozos) + ".")

        # Frases aprendidas: qué hizo las veces anteriores que dijo algo parecido,
        # en esta misma franja del día.
        frases = frases_relevantes(ahora)
        if frases:
            lineas.append(f"CUANDO DICE algo parecido a esto, por la "
                          f"{_franja(ahora.hour)} acabó haciendo:")
            for f in frases:
                certeza = ("es su costumbre" if f["seguro"]
                           else "solo lo hizo así una vez o dos: proponelo, no lo des por hecho")
                lineas.append(f"  · «{f['ejemplo']}» → {f['accion']} "
                              f"({f['veces']}x, {certeza})")

        lineas.append(
            # [AUDITORÍA] Antes decía "para anticiparte": el modelo llamaba
            # herramientas que nadie pidió (buscaba el dólar al decirle «hola»),
            # una búsqueda web y una lectura larga metidas en cada saludo.
            "CÓMO USARLO: SOLO para completar lo que te pida a medias («lo de "
            "siempre», «ponme lo de antes»). NUNCA llames una herramienta por tu "
            "cuenta por esto: a un saludo o a una pregunta, respondé solo a eso. Repetir «lo de antes» es repetir el QUÉ y también el MEDIO "
            "(la misma herramienta). Decí en una frase corta POR QUÉ elegís eso "
            "(«te pongo lo último que escuchamos») para que sepa de dónde salió. "
            "No recites este bloque, no digas que llevás la cuenta, no des cifras "
            "y no afirmes nada que no esté acá."
        )
        return "\n".join(lineas) + "\n"
    except Exception:
        return ""


def como_texto() -> str:
    """Versión legible para cuando el usuario pregunta qué sabe de él.

    Que pueda pedir esto y borrarlo importa: son sus datos, y un asistente que
    mide en silencio y no rinde cuentas es exactamente lo que no queremos.
    """
    try:
        with _lock:
            datos = _cargar()
            sesiones = int(datos.get("sesiones", 0))
            n = len(datos.get("eventos", {}))
        if not n:
            return "Todavía no aprendí ninguna costumbre tuya."
        partes = [f"Llevo {n} costumbres observadas en {sesiones} sesiones."]
        ahora = costumbres_ahora()
        if ahora:
            partes.append("A esta hora solés: "
                          + ", ".join(_frase(c) for c in ahora) + ".")
        top = mas_usado()
        if top:
            partes.append("Lo que más hacés: "
                          + ", ".join(f"{_frase(t)} ({t['total']} veces)" for t in top) + ".")
        return " ".join(partes)
    except Exception:
        return "No pude leer lo aprendido."


def olvidar_todo() -> str:
    """Borra lo aprendido. El usuario tiene que poder decir «olvidá mis hábitos»."""
    global _estado, _sucio
    try:
        with _lock:
            _estado = _vacio()
            _sucio = True
            _guardar_ahora()
        return "Listo, olvidé todo lo que había aprendido de tus costumbres."
    except Exception as e:
        return f"No pude borrarlo: {e}"
