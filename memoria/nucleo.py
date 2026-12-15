"""memoria/nucleo.py — el cerebro: registro eterno, hechos, búsqueda, ficha, papelera y deshacer.

Problema que resuelve: la memoria de V3 nunca guardó nada y su tope borraba lo más viejo. Aquí:
  · NO se olvida: todo lo dicho se guarda como texto crudo para siempre; solo se borra por orden del usuario (papelera).
  · NUNCA bloquea la voz: guardar y registrar encolan a UN hilo escritor; consultar es local (milisegundos).
  · Todo cambio queda en `diario` por lote y se puede deshacer.
Este módulo no importa nada de `motor/`: sirve igual en V4 y en V3. Ver docs/memoria.md.
"""
from __future__ import annotations

import json
import queue
import re
import sqlite3
import threading
import time
import unicodedata
from concurrent.futures import Future
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

from . import db, secretos

RAIZ = Path(__file__).resolve().parent.parent

DEFECTOS: dict = {
    "ficha_tokens": 900,            # tope de la ficha del prompt (parte del presupuesto M7); con 600 ya se caían datos
    "valor_max": 500,               # caracteres máximos de un dato guardado
    "turno_max": 4000,              # caracteres máximos de un turno registrado
    "copias_conservar": 14,         # copias diarias rotativas de la base
    "buffer_turno_s": 20.0,         # un turno largo se parte cada tanto para no perderlo si se cae el programa
    "espera_cola_s": 0.3,           # cuánto espera `recordar` a que se escriba lo recién guardado
    "copia_cada_h": 6.0,            # si hubo cambios, la copia de hoy se refresca cada tantas horas (además de al cerrar)
    # Qué se guarda. Por defecto SOLO los datos importantes que VIERNES decide anotar (guardar_dato).
    # Las conversaciones palabra por palabra y el registro de herramientas quedan apagados.
    "guardar_conversaciones": False,
    "guardar_acciones": False,
    # Chats de la red neuronal (memoria/chats.py): trabajo permanente; el diario se borra a las tantas horas.
    "guardar_chats": True,
    "chats_diario_h": 24,
}

_PARADAS = set("""
de la el los las un una unos unas y o u que en a al del mi mis tu tus su sus es son fue era eres soy ser estar esta estan
cuando como donde quien quienes cual cuales cuanto cuantos cuantas me te se lo le les por para con sin sobre hay ha he has
hemos han ya mas muy si no yo tu nos eso esa ese esto esta estos estas aquel dime digame dijo dije dijiste dijimos
dicho recuerdas recuerda recuerde acuerdas acuerdo sabes sabe saber hablamos hable hablo conversamos platicamos comente
comentamos cuenta cuentame cosa cosas algo alguna algun tambien pero porque entonces aqui alli ahi vez veces dia
ayer hoy anoche anteayer semana pasada pasado esta este
""".split())

# Palabras de la pregunta que en los datos aparecen de otra forma («¿cómo me llamo?» -> clave «nombre_completo»).
# Sin esto «cómo me llamo» se quedaba en «llam*» y no encontraba nada.
_SINONIMOS = {
    "llamo": "nombre", "llamas": "nombre", "llama": "nombre", "llaman": "nombre", "llamarme": "nombre",
    "llamarlo": "nombre", "nombres": "nombre", "apellido": "nombre", "apellidos": "nombre",
    "cumple": "cumpleanos", "naci": "nacimiento", "nacio": "nacimiento", "anos": "edad",
}
# Si la pregunta habla del propio usuario, sus datos (identidad) van primero en los resultados.
_PRIMERA_PERSONA = {"mi", "mis", "me", "yo", "llamo", "soy", "mio", "mia"}

_ROL_NOMBRE = {"usuario": "usted", "jarvis": "yo"}

# Categorías de los datos guardados (orden = orden en la interfaz). Las tres primeras son las importantes y siempre se
# muestran en la vista «Cerebro», aunque estén vacías.
CATEGORIAS: list[dict] = [
    {"id": "identidad", "nombre": "Sobre ti", "desc": "Tu nombre, edad, ciudad, trabajo, correo…",
     "ejemplo": "«Me llamo Oscar y vivo en Guadalajara»", "fija": True},
    {"id": "personas", "nombre": "Personas", "desc": "Familia, pareja, amigos, compañeros: quién es quién.",
     "ejemplo": "«Mi hermana se llama Laura»", "fija": True},
    {"id": "fechas", "nombre": "Fechas importantes", "desc": "Cumpleaños, aniversarios y fechas que no debe olvidar.",
     "ejemplo": "«Laura cumple el 3 de marzo»", "fija": True},
    {"id": "gustos", "nombre": "Gustos", "desc": "Lo que te gusta y lo que no.", "ejemplo": "", "fija": False},
    {"id": "rutinas", "nombre": "Rutinas", "desc": "Horarios y hábitos.", "ejemplo": "", "fija": False},
    {"id": "salud", "nombre": "Salud", "desc": "Alergias, medicación, condiciones.", "ejemplo": "", "fija": False},
    {"id": "proyectos", "nombre": "Proyectos y trabajo", "desc": "En qué trabajas o estudias.", "ejemplo": "", "fija": False},
    {"id": "otros", "nombre": "Otros", "desc": "Lo que no encaja en las demás.", "ejemplo": "", "fija": False},
]
_IDS_CATEGORIA = [c["id"] for c in CATEGORIAS]
# Nombres que el modelo usa a veces y a qué categoría van (sin tildes, en minúsculas).
_ALIAS_CATEGORIA = {
    "familia": "personas", "amigos": "personas", "amigo": "personas", "pareja": "personas", "contactos": "personas",
    "relaciones": "personas", "persona": "personas", "gente": "personas",
    "fecha": "fechas", "cumpleanos": "fechas", "aniversarios": "fechas", "aniversario": "fechas", "eventos": "fechas",
    "calendario": "fechas",
    "usuario": "identidad", "perfil": "identidad", "personal": "identidad", "datos_personales": "identidad",
    "sobre_mi": "identidad", "yo": "identidad",
    "preferencias": "gustos", "gusto": "gustos", "habitos": "rutinas", "rutina": "rutinas", "horarios": "rutinas",
    "trabajo": "proyectos", "estudios": "proyectos", "proyecto": "proyectos", "salud_y_bienestar": "salud",
}


def categoria_canonica(cat: str) -> str:
    """«familia» -> «personas», «cumpleaños» -> «fechas»… Lo desconocido se conserva tal cual (no se pierde el matiz)."""
    c = _sin_acentos(_norm_clave(cat or "")) or "otros"
    return c if c in _IDS_CATEGORIA else _ALIAS_CATEGORIA.get(c, c)


def _sin_acentos(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def _norm_clave(s: str) -> str:
    """minúsculas y guiones bajos, CONSERVANDO tildes y ñ (se ven en la ficha; el índice ya las ignora al buscar)."""
    return re.sub(r"[^\w]+", "_", (s or "").strip().lower()).strip("_")


def _tokens(texto_norm: str) -> list[str]:
    """Palabras con contenido de la consulta (sin acentos, sin palabras vacías)."""
    vistos: list[str] = []
    for t in re.findall(r"[a-z0-9]+", texto_norm):
        t = _SINONIMOS.get(t, t)
        if len(t) >= 2 and t not in _PARADAS and t not in vistos:
            vistos.append(t)
    return vistos


def _firma_clave(cla: str) -> str:
    """«nombre_hermana» y «hermana_nombre» son la misma clave: sin tildes y con las palabras ordenadas."""
    return "_".join(sorted(p for p in _sin_acentos(cla).split("_") if p))


def _raiz(t: str) -> str:
    """Recorte barato para que «hermanas/hermano» encuentren «hermana»."""
    return t if len(t) < 5 else (t[:4] if len(t) == 5 else t[:len(t) - 2])


def _fts(tokens: list[str], op: str) -> str:
    return f" {op} ".join(f'"{_raiz(t)}"*' for t in tokens)


def _rango_temporal(norm: str, ahora: float) -> Optional[tuple[float, float]]:
    """«ayer», «anteayer», «hoy», «anoche», «la semana pasada», «esta semana» -> (desde, hasta) en epoch."""
    ya = datetime.fromtimestamp(ahora)
    hoy0 = ya.replace(hour=0, minute=0, second=0, microsecond=0)
    d = timedelta(days=1)
    lunes = hoy0 - timedelta(days=hoy0.weekday())
    palabras = set(re.findall(r"[a-z]+", norm))
    if "anteayer" in palabras:
        return ((hoy0 - 2 * d).timestamp(), (hoy0 - d).timestamp())
    if "ayer" in palabras or "anoche" in palabras:
        return ((hoy0 - d).timestamp(), hoy0.timestamp())
    if "semana" in palabras and "pasada" in palabras:
        return ((lunes - 7 * d).timestamp(), lunes.timestamp())
    if "semana" in palabras and "esta" in palabras:
        return (lunes.timestamp(), ahora + 1)
    if "hoy" in palabras:
        return (hoy0.timestamp(), ahora + 1)
    return None


def _tokens_aprox(texto: str) -> int:
    return int(len(texto) / 3.6)


def _fecha(ts: float, hora: bool = False) -> str:
    try:
        return datetime.fromtimestamp(ts).strftime("%d/%m/%Y %H:%M" if hora else "%d/%m/%Y")
    except Exception:
        return "--"


class Memoria:
    def __init__(self, ruta_db: Optional[Path] = None, cfg: Optional[dict] = None,
                 log: Callable[[str], None] = print, metrica: Optional[Callable[..., None]] = None,
                 on_evento: Optional[Callable[[str, dict], None]] = None):
        self.cfg = {**DEFECTOS, **(cfg or {})}
        # Aviso de actividad del cerebro (consultó/guardó/olvidó) para la vista «Cerebro». Nunca puede romper la memoria.
        self._on_evento = on_evento
        self.ruta = Path(ruta_db) if ruta_db else RAIZ / "datos" / "memoria.db"
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        self._carpeta_copias = self.ruta.parent / "memoria_copias"
        self._log = log
        self._metrica = metrica or (lambda *a, **k: None)
        self._cerrada = False
        self._privado = False
        self.sesion_id: Optional[int] = None
        self.ultima_ficha: dict = {}
        self._lock_buf = threading.Lock()
        self._buf: list[str] = []
        self._buf_rol: Optional[str] = None
        self._buf_t0 = 0.0
        self._lectores: list[sqlite3.Connection] = []
        self._local = threading.local()

        self.integridad = db.verificar_y_restaurar(self.ruta, self._carpeta_copias, self._log)
        con = db.abrir(self.ruta)
        try:
            db.crear_esquema(con)
            # Sesiones que quedaron abiertas por un cierre brusco: se cierran en el último turno que tuvieron.
            con.execute("UPDATE sesiones SET fin = COALESCE((SELECT MAX(ts) FROM turnos WHERE sesion_id=sesiones.id), inicio)"
                        " WHERE fin IS NULL")
            con.commit()
        finally:
            con.close()

        self._q: queue.Queue = queue.Queue()
        self._sucio = False                  # hubo escrituras desde la última copia
        self._t_copia = time.time()
        self._hilo = threading.Thread(target=self._escritor, name="memoria-escritor", daemon=True)
        self._hilo.start()
        from memoria.chats import Chats
        self.chats = Chats(self._enc, self._lector_corto, self.cfg)
        self.chats.purgar()
        self._enc(lambda c: db.copia_del_dia(c, self._carpeta_copias, int(self.cfg["copias_conservar"])), copia=True)

    # ------------------------------------------------------------------ hilo escritor
    def _copiar(self, con: sqlite3.Connection) -> None:
        db.copia_del_dia(con, self._carpeta_copias, int(self.cfg["copias_conservar"]), forzar=True)
        self._sucio, self._t_copia = False, time.time()

    def _escritor(self) -> None:
        con = db.abrir(self.ruta)
        try:
            while True:
                item = self._q.get()
                if item is None:
                    self._q.task_done()
                    break
                fn, fut = item
                try:
                    r = fn(con)
                    con.commit()
                    if self._sucio and time.time() - self._t_copia > float(self.cfg["copia_cada_h"]) * 3600:
                        self._copiar(con)            # protege del cierre brusco: la copia no se queda en el arranque
                    if fut is not None:
                        fut.set_result(r)
                except Exception as e:
                    try:
                        con.rollback()
                    except Exception:
                        pass
                    self._log(f"[MEMORIA] error al escribir: {type(e).__name__}: {str(e)[:160]}")
                    if fut is not None:
                        fut.set_exception(e)
                finally:
                    self._q.task_done()
        finally:
            con.close()

    def _enc(self, fn: Callable[[sqlite3.Connection], object], esperar: bool = False, timeout: float = 5.0,
             copia: bool = False):
        """Encola una escritura. Con `esperar` bloquea (solo para herramientas, nunca para el bucle de audio)."""
        if self._cerrada:
            return None
        if not copia:
            self._sucio = True
        fut: Optional[Future] = Future() if esperar else None
        self._q.put((fn, fut))
        return fut.result(timeout) if fut is not None else None

    def esperar(self, timeout: float = 1.0) -> bool:
        """Espera a que todo lo encolado esté en disco."""
        if self._cerrada or self._q.unfinished_tasks == 0:
            return True
        fut: Future = Future()
        self._q.put((lambda c: None, fut))
        try:
            fut.result(timeout)
            return True
        except Exception:
            return False

    def _avisar(self, tipo: str, datos: dict) -> None:
        cb = self._on_evento
        if cb is None:
            return
        try:
            cb(tipo, datos)
        except Exception:
            pass

    def _lector_corto(self):
        """Conexión de solo lectura que se cierra al terminar. Para llamadas desde hilos de vida corta (interfaz,
        asociaciones): `_lector()` deja una conexión abierta por hilo y, con un hilo nuevo por llamada, se acumulaban."""
        from contextlib import closing
        return closing(db.abrir(self.ruta, solo_lectura=True))

    def _lector(self) -> sqlite3.Connection:
        con = getattr(self._local, "con", None)
        if con is None:
            con = db.abrir(self.ruta, solo_lectura=True)
            self._local.con = con
            self._lectores.append(con)
        return con

    # ------------------------------------------------------------------ sesiones y turnos
    def abrir_sesion(self) -> int:
        con = db.abrir(self.ruta)
        try:
            cur = con.execute("INSERT INTO sesiones(inicio) VALUES(?)", (time.time(),))
            con.commit()
            self.sesion_id = int(cur.lastrowid)
        finally:
            con.close()
        self._privado = False
        return self.sesion_id

    def cerrar_sesion(self) -> None:
        self.fin_turno()
        sid = self.sesion_id
        if sid is not None:
            self._enc(lambda c: c.execute("UPDATE sesiones SET fin=? WHERE id=?", (time.time(), sid)))
        self.sesion_id = None

    def registrar_turno(self, rol: str, texto: str) -> None:
        """Acumula un trozo transcrito. No toca el disco: se escribe al cambiar de rol, al `fin_turno` o cada ~20 s."""
        if self._chats_on() and texto:
            self.chats.turno(rol, secretos.limpiar(texto))
        if not self.cfg.get("guardar_conversaciones") or self._privado or not texto or self._cerrada:
            return
        with self._lock_buf:
            ahora = time.time()
            if self._buf_rol is not None and (self._buf_rol != rol or ahora - self._buf_t0 > self.cfg["buffer_turno_s"]):
                self._cerrar_buf_locked()
            if not self._buf:
                self._buf_t0 = ahora
            self._buf_rol = rol
            self._buf.append(texto)

    def chat_tarjeta(self, nombre: str, titulo: str, detalle: str = "") -> None:
        """La tarjeta de herramienta que se ve en el chat («Buscando en internet · canción…») queda en el chat."""
        if self._chats_on():
            self.chats.tarjeta(nombre, titulo, secretos.limpiar(detalle or "")[:200])

    def chat_puente(self, clave: str, titulo: str, modelo: str, pedido: str, respuesta: str, enlace) -> None:
        """Lo que hizo Claude Code/Codex por el puente: un chat de trabajo (General) por proyecto."""
        if self._chats_on():
            self.chats.puente(clave, titulo, modelo, secretos.limpiar(pedido), secretos.limpiar(respuesta or ""), enlace)

    def _chats_on(self) -> bool:
        return bool(self.cfg.get("guardar_chats")) and not self._privado and not self._cerrada

    def fin_turno(self) -> None:
        if self._chats_on():
            try:
                self.chats.cerrar()
            except Exception as e:                      # un chat que falla nunca rompe la memoria
                self._log(f"[MEMORIA] chat no guardado: {e}")
        with self._lock_buf:
            self._cerrar_buf_locked()

    def _cerrar_buf_locked(self) -> None:
        if not self._buf:
            self._buf_rol = None
            return
        texto = re.sub(r"\s+", " ", "".join(self._buf)).strip()
        rol, ts, sid = self._buf_rol or "usuario", self._buf_t0, self.sesion_id
        self._buf, self._buf_rol = [], None
        if not texto or sid is None:
            return
        texto = secretos.limpiar(texto)[: int(self.cfg["turno_max"])]
        self._enc(lambda c: c.execute("INSERT INTO turnos(sesion_id, ts, rol, texto) VALUES(?,?,?,?)",
                                      (sid, ts, rol, texto)))

    def registrar_evento(self, tipo: str, nombre: str = "", detalle: str = "") -> None:
        """Lo que VIERNES hizo (herramientas ejecutadas): así puede responder «¿qué hiciste ayer?»."""
        if self._chats_on():
            if tipo == "herramienta":
                self.chats.herramienta(nombre)
            elif tipo == "modelo":
                self.chats.modelo(nombre)
        if not self.cfg.get("guardar_acciones") or self._privado or self._cerrada:
            return
        sid, ts = self.sesion_id, time.time()
        det = secretos.limpiar(detalle or "")[:300]
        self._enc(lambda c: c.execute("INSERT INTO eventos(ts, sesion_id, tipo, nombre, detalle) VALUES(?,?,?,?,?)",
                                      (ts, sid, tipo, nombre, det)))

    def modo_privado(self, activo: bool) -> str:
        if activo:
            self.fin_turno()           # lo dicho hasta ahora se conserva; desde aquí nada se registra
        self._privado = bool(activo)
        return ("Modo privado activado: no guardaré nada de lo que diga hasta que me avise."
                if activo else "Modo privado desactivado: vuelvo a recordar.")

    # ------------------------------------------------------------------ hechos
    def guardar(self, categoria: str, clave: str, valor: str, fuente: str = "usuario",
                fijo: bool = False, confianza: float = 1.0) -> str:
        """Anota un dato estable. Encola y responde al instante (no bloquea la voz)."""
        if self._privado:
            return "Modo privado activo: no se guardó."
        cat = categoria_canonica(categoria)
        cla = _norm_clave(clave)
        val = re.sub(r"\s+", " ", (valor or "")).strip()
        if not cla or not val:
            return "[ERROR] Falta la clave o el valor."
        if secretos.clave_sensible(cla) or secretos.contiene(val) or secretos.contiene(cla):
            return "[RECHAZADO] Eso parece un secreto (contraseña, llave o tarjeta). No lo guardo."
        val = val[: int(self.cfg["valor_max"])]
        ts = time.time()

        def _sql(c: sqlite3.Connection):
            # El mismo dato aunque la clave venga con o sin tildes («cumpleaños»/«cumpleanos») o con la categoría vieja
            # («familia» = «personas»): se ACTUALIZA en vez de duplicarse.
            # También si el modelo invierte el orden de las palabras («nombre_hermana» = «hermana_nombre»).
            llave = _firma_clave(cla)
            ex = next((f for f in c.execute("SELECT id, valor, categoria, clave, fijo FROM hechos "
                                            "WHERE vigente=1 AND borrado_ts IS NULL ORDER BY id DESC")
                       if _firma_clave(f["clave"]) == llave and categoria_canonica(f["categoria"]) == cat), None)
            if ex and ex["valor"].strip().lower() == val.lower():
                c.execute("UPDATE hechos SET usos=usos+1, ultimo_uso=? WHERE id=?", (ts, ex["id"]))
                self._avisar("reforzado", {"datos": [ex["id"]], "categoria": cat})
                return
            lote = self._lote(c)
            if ex:
                c.execute("UPDATE hechos SET vigente=0, actualizado=? WHERE id=?", (ts, ex["id"]))
            cur = c.execute(
                "INSERT INTO hechos(categoria, clave, valor, fijo, reemplaza_a, fuente, confianza, creado, actualizado)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                # Un dato «fijo» sigue siéndolo aunque se corrija su valor.
                (cat, cla, val, 1 if (fijo or (ex and ex["fijo"])) else 0, ex["id"] if ex else None, fuente, confianza, ts, ts))
            self._diario(c, lote, "crear", "hechos", cur.lastrowid, {"reemplaza": ex["id"] if ex else None})
            # Se avisa tras el commit del escritor (si no, el lector de la interfaz aún no vería la fila).
            nuevo = int(cur.lastrowid)
            self._q.put((lambda _c: self._avisar("guardado", {"datos": [nuevo], "categoria": cat,
                                                              "clave": cla.replace("_", " ")}), None))
        self._enc(_sql)
        # Texto explícito: con un simple «Anotado» el modelo inventó que lo había puesto «en el calendario» (visto 01/10).
        return "Guardado en mi memoria. NO se creó ningún evento de calendario ni recordatorio: no afirmes que sí."

    @staticmethod
    def _lote(c: sqlite3.Connection) -> int:
        return int(c.execute("SELECT COALESCE(MAX(lote), 0) + 1 FROM diario").fetchone()[0])

    @staticmethod
    def _diario(c: sqlite3.Connection, lote: int, accion: str, tabla: str, fila_id: int, detalle: Optional[dict] = None) -> None:
        c.execute("INSERT INTO diario(ts, lote, accion, tabla, fila_id, detalle) VALUES(?,?,?,?,?,?)",
                  (time.time(), lote, accion, tabla, fila_id, json.dumps(detalle) if detalle else None))

    # ------------------------------------------------------------------ búsqueda
    @staticmethod
    def _buscar_hechos(c: sqlite3.Connection, toks: list[str], n: int, solo_vigentes: bool = True,
                       primero: Optional[str] = None) -> list[sqlite3.Row]:
        """`primero`: categoría que va delante (p. ej. «identidad» si la pregunta es sobre el propio usuario)."""
        vig = "AND h.vigente=1" if solo_vigentes else ""
        sql = ("SELECT h.*, bm25(hechos_fts) AS r FROM hechos_fts JOIN hechos h ON h.id = hechos_fts.rowid "
               f"WHERE hechos_fts MATCH ? AND h.borrado_ts IS NULL {vig} ORDER BY (h.categoria = ?) DESC, r LIMIT ?")
        for op in ("AND", "OR"):
            filas = c.execute(sql, (_fts(toks, op), primero or "", n)).fetchall()
            if filas or len(toks) == 1:
                return filas
        return []

    @staticmethod
    def _buscar_turnos(c: sqlite3.Connection, toks: list[str], n: int, rango: Optional[tuple[float, float]],
                       excluir_sesion: Optional[int], operadores: tuple = ("AND", "OR")) -> list[sqlite3.Row]:
        filtros, args = ["t.borrado_ts IS NULL"], []
        if excluir_sesion is not None:
            filtros.append("t.sesion_id != ?"); args.append(excluir_sesion)
        if rango:
            filtros.append("t.ts >= ? AND t.ts < ?"); args += [rango[0], rango[1]]
        where = " AND ".join(filtros)
        if not toks:
            return c.execute(f"SELECT t.*, 0.0 AS r FROM turnos t WHERE {where} ORDER BY t.ts LIMIT ?", (*args, n)).fetchall()
        sql = ("SELECT t.*, bm25(turnos_fts) AS r FROM turnos_fts JOIN turnos t ON t.id = turnos_fts.rowid "
               f"WHERE turnos_fts MATCH ? AND {where} ORDER BY r, t.ts DESC LIMIT ?")
        for op in operadores:
            filas = c.execute(sql, (_fts(toks, op), *args, n)).fetchall()
            if filas or len(toks) == 1:
                return filas
        return []

    @staticmethod
    def _buscar_eventos(c: sqlite3.Connection, toks: list[str], n: int,
                        rango: Optional[tuple[float, float]]) -> list[sqlite3.Row]:
        filtros, args = [], []
        if rango:
            filtros.append("ts >= ? AND ts < ?")
            args += [rango[0], rango[1]]
        if toks:
            conds = " OR ".join(["(nombre LIKE ? OR detalle LIKE ?)" for _ in toks])
            filtros.append(f"({conds})")
            for t in toks:
                args += [f"%{t}%", f"%{t}%"]
        where = (" WHERE " + " AND ".join(filtros)) if filtros else ""
        sql = f"SELECT * FROM eventos{where} ORDER BY ts DESC LIMIT ?"
        args.append(n)
        return c.execute(sql, tuple(args)).fetchall()

    def recordar(self, consulta: str, n: int = 8) -> list[dict]:
        """Hechos primero, luego fragmentos de conversaciones pasadas y eventos de acciones realizadas."""
        t0 = time.perf_counter()
        self.esperar(float(self.cfg["espera_cola_s"]))
        norm = _sin_acentos((consulta or "").lower())
        toks = _tokens(norm)
        rango = _rango_temporal(norm, time.time())
        c = self._lector()
        salida: list[dict] = []
        usados: list[int] = []
        sesiones_usadas: list[int] = []
        acciones_usadas: list[str] = []
        if toks and not rango:
            propio = bool(_PRIMERA_PERSONA & set(re.findall(r"[a-z]+", norm)))
            for h in self._buscar_hechos(c, toks, n, primero="identidad" if propio else None):
                usados.append(h["id"])
                salida.append({"tipo": "dato", "id": h["id"], "fecha": _fecha(h["actualizado"]),
                               "texto": f"{h['categoria']} · {h['clave'].replace('_', ' ')}: {h['valor']}"})
        # Sin conversaciones guardadas (lo normal ahora) solo se busca en los recuerdos.
        historial = bool(self.cfg.get("guardar_conversaciones"))
        if (toks or rango) and historial:
            cupo = max(2, n - len(salida)) if not rango else n * 2
            for t in self._buscar_turnos(c, toks, cupo, rango, self.sesion_id):
                sesiones_usadas.append(t["sesion_id"])
                salida.append({"tipo": "conversacion", "id": t["id"], "fecha": _fecha(t["ts"], True),
                               "texto": f"{_ROL_NOMBRE.get(t['rol'], t['rol'])}: {t['texto'][:300]}"})
            if rango or any(w in norm for w in ("hiciste", "hizo", "accion", "herramienta", "ejecutaste", "abriste", "buscaste")):
                for ev in self._buscar_eventos(c, toks, 3, rango):
                    acciones_usadas.append(ev["nombre"] or "")
                    salida.append({"tipo": "accion", "id": ev["id"], "fecha": _fecha(ev["ts"], True),
                                   "texto": f"Acción '{ev['nombre']}': {ev['detalle'][:250]}"})
        if usados:
            ts = time.time()
            self._enc(lambda cc: cc.executemany("UPDATE hechos SET usos=usos+1, ultimo_uso=? WHERE id=?",
                                                [(ts, i) for i in usados]))
        self._metrica("memoria_recordar", ms=(time.perf_counter() - t0) * 1000, n=len(salida))
        self._avisar("busqueda", {"consulta": (consulta or "")[:120], "datos": usados,
                                  "sesiones": sorted({s for s in sesiones_usadas}),
                                  "acciones": sorted({a for a in acciones_usadas}), "n": len(salida)})
        return salida

    def recordar_texto(self, consulta: str, n: int = 8) -> str:
        res = self.recordar(consulta, n)
        if not res:
            # La búsqueda es por palabras: que no encuentre no significa que no lo sepa (puede estar en la ficha).
            return ("Esa búsqueda no encontró nada. Antes de decir que no lo sabes, revisa [LO QUE SABES DEL USUARIO]: "
                    "si está ahí, respóndelo. Si tampoco está, díselo al usuario con naturalidad; no inventes.")
        lineas = [f"- ({r['tipo']}, {r['fecha']}) {r['texto']}" for r in res]
        return ("Esto es lo que recuerdas (úsalo para responder, no leas la lista tal cual):\n" + "\n".join(lineas))

    # ------------------------------------------------------------------ olvidar y deshacer
    def olvidar(self, consulta: str, para_siempre: bool = False) -> str:
        """Manda a la papelera (o borra del todo si `para_siempre`) los datos que coinciden y las frases que los mencionan."""
        norm = _sin_acentos((consulta or "").lower())
        toks = _tokens(norm)
        if not toks:
            return "[ERROR] No entendí qué debo olvidar."
        sid = self.sesion_id
        self.fin_turno()
        self.esperar(1.0)

        def _sql(c: sqlite3.Connection) -> str:
            hechos = self._buscar_hechos(c, toks, 20, solo_vigentes=False)
            if len(hechos) > 3:
                muestra = "; ".join(f"{h['clave'].replace('_', ' ')}: {h['valor']}" for h in hechos[:5])
                return f"[AMBIGUO] Coinciden varias cosas ({muestra}). Pídele al usuario que diga cuál."
            ult = c.execute("SELECT MAX(id) FROM turnos WHERE sesion_id=? AND rol='usuario'", (sid,)).fetchone()[0] if sid else None
            turnos = [t for t in self._buscar_turnos(c, toks, 30, None, None, operadores=("AND",)) if t["id"] != ult]
            sobran = len(turnos) > 10
            if sobran:
                turnos = []
            if not hechos and not turnos:
                return ("No encuentro nada que coincida para olvidar." if not sobran else
                        "[AMBIGUO] Eso aparece en muchas conversaciones. Pídele al usuario que concrete.")
            if para_siempre:
                for tabla, filas in (("hechos", hechos), ("turnos", turnos)):
                    for f in filas:
                        c.execute(f"DELETE FROM {tabla} WHERE id=?", (f["id"],))
                        c.execute("DELETE FROM diario WHERE tabla=? AND fila_id=?", (tabla, f["id"]))
                verbo = "Borrado para siempre (ya no se puede deshacer)"
            else:
                lote, ts = self._lote(c), time.time()
                for tabla, filas in (("hechos", hechos), ("turnos", turnos)):
                    for f in filas:
                        c.execute(f"UPDATE {tabla} SET borrado_ts=? WHERE id=?", (ts, f["id"]))
                        self._diario(c, lote, "borrar", tabla, f["id"])
                verbo = "Olvidado (queda en la papelera; se puede deshacer)"
            ids = [h["id"] for h in hechos]
            self._q.put((lambda _c: self._avisar("olvidado", {"datos": ids}), None))
            partes = [f"{h['clave'].replace('_', ' ')}: {h['valor']}" for h in hechos]
            msg = f"{verbo}: " + ("; ".join(partes) if partes else "solo conversaciones")
            if turnos:
                msg += f" + {len(turnos)} fragmento(s) de conversación"
            return msg + "."
        return self._enc(_sql, esperar=True) or "[ERROR] La memoria está cerrada."

    def deshacer_ultimo_lote(self) -> str:
        def _sql(c: sqlite3.Connection) -> str:
            f = c.execute("SELECT lote FROM diario WHERE deshecho=0 ORDER BY id DESC LIMIT 1").fetchone()
            if not f:
                return "No hay nada que deshacer."
            filas = c.execute("SELECT * FROM diario WHERE lote=? AND deshecho=0 ORDER BY id DESC", (f["lote"],)).fetchall()
            ts, hechos = time.time(), []
            for d in filas:
                if d["tabla"] not in ("hechos", "turnos"):
                    continue
                if d["accion"] == "crear":
                    c.execute("UPDATE hechos SET borrado_ts=?, vigente=0 WHERE id=?", (ts, d["fila_id"]))
                    rem = (json.loads(d["detalle"]) if d["detalle"] else {}).get("reemplaza")
                    if rem:
                        c.execute("UPDATE hechos SET vigente=1 WHERE id=? AND borrado_ts IS NULL", (rem,))
                    h = c.execute("SELECT clave, valor FROM hechos WHERE id=?", (d["fila_id"],)).fetchone()
                    hechos.append(f"dejé de recordar «{h['clave'].replace('_', ' ')}: {h['valor']}»" if h else "un dato")
                elif d["accion"] == "borrar":
                    c.execute(f"UPDATE {d['tabla']} SET borrado_ts=NULL WHERE id=?", (d["fila_id"],))
                    hechos.append("recuperé " + ("un dato" if d["tabla"] == "hechos" else "una frase de conversación"))
                c.execute("UPDATE diario SET deshecho=1 WHERE id=?", (d["id"],))
            self._q.put((lambda _c: self._avisar("cambio", {}), None))
            return "Deshecho: " + "; ".join(hechos) + "."
        return self._enc(_sql, esperar=True) or "[ERROR] La memoria está cerrada."

    # ------------------------------------------------------------------ ficha y resumen
    def ficha(self) -> str:
        """Lo que VIERNES sabe del usuario, listo para el prompt. Tope de tokens; los datos «fijos» nunca se recortan."""
        t0 = time.perf_counter()
        try:
            c = self._lector()
            # Primero lo fijo y lo del propio usuario (identidad): eso nunca se recorta. Después lo más usado.
            filas = c.execute("SELECT categoria, clave, valor, fijo FROM hechos WHERE vigente=1 AND borrado_ts IS NULL "
                              "ORDER BY fijo DESC, (categoria = 'identidad') DESC, usos DESC, actualizado DESC "
                              "LIMIT 400").fetchall()
            ultima = c.execute("SELECT MAX(inicio) FROM sesiones WHERE id != ? AND id IN (SELECT DISTINCT sesion_id FROM turnos)",
                               (self.sesion_id or -1,)).fetchone()[0]
        except sqlite3.Error as e:
            self._log(f"[MEMORIA] no pude leer la ficha: {e}")
            return ""
        tope = int(self.cfg["ficha_tokens"] * 3.6) - 200      # 200 car.: encabezado + «última conversación» + margen
        grupos: dict[str, list[str]] = {}
        gastado = 0
        for f in filas:
            item = f"{f['clave'].replace('_', ' ')}: {f['valor']}"
            coste = len(item) + 2 + (0 if f["categoria"] in grupos else len(f["categoria"]) + 5)
            if not f["fijo"] and f["categoria"] != "identidad" and gastado + coste > tope:
                continue
            grupos.setdefault(f["categoria"], []).append(item)
            gastado += coste
        if not grupos and not ultima:
            self.ultima_ficha = {"ms": round((time.perf_counter() - t0) * 1000, 2), "tokens": 0, "datos": 0}
            return ""
        lineas = ["(Resumen de lo que sabes. «identidad» es el PROPIO usuario; «personas» son otras personas, no él. "
                  "Lo que diga «no le gusta…» es una preferencia y se respeta siempre. Si necesitas un detalle que no "
                  "está aquí, usa la herramienta `recordar`.)"]
        lineas += [f"- {cat}: " + "; ".join(items) for cat, items in grupos.items()]
        if ultima:
            lineas.append(f"Última conversación anterior: {_fecha(ultima)}.")
        txt = "\n".join(lineas)
        self.ultima_ficha = {"ms": round((time.perf_counter() - t0) * 1000, 2), "tokens": _tokens_aprox(txt),
                             "datos": sum(len(v) for v in grupos.values())}
        self._metrica("memoria_ficha", **self.ultima_ficha)
        return txt

    def que_sabes(self) -> str:
        c = self._lector()
        filas = c.execute("SELECT categoria, clave, valor FROM hechos WHERE vigente=1 AND borrado_ts IS NULL "
                          "ORDER BY categoria, usos DESC, actualizado DESC LIMIT 40").fetchall()
        n_turnos = c.execute("SELECT COUNT(*) FROM turnos WHERE borrado_ts IS NULL").fetchone()[0]
        n_ses = c.execute("SELECT COUNT(*) FROM sesiones").fetchone()[0]
        desde = c.execute("SELECT MIN(ts) FROM turnos WHERE borrado_ts IS NULL").fetchone()[0]
        txt = []
        if filas:
            txt.append("Datos que tienes guardados:\n" + "\n".join(
                f"- {f['categoria']} · {f['clave'].replace('_', ' ')}: {f['valor']}" for f in filas))
        else:
            txt.append("Todavía no tienes datos personales guardados.")
        txt.append(f"Además conservas {n_turnos} frases de {n_ses} conversaciones" + (f", desde el {_fecha(desde)}." if desde else "."))
        txt.append("Cuéntalo con naturalidad y breve; ofrece detallar si quiere.")
        return "\n".join(txt)

    def estadisticas(self) -> dict:
        try:
            c = self._lector()
            q = lambda sql: c.execute(sql).fetchone()[0]
            return {"turnos": q("SELECT COUNT(*) FROM turnos WHERE borrado_ts IS NULL"),
                    "hechos": q("SELECT COUNT(*) FROM hechos WHERE vigente=1 AND borrado_ts IS NULL"),
                    "sesiones": q("SELECT COUNT(*) FROM sesiones"), "eventos": q("SELECT COUNT(*) FROM eventos"),
                    "papelera": q("SELECT (SELECT COUNT(*) FROM hechos WHERE borrado_ts IS NOT NULL) + "
                                  "(SELECT COUNT(*) FROM turnos WHERE borrado_ts IS NOT NULL)"),
                    "bytes_db": self.ruta.stat().st_size, "integridad": self.integridad["estado"],
                    "cola": self._q.unfinished_tasks, "ficha": self.ultima_ficha or None}
        except Exception:
            return {"turnos": None, "hechos": None, "sesiones": None, "eventos": None, "papelera": None,
                    "bytes_db": None, "integridad": self.integridad.get("estado"), "cola": None, "ficha": None}

    # ------------------------------------------------------------------ vista «Cerebro» (solo lectura)
    def cerebro_datos(self) -> dict:
        with self._lector_corto() as c:
            return self._cerebro_datos(c)

    def _cerebro_datos(self, c) -> dict:
        """Lo guardado, agrupado por categoría, para la barra lateral de la interfaz. No cuenta como «uso»."""
        filas = c.execute("SELECT id, categoria, clave, valor, fijo, usos, actualizado FROM hechos "
                          "WHERE vigente=1 AND borrado_ts IS NULL ORDER BY categoria, fijo DESC, usos DESC, actualizado DESC"
                          ).fetchall()
        cats: dict[str, list[dict]] = {}
        for f in filas:
            cats.setdefault(categoria_canonica(f["categoria"]), []).append(
                {"id": f["id"], "clave": f["clave"].replace("_", " "), "valor": f["valor"], "usos": f["usos"],
                 "fijo": bool(f["fijo"]), "fecha": _fecha(f["actualizado"])})
        q = lambda sql: c.execute(sql).fetchone()[0]
        try:
            bytes_copias = sum(p.stat().st_size for p in self._carpeta_copias.glob("memoria_*"))
        except OSError:
            bytes_copias = 0
        salida = []
        for info in CATEGORIAS:                      # primero las conocidas, en su orden; las fijas aunque estén vacías
            items = cats.pop(info["id"], [])
            if items or info["fija"]:
                salida.append({**info, "datos": items})
        for k, v in cats.items():                    # categorías nuevas que el modelo haya inventado
            salida.append({"id": k, "nombre": k.replace("_", " ").capitalize(), "desc": "", "ejemplo": "", "fija": False,
                           "datos": v})
        return {"categorias": salida, "ruta": str(self.ruta), "carpeta_copias": str(self._carpeta_copias),
                "guarda_conversaciones": bool(self.cfg.get("guardar_conversaciones")),
                "totales": {"datos": len(filas),
                            "frases": q("SELECT COUNT(*) FROM turnos"),
                            "acciones": q("SELECT COUNT(*) FROM eventos"),
                            "papelera": q("SELECT COUNT(*) FROM hechos WHERE borrado_ts IS NOT NULL OR vigente=0"),
                            "bytes": self.ruta.stat().st_size if self.ruta.exists() else 0,
                            "bytes_copias": bytes_copias,
                            "copias": len(list(self._carpeta_copias.glob("memoria_*.db")))}}

    # ------------------------------------------------------------------ limpieza (desde la interfaz)
    def borrar_dato(self, hecho_id: int) -> bool:
        """Borra UN recuerdo para siempre (y sus versiones anteriores). Lo pide el usuario desde la vista «Cerebro»."""
        hid = int(hecho_id)

        def _sql(c: sqlite3.Connection) -> bool:
            ids, actual = [], hid
            while actual and actual not in ids:          # la cadena de versiones: el dato y a quién reemplazó
                ids.append(actual)
                f = c.execute("SELECT reemplaza_a FROM hechos WHERE id=?", (actual,)).fetchone()
                actual = f["reemplaza_a"] if f else None
            n = 0
            for i in ids:
                n += c.execute("DELETE FROM hechos WHERE id=?", (i,)).rowcount
                c.execute("DELETE FROM diario WHERE tabla='hechos' AND fila_id=?", (i,))
            return n > 0
        ok = bool(self._enc(_sql, esperar=True))
        if ok:
            self._avisar("olvidado", {"datos": [hid]})
        return ok

    def limpiar(self, que: str) -> dict:
        """Vacía la memoria del todo, sin papelera.
        que = «conversaciones»: borra frases y acciones registradas (los recuerdos quedan).
        que = «todo»: además borra todos los recuerdos.
        En ambos casos se rehacen las copias de seguridad: si no, lo borrado seguiría dentro de las copias viejas."""
        if que not in ("conversaciones", "todo"):
            return {"ok": False, "error": "Opción desconocida."}
        self.fin_turno()

        def _sql(c: sqlite3.Connection) -> dict:
            n = {"frases": c.execute("SELECT COUNT(*) FROM turnos").fetchone()[0],
                 "acciones": c.execute("SELECT COUNT(*) FROM eventos").fetchone()[0], "recuerdos": 0}
            c.execute("DELETE FROM turnos")
            c.execute("DELETE FROM eventos")
            c.execute("DELETE FROM diario WHERE tabla='turnos'")
            c.execute("DELETE FROM sesiones WHERE id != ?", (self.sesion_id or -1,))
            if que == "todo":
                n["recuerdos"] = c.execute("SELECT COUNT(*) FROM hechos").fetchone()[0]
                c.execute("DELETE FROM hechos")
                c.execute("DELETE FROM diario")
            # Las marcas «import_v3:…» de meta se conservan a propósito: así no se vuelven a importar.
            c.execute("INSERT INTO hechos_fts(hechos_fts) VALUES('rebuild')")
            c.execute("INSERT INTO turnos_fts(turnos_fts) VALUES('rebuild')")
            c.commit()
            try:                                        # el archivo encoge de verdad: lo borrado no queda en disco
                c.execute("VACUUM")
                c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error as e:
                self._log(f"[MEMORIA] no pude compactar la base ({e}); lo borrado ya no es accesible.")
            for vieja in list(self._carpeta_copias.glob("memoria_*")):
                try:
                    vieja.unlink()
                except OSError:
                    pass
            self._copiar(c)
            return n
        try:
            r = self._enc(_sql, esperar=True, timeout=30.0)
        except Exception as e:
            return {"ok": False, "error": str(e)}
        self._avisar("cambio", {})
        return {"ok": True, **(r or {})}

    def cerebro_grafo(self, max_datos: int = 200) -> dict:
        with self._lector_corto() as c:
            return self._cerebro_grafo(c, max_datos)

    def _cerebro_grafo(self, c, max_datos: int = 200) -> dict:
        """Red de recuerdos: núcleo → categorías → recuerdos. Además, dos recuerdos quedan conectados entre sí cuando
        comparten un nombre o una palabra clave (p. ej. «hermana: Laura» y «cumpleaños de Laura»): es la asociación
        real que hay en los datos, no decoración. Todo deriva de la base; no se guarda nada nuevo."""
        nodos: list[dict] = [{"id": "nucleo", "tipo": "nucleo", "label": "VIERNES"}]
        enlaces: list[list[str]] = []
        datos = c.execute("SELECT id, categoria, clave, valor, usos, fijo, actualizado FROM hechos "
                          "WHERE vigente=1 AND borrado_ts IS NULL ORDER BY fijo DESC, usos DESC, actualizado DESC LIMIT ?",
                          (max_datos,)).fetchall()
        nombres = {x["id"]: x["nombre"] for x in CATEGORIAS}
        usadas = {categoria_canonica(d["categoria"]) for d in datos} | {x["id"] for x in CATEGORIAS if x["fija"]}
        for cat in [x for x in _IDS_CATEGORIA if x in usadas] + sorted(usadas - set(_IDS_CATEGORIA)):
            nodos.append({"id": f"c:{cat}", "tipo": "categoria", "label": nombres.get(cat, cat.replace("_", " ")), "cat": cat})
            enlaces.append(["nucleo", f"c:{cat}"])
        palabras: dict[int, set[str]] = {}
        for d in datos:
            cat = categoria_canonica(d["categoria"])
            nodos.append({"id": f"h:{d['id']}", "tipo": "dato", "cat": cat, "label": d["clave"].replace("_", " "),
                          "detalle": d["valor"], "peso": int(d["usos"]), "fecha": _fecha(d["actualizado"])})
            enlaces.append([f"c:{cat}", f"h:{d['id']}"])
            # Palabras con contenido del VALOR (lo que distingue al dato; la clave suele ser genérica).
            palabras[d["id"]] = {_raiz(w) for w in _tokens(_sin_acentos(str(d["valor"]).lower()))
                                 if len(w) >= 4 and not w.isdigit()}
        ids = list(palabras)
        for i, x in enumerate(ids):
            for y in ids[i + 1:]:
                if palabras[x] & palabras[y]:
                    enlaces.append([f"h:{x}", f"h:{y}"])
        return {"nodos": nodos, "enlaces": enlaces}

    def asociar(self, texto: str) -> dict:
        toks = _tokens(_sin_acentos((texto or "").lower()))[:8]
        if not toks:
            return {"datos": [], "sesiones": []}
        with self._lector_corto() as c:
            return self._asociar(c, toks)

    def _asociar(self, c, toks: list) -> dict:
        """Qué recuerdos «se activan» con lo que se acaba de decir (para iluminar la red). Solo lectura: no suma usos."""
        try:
            datos = [h["id"] for h in self._buscar_hechos(c, toks, 6)]
        except sqlite3.Error:
            return {"datos": [], "sesiones": []}
        return {"datos": datos, "sesiones": []}

    # ------------------------------------------------------------------ importación
    def importar_conversaciones_v3(self, carpeta: Path, esperar: bool = True) -> int:
        """Trae las conversaciones de V3 (solo lectura, una vez por archivo). Devuelve cuántas sesiones nuevas entraron."""
        carpeta = Path(carpeta)
        if not carpeta.exists():
            return 0
        lotes = []
        for p in sorted(carpeta.glob("*_conversacion.json")):
            try:
                d = json.loads(p.read_text(encoding="utf-8-sig"))
                msgs = [(datetime.fromisoformat(m["timestamp"]).timestamp(),
                         "usuario" if m.get("role") == "user" else "jarvis", str(m.get("content", "")))
                        for m in d.get("messages", []) if m.get("content")]
            except Exception as e:
                self._log(f"[MEMORIA] no pude leer {p.name}: {type(e).__name__}")
                continue
            if msgs:
                lotes.append((f"import_v3:{p.stem}", msgs))

        def _sql(c: sqlite3.Connection) -> int:
            nuevos = 0
            for clave, msgs in lotes:
                if c.execute("SELECT 1 FROM meta WHERE clave=?", (clave,)).fetchone():
                    continue
                cur = c.execute("INSERT INTO sesiones(inicio, fin) VALUES(?,?)", (msgs[0][0], msgs[-1][0]))
                c.executemany("INSERT INTO turnos(sesion_id, ts, rol, texto) VALUES(?,?,?,?)",
                              [(cur.lastrowid, ts, rol, secretos.limpiar(txt)[: int(self.cfg['turno_max'])]) for ts, rol, txt in msgs])
                c.execute("INSERT INTO meta(clave, valor) VALUES(?,?)", (clave, str(len(msgs))))
                nuevos += 1
            return nuevos
        r = self._enc(_sql, esperar=esperar, timeout=30.0)
        return int(r or 0)

    # ------------------------------------------------------------------ cierre
    def cerrar(self) -> None:
        """Vacía las escrituras recientes con un presupuesto corto y detiene el escritor.

        La copia diaria se hace durante la ejecución; forzar otra copia al salir retenía la X
        varios segundos. SQLite/WAL conserva las operaciones que alcancen a confirmarse aquí.
        """
        if self._cerrada:
            return
        try:
            self.cerrar_sesion()
            self.esperar(0.25)
        finally:
            self._cerrada = True
            self._q.put(None)
            self._hilo.join(timeout=0.25)
            for con in self._lectores:
                try:
                    con.close()
                except Exception:
                    pass
            self._lectores.clear()
            self._local = threading.local()
