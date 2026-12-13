"""memoria/secretos.py — impide que contraseñas, llaves y tarjetas lleguen a la memoria.

Problema que resuelve: VIERNES escucha todo y lo guarda para siempre (principio de no-olvido). Si el usuario dicta una
contraseña o una tarjeta, quedaría en claro en la base. Aquí se detecta y se reemplaza por «[SECRETO]» ANTES de escribir
(constitución, regla 11). Es deliberadamente conservador: prefiere tapar de más a guardar un secreto.
"""
from __future__ import annotations

import re

MARCA = "[SECRETO]"

_TARJETA = re.compile(r"(?<![\w-])(?:\d[ -]?){12,18}\d(?![\w-])")
_LLAVE_CONOCIDA = re.compile(r"\b(?:AIza[0-9A-Za-z_\-]{20,}|sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9\-]{10,})")
_TOKEN_LARGO = re.compile(r"(?<![\w/.-])[A-Za-z0-9_\-]{32,}(?![\w/.-])")
_DICHO = re.compile(
    r"(?i)\b(contraseña|contrasena|clave|password|pin|cvv|token)\b(\s*(?:de\s+[\wáéíóúñ]+\s+)?(?:es|son|:|=)\s*)(\S+)")


def _luhn(digitos: str) -> bool:
    total, alterna = 0, False
    for c in reversed(digitos):
        d = int(c)
        if alterna:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alterna = not alterna
    return total % 10 == 0


def _tarjeta(m: re.Match) -> str:
    solo = re.sub(r"\D", "", m.group(0))
    return MARCA if 13 <= len(solo) <= 19 and _luhn(solo) else m.group(0)


def _token(m: re.Match) -> str:
    t = m.group(0)
    return MARCA if re.search(r"\d", t) and re.search(r"[A-Za-z]", t) else t


def limpiar(texto: str) -> str:
    """Devuelve el texto con los secretos tapados (igual si no hay ninguno)."""
    if not texto:
        return texto
    t = _LLAVE_CONOCIDA.sub(MARCA, texto)
    t = _DICHO.sub(lambda m: f"{m.group(1)}{m.group(2)}{MARCA}", t)
    t = _TARJETA.sub(_tarjeta, t)
    t = _TOKEN_LARGO.sub(_token, t)
    return t


def contiene(texto: str) -> bool:
    return limpiar(texto) != texto


_CLAVES_SENSIBLES = {"contrasena", "password", "passwd", "pin", "cvv", "token", "tarjeta", "apikey", "secreto", "llave"}


def clave_sensible(clave: str) -> bool:
    """True si la CLAVE de un dato guardado sugiere un secreto (p. ej. `contrasena_wifi`)."""
    partes = set(re.split(r"[_\W]+", clave.lower()))
    return bool(partes & _CLAVES_SENSIBLES) or "api_key" in clave.lower()
