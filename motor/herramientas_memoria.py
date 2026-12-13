"""motor/herramientas_memoria.py — las herramientas de memoria que ve el modelo (adaptador de `memoria/` al registro).

Problema que resuelve: cada esquema de herramienta cuesta tokens en CADA conexión (M7). Aquí hay pocas, con descripciones
cortas, y las reglas de uso viven en la propia descripción, no en el prompt. La lógica está toda en `memoria/`.
"""
from __future__ import annotations

from .herramientas import Herramienta, Registro

NOMBRES = ("recordar", "guardar_dato", "olvidar", "que_sabes_de_mi", "modo_privado", "deshacer_memoria")


def registrar(registro: Registro, mem) -> None:
    def decl(nombre: str, desc: str, props: dict | None = None, req: list | None = None) -> dict:
        d = {"name": nombre, "description": desc, "parameters": {"type": "OBJECT", "properties": props or {}}}
        if req:
            d["parameters"]["required"] = req
        return d

    txt = {"type": "STRING"}
    registro.registrar(Herramienta(
        "recordar",
        decl("recordar",
             "Busca en los datos que tienes guardados del usuario (personas, fechas, gustos…). "
             "Úsala SOLO si lo que necesitas no está ya en tu contexto. Si no hay resultado, dilo; no inventes.",
             {"consulta": {**txt, "description": "palabras clave de lo que buscas, p. ej. «mi nombre», «hermana», "
                                                 "«cumpleaños Laura»"}}, ["consulta"]),
        lambda a: mem.recordar_texto(str(a.get("consulta", ""))), timeout_s=5.0, silenciosa=True))
    registro.registrar(Herramienta(
        "guardar_dato",
        decl("guardar_dato",
             "Guarda EN SILENCIO un dato estable que el usuario acaba de revelar (quién es, sus personas, fechas, gustos…). "
             "Incluye el matiz en el valor («Ernesto (no le gusta que lo llamen así)»). Para corregir un dato que ya "
             "conoces, usa la MISMA clave que aparece en LO QUE SABES. Guarda SOLO lo que el usuario dijo, tal cual; "
             "si no entendiste bien un nombre, pregunta antes de guardarlo. No para clima, búsquedas ni órdenes puntuales.",
             {"categoria": {**txt, "description": "identidad (SOLO del propio usuario) | personas (familia, amigos: quién es "
                                                  "quién) | fechas (cumpleaños, aniversarios) | gustos | rutinas | salud | "
                                                  "proyectos | otros"},
              "clave": {**txt, "description": "corta y descriptiva. Para el usuario usa siempre: nombre_completo, "
                                              "primer_nombre, como_llamarlo, edad, ciudad_donde_vive. Para otros: "
                                              "hermana_nombre, cumpleanos_laura"},
              "valor": txt}, ["categoria", "clave", "valor"]),
        lambda a: mem.guardar(str(a.get("categoria", "otros")), str(a.get("clave", "")), str(a.get("valor", ""))),
        timeout_s=5.0, silenciosa=True))
    registro.registrar(Herramienta(
        "olvidar",
        decl("olvidar",
             "Olvida lo que el usuario pida olvidar. Va a la papelera y se puede deshacer; para_siempre=true SOLO si dice "
             "«bórralo para siempre». Confirma en una frase.",
             {"consulta": {**txt, "description": "qué olvidar, en palabras clave"},
              "para_siempre": {"type": "BOOLEAN"}}, ["consulta"]),
        lambda a: mem.olvidar(str(a.get("consulta", "")), bool(a.get("para_siempre", False))), timeout_s=8.0, silenciosa=True))
    registro.registrar(Herramienta(
        "que_sabes_de_mi",
        decl("que_sabes_de_mi", "Lista lo que sabes del usuario, cuando pregunte qué sabes o qué recuerdas de él."),
        lambda a: mem.que_sabes(), timeout_s=5.0, silenciosa=True))
    registro.registrar(Herramienta(
        "modo_privado",
        decl("modo_privado",
             "activo=true cuando el usuario pida que algo no se guarde («esto no lo anotes», «off the record»); false al terminar.",
             {"activo": {"type": "BOOLEAN"}}, ["activo"]),
        lambda a: mem.modo_privado(bool(a.get("activo", True))), timeout_s=5.0, silenciosa=True))
    registro.registrar(Herramienta(
        "deshacer_memoria",
        decl("deshacer_memoria", "Deshace lo último que se guardó u olvidó («deshaz eso», «no, no lo olvides»)."),
        lambda a: mem.deshacer_ultimo_lote(), timeout_s=8.0, silenciosa=True))
