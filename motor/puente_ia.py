"""motor/puente_ia.py — el puente entre VIERNES y las IAs de código instaladas en la PC.

VIERNES le pasa un pedido a Claude Code, Codex o Gemini CLI, que trabajan sin ventana dentro de la carpeta de un
proyecto, y el resultado vuelve al chat de VIERNES. Si el usuario nombra un proyecto («continúa con Jarvis»), se busca
la sesión de Claude Code con ese título o carpeta y se retoma con todo su contexto.

Permisos: solo editan archivos dentro de la carpeta del proyecto. Lo demás (comandos, borrar fuera) se bloquea y se
avisa, para que el usuario lo permita o lo siga en la app. Claude Code además puede usar Notion (su conector).
Gasta del plan de cada herramienta, igual que usarla directo; el trabajo vive en ella aunque se borre el chat de VIERNES.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unicodedata
from datetime import datetime
from pathlib import Path

HERRAMIENTAS = {"claude": "Claude Code", "codex": "Codex", "gemini": "Gemini CLI"}
PROYECTOS = Path.home() / ".claude" / "projects"
TRABAJOS = Path.home() / "Documents" / "VIERNES Trabajos"
TOPE_S = 1800                         # 30 min por pedido
_SIN_VENTANA = 0x08000000 if os.name == "nt" else 0
_cache: tuple[float, list[dict]] = (0.0, [])


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFD", (t or "").lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn")


def _palabras(t: str) -> set[str]:
    return {p for p in re.findall(r"[a-z0-9]+", _norm(t)) if len(p) > 1 and p not in
            {"el", "la", "los", "las", "de", "del", "en", "con", "proyecto", "que", "un", "una", "mi", "version",
            "continua", "sigue", "seguir", "trabajar", "trabajando", "retoma"}}


def _trozos(f: Path, n: int = 262144) -> str:
    """Inicio y final del jsonl (las sesiones largas pesan MB: no se leen enteras)."""
    with open(f, "rb") as h:
        ini = h.read(n)
        tam = f.stat().st_size
        fin = b""
        if tam > 2 * n:
            h.seek(tam - n)
            fin = h.read()
    return (ini + b"\n" + fin).decode("utf-8", "replace")


def sesiones() -> list[dict]:
    """Sesiones de Claude Code de la PC: id, título, carpeta y fecha. Caché de 5 min."""
    global _cache
    if time.time() - _cache[0] < 300:
        return _cache[1]
    out = []
    for f in PROYECTOS.glob("*/*.jsonl") if PROYECTOS.is_dir() else []:
        try:
            txt = _trozos(f)
        except OSError:
            continue
        cwd = re.search(r'"cwd":"((?:[^"\\]|\\.)*)"', txt)
        titulos = re.findall(r'"(?:customTitle|aiTitle)":"((?:[^"\\]|\\.)*)"', txt)
        if not cwd:
            continue
        carpeta = json.loads(f'"{cwd.group(1)}"')
        if any(x in carpeta.lower() for x in ("scratch", "worktrees", "\\temp\\", "/temp/")):
            continue                  # sesiones temporales del sistema, no proyectos del usuario
        titulo = json.loads(f'"{titulos[-1]}"') if titulos else Path(carpeta).name
        out.append({"id": f.stem, "titulo": titulo, "carpeta": carpeta, "t": f.stat().st_mtime})
    out.sort(key=lambda s: -s["t"])
    _cache = (time.time(), out)
    return out


def buscar(proyecto: str) -> dict | None:
    """La sesión que mejor coincide con las palabras del usuario (título o nombre de carpeta); la más reciente gana."""
    quiero = _palabras(proyecto)
    if not quiero:
        return None
    mejor, puntos = None, 0
    for s in sesiones():
        tiene = _palabras(s["titulo"] + " " + Path(s["carpeta"]).name)
        p = len(quiero & tiene)
        if p > puntos:
            mejor, puntos = s, p
    return mejor if puntos * 2 >= len(quiero) else None    # al menos la mitad de las palabras


def destino(cwd: str, texto: str) -> str:
    """Qué abrir del resultado: el localhost que mencione, si no la página o archivo principal, si no la carpeta."""
    m = re.search(r"https?://(?:localhost|127\.0\.0\.1)(?::\d+)?[^\s)\]>'\"`]*", texto or "")
    if m:
        return m.group(0).rstrip(".,;")
    base = Path(cwd)
    for patron in ("index.html", "*/index.html", "*.html"):
        hallados = sorted(base.glob(patron), key=lambda f: f.stat().st_mtime, reverse=True)
        if hallados:
            return str(hallados[0])
    return str(base)


def carpeta_nueva(pedido: str) -> Path:
    slug = "-".join(sorted(_palabras(pedido), key=len, reverse=True)[:3]) or "trabajo"
    d = TRABAJOS / f"{datetime.now():%Y-%m-%d}-{slug}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _correr(cmd: list[str], cwd: str, entrada: str | None = None) -> str:
    exe = shutil.which(cmd[0])
    if not exe:
        raise RuntimeError(f"{cmd[0]} no está instalado en esta PC.")
    # Si VIERNES se abrió desde otra sesión de Claude, sus variables desviarían el login: se usa la cuenta del usuario.
    env = {k: v for k, v in os.environ.items() if not (k.startswith(("CLAUDE", "OTEL_")) or k in
           ("ANTHROPIC_MODEL", "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN"))}
    r = subprocess.Popen([exe] + cmd[1:], cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, env=env, encoding="utf-8", errors="replace",
                         creationflags=_SIN_VENTANA)
    try:
        r.stdout, r.stderr = r.communicate(entrada, timeout=TOPE_S)
    except subprocess.TimeoutExpired:
        # codex/claude son .cmd que lanzan node: hay que matar el árbol entero o los tubos quedan abiertos.
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(r.pid)], capture_output=True, creationflags=_SIN_VENTANA)
        r.communicate()
        raise RuntimeError(f"No terminó en {TOPE_S // 60} minutos y lo detuve.")
    if r.returncode and not r.stdout.strip():
        err = (r.stderr or f"salió con código {r.returncode}").strip()
        if "IneligibleTier" in err or "no longer supported" in err:
            raise RuntimeError("Google ya no deja usar Gemini CLI con la cuenta gratis; pide pasarse a Antigravity.")
        raise RuntimeError(err[-400:])
    return r.stdout


def ejecutar(herr: str, pedido: str, cwd: str, sesion: str | None = None, bifurcar: bool = False) -> dict:
    """Corre el pedido. Devuelve {texto, sesion, modelo, entrada, salida, bloqueado}.
    bifurcar: retoma una sesión que el usuario quizá tiene abierta en la app; se copia para no pisarla."""
    if herr == "claude":
        cmd = ["claude", "-p", "--output-format", "json", "--permission-mode", "acceptEdits", "--model", "sonnet"]
        # Sin skills, plugins ni MCP del usuario: el arranque baja de ~30 mil a ~6 mil tokens nuevos (medido).
        # Notion es la excepción: solo se cargan los conectores cuando el pedido lo nombra.
        cmd += (["--allowedTools", "mcp__claude_ai_Notion"] if "notion" in pedido.lower()
                else ["--strict-mcp-config", "--disable-slash-commands", "--setting-sources", "project,local"])
        if sesion:
            cmd += ["--resume", sesion] + (["--fork-session"] if bifurcar else [])
        d = json.loads(_correr(cmd, cwd, pedido))
        u = d.get("usage") or {}
        modelos = [m.get("canonicalModel") or k for k, m in (d.get("modelUsage") or {}).items()]
        return {"texto": d.get("result") or "", "sesion": d.get("session_id") or sesion,
                "modelo": modelos[0] if modelos else "claude",
                "entrada": (u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
                + (u.get("cache_read_input_tokens") or 0),
                "salida": u.get("output_tokens") or 0,
                "bloqueado": [p.get("tool_name", "?") for p in d.get("permission_denials") or []]}
    if herr == "codex":
        with tempfile.TemporaryDirectory() as tmp:
            fin = os.path.join(tmp, "fin.txt")
            base = ["codex", "exec"] + (["resume", sesion] if sesion else []) + \
                   ["--json", "--skip-git-repo-check", "-o", fin]
            if not sesion:
                base += ["-s", "workspace-write"]
            salida = _correr(base + ["-"], cwd, pedido)
            texto = Path(fin).read_text(encoding="utf-8", errors="replace") if os.path.exists(fin) else ""
        hilo, ent, sal = sesion, 0, 0
        for linea in salida.splitlines():
            try:
                ev = json.loads(linea)
            except ValueError:
                continue
            hilo = ev.get("thread_id") or hilo
            u = ev.get("usage") or {}
            ent += u.get("input_tokens") or 0
            sal += u.get("output_tokens") or 0
        return {"texto": texto.strip(), "sesion": hilo, "modelo": "codex", "entrada": ent, "salida": sal,
                "bloqueado": []}
    if herr == "gemini":
        cmd = ["gemini", "-o", "json", "--approval-mode", "auto_edit"] + (["--resume", "latest"] if sesion else [])
        d = json.loads(_correr(cmd + ["-p", pedido], cwd))
        ent = sal = 0
        modelo = "gemini"
        for nombre, m in ((d.get("stats") or {}).get("models") or {}).items():
            t = m.get("tokens") or {}
            ent += t.get("prompt") or 0
            sal += t.get("candidates") or 0
            modelo = nombre
        return {"texto": d.get("response") or "", "sesion": "latest", "modelo": modelo, "entrada": ent,
                "salida": sal, "bloqueado": []}
    raise ValueError(f"Herramienta desconocida: {herr}")


def abrir_en_terminal(herr: str, cwd: str, sesion: str | None) -> None:
    """Abre la sesión en una terminal visible para seguirla a mano."""
    cmd = {"claude": f"claude --resume {sesion}" if sesion else "claude",
           "codex": f"codex resume {sesion}" if sesion else "codex",
           "gemini": "gemini --resume latest" if sesion else "gemini"}[herr]
    subprocess.Popen(["cmd", "/c", "start", "", "cmd", "/k", cmd], cwd=cwd)


if __name__ == "__main__":        # autoprueba sin llamar a ninguna IA
    assert _palabras("continúa el proyecto JARVIS versión 2.3") == {"jarvis"}
    global_ses = [{"id": "a", "titulo": "Asistente Jarvis v2", "carpeta": r"C:\x\JARVIS", "t": 2},
                  {"id": "b", "titulo": "Plan matutino de ingresos", "carpeta": r"C:\x\os", "t": 3}]
    _cache = (time.time(), global_ses)
    assert buscar("continúa con el proyecto de jarvis")["id"] == "a"
    assert buscar("ingresos matutino")["id"] == "b"
    assert buscar("tacos al pastor") is None
    with tempfile.TemporaryDirectory() as t:
        assert destino(t, "Corre en http://localhost:5173/ ya.") == "http://localhost:5173/"
        assert destino(t, "listo") == t
        (Path(t) / "index.html").write_text("x")
        assert destino(t, "listo").endswith("index.html")
    print("ok", len(sesiones()))
