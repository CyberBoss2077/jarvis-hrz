// ============================================================================
// PERIÓDICO DE VIERNES — una sola plantilla para noticias y para «¿quién es…?»
// ----------------------------------------------------------------------------
// Python arma la página completa (motor/perfil.py y actions/noticias.py) y llama a
//   window._periodicoAbrir(pagina)
// pagina = {tipo, edicion, caja_izq[], caja_der{titulo, lineas[]}, lema, vol, fecha, edicion_txt,
//           titular, subtitulo, entradilla, linea_fecha, cuerpo[str | {titulo, texto, url}],
//           foto{url, pie, retrato}, ficha{titulo, filas[[etq, valor]]},
//           secciones[{titulo, texto, url}], pie[{titulo, texto, imagen, pagina, url}], url, fuente}
// La página tiene un tamaño FIJO (como un periódico impreso) y se escala para
// caber en pantalla sin scroll. Se cierra sola cuando VIERNES termina de hablar
// (window._periodicoEstado recibe el estado de la esfera), con la X, Esc o un clic fuera.
// ============================================================================
(function () {
  'use strict';

  const ANCHO = 820, ALTO = 1180;      // tamaño de diseño de la página
  const ALTO_PANTALLA = 0.9;           // ocupa como mucho el 90 % del alto: se ve grande sin taparlo todo
  const CIERRE_MS = 2000;              // margen tras callar (cubre las pausas entre frases)
  const SIN_HABLA_MS = 15000;          // se abrió con VIERNES ya callado: se ve un rato y se cierra
  const MIN_VISIBLE_MS = 8000;         // nunca desaparece antes de esto
  const MAX_MS = 120000;               // tope absoluto, pase lo que pase

  let _ed = null;                      // edición abierta
  let _estado = '';                    // último estado de la esfera (SPEAKING, LISTENING…)
  let _focoPrevio = null;
  const _recortes = new Set();         // ediciones que ya dejaron su recorte en el chat

  function el(tag, cls, txt) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (txt != null) e.textContent = txt;
    return e;
  }

  function _urlSegura(u) { return /^https?:\/\//i.test(String(u || '')) ? String(u) : ''; }

  function _abrirEnlace(url) {
    url = _urlSegura(url);
    if (!url) return;
    try { window.pywebview.api.open_url_in_browser(url); } catch (e) {}
  }

  function _enlazar(nodo, url) {
    if (!_urlSegura(url)) return;
    nodo.classList.add('pd-enlace');
    nodo.tabIndex = 0;
    nodo.setAttribute('role', 'link');
    nodo.addEventListener('click', (e) => { e.stopPropagation(); _abrirEnlace(url); });
    nodo.addEventListener('keydown', (e) => { if (e.key === 'Enter') _abrirEnlace(url); });
  }

  function _img(url, cls, alt) {
    const i = new Image();
    i.className = cls || '';
    i.alt = alt || '';
    i.decoding = 'async';
    i.referrerPolicy = 'no-referrer';
    i.addEventListener('load', () => i.classList.add('cargada'));
    i.addEventListener('error', () => i.closest('.pd-foto, .pd-mini') && i.closest('.pd-foto, .pd-mini').classList.add('sin-foto'));
    if (_urlSegura(url)) i.src = url; else setTimeout(() => i.dispatchEvent(new Event('error')), 0);
    return i;
  }

  // ---- «El Diario de VIERNES»: diseño propio para las NOTICIAS DEL DÍA ----
  // Moderno de diario de referencia: mancheta con secciones, portada a dos columnas (foto grande + titular),
  // tres notas con foto y «Más titulares» a dos columnas. Usa `pagina.notas` (todas, la portada primero).
  // Las páginas de personas («¿quién es…?») siguen con «The Chronicle».
  function _construirDiario(p) {
    const fondo = el('div', 'pd-fondo');
    fondo.setAttribute('role', 'dialog');
    fondo.setAttribute('aria-modal', 'true');
    fondo.setAttribute('aria-label', 'El Diario de VIERNES: ' + (p.titular || ''));
    const marco = el('div', 'pd-marco');
    const hoja = el('article', 'pd-hoja dj');
    hoja.lang = 'es';
    marco.appendChild(hoja);
    fondo.appendChild(marco);
    const cerrar = el('button', 'pd-cerrar');
    cerrar.type = 'button';
    cerrar.title = 'Cerrar (Esc)';
    cerrar.setAttribute('aria-label', 'Cerrar el diario');
    cerrar.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>';
    cerrar.addEventListener('click', () => window._periodicoCerrar());
    marco.appendChild(cerrar);

    const notas = (p.notas || []).filter((n) => n && n.titulo);
    const lead = notas[0] || { titulo: p.titular, texto: p.entradilla, url: p.url, imagen: p.foto && p.foto.url };
    const resto = notas.slice(1);
    const conFoto = resto.filter((n) => _urlSegura(n.imagen)).slice(0, 3);
    const lista = resto.filter((n) => conFoto.indexOf(n) < 0);
    const medio = (n) => [n.medio, n.hace].filter(Boolean).join(' · ');

    // Mancheta
    const sup = el('div', 'dj-sup');
    sup.appendChild(el('span', null, p.fecha || ''));
    sup.appendChild(el('span', 'dj-sup-c', p.edicion_txt || ''));
    sup.appendChild(el('span', 'dj-sup-d', (p.vol || '').replace(/^VOL\.[^N]*/, '')));
    hoja.appendChild(sup);
    const cab = el('header', 'dj-cab');
    cab.appendChild(el('h1', 'dj-nombre', 'El Diario de VIERNES'));
    cab.appendChild(el('div', 'dj-lema', p.lema || ''));
    hoja.appendChild(cab);
    const nav = el('nav', 'dj-nav');
    ['Portada', 'Economía', 'Deportes', 'Tecnología', 'Mundo', 'Opinión'].forEach((s) => {
      nav.appendChild(el('span', s === (p.seccion || 'Portada') ? 'activa' : null, s));
    });
    hoja.appendChild(nav);

    // Portada: foto grande + titular
    const portada = el('section', 'dj-portada');
    const fig = el('figure', 'pd-foto dj-foto');
    const mf = el('div', 'pd-foto-marco');
    mf.appendChild(_img(lead.imagen, 'pd-foto-img', lead.titulo));
    fig.appendChild(mf);
    _enlazar(mf, lead.url);
    portada.appendChild(fig);
    const txt = el('div', 'dj-portada-txt');
    txt.appendChild(el('span', 'dj-ante', (p.seccion || 'Portada') + ' · Lo más importante'));
    const tit = el('h2', 'dj-titular', lead.titulo || p.titular || '');
    _enlazar(tit, lead.url);
    txt.appendChild(tit);
    if (lead.texto) txt.appendChild(el('p', 'dj-entradilla', lead.texto));
    txt.appendChild(el('span', 'dj-medio', medio(lead)));
    portada.appendChild(txt);
    hoja.appendChild(portada);

    // Tres notas con foto
    if (conFoto.length) {
      const fila = el('section', 'dj-fila');
      conFoto.forEach((n) => {
        const b = el('div', 'dj-nota');
        const mini = el('div', 'pd-mini dj-mini');
        mini.appendChild(_img(n.imagen, 'pd-mini-img', n.titulo));
        b.appendChild(mini);
        b.appendChild(el('h3', null, n.titulo));
        if (n.texto) b.appendChild(el('p', null, n.texto));
        b.appendChild(el('span', 'dj-medio', medio(n)));
        _enlazar(b, n.url);
        fila.appendChild(b);
      });
      hoja.appendChild(fila);
    }

    // Más titulares
    if (lista.length) {
      const mas = el('section', 'dj-mas');
      mas.appendChild(el('h4', 'dj-mas-tit', 'Más titulares'));
      const cols = el('ol', 'dj-lista');
      lista.slice(0, 6).forEach((n) => {
        const li = el('li');
        li.appendChild(el('b', null, n.titulo));
        li.appendChild(el('span', 'dj-medio', medio(n)));
        _enlazar(li, n.url);
        cols.appendChild(li);
      });
      mas.appendChild(cols);
      hoja.appendChild(mas);
    }

    const fin = el('footer', 'pd-fin dj-fin');
    fin.appendChild(el('span', null, 'Fuente: ' + (p.fuente || '')));
    fin.appendChild(el('span', null, 'Compilado por Viernes'));
    hoja.appendChild(fin);

    fondo.addEventListener('click', (e) => { if (e.target === fondo) window._periodicoCerrar(); });
    marco.addEventListener('pointerdown', _tocada);
    return { fondo, marco, hoja, cerrar, diario: true };
  }

  // ---- Construcción de la página (siempre la misma estructura) ----
  function _construir(p) {
    if (p.tipo === 'noticias' && Array.isArray(p.notas) && p.notas.length) return _construirDiario(p);
    const fondo = el('div', 'pd-fondo');
    fondo.setAttribute('role', 'dialog');
    fondo.setAttribute('aria-modal', 'true');
    fondo.setAttribute('aria-label', p.titular || 'The Chronicle');

    const marco = el('div', 'pd-marco');           // tamaño escalado (lo que ocupa de verdad)
    const hoja = el('article', 'pd-hoja');          // 820×1180, escalada con transform
    hoja.lang = 'es';
    marco.appendChild(hoja);
    fondo.appendChild(marco);

    const cerrar = el('button', 'pd-cerrar');
    cerrar.type = 'button';
    cerrar.title = 'Cerrar (Esc)';
    cerrar.setAttribute('aria-label', 'Cerrar el periódico');
    cerrar.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>';
    cerrar.addEventListener('click', () => window._periodicoCerrar());
    marco.appendChild(cerrar);

    // Cabecera: recuadros + nombre + lema
    const cab = el('header', 'pd-cab');
    const izq = el('div', 'pd-caja');
    (p.caja_izq || []).forEach((t) => izq.appendChild(el('span', null, t)));
    const centro = el('div', 'pd-nombre');
    centro.appendChild(el('h1', 'pd-chronicle', 'The Chronicle'));
    centro.appendChild(el('div', 'pd-lema', p.lema || ''));
    const der = el('div', 'pd-caja');
    der.appendChild(el('b', null, (p.caja_der && p.caja_der.titulo) || 'Edición global'));
    ((p.caja_der && p.caja_der.lineas) || []).forEach((t) => der.appendChild(el('span', null, t)));
    cab.appendChild(izq); cab.appendChild(centro); cab.appendChild(der);
    hoja.appendChild(cab);

    const linea = el('div', 'pd-linea');
    linea.appendChild(el('span', null, p.vol || ''));
    linea.appendChild(el('span', 'pd-linea-c', p.fecha || ''));
    linea.appendChild(el('span', 'pd-linea-d', p.edicion_txt || ''));
    hoja.appendChild(linea);

    const tit = el('h2', 'pd-titular', p.titular || '');
    _enlazar(tit, p.url);
    hoja.appendChild(tit);
    hoja.appendChild(el('div', 'pd-subtitulo', p.subtitulo || ''));

    // Cuerpo a tres columnas: texto | foto | ficha + secciones
    const cuerpo = el('section', 'pd-cuerpo');
    const colIzq = el('div', 'pd-col pd-col-izq');
    colIzq.appendChild(el('p', 'pd-entradilla', p.entradilla || ''));
    const texto = el('div', 'pd-texto');
    (p.cuerpo || []).forEach((c, i) => {
      const par = el('p');
      if (i === 0 && p.linea_fecha) par.appendChild(el('b', 'pd-data', p.linea_fecha + ' '));
      if (typeof c === 'string') par.appendChild(document.createTextNode(c));
      else {
        par.appendChild(el('b', 'pd-par-tit', (c.titulo || '') + '. '));
        par.appendChild(document.createTextNode(c.texto || ''));
        if (c.medio) par.appendChild(el('i', 'pd-par-medio', ' (' + c.medio + ')'));
        _enlazar(par, c.url);
      }
      texto.appendChild(par);
    });
    colIzq.appendChild(texto);

    const colFoto = el('figure', 'pd-foto' + ((p.foto && p.foto.retrato) ? ' retrato' : ''));
    const marcoFoto = el('div', 'pd-foto-marco');
    marcoFoto.appendChild(_img(p.foto && p.foto.url, 'pd-foto-img', p.titular));
    colFoto.appendChild(marcoFoto);
    colFoto.appendChild(el('figcaption', 'pd-foto-pie', (p.foto && p.foto.pie) || ''));
    _enlazar(marcoFoto, p.url);

    const colDer = el('div', 'pd-col pd-col-der');
    if (p.ficha && (p.ficha.filas || []).length) {
      const ficha = el('div', 'pd-ficha');
      ficha.appendChild(el('div', 'pd-ficha-cab', (p.ficha.titulo || 'Perfil').toUpperCase()));
      const lista = el('div', 'pd-ficha-filas');
      p.ficha.filas.forEach(([k, v]) => {
        const f = el('div', 'pd-ficha-fila');
        f.appendChild(el('b', null, k + ': '));
        f.appendChild(document.createTextNode(v || ''));
        lista.appendChild(f);
      });
      ficha.appendChild(lista);
      colDer.appendChild(ficha);
    }
    const secs = el('div', 'pd-secciones');
    (p.secciones || []).forEach((s) => {
      const b = el('div', 'pd-seccion');
      b.appendChild(el('h3', null, s.titulo || ''));
      const t = el('p', null, s.texto || '');
      b.appendChild(t);
      _enlazar(b, s.url);
      secs.appendChild(b);
    });
    colDer.appendChild(secs);

    cuerpo.appendChild(colIzq); cuerpo.appendChild(colFoto); cuerpo.appendChild(colDer);
    hoja.appendChild(cuerpo);

    // Pie: tres notas con miniatura y número de página
    const pie = el('section', 'pd-pie');
    (p.pie || []).slice(0, 3).forEach((n) => {
      const b = el('div', 'pd-pie-nota');
      const tx = el('div', 'pd-pie-txt');
      tx.appendChild(el('h4', null, n.titulo || ''));
      tx.appendChild(el('p', null, n.texto || ''));
      tx.appendChild(el('b', 'pd-pagina', n.pagina || ''));
      b.appendChild(tx);
      const mini = el('div', 'pd-mini');
      mini.appendChild(_img(n.imagen, 'pd-mini-img', n.titulo));
      b.appendChild(mini);
      _enlazar(b, n.url);
      pie.appendChild(b);
    });
    hoja.appendChild(pie);

    const fin = el('footer', 'pd-fin');
    fin.appendChild(el('span', null, 'Fuente: ' + (p.fuente || '')));
    fin.appendChild(el('span', null, 'Compilado por Viernes'));
    hoja.appendChild(fin);

    fondo.addEventListener('click', (e) => { if (e.target === fondo) window._periodicoCerrar(); });
    // Si el usuario se pone a leer o a tocar, no se le cierra en la cara.
    marco.addEventListener('pointerdown', _tocada);
    return { fondo, marco, hoja, cerrar };
  }

  // ---- Ajustes de maquetación (tamaño fijo, sin scroll) ----
  // Titular y subtítulo se encogen hasta caber en sus líneas.
  function _encajar(nodo, maxPx, minPx, lineas) {
    const lh = parseFloat(getComputedStyle(nodo).lineHeight) / parseFloat(getComputedStyle(nodo).fontSize) || 1.05;
    let px = maxPx;
    nodo.style.fontSize = px + 'px';
    while (px > minPx && (nodo.scrollHeight > Math.ceil(px * lh * lineas) + 2 || nodo.scrollWidth > nodo.clientWidth + 1)) {
      px -= 2;
      nodo.style.fontSize = px + 'px';
    }
  }

  // Deja en `p` las palabras que caben (búsqueda binaria). Devuelve cuántas quedaron.
  function _cortarParrafo(p, sobra) {
    // Lo que va detrás del texto (p. ej. «(El Tiempo)») se sacrifica primero.
    let nodo = null;
    while (p.lastChild && !(p.lastChild.nodeType === 3 && p.lastChild.textContent.trim())) {
      if (p.lastChild.nodeType === 3 || p.childNodes.length > 1) p.lastChild.remove(); else break;
      if (!sobra()) return 99;
    }
    nodo = p.lastChild && p.lastChild.nodeType === 3 ? p.lastChild : null;
    if (!nodo) return 0;
    const palabras = nodo.textContent.trim().split(/\s+/);
    let lo = 0, hi = palabras.length;
    while (lo < hi) {
      const mid = Math.ceil((lo + hi) / 2);
      nodo.textContent = palabras.slice(0, mid).join(' ') + '…';
      if (sobra()) hi = mid - 1; else lo = mid;
    }
    nodo.textContent = lo ? palabras.slice(0, lo).join(' ').replace(/[,;:]$/, '') + '…' : '';
    return lo;
  }

  // Llena el bloque como en un periódico: entran los párrafos que caben, el que
  // no cabe se corta por palabras y los siguientes se quitan. `bloques` son los
  // hijos que se pueden quitar enteros (párrafos o secciones con su título).
  function _recortar(contenedor, selBloque) {
    if (!contenedor) return;
    const sobra = () => contenedor.scrollHeight > contenedor.clientHeight + 1;
    if (!sobra()) return;
    const bloques = Array.from(contenedor.querySelectorAll(selBloque || ':scope > p'));
    bloques.forEach((b) => { b.style.display = 'none'; });
    for (let i = 0; i < bloques.length; i++) {
      const b = bloques[i];
      b.style.display = '';
      if (!sobra()) continue;
      const p = b.matches('p') ? b : b.querySelector('p');
      const quedan = p ? _cortarParrafo(p, sobra) : 0;
      if (quedan < 8 || sobra()) {
        b.remove();                       // un muñón de 3 palabras queda peor que nada
        const prev = bloques.slice(0, i).reverse().find((x) => x.isConnected);
        const pp = prev && (prev.matches('p') ? prev : prev.querySelector('p'));
        if (pp && !/…$/.test(pp.textContent)) pp.appendChild(document.createTextNode('…'));
      }
      bloques.slice(i + 1).forEach((x) => x.remove());
      break;
    }
  }

  // Un párrafo con su propio alto (el de las notas del pie).
  function _recortarSolo(p) {
    if (!p) return;
    const sobra = () => p.scrollHeight > p.clientHeight + 1;
    if (sobra()) _cortarParrafo(p, sobra);
  }

  function _maquetar(c) {
    if (c.diario) {                     // el Diario recorta con CSS (line-clamp); solo se ajusta el titular
      const t = c.hoja.querySelector('.dj-titular');
      if (t) _encajar(t, 46, 26, 4);
      return;
    }
    // Titulares cortos («¿Quién fue X?») en 1–2 líneas enormes; los de noticias, hasta 3.
    const tit = c.hoja.querySelector('.pd-titular');
    _encajar(tit, 86, 30, (tit.textContent || '').length > 60 ? 3 : 2);
    _encajar(c.hoja.querySelector('.pd-subtitulo'), 30, 17, 1);
    _recortar(c.hoja.querySelector('.pd-texto'), ':scope > p');
    _recortar(c.hoja.querySelector('.pd-secciones'), ':scope > .pd-seccion');
    c.hoja.querySelectorAll('.pd-pie-txt p').forEach(_recortarSolo);
  }

  function _escalar() {
    if (!_ed) return;
    const s = Math.min((window.innerHeight * ALTO_PANTALLA) / ALTO, (window.innerWidth * 0.94) / ANCHO, 1.15);
    _ed.hoja.style.transform = 'scale(' + s + ')';
    _ed.marco.style.width = Math.round(ANCHO * s) + 'px';
    _ed.marco.style.height = Math.round(ALTO * s) + 'px';
  }
  window.addEventListener('resize', _escalar);

  // ---- API para Python ----
  window._periodicoAbrir = function (pagina, opciones) {
    try {
      if (!pagina || !pagina.titular) return;
      const reabrir = !!(opciones && opciones.reabrir);
      if (_ed) _quitar(_ed, true);
      const c = _construir(pagina);
      _focoPrevio = document.activeElement;
      c.fondo.classList.add('midiendo');            // en el DOM pero invisible, para medir y recortar
      document.body.appendChild(c.fondo);
      _ed = { pagina, ...c, auto: !reabrir, hablo: _estado === 'SPEAKING', tCierre: null, tSinVoz: null };
      _escalar();
      _maquetar(c);
      // Las fuentes web pueden llegar después: se vuelve a maquetar una vez cargadas.
      if (document.fonts && document.fonts.ready) {
        document.fonts.ready.then(() => { if (_ed && _ed.hoja === c.hoja) _maquetar(c); });
      }
      c.fondo.classList.remove('midiendo');
      void c.fondo.offsetWidth;
      c.fondo.classList.add('visible');
      _ed.t0 = Date.now();
      if (_ed.auto) {
        const ed = _ed;
        ed.tSinVoz = setTimeout(() => { if (_ed === ed && ed.auto) window._periodicoCerrar(); }, MAX_MS);   // tope
        _vigilar(ed);
      }
      setTimeout(() => { try { c.cerrar.focus({ preventScroll: true }); } catch (e) {} }, 80);
      if (!reabrir) _recorteEnChat(pagina);
    } catch (e) {
      console.error('[periodico]', e);
    }
  };

  // Estado de la esfera (lo manda Python en cada cambio). Al dejar de hablar, se cierra.
  // Cierre automático: mientras VIERNES habla o piensa, abierta; cuando calla, se cierra a los CIERRE_MS. Si se abrió
  // con VIERNES ya callado (la edición tarda ~2 s en prepararse y a veces llega cuando ya terminó de leer), se cierra
  // a los SIN_HABLA_MS. Siempre queda visible al menos MIN_VISIBLE_MS. Si el usuario la toca, ya no se cierra sola.
  // Si el usuario la toca (para leer o abrir una nota), no se le cierra en la cara: espera LEYENDO_MS desde el
  // último toque. Reabierta a mano desde el chat (auto = false), solo se cierra con la X, Esc o un clic fuera.
  const LEYENDO_MS = 25000;
  function _tocada() {
    if (!_ed || !_ed.auto) return;
    _ed.tToque = Date.now();
    _vigilar(_ed);
  }
  function _vigilar(ed) {
    clearTimeout(ed.tCierre);
    ed.tCierre = null;
    if (!ed.auto || _ed !== ed) return;
    if (_estado === 'SPEAKING' || _estado === 'THINKING') { ed.hablo = true; return; }
    const ahora = Date.now();
    const espera = Math.max(ed.hablo ? CIERRE_MS : SIN_HABLA_MS, MIN_VISIBLE_MS - (ahora - ed.t0),
                            ed.tToque ? LEYENDO_MS - (ahora - ed.tToque) : 0);
    ed.tCierre = setTimeout(() => { if (_ed === ed && ed.auto) window._periodicoCerrar(); }, espera);
  }
  window._periodicoEstado = function (nombre) {
    _estado = String(nombre || '');
    if (_ed) _vigilar(_ed);
  };

  // Compatibilidad: fin de turno (el cierre real lo decide _periodicoEstado).
  window._periodicoFin = function () { if (_ed && _ed.auto && _estado !== 'SPEAKING') window._periodicoEstado(_estado); };
  window._periodicoSeguir = function () {};

  function _quitar(ed, inmediato) {
    clearTimeout(ed.tCierre);
    clearTimeout(ed.tSinVoz);
    const f = ed.fondo;
    if (inmediato) { f.remove(); return; }
    f.classList.remove('visible');
    f.classList.add('saliendo');
    setTimeout(() => f.remove(), 450);
  }

  window._periodicoCerrar = function () {
    if (!_ed) return;
    const ed = _ed;
    _ed = null;
    _quitar(ed, false);
    try { if (_focoPrevio && _focoPrevio.focus) _focoPrevio.focus({ preventScroll: true }); } catch (e) {}
  };

  // El usuario interrumpió a VIERNES: la página abierta por voz se va YA (sin esperar MIN_VISIBLE_MS ni CIERRE_MS).
  // La reabierta a mano desde el chat (auto = false) no se toca.
  window._periodicoCerrarAuto = function () {
    if (_ed && _ed.auto) window._periodicoCerrar();
  };

  // Recorte en el chat: UNO por edición; tocarlo reabre esa misma página (sin duplicar nada).
  function _recorteEnChat(pagina) {
    const clave = (pagina.tipo || '') + ':' + pagina.edicion;
    if (_recortes.has(clave)) return;
    _recortes.add(clave);
    const cc = document.getElementById('chatContainer');
    if (!cc) return;
    const r = el('button', 'pd-recorte');
    r.type = 'button';
    r.title = 'Abrir la página';
    r.appendChild(el('span', 'pd-recorte-cab' + (pagina.tipo === 'noticias' ? ' dj-recorte' : ''),
                     pagina.tipo === 'noticias' ? 'El Diario de VIERNES' : 'The Chronicle'));
    r.appendChild(el('span', 'pd-recorte-tit', pagina.titular));
    r.appendChild(el('span', 'pd-recorte-pie', (pagina.subtitulo || '') + ' · Abrir'));
    r.addEventListener('click', () => window._periodicoAbrir(pagina, { reabrir: true }));
    const grupos = cc.querySelectorAll('.mensaje.asistente.actividad .act-lista');
    const destino = grupos.length ? grupos[grupos.length - 1] : null;
    if (destino) destino.appendChild(r);
    else {
      const fila = el('div', 'mensaje asistente');
      fila.appendChild(r);
      cc.appendChild(fila);
    }
  }

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && _ed) { e.stopPropagation(); window._periodicoCerrar(); }
  }, true);
})();
