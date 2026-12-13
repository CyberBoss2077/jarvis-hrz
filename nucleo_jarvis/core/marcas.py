"""core/marcas.py — Separa lo que VIERNES DICE de lo que se le ORDENA.

El problema que resuelve
------------------------
Varias herramientas devuelven un único texto que mezcla dos cosas de naturaleza
opuesta:

  1. DATOS o TEXTO para el usuario (los titulares, la agenda del día...).
  2. INSTRUCCIONES para el modelo sobre cómo presentarlos ("Genera un informe
     matutino breve que empiece con...", "Lee estos titulares en voz alta...").

Al llegar mezcladas, el modelo no tiene forma fiable de distinguirlas, y pasaba
lo que tenía que pasar: daba el informe y acto seguido LEÍA EN VOZ ALTA las
instrucciones de cómo darlo. Peor todavía con los textos largos, porque el
troceo para voz le dice explícitamente «leé este tramo COMPLETO y TAL CUAL»: ahí
recitar las instrucciones deja de ser un despiste y pasa a ser lo que se le
pidió.

La solución
-----------
Las instrucciones van en un bloque DELIMITADO al final del resultado. Quien
consume el resultado (main.py) lo parte en dos con `separar_instrucciones`:

  · el CUERPO es lo único que puede llegar al usuario (chat, subtítulo) y lo
    único que se trocea para leer en voz alta;
  · las INSTRUCCIONES se le pasan al modelo aparte, fuera del texto marcado
    como «leer tal cual».

Así la regla deja de depender de que el modelo acierte: el texto que se le manda
leer literalmente ya no contiene ninguna orden que pueda recitar.
"""
from __future__ import annotations

# Delimitador del bloque de instrucciones. Se eligió una marca con dobles
# corchetes y a propósito muy explícita: si algún día se filtrase por un camino
# nuevo, al menos el usuario ve un aviso comprensible y no una orden interna
# disfrazada de contenido.
MARCA_INICIO = "[[PARA VIERNES — NO LEER NI REPETIR ESTO]]"


def envolver_instrucciones(instrucciones: str) -> str:
    """Bloque de instrucciones listo para pegar al final de un resultado.

    Devuelve "" si no hay instrucciones, para que el llamante pueda concatenar
    sin condicionales.
    """
    texto = (instrucciones or "").strip()
    if not texto:
        return ""
    return f"\n\n{MARCA_INICIO}\n{texto}"


def separar_instrucciones(payload: str) -> tuple[str, str]:
    """Parte un resultado de herramienta en (cuerpo, instrucciones).

    El cuerpo es lo que se puede mostrar y leer; las instrucciones son solo para
    el modelo. Si el resultado no trae bloque, devuelve (payload, "") y todo
    sigue funcionando igual que antes: las herramientas que no se han adaptado no
    se rompen.
    """
    texto = str(payload or "")
    i = texto.find(MARCA_INICIO)
    if i < 0:
        return texto.strip(), ""
    cuerpo = texto[:i].strip()
    instrucciones = texto[i + len(MARCA_INICIO):].strip()
    return cuerpo, instrucciones
