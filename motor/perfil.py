"""motor/perfil.py — «¿Quién es…?»: ficha de una persona famosa como página de periódico (misma plantilla que las noticias).

Fuentes públicas sin clave: Wikipedia (resumen, texto por secciones, imágenes del artículo) y Wikidata (nacimiento,
fallecimiento, nacionalidad, campo, premios, obras). Todo en ~1–2 s. La herramienta devuelve al modelo un resumen con los
datos para que responda en voz, y abre la página en pantalla.
"""
from __future__ import annotations

import json
import re
import threading
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Callable, Optional

_UA = {"User-Agent": "JARVIS-HRZ/4 (asistente personal; contacto local)"}
_MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
          "noviembre", "diciembre"]
_SECCIONES_FUERA = {"véase también", "referencias", "bibliografía", "enlaces externos", "notas", "fuentes",
                    "lecturas adicionales", "galería", "filmografía", "discografía", "obras", "premios y distinciones",
                    "see also", "references", "external links", "further reading", "notes", "bibliography"}
_IMG_FUERA = re.compile(r"(flag|bandera|escudo|coat_of_arms|signature|firma|logo|icon|commons|wiki|symbol|"
                        r"map|mapa|locator|seal|sello|\.svg|\.gif|\.tif)", re.I)

DECLARACION = {
    "name": "perfil_persona",
    "description": ("Ficha de una PERSONA conocida (científico, artista, deportista, político, figura histórica…). "
                    "Llámala SIEMPRE que pregunten «quién es/fue X», «háblame de X», «qué hizo X», antes de buscar en "
                    "internet: abre en pantalla su página tipo periódico (foto, datos, trayectoria) y te devuelve los "
                    "datos para responder. No la uses para personas privadas o del entorno del usuario."),
    "parameters": {"type": "OBJECT", "properties": {
        "nombre": {"type": "STRING", "description": "nombre de la persona, tal como se la conoce (p. ej. «Albert Einstein»)"},
    }, "required": ["nombre"]},
}


def _get(url: str, timeout: float = 8.0) -> Any:
    # Un reintento corto: Wikimedia limita ráfagas (429) y a veces responde vacío.
    for intento in range(2):
        try:
            req = urllib.request.Request(url, headers=_UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception:
            if intento:
                raise
            import time as _t
            _t.sleep(0.6)


def _api(lang: str, **params) -> dict:
    params.setdefault("format", "json")
    params.setdefault("formatversion", "2")
    return _get(f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode(params))


def _buscar_titulo(nombre: str) -> tuple[str, str]:
    """(idioma, título del artículo) para el nombre pedido. Primero español; si no hay, inglés."""
    for lang in ("es", "en"):
        try:
            r = _api(lang, action="query", list="search", srsearch=nombre, srlimit=1, srprop="")
            hits = (r.get("query") or {}).get("search") or []
            if hits:
                return lang, hits[0]["title"]
        except Exception:
            continue
    return "", ""


def _fecha(valor: dict) -> tuple[str, Optional[int]]:
    """Fecha de Wikidata → («14 de marzo de 1879», 1879)."""
    try:
        t = valor["time"]
        prec = int(valor.get("precision", 11))
        neg = t.startswith("-")
        y, m, d = t.lstrip("+-").split("T")[0].split("-")
        y, m, d = int(y), int(m), int(d)
        anio = -y if neg else y
        sufijo = " a. C." if neg else ""
        if prec >= 11 and m and d:
            return f"{d} de {_MESES[m - 1]} de {y}{sufijo}", anio
        if prec == 10 and m:
            return f"{_MESES[m - 1]} de {y}{sufijo}", anio
        return f"{y}{sufijo}", anio
    except Exception:
        return "", None


def _claims(entidad: dict, prop: str) -> list:
    return [c.get("mainsnak", {}).get("datavalue", {}).get("value")
            for c in (entidad.get("claims", {}).get(prop) or [])
            if c.get("mainsnak", {}).get("datavalue")]


def _etiquetas(ids: list[str]) -> dict:
    ids = [i for i in dict.fromkeys(ids) if i][:45]
    if not ids:
        return {}
    try:
        r = _get("https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode({
            "action": "wbgetentities", "ids": "|".join(ids), "props": "labels", "languages": "es|en", "format": "json"}))
        out = {}
        for q, e in (r.get("entities") or {}).items():
            lab = e.get("labels") or {}
            out[q] = (lab.get("es") or lab.get("en") or {}).get("value", "")
        return out
    except Exception:
        return {}


def _secciones(texto: str) -> list[tuple[str, str]]:
    """Texto plano de Wikipedia → [(título, primer párrafo útil)] por secciones y subsecciones."""
    partes = re.split(r"^(={2,6})\s*(.+?)\s*\1\s*$", texto, flags=re.M)
    out = []
    intro = partes[0].strip()
    if intro:
        out.append(("", intro))
    for i in range(1, len(partes) - 2, 3):
        titulo, cuerpo = partes[i + 1].strip(" ="), partes[i + 2].strip()
        titulo = re.sub(r"^\d{4}(?:[-–]\d{2,4})?\s*:\s*", "", titulo)       # «2008-09: Triplete…» → «Triplete…»
        titulo = titulo[:1].upper() + titulo[1:]
        if titulo.lower() in _SECCIONES_FUERA or not cuerpo:
            continue
        parrafos = [p.strip() for p in cuerpo.split("\n") if len(p.strip()) > 80]
        if parrafos:
            out.append((titulo, " ".join(parrafos[:3])))
    return out


def _primera_frase(t: str, maximo: int = 140) -> str:
    t = " ".join((t or "").split())
    m = re.match(r"(.{30,}?[.;])\s", t + " ")
    s = m.group(1) if m else t
    return s if len(s) <= maximo else s[: maximo - 1].rsplit(" ", 1)[0] + "…"


def _limpiar_parentesis(t: str) -> str:
    """Quita la pronunciación y fechas entre paréntesis del arranque de Wikipedia («(Ulm, 14 de marzo… – Princeton…)»)."""
    t = re.sub(r"\s*\([^()]{0,600}\)", "", t, count=1).strip()
    return re.sub(r"\s*\((?:pronunciación|pronunciado|AFI|IPA|en [a-zé]+:)[^()]*\)", "", t, flags=re.I).strip()


def _imagenes(lang: str, titulo: str, excluir: str) -> list[dict]:
    try:
        r = _api(lang, action="query", generator="images", titles=titulo, gimlimit="50",
                 prop="imageinfo", iiprop="url|mime|size", iiurlwidth="330")
    except Exception:
        return []
    out = []
    for p in (r.get("query") or {}).get("pages") or []:
        nombre = p.get("title", "")
        info = (p.get("imageinfo") or [{}])[0]
        if info.get("mime") not in ("image/jpeg", "image/png") or _IMG_FUERA.search(nombre):
            continue
        if info.get("width", 0) < 220 or info.get("height", 0) < 160:
            continue
        url = info.get("thumburl") or info.get("url")
        if not url or (excluir and excluir.split("/")[-1].split("px-")[-1] in url):
            continue
        out.append({"url": url, "nombre": re.sub(r"^(Archivo|File):|\.\w+$", "", nombre).replace("_", " ")})
    return out


def _foto_media(res: dict) -> str:
    """Miniatura de ~800 px del artículo (el original puede pesar varios MB y tardar en cargar)."""
    th = (res.get("thumbnail") or {}).get("source", "")
    if th and re.search(r"/\d+px-", th):
        # Wikimedia solo sirve anchos estándar (250, 330, 500, 960, 1280…): uno inventado da error.
        return re.sub(r"/\d+px-", "/960px-", th)
    return th or (res.get("originalimage") or {}).get("source", "")


def investigar(nombre: str) -> Optional[dict]:
    """Datos de la persona para la página. None si no hay artículo."""
    lang, titulo = _buscar_titulo(nombre)
    if not titulo:
        return None
    t_q = urllib.parse.quote(titulo.replace(" ", "_"))

    def _resumen():
        return _get(f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{t_q}")

    def _texto():
        r = _api(lang, action="query", prop="extracts", explaintext="1", exsectionformat="wiki", titles=titulo)
        return ((r.get("query") or {}).get("pages") or [{}])[0].get("extract", "")

    with ThreadPoolExecutor(max_workers=3) as ex:
        f_res, f_txt = ex.submit(_resumen), ex.submit(_texto)
        res = f_res.result()
        f_img = ex.submit(_imagenes, lang, titulo, ((res.get("originalimage") or {}).get("source") or ""))
        texto = f_txt.result()
        imgs = f_img.result()

    datos: dict[str, Any] = {
        "titulo": res.get("title") or titulo,
        "descripcion": res.get("description") or "",
        "resumen": res.get("extract") or "",
        "foto": _foto_media(res),
        "url": ((res.get("content_urls") or {}).get("desktop") or {}).get("page", ""),
        "secciones": _secciones(texto),
        "imagenes": imgs,
        "lang": lang,
        "humano": False,
    }
    q = res.get("wikibase_item")
    if q:
        try:
            ent = _get(f"https://www.wikidata.org/wiki/Special:EntityData/{q}.json")["entities"][q]
            ids = []
            v = lambda p: _claims(ent, p)
            nac, n_anio = _fecha(v("P569")[0]) if v("P569") else ("", None)
            fal, f_anio = _fecha(v("P570")[0]) if v("P570") else ("", None)
            refs = {p: [x.get("id") for x in v(p) if isinstance(x, dict) and x.get("id")]
                    for p in ("P19", "P20", "P27", "P101", "P106", "P166", "P800", "P31")}
            for lst in refs.values():
                ids.extend(lst[:4])
            lab = _etiquetas(ids)
            nombres = lambda p, n: [lab.get(i, "") for i in refs[p][:n] if lab.get(i)]
            datos.update({
                "humano": "Q5" in refs["P31"],
                "nacimiento": nac, "anio_nac": n_anio,
                "lugar_nac": ", ".join(nombres("P19", 1)),
                "fallecimiento": fal, "anio_fal": f_anio,
                "lugar_fal": ", ".join(nombres("P20", 1)),
                "nacionalidad": ", ".join(nombres("P27", 2)),
                "campo": ", ".join(nombres("P101", 2)) or ", ".join(nombres("P106", 2)),
                "ocupacion": ", ".join(nombres("P106", 2)),
                "premios": ", ".join(nombres("P166", 2)),
                "obras": ", ".join(nombres("P800", 3)),
            })
            if not datos["foto"] and v("P18"):
                archivo = urllib.parse.quote(str(v("P18")[0]).replace(" ", "_"))
                datos["foto"] = f"https://commons.wikimedia.org/wiki/Special:FilePath/{archivo}?width=900"
        except Exception:
            pass
    return datos


def _hoy() -> str:
    d = datetime.now()
    dias = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
    return f"{dias[d.weekday()].capitalize()} {d.day} de {_MESES[d.month - 1]} de {d.year}"


def pagina(d: dict, edicion: int) -> dict:
    """Datos → modelo de página (la misma plantilla que el periódico de noticias)."""
    nombre = d["titulo"]
    vivo = not d.get("fallecimiento")
    if d.get("humano"):
        titular = f"¿Quién {'es' if vivo else 'fue'} {nombre}?"
    else:
        titular = f"¿Qué es {nombre}?"
    anios = ""
    if d.get("anio_nac"):
        anios = f"{d['anio_nac']}–{d['anio_fal']}" if d.get("anio_fal") else f"n. {d['anio_nac']}"
    desc = (d.get("descripcion") or d.get("ocupacion") or "").strip()
    subtitulo = (desc[:1].upper() + desc[1:]) if desc else _primera_frase(d.get("resumen", ""), 90)
    if anios and d.get("humano") and anios not in subtitulo:   # Wikipedia a veces ya trae los años en la descripción
        subtitulo += f" ({anios})"

    secs = d.get("secciones") or []
    intro = _limpiar_parentesis(secs[0][1]) if secs and not secs[0][0] else _limpiar_parentesis(d.get("resumen", ""))
    resto = [s for s in secs if s[0]]
    entradilla = _primera_frase(_limpiar_parentesis(d.get("resumen", "")) or intro, 190)
    lugar = (d.get("lugar_nac") or "").split(",")[0].upper()
    fecha_corta = (d.get("nacimiento") or "").rsplit(" de ", 1)[0] if d.get("nacimiento") else ""
    linea_fecha = f"{lugar}, {fecha_corta} —" if lugar and fecha_corta else (f"{lugar} —" if lugar else "")
    cuerpo = [intro] + [s[1] for s in resto[:2]]

    filas = [["Nombre", nombre]]
    if d.get("nacimiento"):
        filas.append(["Nacimiento", d["nacimiento"] + (f", {d['lugar_nac']}" if d.get("lugar_nac") else "")])
    if d.get("fallecimiento"):
        filas.append(["Fallecimiento", d["fallecimiento"] + (f", {d['lugar_fal']}" if d.get("lugar_fal") else "")])
    for k, etq in (("nacionalidad", "Nacionalidad"), ("campo", "Campo"), ("premios", "Premios"), ("obras", "Conocido por")):
        if d.get(k):
            filas.append([etq, d[k]])
    area = (d.get("campo") or d.get("ocupacion") or "Biografía").split(",")[0]

    # Columna derecha: secciones a partir de la 3.ª (las dos primeras van en el cuerpo).
    der = [{"titulo": t, "texto": x} for t, x in resto[2:5]] or [{"titulo": t, "texto": x} for t, x in resto[:2]]
    # Pie: tres secciones más con imágenes del artículo.
    imgs = d.get("imagenes") or []
    candidatas = resto[5:] if len(resto) > 7 else resto[-3:]
    pie = []
    for k in range(3):
        t, x = candidatas[k] if k < len(candidatas) else ((resto[k][0], resto[k][1]) if k < len(resto) else ("", ""))
        if not t:
            continue
        pie.append({"titulo": t, "texto": _primera_frase(x, 120), "imagen": imgs[k]["url"] if k < len(imgs) else "",
                    "pagina": f"PÁGINA {4 + 2 * k}", "url": d.get("url", "")})

    return {
        "tipo": "perfil", "edicion": edicion,
        "caja_izq": ["Información", "que conecta", "un mundo", "en constante", "cambio"],
        "caja_der": {"titulo": "Edición global", "lineas": ["Ciencia", "Tecnología", "Cultura", "Actualidad", "y más"]},
        "lema": "El periódico global para una sociedad más informada",
        "vol": f"VOL. CXXVIII … N.º {28000 + edicion:,}".replace(",", "."),
        "fecha": _hoy(), "edicion_txt": "Edición internacional",
        "titular": titular, "subtitulo": subtitulo,
        "entradilla": entradilla, "linea_fecha": linea_fecha, "cuerpo": cuerpo,
        "foto": {"url": d.get("foto", ""), "pie": f"{nombre}{f' ({anios})' if anios else ''}" + (f", {desc}." if desc else "."),
                 "retrato": bool(d.get("humano"))},
        "ficha": {"titulo": f"Perfil | {area}", "filas": filas[:7]},
        "secciones": der,
        "pie": pie,
        "url": d.get("url", ""),
        "fuente": "Wikipedia · Wikidata",
    }


def texto_para_modelo(d: dict) -> str:
    partes = [f"{d['titulo']}: {d.get('descripcion', '')}".strip(": ")]
    for k, etq in (("nacimiento", "Nació"), ("lugar_nac", "en"), ("fallecimiento", "Murió"), ("nacionalidad", "Nacionalidad"),
                   ("campo", "Campo"), ("premios", "Premios"), ("obras", "Conocido por")):
        if d.get(k):
            partes.append(f"{etq}: {d[k]}")
    partes.append("Resumen: " + _limpiar_parentesis(d.get("resumen", ""))[:900])
    return "\n".join(partes)


class Perfiles:
    """La herramienta: investiga, abre la página y devuelve el texto al modelo."""

    def __init__(self, eval_js: Callable[[str], None], log: Callable[[str], None] = print,
                 tarjeta: Optional[Callable[[str, dict], bool]] = None):
        self._eval_js, self._log = eval_js, log
        self._tarjeta = tarjeta              # (clase, datos) -> True si el teléfono es el que se está usando
        self._n = 0
        self._lock = threading.Lock()

    def herramienta(self, args: dict) -> str:
        nombre = str((args or {}).get("nombre") or "").strip()
        if not nombre:
            return "[ERROR] Falta `nombre`."
        try:
            d = investigar(nombre)
        except Exception as e:
            return f"[ERROR] No pude consultar Wikipedia: {type(e).__name__}: {e}"
        if not d:
            return f"No encontré un artículo sobre «{nombre}». Responde con lo que sepas o búscalo en internet."
        with self._lock:
            self._n += 1
            n = self._n
        mostrado = False
        try:
            p = pagina(d, n)
            # En el teléfono si es el que se está usando ahora; si no, la página del PC.
            if not (self._tarjeta is not None and self._tarjeta("perfil", p)):
                self._eval_js(f"if(window._periodicoAbrir) window._periodicoAbrir({json.dumps(p, ensure_ascii=False)});")
            mostrado = True
        except Exception as e:
            self._log(f"[PERFIL] no pude mostrar la página: {e}")
        return texto_para_modelo(d) + (
            "\n\n(Instrucción: " + ("La pantalla muestra ahora su página tipo periódico. " if mostrado else "")
            + "Cuéntale al usuario quién es en 3 o 4 frases naturales, con lo más relevante. No leas listas ni fechas sueltas.)")
