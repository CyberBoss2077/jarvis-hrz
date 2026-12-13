"""reminder.py — Alias de compatibilidad hacia `recordatorios`.

[AUDITORÍA] La versión anterior leía `time` como un retraso ("5m"): con
"14:30" no reconocía nada y el aviso sonaba a los 60 s, ignoraba `date` y vivía
en un hilo en memoria (se perdía al reiniciar). Ahora todo va al sistema
persistente de recordatorios, que entiende fecha + hora y sobrevive reinicios.
"""


def reminder(parameters: dict, response=None, player=None) -> str:
    from actions.recordatorios import recordatorios
    parameters = parameters or {}
    when = " ".join(str(parameters.get(k) or "").strip() for k in ("date", "time")).strip()
    return recordatorios(
        parameters={
            "action": "add",
            "message": parameters.get("message", ""),
            "when": when or str(parameters.get("when") or ""),
        },
        player=player,
    )
