"""windows_settings.py — Delegates to computer_settings for actual system control."""
from actions.computer_settings import computer_settings


def windows_settings(parameters: dict, player=None) -> str:
    """Route windows settings requests to the real implementation."""
    return computer_settings(parameters=parameters, player=player)
