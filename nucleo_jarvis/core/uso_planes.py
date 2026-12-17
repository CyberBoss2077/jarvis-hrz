"""uso_planes.py — cuota restante de Claude Code y Codex, leída de sus propias herramientas (sin gastar tokens)."""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

_cache: tuple[float, list] = (0.0, [])


def leer_claude(texto: str) -> list[dict]:
    """Salida de `claude -p /usage`."""
    out = []
    for que, usado, reinicia in re.findall(
            r"Current (session|week \(all models\)): (\d+)% used.*?resets ([^(\n]+)", texto):
        out.append({"nombre": "Sesión" if que == "session" else "Semana",
                    "restante": max(0, 100 - int(usado)), "reinicia": reinicia.strip()})
    return out


def leer_codex(linea: str) -> list[dict]:
    """Última línea con rate_limits de un rollout de Codex."""
    def buscar(o):
        if isinstance(o, dict):
            if isinstance(o.get("rate_limits"), dict):
                return o["rate_limits"]
            for v in o.values():
                r = buscar(v)
                if r:
                    return r
    out = []
    lim = buscar(json.loads(linea)) or {}
    for v in (lim.get("primary"), lim.get("secondary")):
        if not v:
            continue
        mins = v.get("window_minutes") or 0
        nombre = "Mes" if mins >= 40000 else "Semana" if mins >= 10000 else "Sesión"
        fin = v.get("resets_at")
        out.append({"nombre": nombre, "restante": max(0, 100 - round(v.get("used_percent", 0))),
                    "reinicia": _dt.datetime.fromtimestamp(fin).strftime("%d/%m %H:%M") if fin else ""})
    return out


def _claude() -> list[dict]:
    exe = shutil.which("claude")
    if not exe:
        return []
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC", "CLAUDE"))}
    r = subprocess.run([exe, "-p", "/usage", "--setting-sources", "", "--model", "sonnet"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45, env=env,
                       cwd=str(Path.home()), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return leer_claude(r.stdout)


def _codex() -> list[dict]:
    archivos = sorted((Path.home() / ".codex" / "sessions").glob("*/*/*/*.jsonl"),
                      key=lambda p: p.stat().st_mtime, reverse=True)
    for p in archivos[:5]:
        for linea in reversed(p.read_text(encoding="utf-8", errors="replace").splitlines()):
            if '"rate_limits":{' in linea:
                return leer_codex(linea)
    return []


def planes(forzar: bool = False) -> list[dict]:
    global _cache
    if not forzar and time.time() - _cache[0] < 300:
        return _cache[1]
    out = []
    for nombre, leer in (("Claude Code", _claude), ("Codex", _codex)):
        try:
            v = leer()
        except Exception as e:
            print(f"[USO] No pude leer {nombre}: {type(e).__name__}: {e}")
            v = []
        out.append({"nombre": nombre, "ventanas": v})
    _cache = (time.time(), out)
    return out


if __name__ == "__main__":
    c = leer_claude("Current session: 31% used · 37m of 5h · resets Dec 17, 12am (X)\n"
                    "Current week (all models): 96% used · day 5 of 7 · resets Dec 19, 2am (X)")
    assert [(v["nombre"], v["restante"]) for v in c] == [("Sesión", 69), ("Semana", 4)]
    x = leer_codex('{"p":{"rate_limits":{"primary":{"used_percent":38.0,"window_minutes":43200},"secondary":null}}}')
    assert x == [{"nombre": "Mes", "restante": 62, "reinicia": ""}]
    print("ok", planes())
