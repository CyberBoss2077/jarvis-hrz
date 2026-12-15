"""Herramientas de IA instaladas en esta PC (Claude Code, Codex, Gemini CLI, Ollama, LM Studio).

Solo detecta y muestra; no las usa. Se revisa una vez cada 10 minutos como mucho, para no gastar recursos.
"""
from __future__ import annotations

import shutil
import subprocess
import time
import urllib.request

_CLI = (("claude", "Claude Code"), ("codex", "Codex"), ("gemini", "Gemini CLI"))
_SERVIDORES = (("Ollama", "http://localhost:11434/api/tags"), ("LM Studio", "http://localhost:1234/v1/models"))
_cache: tuple[float, list[dict]] = (0.0, [])


def _version(exe: str) -> str:
    try:
        r = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=8,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return (r.stdout or r.stderr).strip().splitlines()[0][:40] if (r.stdout or r.stderr).strip() else ""
    except Exception:
        return ""


def _responde(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def detectar(forzar: bool = False) -> list[dict]:
    global _cache
    if not forzar and _cache[1] and time.time() - _cache[0] < 600:
        return _cache[1]
    out = []
    for cmd, nombre in _CLI:
        exe = shutil.which(cmd)
        out.append({"nombre": nombre, "instalado": bool(exe), "version": _version(exe) if exe else ""})
    for nombre, url in _SERVIDORES:
        out.append({"nombre": nombre, "instalado": _responde(url), "version": "servidor local"})
    _cache = (time.time(), out)
    return out
