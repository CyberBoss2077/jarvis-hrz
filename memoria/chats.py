"""memoria/chats.py — los chats de la red neuronal, en dos carpetas.

· «general» (trabajo): lo que pidió crear algo (página web, documento, código, imagen…). Un chat por tarea, completo y
  permanente; las peticiones de los minutos siguientes («ponle fondo negro») caen en el mismo chat.
· «diario»: la plática del día a día, completa (texto de VIERNES, del usuario y las tarjetas de herramientas). Cada
  chat dura 24 h desde que se creó y luego se borra solo: la memoria queda limpia.

Todo vive en memoria.db (tablas `chats` y `chat_msgs`) y se escribe por la cola de la memoria, nunca desde el hilo
de audio.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from typing import Callable, Optional

# Herramientas que «crean algo»: si se usó alguna, el intercambio es trabajo (carpeta general).
CREACION = frozenset({
    "auto_programmer", "dev_agent", "document_creator", "image_generation", "create_qr_code", "tool_creator",
    "terminal_agent", "codebase", "file_processor", "arca_invoice", "self_edit", "code_agent", "code_helper",
    "git_control", "deep_research", "resolver_ejercicio",
})
SEGUIMIENTO_S = 600        # una petición dentro de 10 min de una tarea sigue en ese chat
MAX_MSG = 4000             # caracteres por mensaje
ESPERA_RESPUESTA_S = 180   # un turno sin respuesta de VIERNES espera así a que llegue, antes de guardarse solo
_MESES = "ene feb mar abr may jun jul ago sep oct nov dic".split()


def _fecha_corta(ts: float) -> str:
    d = datetime.fromtimestamp(ts)
    return f"{d.day} {_MESES[d.month - 1]}"


class Chats:
    def __init__(self, enc: Callable, lector: Callable, cfg: dict):
        self._enc, self._lector, self.cfg = enc, lector, cfg
        self._lock = threading.Lock()
        self._u: list[str] = []
        self._v: list[str] = []
        self._tarjetas: list[str] = []
        self._tools: list[str] = []
        self._modelo: Optional[str] = None
        self._t0 = 0.0
        self._tarea: Optional[str] = None       # clave del último chat de trabajo
        self._tarea_t = 0.0
        self._t_purga = 0.0

    def _vida_s(self) -> float:
        return max(1.0, float(self.cfg.get("chats_diario_h", 24) or 24)) * 3600

    # ---- captura (la llama Memoria, que ya filtra modo privado y cierre) ----
    def turno(self, rol: str, texto: str) -> None:
        with self._lock:
            if not (self._u or self._v or self._tarjetas):
                self._t0 = time.time()
            (self._u if rol == "usuario" else self._v).append(texto)

    def tarjeta(self, nombre: str, titulo: str, detalle: str = "") -> None:
        with self._lock:
            if not (self._u or self._v or self._tarjetas):
                self._t0 = time.time()
            self._tarjetas.append(titulo + (f" · {detalle}" if detalle else ""))
            if nombre and nombre not in self._tools:
                self._tools.append(nombre)

    def herramienta(self, nombre: str) -> None:
        with self._lock:
            if nombre and nombre not in self._tools:
                self._tools.append(nombre)

    def modelo(self, nombre: str) -> None:
        with self._lock:
            self._modelo = nombre

    def cerrar(self) -> None:
        with self._lock:
            u, v = " ".join("".join(self._u).split()), " ".join("".join(self._v).split())
            if not v.strip(" .…") and (u or self._tarjetas) and time.time() - self._t0 < ESPERA_RESPUESTA_S:
                return      # Gemini cierra el turno al llamar una herramienta; la respuesta real llega en el siguiente
            v = v.lstrip(" .…")         # el «…» de espera de Gemini no es parte de la respuesta
            tarjetas, tools = list(self._tarjetas), list(self._tools)
            modelo, ts = self._modelo or "Gemini Live", self._t0 or time.time()
            self._u, self._v, self._tarjetas, self._tools, self._modelo = [], [], [], [], None
        if not (u or v):
            return
        ahora = time.time()
        crea = any(t in CREACION for t in tools)
        sigue = bool(self._tarea) and ahora - self._tarea_t < SEGUIMIENTO_S
        if crea:                 # solo lo que crea algo va a General; la plática de después sigue en el Diario
            if not sigue:
                self._tarea = f"tarea-{int(ts * 1000)}"
            self._tarea_t = ahora
            clave, carpeta, titulo = self._tarea, "general", (u or v)[:70]
        else:
            clave, carpeta, titulo = None, "diario", f"Diario · {_fecha_corta(ts)}"
        herr = ",".join(t for t in tools if t != "consultar_cerebro")
        msgs = ([("usuario", u, None)] if u else []) + [("herramienta", t, None) for t in tarjetas] \
            + ([("viernes", v, modelo)] if v else [])
        vida, purgar = self._vida_s(), ahora - self._t_purga > 600
        if purgar:
            self._t_purga = ahora

        def _sql(c):
            if purgar:
                _purga(c, ahora - vida)
            if clave is None:          # el diario vigente: el último creado hace menos de 24 h
                fila = c.execute("SELECT id, herramientas FROM chats WHERE carpeta='diario' AND inicio>? "
                                 "ORDER BY inicio DESC LIMIT 1", (ahora - vida,)).fetchone()
            else:
                fila = c.execute("SELECT id, herramientas FROM chats WHERE clave=?", (clave,)).fetchone()
            if fila is None:
                cid = c.execute("INSERT INTO chats(carpeta, clave, titulo, inicio, fin, modelo, herramientas) "
                                "VALUES(?,?,?,?,?,?,?)", (carpeta, clave, titulo, ts, ahora, modelo, herr)).lastrowid
            else:
                cid = fila[0]
                todas = ",".join(dict.fromkeys(x for x in (fila[1] or "").split(",") + herr.split(",") if x))
                c.execute("UPDATE chats SET fin=?, modelo=?, herramientas=? WHERE id=?", (ahora, modelo, todas, cid))
            for i, (rol, texto, mod) in enumerate(msgs):
                c.execute("INSERT INTO chat_msgs(chat_id, ts, rol, texto, modelo) VALUES(?,?,?,?,?)",
                          (cid, ts + i * 0.001, rol, texto[:MAX_MSG], mod))
            c.commit()
        self._enc(_sql)

    def puente(self, clave: str, titulo: str, modelo: str, pedido: str, respuesta: str, enlace) -> None:
        """Pedido y resultado del puente (Claude Code/Codex). `enlace` = cómo retomar esa sesión en su app."""
        ahora = time.time()
        msgs = [("usuario", pedido, None), ("viernes", respuesta, modelo)] + \
            ([("enlace", json.dumps(enlace), None)] if enlace else [])

        def _sql(c):
            fila = c.execute("SELECT id FROM chats WHERE clave=?", (clave,)).fetchone()
            if fila is None:
                cid = c.execute("INSERT INTO chats(carpeta, clave, titulo, inicio, fin, modelo, herramientas) "
                                "VALUES('general',?,?,?,?,?,'puente_ia')", (clave, titulo, ahora, ahora, modelo)).lastrowid
            else:
                cid = fila[0]
                c.execute("UPDATE chats SET fin=?, modelo=? WHERE id=?", (ahora, modelo, cid))
            for i, (rol, texto, mod) in enumerate(msgs):
                c.execute("INSERT INTO chat_msgs(chat_id, ts, rol, texto, modelo) VALUES(?,?,?,?,?)",
                          (cid, ahora + i * 0.001, rol, texto[:MAX_MSG], mod))
            c.commit()
        self._enc(_sql)

    def enlace(self, chat_id: int) -> Optional[dict]:
        with self._lector() as c:
            f = c.execute("SELECT texto FROM chat_msgs WHERE chat_id=? AND rol='enlace' ORDER BY id DESC LIMIT 1",
                          (chat_id,)).fetchone()
        return json.loads(f[0]) if f else None

    def purgar(self) -> None:
        corte = time.time() - self._vida_s()
        self._t_purga = time.time()
        self._enc(lambda c: (_purga(c, corte), c.commit()))

    # ---- lectura para la interfaz ----
    def listar(self) -> list[dict]:
        corte = time.time() - self._vida_s()
        with self._lector() as c:
            filas = c.execute("SELECT ch.id, ch.carpeta, ch.titulo, ch.inicio, ch.fin, ch.modelo, ch.herramientas, "
                              "(SELECT COUNT(*) FROM chat_msgs m WHERE m.chat_id=ch.id AND m.rol!='enlace') n, "
                              "ch.clave FROM chats ch "
                              "WHERE ch.carpeta!='diario' OR ch.inicio>? ORDER BY ch.fin DESC LIMIT 300",
                              (corte,)).fetchall()
        out = []
        for f in filas:
            d = {"id": f[0], "carpeta": f[1], "titulo": f[2], "fecha": _fecha_corta(f[4]), "modelo": f[5] or "",
                 "herramientas": [x for x in (f[6] or "").split(",") if x], "mensajes": f[7],
                 "puente": (f[8] or "").startswith("puente|")}
            if f[1] == "diario":       # cuánto le queda antes de borrarse
                d["borra_en_h"] = max(0, round((f[3] + self._vida_s() - time.time()) / 3600, 1))
            out.append(d)
        return out

    def leer(self, chat_id: int) -> list[dict]:
        with self._lector() as c:
            filas = c.execute("SELECT ts, rol, texto, modelo FROM chat_msgs WHERE chat_id=? AND rol!='enlace' "
                              "ORDER BY id",
                              (chat_id,)).fetchall()
        return [{"hora": datetime.fromtimestamp(f[0]).strftime("%H:%M"), "rol": f[1], "texto": f[2],
                 "modelo": f[3] or ""} for f in filas]

    def borrar(self, chat_id: int) -> None:
        def _sql(c):
            c.execute("DELETE FROM chat_msgs WHERE chat_id=?", (chat_id,))
            c.execute("DELETE FROM chats WHERE id=?", (chat_id,))
            c.commit()
        self._enc(_sql, esperar=True)


def _purga(c, corte: float) -> None:
    """Borra los chats del diario creados antes de `corte`. Los de trabajo no se tocan nunca."""
    viejos = [r[0] for r in c.execute("SELECT id FROM chats WHERE carpeta='diario' AND inicio<?", (corte,))]
    for cid in viejos:
        c.execute("DELETE FROM chat_msgs WHERE chat_id=?", (cid,))
        c.execute("DELETE FROM chats WHERE id=?", (cid,))
