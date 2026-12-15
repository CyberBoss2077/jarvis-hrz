"""memoria/db.py — esquema SQLite, copia diaria y restauración tras corrupción.

Problema que resuelve: una memoria que se pierde es peor que no tenerla. Aquí vive todo lo que protege el archivo:
  · esquema con FTS5 (búsqueda de texto sin acentos) y disparadores que lo mantienen al día,
  · chequeo de integridad al abrir y restauración AUTOMÁTICA desde la última copia si el archivo está dañado,
  · copia diaria con la API de respaldo de SQLite (segura con la base en uso), rotativa.
"""
from __future__ import annotations

import shutil
import sqlite3
import time
from datetime import date
from pathlib import Path
from typing import Callable

VERSION_ESQUEMA = 1

_ESQUEMA = """
CREATE TABLE IF NOT EXISTS meta(clave TEXT PRIMARY KEY, valor TEXT);

CREATE TABLE IF NOT EXISTS sesiones(
    id INTEGER PRIMARY KEY, inicio REAL NOT NULL, fin REAL);

CREATE TABLE IF NOT EXISTS turnos(
    id INTEGER PRIMARY KEY, sesion_id INTEGER NOT NULL, ts REAL NOT NULL,
    rol TEXT NOT NULL, texto TEXT NOT NULL, borrado_ts REAL);
CREATE INDEX IF NOT EXISTS ix_turnos_sesion ON turnos(sesion_id, ts);
CREATE INDEX IF NOT EXISTS ix_turnos_ts ON turnos(ts);

CREATE TABLE IF NOT EXISTS eventos(
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, sesion_id INTEGER,
    tipo TEXT NOT NULL, nombre TEXT, detalle TEXT);
CREATE INDEX IF NOT EXISTS ix_eventos_ts ON eventos(ts);

CREATE TABLE IF NOT EXISTS hechos(
    id INTEGER PRIMARY KEY, categoria TEXT NOT NULL, clave TEXT NOT NULL, valor TEXT NOT NULL,
    alias TEXT NOT NULL DEFAULT '', fijo INTEGER NOT NULL DEFAULT 0, vigente INTEGER NOT NULL DEFAULT 1,
    reemplaza_a INTEGER, fuente TEXT NOT NULL DEFAULT 'usuario', confianza REAL NOT NULL DEFAULT 1.0,
    creado REAL NOT NULL, actualizado REAL NOT NULL, usos INTEGER NOT NULL DEFAULT 0, ultimo_uso REAL,
    borrado_ts REAL);
CREATE INDEX IF NOT EXISTS ix_hechos_clave ON hechos(categoria, clave, vigente);

CREATE TABLE IF NOT EXISTS diario(
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, lote INTEGER NOT NULL, accion TEXT NOT NULL,
    tabla TEXT NOT NULL, fila_id INTEGER NOT NULL, detalle TEXT, deshecho INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_diario_lote ON diario(lote);

CREATE VIRTUAL TABLE IF NOT EXISTS hechos_fts USING fts5(
    categoria, clave, valor, alias, content='hechos', content_rowid='id', tokenize='unicode61 remove_diacritics 2');
CREATE VIRTUAL TABLE IF NOT EXISTS turnos_fts USING fts5(
    texto, content='turnos', content_rowid='id', tokenize='unicode61 remove_diacritics 2');

CREATE TRIGGER IF NOT EXISTS hechos_ai AFTER INSERT ON hechos BEGIN
    INSERT INTO hechos_fts(rowid, categoria, clave, valor, alias)
    VALUES (new.id, new.categoria, new.clave, new.valor, new.alias);
END;
CREATE TRIGGER IF NOT EXISTS hechos_ad AFTER DELETE ON hechos BEGIN
    INSERT INTO hechos_fts(hechos_fts, rowid, categoria, clave, valor, alias)
    VALUES ('delete', old.id, old.categoria, old.clave, old.valor, old.alias);
END;
CREATE TRIGGER IF NOT EXISTS hechos_au AFTER UPDATE OF categoria, clave, valor, alias ON hechos BEGIN
    INSERT INTO hechos_fts(hechos_fts, rowid, categoria, clave, valor, alias)
    VALUES ('delete', old.id, old.categoria, old.clave, old.valor, old.alias);
    INSERT INTO hechos_fts(rowid, categoria, clave, valor, alias)
    VALUES (new.id, new.categoria, new.clave, new.valor, new.alias);
END;
CREATE TRIGGER IF NOT EXISTS turnos_ai AFTER INSERT ON turnos BEGIN
    INSERT INTO turnos_fts(rowid, texto) VALUES (new.id, new.texto);
END;
CREATE TRIGGER IF NOT EXISTS turnos_ad AFTER DELETE ON turnos BEGIN
    INSERT INTO turnos_fts(turnos_fts, rowid, texto) VALUES ('delete', old.id, old.texto);
END;
CREATE TRIGGER IF NOT EXISTS turnos_au AFTER UPDATE OF texto ON turnos BEGIN
    INSERT INTO turnos_fts(turnos_fts, rowid, texto) VALUES ('delete', old.id, old.texto);
    INSERT INTO turnos_fts(rowid, texto) VALUES (new.id, new.texto);
END;
CREATE TABLE IF NOT EXISTS chats(id INTEGER PRIMARY KEY, carpeta TEXT NOT NULL, clave TEXT UNIQUE, titulo TEXT,
    inicio REAL, fin REAL, modelo TEXT, herramientas TEXT);
CREATE TABLE IF NOT EXISTS chat_msgs(id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, ts REAL, rol TEXT, texto TEXT, modelo TEXT);
CREATE INDEX IF NOT EXISTS chat_msgs_chat ON chat_msgs(chat_id, ts);
"""


def abrir(ruta: Path, solo_lectura: bool = False) -> sqlite3.Connection:
    con = sqlite3.connect(str(ruta), timeout=5.0, check_same_thread=False)
    con.row_factory = sqlite3.Row
    if not solo_lectura:
        con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA busy_timeout=5000")
    if solo_lectura:
        con.execute("PRAGMA query_only=ON")
    return con


def crear_esquema(con: sqlite3.Connection) -> None:
    con.executescript(_ESQUEMA)
    con.execute("INSERT OR IGNORE INTO meta(clave, valor) VALUES('esquema', ?)", (str(VERSION_ESQUEMA),))
    con.commit()


# ---------------------------------------------------------------------------------------------- copias
def _copias(carpeta: Path) -> list[Path]:
    return sorted(carpeta.glob("memoria_????????.db")) if carpeta.exists() else []


def hacer_copia(con: sqlite3.Connection, carpeta: Path, conservar: int = 14, hoy: date | None = None) -> Path | None:
    """Copia coherente de la base EN USO (API de respaldo de SQLite). Una por día; conserva las últimas `conservar`."""
    carpeta.mkdir(parents=True, exist_ok=True)
    destino = carpeta / f"memoria_{(hoy or date.today()).strftime('%Y%m%d')}.db"
    tmp = destino.with_suffix(".tmp")
    if tmp.exists():
        tmp.unlink()
    dst = sqlite3.connect(str(tmp))
    try:
        con.backup(dst)
    finally:
        dst.close()
    tmp.replace(destino)
    for vieja in _copias(carpeta)[:-max(1, conservar)]:
        try:
            vieja.unlink()
        except OSError:
            pass
    return destino


def copia_del_dia(con: sqlite3.Connection, carpeta: Path, conservar: int = 14, forzar: bool = False) -> Path | None:
    """Copia de hoy. Sin `forzar`, solo si todavía no existe (arranque); con `forzar` REFRESCA la de hoy con lo último
    (cierre y cada pocas horas): una copia tomada con la base vacía al arrancar no serviría para restaurar nada."""
    hoy = date.today().strftime("%Y%m%d")
    if not forzar and (carpeta / f"memoria_{hoy}.db").exists():
        return None
    dest = hacer_copia(con, carpeta, conservar)
    con.execute("INSERT OR REPLACE INTO meta(clave, valor) VALUES('ultima_copia', ?)", (hoy,))
    con.commit()
    return dest


# ---------------------------------------------------------------------------------------------- integridad
def _sana(ruta: Path) -> tuple[bool, str]:
    try:
        con = sqlite3.connect(str(ruta), timeout=5.0)
        try:
            r = con.execute("PRAGMA quick_check").fetchone()
            return (r is not None and r[0] == "ok"), (r[0] if r else "sin respuesta")
        finally:
            con.close()
    except sqlite3.Error as e:
        return False, str(e)


def verificar_y_restaurar(ruta: Path, carpeta_copias: Path, log: Callable[[str], None] = print) -> dict:
    """Si el archivo existe y está dañado: lo aparta (nunca lo borra) y restaura la copia más reciente que esté sana.

    Devuelve {"estado": "ok" | "nueva" | "restaurada" | "vacia_tras_dano", "detalle": str, "ms": float}.
    """
    t0 = time.perf_counter()
    if not ruta.exists():
        return {"estado": "nueva", "detalle": "base nueva", "ms": 0.0}
    ok, detalle = _sana(ruta)
    ms = (time.perf_counter() - t0) * 1000
    if ok:
        return {"estado": "ok", "detalle": "ok", "ms": round(ms, 1)}
    marca = time.strftime("%Y%m%d-%H%M%S")
    apartada = ruta.with_name(f"{ruta.stem}.corrupta-{marca}.db")
    log(f"[MEMORIA] La base está dañada ({detalle[:80]}). La aparto en {apartada.name} y busco una copia sana.")
    for sufijo in ("", "-wal", "-shm"):
        p = Path(str(ruta) + sufijo)
        if p.exists():
            shutil.move(str(p), str(apartada) + sufijo)
    for copia in reversed(_copias(carpeta_copias)):
        if _sana(copia)[0]:
            shutil.copy2(copia, ruta)
            log(f"[MEMORIA] Restaurada desde {copia.name}.")
            return {"estado": "restaurada", "detalle": copia.name, "ms": round((time.perf_counter() - t0) * 1000, 1)}
    log("[MEMORIA] No hay copia sana: empiezo con una base vacía (la dañada quedó apartada, no se borró).")
    return {"estado": "vacia_tras_dano", "detalle": apartada.name, "ms": round((time.perf_counter() - t0) * 1000, 1)}
