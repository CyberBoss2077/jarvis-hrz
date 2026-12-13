"""noticias.py — Obtiene noticias recientes por país y categoría desde Google News RSS.

Categorías soportadas: general, deportes, finanzas, tecnologia.
Se usa el código ISO alpha-2 del país (el mismo que entrega el mapa: CO, US, FR...).
Incluye carga lazy de imágenes og:image desde los artículos reales.
"""
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
import re
import json
import threading
from concurrent.futures import ThreadPoolExecutor

# Caché de imágenes ya resueltas: {link_google_news: url_imagen}. Resolver una
# imagen cuesta ~1.5s en 2 peticiones HTTP, así que no se repite el trabajo.
_IMG_CACHE = {}
_img_lock = threading.Lock()

# Mapeo de nuestras categorías a los "topics" de Google News
_TOPICS = {
    "deportes": "SPORTS",
    "finanzas": "BUSINESS",
    "tecnologia": "TECHNOLOGY",
    "general": None,  # portada / titulares principales
}

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

_OG_RE = re.compile(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', re.IGNORECASE)
_OG_RE2 = re.compile(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']', re.IGNORECASE)


# Idioma (hl) y ceid por país, para que Google News devuelva la EDICIÓN LOCAL de
# cada país en su idioma. Sin esto, todos los países salían en es-419 y devolvían
# noticias mezcladas o genéricas en vez de las locales.
_COUNTRY_LANG = {
    "US": "en-US", "GB": "en-GB", "CA": "en-CA", "AU": "en-AU", "IE": "en-IE",
    "NZ": "en-NZ", "IN": "en-IN", "ZA": "en-ZA",
    "CO": "es-419", "MX": "es-419", "AR": "es-419", "CL": "es-419", "PE": "es-419",
    "VE": "es-419", "EC": "es-419", "BO": "es-419", "PY": "es-419", "UY": "es-419",
    "CR": "es-419", "PA": "es-419", "GT": "es-419", "HN": "es-419", "NI": "es-419",
    "SV": "es-419", "DO": "es-419", "PR": "es-419", "CU": "es-419",
    "ES": "es-ES",
    "BR": "pt-BR", "PT": "pt-PT",
    "FR": "fr-FR", "BE": "fr-BE", "CH": "de-CH",
    "DE": "de-DE", "AT": "de-AT",
    "IT": "it-IT",
    "NL": "nl-NL", "RU": "ru-RU", "JP": "ja-JP", "KR": "ko-KR",
    "CN": "zh-CN", "TW": "zh-TW", "HK": "zh-HK",
    "SA": "ar-SA", "AE": "ar-AE", "EG": "ar-EG",
    "TR": "tr-TR", "PL": "pl-PL", "SE": "sv-SE", "NO": "no-NO", "DK": "da-DK",
    "FI": "fi-FI", "GR": "el-GR", "IL": "he-IL", "TH": "th-TH", "ID": "id-ID",
    "VN": "vi-VN", "PH": "en-PH", "MY": "ms-MY", "UA": "uk-UA", "CZ": "cs-CZ",
    "RO": "ro-RO", "HU": "hu-HU",
}


def _build_url(country_code: str, category: str) -> str:
    cc = (country_code or "US").upper()
    topic = _TOPICS.get((category or "general").lower())
    # Usar el idioma local del país para obtener SUS noticias, no genéricas.
    hl = _COUNTRY_LANG.get(cc, "en-US")
    lang = f"hl={hl}&gl={cc}&ceid={cc}:{hl.split('-')[0]}"
    if topic:
        return f"https://news.google.com/rss/headlines/section/topic/{topic}?{lang}"
    return f"https://news.google.com/rss?{lang}"


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _decode_google_news_url(article_url: str) -> str | None:
    """Decodifica una URL de Google News para obtener la URL real del artículo."""
    try:
        m = re.search(r"/articles/([^?/]+)", article_url)
        if not m:
            return None
        art_id = m.group(1)
        req = urllib.request.Request(article_url, headers={"User-Agent": _UA})
        html = urllib.request.urlopen(req, timeout=6).read().decode("utf-8", "replace")
        sig = re.search(r'data-n-a-sg="([^"]+)"', html)
        ts = re.search(r'data-n-a-ts="([^"]+)"', html)
        if not (sig and ts):
            return None
        sig_val, ts_val = sig.group(1), ts.group(1)
        payload = [
            "Fbv4je",
            json.dumps(["garturlreq", [["X", "X", ["X", "X"], None, None, 1, 1,
                "US:en", None, 1, None, None, None, None, None, 0, 1],
                "X", "X", 1, [1, 1, 1], 1, 1, None, 0, 0, None, 0],
                art_id, int(ts_val), sig_val]),
        ]
        body = "f.req=" + urllib.parse.quote(json.dumps([[payload]]))
        req2 = urllib.request.Request(
            "https://news.google.com/_/DotsSplashUi/data/batchexecute",
            data=body.encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                     "User-Agent": _UA})
        resp = urllib.request.urlopen(req2, timeout=6).read().decode("utf-8", "replace")
        if "garturlres" in resp:
            m2 = re.search(r'(https?://[^"\\]+)', resp.split("garturlres")[1])
            if m2:
                return m2.group(1)
    except Exception:
        pass
    return None


def _meta_og(html: str, prop: str) -> str:
    """Valor de <meta property|name="prop" content="..."> (en cualquier orden de atributos)."""
    p = re.escape(prop)
    for patron in (rf'<meta[^>]+(?:property|name)=["\']{p}["\'][^>]+content=["\']([^"\']*)["\']',
                   rf'<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:property|name)=["\']{p}["\']'):
        m = re.search(patron, html, re.IGNORECASE)
        if m and m.group(1).strip():
            import html as _html
            return _html.unescape(m.group(1)).strip()
    return ""


def fetch_og_meta(google_link: str) -> dict:
    """Imagen, entradilla y URL real de un artículo de Google News: {image, description, url}.

    Cada llamada cuesta 2 peticiones HTTP (resolver la URL real de Google News y
    leer el <head> del artículo), unos 1.5s. Por eso se cachea el resultado: al
    volver a una noticia ya vista, aparece al instante. El periódico usa la
    entradilla (og:description) para las columnas: el RSS no trae resumen.
    """
    vacio = {"image": "", "description": "", "url": ""}
    if not google_link:
        return vacio
    with _img_lock:
        if google_link in _IMG_CACHE:
            return dict(_IMG_CACHE[google_link])
    meta = dict(vacio)
    try:
        real_url = _decode_google_news_url(google_link)
        if real_url:
            meta["url"] = real_url
            req = urllib.request.Request(real_url, headers={"User-Agent": _UA})
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = resp.read(80000).decode("utf-8", "replace")
            m = _OG_RE.search(data) or _OG_RE2.search(data)
            if m:
                meta["image"] = m.group(1)
            desc = _meta_og(data, "og:description") or _meta_og(data, "description")
            meta["description"] = " ".join(desc.split())[:600]
    except Exception:
        pass
    with _img_lock:
        # Guardar también los fallos: evita reintentar en vano un medio que no
        # expone og:image y que volvería a costar segundos.
        if len(_IMG_CACHE) > 400:
            _IMG_CACHE.clear()
        _IMG_CACHE[google_link] = meta
    return dict(meta)


def fetch_og_image(google_link: str) -> str:
    """Solo la imagen og:image (compatibilidad)."""
    return fetch_og_meta(google_link).get("image", "")


def precargar_imagenes(country_code: str = "", categorias=None, limit: int = 8) -> int:
    """Precalienta la caché de imágenes al arrancar VIERNES.

    Resolver una imagen cuesta ~1.5s, así que al pedir noticias por voz las
    primeras tardaban en aparecer. Haciendo este trabajo por adelantado y en
    segundo plano, cuando el usuario pide noticias las imágenes ya están listas
    y salen al instante.

    Devuelve cuántas imágenes quedaron en caché.
    """
    if not country_code:
        try:
            from actions.geolocation import get_user_country
            country_code = get_user_country().get("code") or "US"
        except Exception:
            country_code = "US"

    cats = list(categorias) if categorias else ["general"]

    # Traer los RSS de todas las categorías en paralelo, y luego resolver todas
    # las imágenes en un único lote. Hacerlo categoría por categoría tardaba el
    # doble sin motivo, porque cada lote esperaba a que terminase el anterior.
    enlaces = []
    try:
        with ThreadPoolExecutor(max_workers=min(4, len(cats))) as ex:
            for items in ex.map(
                lambda c: _obtener_seguro(country_code, c, limit), cats
            ):
                enlaces.extend(it["link"] for it in items)
    except Exception:
        for c in cats:
            enlaces.extend(it["link"] for it in _obtener_seguro(country_code, c, limit))

    if not enlaces:
        return 0
    try:
        imgs = fetch_og_images(enlaces)
    except Exception:
        return 0
    return sum(1 for v in imgs.values() if v)


def _obtener_seguro(cc: str, categoria: str, limit: int) -> list:
    """obtener_noticias que nunca lanza: para usar dentro de la precarga."""
    try:
        return obtener_noticias(cc, categoria, limit)
    except Exception:
        return []


def fetch_og_images(links: list) -> dict:
    """Resuelve varias imágenes EN PARALELO. Devuelve {link: url_imagen}.

    Es la clave del rendimiento del panel: en serie, 8 imágenes tardaban unos
    12s (se cargaban de una en una); en paralelo bajan a ~2s.
    """
    links = [l for l in (links or []) if l]
    if not links:
        return {}

    return {l: m.get("image", "") for l, m in fetch_og_metas(links).items()}


def fetch_og_metas(links: list) -> dict:
    """Como fetch_og_meta, para varias EN PARALELO. Devuelve {link: {image, description, url}}."""
    links = [l for l in (links or []) if l]
    pendientes = []
    resultado = {}
    with _img_lock:
        for l in links:
            if l in _IMG_CACHE:
                resultado[l] = dict(_IMG_CACHE[l])
            else:
                pendientes.append(l)
    if pendientes:
        try:
            with ThreadPoolExecutor(max_workers=min(12, len(pendientes))) as ex:
                for link, meta in zip(pendientes, ex.map(fetch_og_meta, pendientes)):
                    resultado[link] = meta
        except Exception:
            for link in pendientes:
                resultado.setdefault(link, {"image": "", "description": "", "url": ""})
    return resultado


def _traducir_a_es(textos: list, src_lang: str) -> list:
    """Traduce una lista de títulos al español usando el endpoint gratuito de Google
    Translate. Si el idioma origen ya es español o falla, devuelve los originales."""
    if not textos:
        return textos
    if src_lang.startswith("es"):
        return textos  # ya está en español
    resultado = list(textos)
    # Traducir en lotes usando '\n' como separador para minimizar llamadas.
    joined = "\n".join(textos)
    try:
        params = urllib.parse.urlencode({
            "client": "gtx",
            "sl": src_lang.split("-")[0],  # idioma origen (auto si vacío)
            "tl": "es",
            "dt": "t",
            "q": joined,
        })
        url = f"https://translate.googleapis.com/translate_a/single?{params}"
        req = urllib.request.Request(url, headers={"User-Agent": _UA})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        # data[0] es una lista de segmentos traducidos; los unimos y volvemos a separar.
        traducido = "".join(seg[0] for seg in data[0] if seg and seg[0])
        partes = traducido.split("\n")
        if len(partes) == len(textos):
            resultado = [p.strip() for p in partes]
    except Exception:
        pass
    return resultado


def obtener_noticias(country_code: str, category: str = "general", limit: int = 15) -> list:
    """Devuelve una lista de noticias [{title, link, source, date}] del país y categoría.

    Las noticias son de la EDICIÓN LOCAL del país, pero los títulos se traducen al
    español para que siempre sean legibles (aunque la fuente sea en otro idioma).
    """
    cc = (country_code or "US").upper()
    src_lang = _COUNTRY_LANG.get(cc, "en-US")
    url = _build_url(country_code, category)
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=12) as resp:
        data = resp.read()

    root = ET.fromstring(data)
    items = []
    for item in root.iter("item"):
        title = ""
        link = ""
        date = ""
        source = ""
        source_url = ""
        for child in item:
            tag = _strip_ns(child.tag)
            if tag == "title":
                title = (child.text or "").strip()
            elif tag == "link":
                link = (child.text or "").strip()
            elif tag == "pubDate":
                date = (child.text or "").strip()
            elif tag == "source":
                source = (child.text or "").strip()
                # El RSS ya incluye el sitio del medio: lo aprovechamos para
                # mostrar su favicon al instante, sin ninguna petición extra.
                source_url = (child.get("url") or "").strip()

        # Google News suele formatear el título como "Titular - Fuente"
        if not source and " - " in title:
            partes = title.rsplit(" - ", 1)
            if len(partes) == 2:
                title, source = partes[0].strip(), partes[1].strip()
        elif source and title.endswith(f" - {source}"):
            title = title[: -(len(source) + 3)].strip()
        # Algunos medios repiten su nombre con otra barra: «Titular | El Colombiano».
        if source:
            for sep in (" | ", " – ", " — ", " - "):
                if title.lower().endswith((sep + source).lower()):
                    title = title[: -(len(sep) + len(source))].strip()

        if title and link:
            dominio = ""
            if source_url:
                try:
                    dominio = urllib.parse.urlparse(source_url).netloc
                except Exception:
                    dominio = ""
            items.append({
                "title": title,
                "link": link,
                "source": source,
                "source_url": source_url,
                "domain": dominio,
                # Favicon del medio: lo resuelve el navegador al instante, así la
                # tarjeta nunca se ve vacía mientras llega la imagen real.
                "favicon": (
                    f"https://www.google.com/s2/favicons?sz=64&domain={dominio}"
                    if dominio else ""
                ),
                "date": date,
            })
        if len(items) >= limit:
            break

    # Traducir los títulos al español si el país no es hispanohablante.
    if items and not src_lang.startswith("es"):
        titulos = [it["title"] for it in items]
        traducidos = _traducir_a_es(titulos, src_lang)
        for it, tr in zip(items, traducidos):
            if tr:
                it["title"] = tr

    return items


# ---------------------------------------------------------------------------
# Acción para VIERNES (voz/chat)
# ---------------------------------------------------------------------------
# El panel del mapa ya usaba obtener_noticias(), pero VIERNES no tenía forma de
# consultarlas al hablar: no existía una herramienta registrada, así que al pedir
# "noticias" el modelo respondía de memoria. Esto lo conecta usando el PAÍS del
# usuario, detectado por su ubicación real.

# Palabras clave -> categoría, para entender "noticias de deportes", "cómo va la
# bolsa", "novedades de tecnología", etc.
_CAT_KEYWORDS = {
    "deportes": (
        "deporte", "deportiva", "deportivas", "futbol", "fútbol", "balompié",
        "liga", "partido", "partidos", "gol", "goles", "nba", "tenis",
        "ciclismo", "beisbol", "béisbol", "basquet", "básquet", "baloncesto",
        "mundial", "champions", "seleccion", "selección", "olimpic",
    ),
    "finanzas": (
        "finanza", "financiera", "financieras", "economia", "economía",
        "economica", "económica", "bolsa", "mercado", "mercados", "dolar",
        "dólar", "euro", "peso", "inflacion", "inflación", "negocio",
        "negocios", "empresa", "empresas", "cripto", "bitcoin", "acciones",
        "banco", "bancos", "tasa", "tasas",
    ),
    "tecnologia": (
        "tecnologia", "tecnología", "tecnologica", "tecnológica", "tech",
        "informatica", "informática", "software", "hardware", "gadget",
        "inteligencia artificial", " ia ", "android", "iphone", "apple",
        "google", "microsoft", "videojuego", "videojuegos", "startup",
        "internet", "ciberseguridad",
    ),
}

_CATEGORIA_LABEL = {
    "general": "titulares",
    "deportes": "deportes",
    "finanzas": "economía y finanzas",
    "tecnologia": "tecnología",
}


def detectar_categoria(texto: str) -> str:
    """Deduce la categoría de noticias a partir de lo que dijo el usuario."""
    t = f" {(texto or '').lower()} "
    for cat, claves in _CAT_KEYWORDS.items():
        for k in claves:
            if k in t:
                return cat
    return "general"


def _pais_del_usuario() -> tuple:
    """(codigo_iso, nombre_pais, ciudad) según la ubicación real del usuario."""
    try:
        from actions.geolocation import get_user_country
        info = get_user_country()
        return info.get("code") or "US", info.get("name") or "", info.get("city") or ""
    except Exception:
        return "US", "", ""


def noticias_action(parameters: dict, player=None) -> str:
    """Devuelve las noticias actuales del país del usuario, listas para leer.

    parameters:
      category  -> general | deportes | finanzas | tecnologia (opcional)
      query     -> texto original del usuario, para deducir la categoría (opcional)
      country   -> país o código ISO, si el usuario pide otro país (opcional)
      limit     -> cuántas noticias devolver (por defecto 6)
    """
    parameters = parameters or {}

    # Categoría: explícita o deducida de lo que dijo el usuario.
    categoria = str(parameters.get("category") or "").strip().lower()
    if categoria not in _TOPICS:
        categoria = detectar_categoria(parameters.get("query") or "")

    # País: el que pidió el usuario, o el suyo según su ubicación.
    pedido = str(parameters.get("country") or "").strip()
    ciudad = ""
    if pedido:
        try:
            from actions.geolocation import country_code_from_name, country_name_from_code
            cc = country_code_from_name(pedido) or (pedido.upper() if len(pedido) == 2 else "")
            nombre = country_name_from_code(cc) if cc else pedido
        except Exception:
            cc, nombre = (pedido.upper() if len(pedido) == 2 else ""), pedido
        if not cc:
            cc, nombre, ciudad = _pais_del_usuario()
    else:
        cc, nombre, ciudad = _pais_del_usuario()

    try:
        limit = int(parameters.get("limit") or 6)
    except (TypeError, ValueError):
        limit = 6
    limit = max(1, min(limit, 8))

    try:
        # El periódico necesita portada + 4 secundarias aunque VIERNES lea menos.
        items = obtener_noticias(cc, categoria, max(limit, 8))
    except Exception as e:
        return (
            f"No pude consultar las noticias en este momento ({e}). "
            "Puede ser un problema de conexión; inténtalo de nuevo en un momento."
        )

    if not items:
        return (
            f"No encontré noticias de {_CATEGORIA_LABEL.get(categoria, categoria)} "
            f"para {nombre or cc} en este momento."
        )

    lugar = nombre or cc
    etiqueta = _CATEGORIA_LABEL.get(categoria, categoria)
    lineas = [f"Titulares de {etiqueta} en {lugar}:"]

    for i, it in enumerate(items[:3], 1):
        fuente = f" ({it['source']})" if it.get("source") else ""
        lineas.append(f"{i}. {it['title']}{fuente}")

    # La edición del día en pantalla, como un periódico.
    mostrado = publicar_periodico(player, items, cc, lugar, categoria)

    return "\n".join(lineas) + (
        "\n\n(Instrucción: "
        + ("En un par de segundos la pantalla muestra la edición del día en forma de periódico. " if mostrado else "")
        + "Lee estos 3 titulares al usuario de forma clara y directa en 2 o 3 frases. No leas números de lista ni URLs.)"
    )


# ---------------------------------------------------------------------------
# Periódico en pantalla
# ---------------------------------------------------------------------------
_edicion_n = 0
_edicion_lock = threading.Lock()

_CATEGORIA_SECCION = {
    "general": "Portada", "deportes": "Deportes", "finanzas": "Economía", "tecnologia": "Tecnología",
}


_MESES_ES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
             "noviembre", "diciembre"]


def _hoy_largo() -> str:
    from datetime import datetime
    d = datetime.now()
    dias = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]
    return f"{dias[d.weekday()]} {d.day} de {_MESES_ES[d.month - 1]} de {d.year}"


def _hace(fecha: str) -> str:
    try:
        from email.utils import parsedate_to_datetime
        from datetime import datetime, timezone
        dt = parsedate_to_datetime(fecha)
        m = int((datetime.now(timezone.utc) - dt).total_seconds() // 60)
        if m < 60:
            return f"hace {max(m, 1)} min"
        h = m // 60
        return f"hace {h} h" if h < 24 else f"hace {h // 24} d"
    except Exception:
        return ""


def _frase(t: str, maximo: int = 150) -> str:
    t = " ".join((t or "").split())
    m = re.match(r"(.{30,}?[.;:])\s", t + " ")
    s = m.group(1) if m else t
    return s if len(s) <= maximo else s[: maximo - 1].rsplit(" ", 1)[0] + "…"


def pagina_noticias(notas: list, metas: dict, lugar: str, categoria: str, edicion: int) -> dict:
    """Edición del día con la MISMA plantilla que las fichas de personas.

    Portada = la primera noticia que tenga foto (y, si se puede, entradilla): así
    todas las ediciones salen con el mismo formato, foto grande al centro.
    """
    def meta(n):
        return metas.get(n["link"]) or {}

    con_foto = [n for n in notas if meta(n).get("image")]
    lead = next((n for n in con_foto if meta(n).get("description")), con_foto[0] if con_foto else notas[0])
    resto = [n for n in notas if n is not lead]

    def nota(n, corto=0):
        m = meta(n)
        texto = m.get("description") or ""
        return {"titulo": n["title"], "texto": _frase(texto, corto) if corto else texto,
                "medio": n.get("source", ""), "hace": _hace(n.get("date", "")),
                "url": m.get("url") or n["link"], "imagen": m.get("image", "")}

    lm = meta(lead)
    seccion = _CATEGORIA_SECCION.get(categoria, "Portada")
    desc = lm.get("description") or ""
    filas = [["Medio", lead.get("source", "")], ["Publicado", _hace(lead.get("date", "")) or "hoy"],
             ["Edición", lugar], ["Sección", seccion], ["En esta edición", f"{len(notas)} noticias"]]
    # Pie: tres notas con foto si las hay (se prefieren las que traen imagen).
    pie_src = sorted(resto[3:], key=lambda n: 0 if meta(n).get("image") else 1)[:3]
    medio_resto = [n for n in resto[3:] if n not in pie_src]
    return {
        "tipo": "noticias", "edicion": edicion,
        "caja_izq": ["Información", "que conecta", "un mundo", "en constante", "cambio"],
        "caja_der": {"titulo": f"Edición {seccion.lower()}",
                     "lineas": ["Actualidad", "Economía", "Deportes", "Tecnología", "y más"]},
        "lema": f"El periódico de {lugar} para una sociedad más informada",
        "vol": f"VOL. CXXVIII … N.º {28000 + edicion:,}".replace(",", "."),
        "fecha": _hoy_largo(), "edicion_txt": f"Edición {lugar}",
        "titular": lead["title"],
        "subtitulo": _frase(desc, 110) if desc else (lead.get("source", "") + " · " + (_hace(lead.get("date", "")) or "hoy")),
        "entradilla": desc or lead["title"],
        "linea_fecha": f"{lugar.upper()}, {_hoy_largo().split(' ', 1)[1].rsplit(' de ', 1)[0]} —",
        "cuerpo": [nota(n, 220) for n in resto[:2]],
        "foto": {"url": lm.get("image", ""), "pie": f"{lead.get('source', '')} · {_hace(lead.get('date', '')) or 'hoy'}",
                 "retrato": False},
        "ficha": {"titulo": f"Resumen | {seccion}", "filas": filas},
        "secciones": [nota(n, 260) for n in resto[2:3] + medio_resto[:1]],
        "pie": [{**nota(n, 110), "pagina": f"PÁGINA {4 + 2 * k}"} for k, n in enumerate(pie_src)],
        "url": lm.get("url") or lead["link"],
        "fuente": f"Google News · edición local de {lugar}",
        # Todas las notas en orden (la portada primero): las usan el diseño «Diario» del PC y la tarjeta del teléfono.
        "seccion": seccion, "lugar": lugar,
        "notas": [nota(lead)] + [nota(n, 240) for n in resto],
    }


def publicar_periodico(player, items: list, cc: str, lugar: str, categoria: str) -> bool:
    """Prepara la edición (fotos + entradillas, ~2 s) en segundo plano y la abre COMPLETA.

    La herramienta responde al instante; VIERNES empieza a hablar y el periódico
    aparece entero en cuanto está listo, siempre con la misma maquetación.
    """
    global _edicion_n
    if player is None or not hasattr(player, "_eval_js") or not items:
        return False
    with _edicion_lock:
        _edicion_n += 1
        edicion = _edicion_n
    notas = [dict(it) for it in items[:8]]

    def _preparar():
        try:
            metas = fetch_og_metas([n["link"] for n in notas])
            src = _COUNTRY_LANG.get((cc or "US").upper(), "en-US")
            if not src.startswith("es"):
                con = [n["link"] for n in notas if (metas.get(n["link"]) or {}).get("description")]
                trad = _traducir_a_es([metas[l]["description"] for l in con], src)
                for l, t in zip(con, trad):
                    if t:
                        metas[l] = {**metas[l], "description": t}
            pagina = pagina_noticias(notas, metas, lugar, categoria, edicion)
            # En el teléfono si es el que se está usando; si no, el periódico del PC.
            tarjeta = getattr(player, "tarjeta", None)
            if callable(tarjeta) and tarjeta("noticias", pagina):
                return
            player._eval_js("if(window._periodicoAbrir) window._periodicoAbrir("
                            + json.dumps(pagina, ensure_ascii=False) + ");")
        except Exception as e:
            print(f"[NOTICIAS] no pude preparar el periódico: {e}")

    threading.Thread(target=_preparar, name="periodico", daemon=True).start()
    return True
