"""gemini_client.py — Llamadas a Gemini con respaldo de modelo y de clave.

POR QUÉ EXISTE

Por el proyecto había media docena de sitios que llamaban a Gemini con un modelo
FIJO escrito a mano, y eso daba dos fallos distintos:

  · Modelos que ya no existen. `gemini-2.0-flash` estaba escrito en main.py y en
    code_helper.py, y con la clave del usuario devuelve 404: esas funciones
    estaban muertas sin que nadie se enterara.
  · Modelos sobrecargados. Un modelo concreto puede devolver 503 ("high demand")
    durante un rato. Con el modelo fijo, la función falla y ya está, aunque haya
    cinco modelos equivalentes disponibles y libres.

Aquí se centraliza: se prueba una CADENA de modelos en orden, se salta el que
esté caído o no exista, y se rota de clave cuando el problema es de cuota. El
resultado es que "mirar la pantalla" o "resolver un ejercicio" siguen
funcionando aunque un modelo concreto esté saturado.

EL ORDEN DE LA CADENA IMPORTA, Y MUCHO

Las cadenas están ordenadas por medición real contra la clave del usuario, no a
ojo. Y hay que REMEDIRLAS de vez en cuando, porque los modelos se retiran y su
carga cambia: la tabla anterior de este archivo se quedó vieja y dejó a
`gemini-3.5-flash` de primero, que pasó a tardar 7 s o a devolver 503 según el
momento. Como es el primero de la cadena, CADA llamada pagaba ese peaje antes de
llegar al siguiente. Se notaba en voz: `openrouter_agent` tardaba 6,7 s y 15,6 s
en llamadas seguidas, con un turno completo de 17,4 s.

Medición de TEXTO (prompt de ~120 palabras, mejor de 2 intentos):

    gemini-3.1-flash-lite     1,21 s   OK
    gemini-3.5-flash-lite     1,33 s   OK
    gemini-flash-lite-latest  3,24 s   OK
    gemini-3.8-flash          4,15 s   OK
    gemini-3-flash-preview    4,69 s   OK
    gemini-3.7-flash          4,82 s   OK
    gemini-3.5-flash          7,22 s   OK   <- era el PRIMERO de la cadena
    gemini-3.6-flash          8,51 s   OK
    gemini-flash-latest      10,76 s   OK
    gemini-2.5-flash                   404  <- era el último recurso: no existe
    gemini-2.5-flash-lite              404

Medición de VISIÓN (captura con texto conocido; se comprobó que además lo LEEN
bien, no solo que contestan: todos los que responden aciertan 4/4):

    gemini-3.1-flash-lite     2,70 s   OK
    gemini-3.5-flash          3,27 s   OK
    gemini-3-flash-preview    4,32 s   OK
    gemini-flash-lite-latest  8,12 s   OK
    gemini-3.5-flash-lite     9,50 s   OK
    gemini-3.8-flash         14,09 s   OK
    gemini-3.6-flash         39,80 s   OK  <- estaba en la cadena
    gemini-3.7-flash                   503
"""
from __future__ import annotations

import time

# Cadena para tareas con IMAGEN (describir pantalla, leer un ejercicio de una
# foto, localizar un elemento). Orden por lo medido arriba; los dos primeros
# aciertan igual que los grandes y son los más rápidos con diferencia.
MODELOS_VISION = (
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash",
    "gemini-3-flash-preview",
    "gemini-flash-lite-latest",
)

# Cadena para tareas de TEXTO (generar código, resumir, redactar). Los dos
# primeros son "lite" porque en texto son los más rápidos; detrás quedan flash
# completos, así que si los lite fallan la calidad SUBE en vez de bajar.
MODELOS_TEXTO = (
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3.8-flash",
    "gemini-3-flash-preview",
)

# ── Memoria de modelos caídos ──────────────────────────────────────────────
# Sin esto, un modelo que devuelve 503 se reintentaba en CADA llamada: una
# petición perdida y su espera, una y otra vez. Se recuerda el fallo un rato y
# se salta ese modelo mientras dure.
#
# Los dos plazos son distintos a propósito: un 404 significa "este modelo ya no
# existe para esta clave" y no se va a arreglar en minutos; un 503 es carga
# pasajera y conviene volver a probar pronto, porque suele ser el más rápido de
# la cadena y no interesa quedarse en el suplente más tiempo del necesario.
_OLVIDO_404 = 1800.0   # 30 min
_OLVIDO_503 = 90.0     # 1,5 min
_caidos: dict[str, float] = {}


def _marcar_caido(modelo: str, error: object):
    msg = str(error or "").lower()
    plazo = _OLVIDO_404 if ("404" in msg or "not found" in msg) else _OLVIDO_503
    _caidos[modelo] = time.monotonic() + plazo


def _esta_caido(modelo: str) -> bool:
    hasta = _caidos.get(modelo)
    if hasta is None:
        return False
    if time.monotonic() >= hasta:
        _caidos.pop(modelo, None)
        return False
    return True


def _ordenar_por_salud(modelos: tuple[str, ...]) -> tuple[str, ...]:
    """Pone al final los modelos que fallaron hace poco, sin descartarlos.

    Reordenar en vez de filtrar es deliberado: si TODOS están marcados como
    caídos (un corte de red los marca todos de golpe), filtrar dejaría la cadena
    vacía y la función fallaría sin intentar nada. Así, en el peor caso, se
    prueban igual y solo se ha perdido el orden preferente.
    """
    sanos = [m for m in modelos if not _esta_caido(m)]
    tocados = [m for m in modelos if _esta_caido(m)]
    return tuple(sanos + tocados)

# Códigos que significan "este MODELO no sirve ahora; prueba con el siguiente".
# 503 = sobrecargado, 404 = no existe para esta clave, 500 = fallo interno.
_REINTENTAR_MODELO = ("503", "404", "500", "unavailable", "not found",
                      "overloaded", "high demand", "internal")


def _es_problema_de_modelo(error: object) -> bool:
    msg = str(error or "").lower()
    return any(h in msg for h in _REINTENTAR_MODELO)


def _clave_gemini() -> str:
    try:
        from config.api_pool import get_active_key
        clave = get_active_key("gemini")
        if clave:
            return clave
    except Exception:
        pass
    try:
        import json
        from config.paths import api_keys_path
        datos = json.loads(api_keys_path().read_text(encoding="utf-8"))
        return (datos.get("gemini_api_key") or "").strip()
    except Exception:
        return ""


def _num_de_config(clave_cfg: str, por_defecto: float) -> float:
    """Lee un número de la config sin poder fallar. Para los topes de tiempo."""
    try:
        from config.paths import read_config
        v = (read_config() or {}).get(clave_cfg)
        if v is not None:
            n = float(v)
            if n > 0:
                return n
    except Exception:
        pass
    return por_defecto


def _modelos_de_config(clave_cfg: str, por_defecto: tuple[str, ...]) -> tuple[str, ...]:
    """Permite fijar la cadena desde config, sin tocar código.

    En config/api_keys.json:
        "gemini_vision_models": ["gemini-3.5-flash", "gemini-3.1-flash-lite"]
    """
    try:
        from config.paths import read_config
        v = (read_config() or {}).get(clave_cfg)
        if isinstance(v, str):
            v = [x.strip() for x in v.split(",")]
        if isinstance(v, list):
            limpios = tuple(str(x).strip() for x in v if str(x).strip())
            if limpios:
                return limpios
    except Exception:
        pass
    return por_defecto


def generar(
    instruccion: str,
    imagen: bytes | None = None,
    mime: str = "image/jpeg",
    modelos: tuple[str, ...] | None = None,
    *,
    para_vision: bool | None = None,
) -> str:
    """Pide algo a Gemini y devuelve el texto. Lanza excepción si todo falla.

    Prueba cada modelo de la cadena; si uno está caído o no existe, pasa al
    siguiente. Si el fallo es de cuota o de clave inválida, rota a la siguiente
    clave del pool y vuelve a empezar la cadena.
    """
    from google import genai
    from google.genai import types

    if modelos is None:
        if para_vision is None:
            para_vision = imagen is not None
        modelos = _modelos_de_config(
            "gemini_vision_models" if para_vision else "gemini_text_models",
            MODELOS_VISION if para_vision else MODELOS_TEXTO,
        )
    # Los que acaban de fallar van al final: no se pierde una petición y su
    # espera en un modelo que se sabe caído.
    modelos = _ordenar_por_salud(modelos)

    try:
        from config.api_pool import key_count
        vueltas_clave = max(1, min(3, key_count("gemini")))
    except Exception:
        vueltas_clave = 1

    # ── Tope de tiempo, medido en una sesión real ────────────────────────────
    # Sin esto, una tanda de 503 se fue a 168 SEGUNDOS en una sola llamada a
    # screen_vision (el tope de la herramienta son 180: faltó poco para agotarlo).
    # El motivo es que el SDK REINTENTA cada 503 por su cuenta con espera
    # creciente, y eso se multiplica por cada modelo de la cadena. Desde fuera,
    # VIERNES se quedaba callado casi tres minutos mirando una captura.
    #
    # Se ponen dos frenos: uno por intento y otro para el conjunto. Rendirse a
    # los 60 s y decir "no pude" es infinitamente mejor que seguir esperando:
    # quien preguntó ya dejó de esperar hace rato.
    limite_intento_ms = int(_num_de_config("gemini_timeout_seg", 25.0) * 1000)
    limite_total = _num_de_config("gemini_limite_total_seg", 60.0)
    t_inicio = time.monotonic()

    partes = [types.Part(text=instruccion)]
    if imagen:
        partes.append(types.Part(
            inline_data=types.Blob(data=imagen, mime_type=mime)))
    contenido = [types.Content(parts=partes)]

    ultimo: Exception | None = None
    for vuelta in range(vueltas_clave):
        clave = _clave_gemini()
        if not clave:
            raise RuntimeError("no hay clave de Gemini configurada")
        # El timeout va en el cliente porque es lo que corta la espera DENTRO del
        # SDK; comprobar el reloj entre intentos no sirve si un solo intento se
        # queda colgado dos minutos.
        _http = None
        try:
            _http = types.HttpOptions(timeout=limite_intento_ms)
        except Exception:
            _http = None
        cliente = (genai.Client(api_key=clave, http_options=_http) if _http
                   else genai.Client(api_key=clave))

        for modelo in modelos:
            transcurrido = time.monotonic() - t_inicio
            if transcurrido >= limite_total:
                print(f"[GEMINI] {transcurrido:.0f}s probando modelos; me rindo "
                      f"en vez de seguir haciendo esperar.")
                ultimo = ultimo or TimeoutError(
                    f"Gemini no respondió en {limite_total:.0f}s")
                break
            try:
                resp = cliente.models.generate_content(
                    model=modelo, contents=contenido)
                texto = (resp.text or "").strip()
                try:
                    from core import uso_modelos
                    um = getattr(resp, "usage_metadata", None)
                    uso_modelos.registrar("gemini", modelo, "vision" if imagen else "texto",
                                          getattr(um, "prompt_token_count", 0) or 0,
                                          getattr(um, "candidates_token_count", 0) or 0)
                except Exception:
                    pass
                if texto:
                    # Respondió: si venía marcado como caído, se rehabilita ya.
                    _caidos.pop(modelo, None)
                    return texto
                ultimo = RuntimeError(f"{modelo} devolvió una respuesta vacía")
            except Exception as e:
                ultimo = e
                if _es_problema_de_modelo(e):
                    _marcar_caido(modelo, e)
                    print(f"[GEMINI] {modelo} no disponible ({getattr(e, 'code', '')}"
                          f"); probando el siguiente.")
                    continue
                # No es del modelo: puede ser de la clave (cuota, inválida).
                break

        # Se agotó la cadena con esta clave. Si el motivo es de clave, se rota.
        try:
            from config.api_pool import key_count, rotate_key, should_rotate
            if (should_rotate(ultimo) and key_count("gemini") > 1
                    and vuelta + 1 < vueltas_clave):
                rotate_key("gemini", str(ultimo)[:60])
                continue
        except Exception:
            pass
        break

    raise ultimo or RuntimeError("Gemini no devolvió nada")
