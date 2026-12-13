/* VIERNES en el teléfono — tarjetas visuales.
   El PC manda {tipo:'tarjeta', clase, datos}:
     · clima     → datos de actions/clima_panel.py obtener_clima()
     · noticias  → página de actions/noticias.py pagina_noticias() (con `notas`: todas las noticias, la portada primero)
     · perfil    → página de motor/perfil.py pagina() («¿quién es…?»)
     · pantalla  → {img: data:image/jpeg;base64,…, titulo, monitor, monitores}
   Cada clase tiene una versión compacta (bajo el núcleo y en el chat) y una completa (visor a pantalla completa).
   Todo se arma con textContent (nada de innerHTML con datos): los titulares vienen de internet. */
(function () {
  'use strict';

  function h(tag, cls, txt) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (txt != null && txt !== '') e.textContent = String(txt);
    return e;
  }
  const seguro = (u) => (/^https?:\/\//i.test(String(u || '')) ? String(u) : '');
  const esCaptura = (u) => /^data:image\/(jpeg|png);base64,/.test(String(u || ''));
  function foto(src, cls, alt) {
    const i = new Image();
    i.className = cls || '';
    i.alt = alt || '';
    i.decoding = 'async';
    i.loading = 'lazy';
    i.referrerPolicy = 'no-referrer';
    const u = esCaptura(src) ? src : seguro(src);
    i.addEventListener('error', () => { const p = i.parentElement; i.remove(); if (p) p.classList.add('sin-foto'); });
    if (u) i.src = u; else setTimeout(() => i.dispatchEvent(new Event('error')), 0);
    return i;
  }
  function enlace(nodo, url) {
    const u = seguro(url);
    if (!u) return nodo;
    const a = h('a', 'tj-enlace');
    a.href = u; a.target = '_blank'; a.rel = 'noopener noreferrer';
    a.appendChild(nodo);
    return a;
  }

  // ------------------------------------------------------------ íconos del clima (SVG fijo, sin datos)
  const NUBE = '<path d="M19 47h27a11 11 0 0 0 .6-22A15 15 0 0 0 18 29.6 8.8 8.8 0 0 0 19 47z" fill="#cbd5e1"/>';
  const NUBE_OSC = '<path d="M19 43h27a11 11 0 0 0 .6-22A15 15 0 0 0 18 25.6 8.8 8.8 0 0 0 19 43z" fill="#94a3b8"/>';
  const SOL = (cx, cy, r) => `<circle cx="${cx}" cy="${cy}" r="${r}" fill="#fbbf24"/><g stroke="#fbbf24" stroke-width="${r / 3}" stroke-linecap="round">` +
    [0, 45, 90, 135, 180, 225, 270, 315].map((a) => {
      const t = a * Math.PI / 180, r1 = r * 1.5, r2 = r * 2.05;
      return `<path d="M${(cx + Math.cos(t) * r1).toFixed(1)} ${(cy + Math.sin(t) * r1).toFixed(1)}L${(cx + Math.cos(t) * r2).toFixed(1)} ${(cy + Math.sin(t) * r2).toFixed(1)}"/>`;
    }).join('') + '</g>';
  // Luna creciente: un círculo al que una máscara le quita otro desplazado (id único por tamaño y posición).
  const LUNA = (cx, cy, r) => {
    const id = `lm${cx}_${cy}_${r}`;
    return `<mask id="${id}"><rect width="64" height="64" fill="#fff"/><circle cx="${cx + r * .5}" cy="${cy - r * .35}" r="${r * .82}" fill="#000"/></mask>` +
      `<circle cx="${cx}" cy="${cy}" r="${r}" fill="#e2e8f0" mask="url(#${id})"/>`;
  };
  const GOTAS = (n, c) => '<g stroke="' + c + '" stroke-width="3.4" stroke-linecap="round">' +
    Array.from({ length: n }, (_, i) => `<path d="M${22 + i * 10} 50l-3 8"/>`).join('') + '</g>';
  const FIG = {
    soleado: (d) => d ? SOL(32, 32, 11) : LUNA(30, 32, 16),
    'nube-sol': (d) => (d ? SOL(24, 22, 8) : LUNA(22, 22, 11)) + NUBE,
    nublado: () => '<g transform="translate(6 -6) scale(.8)" opacity=".7">' + NUBE + '</g>' + NUBE,
    niebla: () => NUBE_OSC + '<g stroke="#cbd5e1" stroke-width="3.4" stroke-linecap="round"><path d="M12 50h40M18 57h30"/></g>',
    lluvia: () => NUBE_OSC + GOTAS(3, '#667085'),
    'lluvia-fuerte': () => NUBE_OSC + GOTAS(4, '#667085'),
    nieve: () => NUBE_OSC + '<g fill="#f1f5f9"><circle cx="22" cy="53" r="3"/><circle cx="32" cy="57" r="3"/><circle cx="42" cy="53" r="3"/></g>',
    tormenta: () => NUBE_OSC + '<path d="M34 41l-9 12h7l-4 10 12-14h-7l4-8z" fill="#fbbf24"/>',
  };
  function icono(anim, dia, px) {
    const f = FIG[anim] || FIG['nube-sol'];
    const s = document.createElement('span');
    s.className = 'tj-ico';
    s.style.width = s.style.height = (px || 40) + 'px';
    s.setAttribute('aria-hidden', 'true');
    s.innerHTML = '<svg viewBox="0 0 64 64">' + f(dia !== false) + '</svg>';   // SVG fijo: no lleva datos externos
    return s;
  }
  const grados = (v) => (v == null || v === '' ? '--' : Math.round(v) + '°');

  // ------------------------------------------------------------ CLIMA
  function climaCompacta(d) {
    const c = h('div', 'tj tj-clima cielo-' + (d.anim || 'nube-sol') + (d.es_dia === false ? ' noche' : ''));
    const cab = h('div', 'tj-cab');
    cab.appendChild(h('span', 'tj-etq', 'Clima'));
    cab.appendChild(h('span', 'tj-lugar', d.ciudad || 'Su ubicación'));
    c.appendChild(cab);
    const main = h('div', 'tj-clima-main');
    main.appendChild(icono(d.anim, d.es_dia, 64));
    const t = h('div', 'tj-clima-temp');
    t.appendChild(h('b', null, d.temp != null ? Math.round(d.temp) + '°' : '--'));
    const tx = h('div', 'tj-clima-txt');
    tx.appendChild(h('span', 'tj-cond', d.condicion || ''));
    tx.appendChild(h('span', 'tj-sub', 'Máx ' + grados(d.max_hoy) + ' · Mín ' + grados(d.min_hoy) +
      (d.prob_lluvia != null ? ' · Lluvia ' + d.prob_lluvia + '%' : '')));
    t.appendChild(tx);
    main.appendChild(t);
    c.appendChild(main);
    const horas = (d.por_hora || []).slice(0, 6);
    if (horas.length) {
      const fila = h('div', 'tj-horas');
      horas.forEach((x) => {
        const k = h('div', 'tj-hora');
        k.appendChild(h('span', null, x.hora));
        k.appendChild(icono(x.anim, x.es_dia, 24));
        k.appendChild(h('b', null, grados(x.temp)));
        fila.appendChild(k);
      });
      c.appendChild(fila);
    }
    return c;
  }
  function metrica(etq, valor, extra) {
    const m = h('div', 'cl-met');
    m.appendChild(h('span', 'cl-met-etq', etq));
    m.appendChild(h('b', null, valor));
    if (extra) m.appendChild(h('small', null, extra));
    return m;
  }
  function climaCompleta(d) {
    const raiz = h('div', 'cl');
    const hero = climaCompacta(d);
    hero.classList.add('tj-hero');
    if (d.sensacion != null || d.amanecer) {
      hero.appendChild(h('p', 'tj-sub cl-sens', [d.sensacion != null ? 'Sensación térmica ' + grados(d.sensacion) : '',
        d.amanecer ? 'Amanecer ' + d.amanecer : '', d.atardecer ? 'Atardecer ' + d.atardecer : ''].filter(Boolean).join(' · ')));
    }
    raiz.appendChild(hero);
    const mets = h('div', 'cl-mets');
    mets.appendChild(metrica('Humedad', d.humedad != null ? d.humedad + '%' : '--', d.punto_rocio != null ? 'Rocío ' + grados(d.punto_rocio) : ''));
    mets.appendChild(metrica('Viento', d.viento != null ? d.viento + ' km/h' : '--', [d.viento_dir_txt ? 'Del ' + d.viento_dir_txt : '', d.rafagas != null ? 'Ráfagas ' + d.rafagas : ''].filter(Boolean).join(' · ')));
    mets.appendChild(metrica('Índice UV', d.uv != null ? String(d.uv) : '--', d.uv_txt || ''));
    mets.appendChild(metrica('Lluvia', d.prob_lluvia != null ? d.prob_lluvia + '%' : '--', 'Probabilidad'));
    mets.appendChild(metrica('Presión', d.presion != null ? d.presion + ' hPa' : '--', d.nubes != null ? 'Nubes ' + d.nubes + '%' : ''));
    mets.appendChild(metrica('Visibilidad', d.visibilidad_km != null ? d.visibilidad_km + ' km' : '--', ''));
    raiz.appendChild(mets);
    if ((d.por_hora || []).length) {
      raiz.appendChild(h('h3', 'cl-tit', 'Próximas 24 horas'));
      const fila = h('div', 'tj-horas cl-horas');
      d.por_hora.forEach((x) => {
        const k = h('div', 'tj-hora');
        k.appendChild(h('span', null, x.hora));
        k.appendChild(icono(x.anim, x.es_dia, 26));
        k.appendChild(h('b', null, grados(x.temp)));
        if (x.prob_lluvia) k.appendChild(h('small', null, x.prob_lluvia + '%'));
        fila.appendChild(k);
      });
      raiz.appendChild(fila);
    }
    const dias = d.pronostico || [];
    if (dias.length) {
      raiz.appendChild(h('h3', 'cl-tit', 'Próximos ' + dias.length + ' días'));
      const lo = Math.min.apply(null, dias.map((x) => x.min)), hi = Math.max.apply(null, dias.map((x) => x.max));
      const r = Math.max(1, hi - lo);
      const lista = h('div', 'cl-dias');
      dias.forEach((x) => {
        const f = h('div', 'cl-dia');
        f.appendChild(h('b', 'cl-dia-n', x.dia));
        f.appendChild(icono(x.anim, true, 26));
        f.appendChild(h('span', 'cl-dia-ll', x.prob_lluvia ? x.prob_lluvia + '%' : ''));
        f.appendChild(h('span', 'cl-dia-min', grados(x.min)));
        const barra = h('span', 'cl-barra');
        const i = h('i');
        i.style.left = ((x.min - lo) / r * 100).toFixed(1) + '%';
        i.style.width = Math.max(6, (x.max - x.min) / r * 100).toFixed(1) + '%';
        barra.appendChild(i);
        f.appendChild(barra);
        f.appendChild(h('span', 'cl-dia-max', grados(x.max)));
        lista.appendChild(f);
      });
      raiz.appendChild(lista);
    }
    if ((d.recomendaciones || []).length) {
      raiz.appendChild(h('h3', 'cl-tit', 'Recomendaciones'));
      const ul = h('ul', 'cl-recs');
      d.recomendaciones.forEach((t) => ul.appendChild(h('li', null, t)));
      raiz.appendChild(ul);
    }
    raiz.appendChild(h('p', 'tj-fuente', 'Open-Meteo · ' + (d.actualizado ? 'actualizado ' + d.actualizado : '')));
    return raiz;
  }

  // ------------------------------------------------------------ NOTICIAS (diario para el teléfono)
  function notasDe(p) {
    if (Array.isArray(p.notas) && p.notas.length) return p.notas;
    const lead = { titulo: p.titular, texto: p.entradilla, medio: (p.foto && p.foto.pie) || '', url: p.url, imagen: p.foto && p.foto.url };
    return [lead].concat(p.cuerpo || [], p.secciones || [], p.pie || []).filter((n) => n && typeof n === 'object' && n.titulo);
  }
  function mancheta(p, compacta) {
    const m = h('header', 'dr-mancheta');
    const fila = h('div', 'dr-fila');
    fila.appendChild(h('span', null, p.fecha || ''));
    fila.appendChild(h('span', null, p.edicion_txt || ''));
    m.appendChild(fila);
    m.appendChild(h('h1', 'dr-nombre', 'El Diario de VIERNES'));
    if (!compacta) m.appendChild(h('div', 'dr-lema', p.lema || 'Lo más importante del día, en un vistazo'));
    const cinta = h('div', 'dr-cinta');
    cinta.appendChild(h('b', null, p.seccion || 'Portada'));
    cinta.appendChild(h('span', null, (notasDe(p).length) + ' noticias'));
    m.appendChild(cinta);
    return m;
  }
  function noticiasCompacta(p) {
    const c = h('div', 'tj tj-diario');
    c.appendChild(mancheta(p, true));
    const ns = notasDe(p);
    const lead = ns[0] || {};
    // Compacta: miniatura al lado del titular, para que el titular se lea sin abrir la tarjeta
    const portada = h('div', 'dr-portada compacta');
    const ph = h('div', 'dr-foto');
    ph.appendChild(foto(lead.imagen || (p.foto && p.foto.url), 'dr-img', ''));
    portada.appendChild(ph);
    const tx = h('div', 'dr-portada-txt');
    tx.appendChild(h('h2', 'dr-titular', lead.titulo || p.titular));
    tx.appendChild(h('span', 'dr-medio', [lead.medio, lead.hace].filter(Boolean).join(' · ')));
    portada.appendChild(tx);
    c.appendChild(portada);
    const lista = h('ol', 'dr-breves');
    ns.slice(1, 4).forEach((n) => {
      const li = h('li');
      li.appendChild(h('span', null, n.titulo));
      if (n.medio) li.appendChild(h('small', null, n.medio));
      lista.appendChild(li);
    });
    c.appendChild(lista);
    c.appendChild(h('span', 'tj-mas', 'Leer la edición completa'));
    return c;
  }
  function noticiasCompleta(p) {
    const raiz = h('article', 'dr');
    raiz.appendChild(mancheta(p, false));
    const ns = notasDe(p);
    const lead = ns[0] || {};
    const portada = h('section', 'dr-portada grande');
    const ph = h('div', 'dr-foto');
    ph.appendChild(foto(lead.imagen || (p.foto && p.foto.url), 'dr-img', lead.titulo || ''));
    portada.appendChild(ph);
    portada.appendChild(h('span', 'dr-antetitulo', p.seccion || 'Portada'));
    portada.appendChild(enlace(h('h2', 'dr-titular', lead.titulo || p.titular), lead.url || p.url));
    if (lead.texto || p.entradilla) portada.appendChild(h('p', 'dr-entradilla', lead.texto || p.entradilla));
    portada.appendChild(h('span', 'dr-medio', [lead.medio, lead.hace].filter(Boolean).join(' · ')));
    raiz.appendChild(portada);

    const conFoto = ns.slice(1).filter((n) => seguro(n.imagen)).slice(0, 4);
    if (conFoto.length) {
      const rej = h('section', 'dr-rejilla');
      conFoto.forEach((n) => {
        const b = h('div', 'dr-nota');
        const f = h('div', 'dr-foto dr-mini');
        f.appendChild(foto(n.imagen, 'dr-img', ''));
        b.appendChild(f);
        b.appendChild(h('h3', null, n.titulo));
        if (n.texto) b.appendChild(h('p', null, n.texto));
        b.appendChild(h('span', 'dr-medio', [n.medio, n.hace].filter(Boolean).join(' · ')));
        rej.appendChild(enlace(b, n.url));
      });
      raiz.appendChild(rej);
    }
    const resto = ns.slice(1).filter((n) => conFoto.indexOf(n) < 0);
    if (resto.length) {
      raiz.appendChild(h('h3', 'dr-seccion', 'Más titulares'));
      const ul = h('div', 'dr-lista');
      resto.forEach((n) => {
        const b = h('div', 'dr-item');
        b.appendChild(h('b', null, n.titulo));
        b.appendChild(h('span', 'dr-medio', [n.medio, n.hace].filter(Boolean).join(' · ')));
        ul.appendChild(enlace(b, n.url));
      });
      raiz.appendChild(ul);
    }
    raiz.appendChild(h('p', 'tj-fuente', p.fuente || ''));
    return raiz;
  }

  // ------------------------------------------------------------ PERFIL («¿quién es…?»)
  function perfilCompacta(p) {
    const c = h('div', 'tj tj-perfil');
    const cab = h('div', 'tj-cab');
    cab.appendChild(h('span', 'tj-etq', 'Perfil'));
    cab.appendChild(h('span', 'tj-lugar', (p.ficha && p.ficha.titulo || '').replace(/^Perfil \| /, '')));
    c.appendChild(cab);
    const fila = h('div', 'pf-fila');
    const f = h('div', 'pf-foto');
    f.appendChild(foto(p.foto && p.foto.url, 'pf-img', p.titular));
    fila.appendChild(f);
    const tx = h('div', 'pf-txt');
    tx.appendChild(h('h2', 'pf-nombre', p.titular));
    tx.appendChild(h('span', 'tj-sub', p.subtitulo || ''));
    const filas = ((p.ficha && p.ficha.filas) || []).slice(0, 3);
    filas.forEach(([k, v]) => { const r = h('span', 'pf-dato'); r.appendChild(h('b', null, k + ': ')); r.appendChild(document.createTextNode(v || '')); tx.appendChild(r); });
    fila.appendChild(tx);
    c.appendChild(fila);
    c.appendChild(h('span', 'tj-mas', 'Ver el perfil completo'));
    return c;
  }
  function perfilCompleta(p) {
    const raiz = h('article', 'pf');
    const f = h('div', 'pf-portada');
    f.appendChild(foto(p.foto && p.foto.url, 'pf-img', p.titular));
    raiz.appendChild(f);
    raiz.appendChild(h('h2', 'pf-nombre grande', p.titular));
    if (p.subtitulo) raiz.appendChild(h('p', 'pf-subt', p.subtitulo));
    if (p.entradilla) raiz.appendChild(h('p', 'pf-entradilla', p.entradilla));
    const filas = (p.ficha && p.ficha.filas) || [];
    if (filas.length) {
      const t = h('dl', 'pf-ficha');
      filas.forEach(([k, v]) => { if (!v) return; t.appendChild(h('dt', null, k)); t.appendChild(h('dd', null, v)); });
      raiz.appendChild(t);
    }
    (p.cuerpo || []).forEach((c) => {
      if (typeof c === 'string') raiz.appendChild(h('p', 'pf-par', c));
      else if (c && c.texto) { const q = h('p', 'pf-par'); if (c.titulo) q.appendChild(h('b', null, c.titulo + '. ')); q.appendChild(document.createTextNode(c.texto)); raiz.appendChild(q); }
    });
    (p.secciones || []).forEach((s) => {
      if (!s || !s.titulo) return;
      raiz.appendChild(h('h3', 'pf-sec', s.titulo));
      if (s.texto) raiz.appendChild(h('p', 'pf-par', s.texto));
    });
    if (seguro(p.url)) {
      const a = h('a', 'boton', 'Leer en Wikipedia');
      a.href = p.url; a.target = '_blank'; a.rel = 'noopener noreferrer';
      raiz.appendChild(a);
    }
    raiz.appendChild(h('p', 'tj-fuente', p.fuente || ''));
    return raiz;
  }

  // ------------------------------------------------------------ PANTALLA DEL PC
  function pantallaCompacta(d) {
    const c = h('div', 'tj tj-pantalla');
    const cab = h('div', 'tj-cab');
    cab.appendChild(h('span', 'tj-etq', 'Su PC'));
    cab.appendChild(h('span', 'tj-lugar', d.monitores > 1 ? 'Pantalla ' + d.monitor + ' de ' + d.monitores : 'Pantalla'));
    c.appendChild(cab);
    const m = h('div', 'pt-marco');
    if (esCaptura(d.img)) m.appendChild(foto(d.img, 'pt-img', 'Pantalla del PC'));
    c.appendChild(m);
    if (d.titulo) c.appendChild(h('span', 'tj-sub pt-tit', d.titulo));
    c.appendChild(h('span', 'tj-mas', 'Toque para ampliar'));
    return c;
  }
  function pantallaCompleta(d) {
    const raiz = h('div', 'pt');
    const zona = h('div', 'pt-zona');
    if (esCaptura(d.img)) {
      const i = foto(d.img, 'pt-img', 'Pantalla del PC');
      i.loading = 'eager';
      zona.appendChild(i);
      // Doble toque: acercar / alejar (además del pellizco del navegador)
      let t0 = 0;
      zona.addEventListener('click', (e) => {
        const ahora = Date.now();
        if (ahora - t0 < 300) {
          const cerca = zona.classList.toggle('cerca');
          if (cerca) {
            const r = zona.getBoundingClientRect();
            requestAnimationFrame(() => {
              zona.scrollLeft = (e.clientX - r.left) / r.width * zona.scrollWidth - r.width / 2;
              zona.scrollTop = (e.clientY - r.top) / r.height * zona.scrollHeight - r.height / 2;
            });
          }
        }
        t0 = ahora;
      });
    }
    raiz.appendChild(zona);
    if (d.titulo) raiz.appendChild(h('p', 'pt-tit', d.titulo));
    raiz.appendChild(h('p', 'tj-fuente', 'Doble toque para acercar · ' + new Date().toLocaleTimeString('es-CO', { hour: 'numeric', minute: '2-digit', second: '2-digit' })));
    return raiz;
  }

  const TITULO = { clima: 'Clima', noticias: 'Noticias del día', perfil: 'Perfil', pantalla: 'Pantalla del PC' };
  const COMPACTA = { clima: climaCompacta, noticias: noticiasCompacta, perfil: perfilCompacta, pantalla: pantallaCompacta };
  const COMPLETA = { clima: climaCompleta, noticias: noticiasCompleta, perfil: perfilCompleta, pantalla: pantallaCompleta };

  window.JT = {
    clases: Object.keys(COMPACTA),
    titulo(m) {
      const d = m.datos || {};
      if (m.clase === 'clima') return 'Clima · ' + (d.ciudad || '');
      if (m.clase === 'perfil') return d.titular || 'Perfil';
      return TITULO[m.clase] || 'VIERNES';
    },
    resumen(m) {
      const d = m.datos || {};
      if (m.clase === 'clima') return (d.temp != null ? Math.round(d.temp) + '° · ' : '') + (d.condicion || '') + (d.ciudad ? ' · ' + d.ciudad : '');
      if (m.clase === 'noticias') return (notasDe(d)[0] || {}).titulo || d.titular || '';
      if (m.clase === 'perfil') return d.subtitulo || '';
      return d.titulo || '';
    },
    compacta(m) {
      const f = COMPACTA[m.clase];
      if (!f) return null;
      try { const n = f(m.datos || {}); n.dataset.clase = m.clase; return n; } catch (e) { console.error('[tarjeta]', e); return null; }
    },
    completa(m) {
      const f = COMPLETA[m.clase];
      if (!f) return null;
      try { return f(m.datos || {}); } catch (e) { console.error('[tarjeta]', e); return null; }
    },
  };
})();
