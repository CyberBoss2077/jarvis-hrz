"""agentes.py — IAs locales para Configuración > Agentes: estado e instalación.

Los comandos son una lista fija escrita aquí: la interfaz solo manda el id.
La instalación abre una terminal visible; VIERNES no instala nada por su cuenta.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

# id: (nombre, descripción, comando oficial de instalación en PowerShell)
AGENTES = {
    "claude": ("Claude Code", "Agente de código de Anthropic", "irm https://claude.ai/install.ps1 | iex"),
    "codex": ("Codex", "Agente de código de OpenAI", "npm install -g @openai/codex"),
    "gemini": ("Gemini CLI", "Agente de código de Google", "npm install -g @google/gemini-cli"),
    "opencode": ("OpenCode", "Agente de código abierto, cualquier modelo", "npm install -g opencode-ai"),
    "ollama": ("Ollama", "Modelos locales en tu PC", "winget install --id Ollama.Ollama -e"),
    "lmstudio": ("LM Studio", "Modelos locales con ventana", "winget install --id ElementLabs.LMStudio -e"),
}
# Los servidores pueden estar instalados pero apagados: se busca también el .exe.
_EXES = {
    "opencode": ("opencode", r"..\Roaming\npm\opencode.cmd"),
    "ollama": ("ollama", r"Programs\Ollama\ollama.exe"),
    "lmstudio": ("lms", r"Programs\LM Studio\LM Studio.exe"),
}


def _exe_presente(ident: str) -> bool:
    cmd, rel = _EXES[ident]
    return bool(shutil.which(cmd)) or (Path(os.environ.get("LOCALAPPDATA", "")) / rel).is_file()


SESION = {"claude": "claude auth login", "codex": "codex login", "opencode": "opencode auth login"}


def estado(detectados: list[dict], presente=_exe_presente) -> list[dict]:
    """Une la detección de motor/ia_locales con la lista fija. estado: listo | instalado | falta."""
    por_nombre = {d.get("nombre"): d for d in detectados}
    out = []
    for ident, (nombre, desc, comando) in AGENTES.items():
        d = por_nombre.get(nombre) or {}
        responde = bool(d.get("instalado"))
        if ident in _EXES:
            est = "listo" if responde else ("instalado" if presente(ident) else "falta")
            version = ""
        else:
            version = d.get("version") or ""
            est = ("listo" if version else "instalado") if responde else "falta"
        out.append({"id": ident, "nombre": nombre, "desc": desc, "estado": est, "version": version, "comando": comando,
                    "sesion": ident in SESION and est != "falta"})
    return out


def _terminal(comando, lanzar) -> dict:
    lanzar(["powershell", "-NoExit", "-NoProfile", "-Command", comando],
           creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0), cwd=str(Path.home()))
    return {"ok": True}


def iniciar_sesion(ident, lanzar=subprocess.Popen) -> dict:
    """El login lo hace el propio programa en su terminal; VIERNES no ve credenciales."""
    if not isinstance(ident, str) or ident not in SESION:
        return {"ok": False, "error": "Ese agente no tiene inicio de sesión."}
    return _terminal(SESION[ident], lanzar)


def instalar(ident, lanzar=subprocess.Popen) -> dict:
    """Abre una terminal visible con el comando oficial. Solo ids de AGENTES."""
    if not isinstance(ident, str) or ident not in AGENTES:
        return {"ok": False, "error": "Agente desconocido."}
    return _terminal(AGENTES[ident][2], lanzar)


if __name__ == "__main__":        # autoprueba: no instala nada
    llamadas = []
    assert instalar("codex", lanzar=lambda c, **k: llamadas.append(c))["ok"]
    assert llamadas[0][-1] == "npm install -g @openai/codex"
    for malo in ("x", "codex; del", None, ["codex"]):
        assert not instalar(malo, lanzar=lambda *a, **k: llamadas.append(a))["ok"]
    assert len(llamadas) == 1
    e = {a["id"]: a["estado"] for a in estado(
        [{"nombre": "Claude Code", "instalado": True, "version": "1.0"}, {"nombre": "Ollama", "instalado": False}],
        presente=lambda i: i == "ollama")}
    assert e == {"claude": "listo", "codex": "falta", "gemini": "falta", "opencode": "falta", "ollama": "instalado", "lmstudio": "falta"}
    assert not iniciar_sesion("gemini; del", lanzar=None)["ok"]
    print("ok")
