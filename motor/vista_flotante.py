"""motor/vista_flotante.py — lo que necesita la vista en vivo INTEGRADA en el widget del segundo plano.

Cuando VIERNES mira la pantalla, el propio widget crece hacia arriba y muestra lo que ve (nucleo_jarvis/ui/widget.py +
assets/widget.html). Aquí solo vive el «control» que el widget consulta: qué se puede mirar (pantallas y aplicaciones
abiertas), cambiarlo en caliente y dejar de mirar.
"""
from __future__ import annotations

from typing import Callable, Optional

from .vision import listar_monitores, listar_ventanas


class ControlVista:
    def __init__(self, vision, al_cerrar: Optional[Callable[[], None]] = None):
        self.vision = vision
        self._al_cerrar = al_cerrar

    def objetivos(self) -> dict:
        mons = listar_monitores()
        pantallas = [{"n": m["n"], "nombre": (f"Pantalla {m['n']}" + (" (principal)" if m["principal"] else "")
                                               if len(mons) > 1 else "Pantalla completa")} for m in mons]
        if len(mons) > 1:
            pantallas.append({"n": 0, "nombre": "Todas las pantallas"})
        return {"actual": self.vision.objetivo(), "pantallas": pantallas,
                "ventanas": [{"hwnd": w["hwnd"], "titulo": w["titulo"], "app": w["app"]} for w in listar_ventanas()]}

    def elegir(self, tipo, valor) -> dict:
        try:
            return {"ok": self.vision.elegir(str(tipo), int(valor)) == "ok"}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def cerrar(self) -> None:
        if self._al_cerrar:
            self._al_cerrar()
