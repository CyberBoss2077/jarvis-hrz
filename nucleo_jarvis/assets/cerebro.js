/* ============================================================================
   CEREBRO — la memoria de VIERNES a la vista.
   · Barra lateral: lo que VIERNES sabe de ti, por categorías; borrar un recuerdo o vaciar la memoria.
   · «Ver red neuronal»: la memoria encapsulada en una membrana. Núcleo en el centro, temas (hexágonos) en el
     anillo interior, recuerdos (neuronas) en el exterior. Lo que arrastras se queda donde lo sueltas.
       – Al hablarle, el núcleo se activa; si lo que dices toca un recuerdo, la señal va hasta él.
       – Cuando VIERNES consulta su memoria: barrido de búsqueda → la señal llega al recuerdo → vuelve al núcleo
         con la información. Solo se anima lo que de verdad ocurre.
   Datos: window.pywebview.api.cerebro_datos() / cerebro_grafo() (solo lectura, datos/memoria.db).
   Eventos: Python llama a window.cerebroPulso({tipo, datos, consulta, clave, categoria}).
   Canvas 2D propio, sin librerías externas.
   ============================================================================ */
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const api = () => (window.pywebview && window.pywebview.api) || null;
  const confirmar = (titulo, msg, fn, ok) => (window._mostrarConfirmacion
    ? window._mostrarConfirmacion(titulo, msg, fn, { okText: ok || 'Borrar', okColor: '#dc2626' })
    : (window.confirm(titulo + '\n\n' + msg) && fn()));

  // ---------------------------------------------------------------- categorías
  const CAT = {
    identidad: { color: '#667085', icono: '<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 3.6-7 8-7s8 3 8 7"/>' },
    personas:  { color: '#f472b6', icono: '<circle cx="9" cy="8" r="3.2"/><circle cx="17" cy="9" r="2.6"/><path d="M2.5 20c0-3.4 2.9-6 6.5-6s6.5 2.6 6.5 6M15 14.2c3.3-.4 6.5 1.8 6.5 5.3"/>' },
    fechas:    { color: '#fbbf24', icono: '<rect x="3" y="4.5" width="18" height="16" rx="2"/><path d="M3 9.5h18M8 2.5v4M16 2.5v4"/><circle cx="12" cy="15" r="1.6"/>' },
    gustos:    { color: '#a78bfa', icono: '<path d="M12 20.5s-7.5-4.6-7.5-10A4.3 4.3 0 0 1 12 7.6a4.3 4.3 0 0 1 7.5 2.9c0 5.4-7.5 10-7.5 10z"/>' },
    rutinas:   { color: '#2dd4bf', icono: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>' },
    salud:     { color: '#f87171', icono: '<path d="M3 12h4l2-5 4 10 2-5h6"/>' },
    proyectos: { color: '#34d399', icono: '<rect x="3" y="7" width="18" height="13" rx="2"/><path d="M8 7V5a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>' },
    chats:     { color: '#38bdf8', icono: '' },
    otros:     { color: '#94a3b8', icono: '<circle cx="5" cy="12" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="19" cy="12" r="1.6"/>' },
  };
  const PALETA = ['#2dd4bf', '#c084fc', '#fb923c', '#4ade80', '#e879f9', '#93c5fd'];
  function infoCat(id) {
    if (CAT[id]) return CAT[id];
    let h = 0;
    for (const ch of String(id || '')) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
    return { color: PALETA[h % PALETA.length], icono: CAT.otros.icono };
  }
  function colorTema() {
    const v = getComputedStyle(document.documentElement).getPropertyValue('--jarvis-base').split(',').map(Number);
    return v.length === 3 && v.every(Number.isFinite) ? '#' + v.map((n) => n.toString(16).padStart(2, '0')).join('') : '#7dd3e8';
  }
  const NUCLEO = '#667085';
  const rgb = (hex) => { const n = parseInt(hex.slice(1), 16); return [(n >> 16) & 255, (n >> 8) & 255, n & 255]; };
  const rgba = (hex, a) => { const [r, g, b] = rgb(hex); return `rgba(${r},${g},${b},${a})`; };
  const kb = (b) => (b >= 1048576 ? (b / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(b / 1024)) + ' KB');

  // ================================================================ BARRA LATERAL
  let _datos = null, _recargaPend = null;

  async function cargarLateral() {
    const a = api();
    if (!a || !a.cerebro_datos) return;
    try {
      const r = await a.cerebro_datos();
      if (!r || !r.ok) return pintarLateral(null, (r && r.error) || 'No pude leer la memoria.');
      _datos = r;
      pintarLateral(r);
    } catch (e) { pintarLateral(null, 'No pude leer la memoria.'); }
  }
  function recargarLateralPronto() { clearTimeout(_recargaPend); _recargaPend = setTimeout(cargarLateral, 350); }

  function pintarLateral(r, error) {
    const lista = $('cbLista');
    if (!lista) return;
    const t = (r && r.totales) || {};
    const sub = $('cbSub');
    if (sub) sub.textContent = r ? `${t.datos || 0} ${t.datos === 1 ? 'recuerdo guardado' : 'recuerdos guardados'}` : 'Memoria no disponible';
    if (!r) { lista.innerHTML = `<div class="cb-vacio">${esc(error || '')}</div>`; return; }
    const cerradas = new Set(JSON.parse(localStorage.getItem('cb_cerradas2') || '[]'));
    lista.innerHTML = (r.categorias || []).map((c) => {
      const inf = infoCat(c.id), n = c.datos.length;
      const cuerpo = n
        ? c.datos.map((d) => `
            <div class="cb-item" data-id="${d.id}">
              <div class="cb-item-txt">
                <div class="cb-clave">${esc(d.clave)}</div>
                <div class="cb-valor">${esc(d.valor)}</div>
              </div>
            </div>`).join('')
        : `<div class="cb-cat-vacia">${esc(c.desc || 'Sin datos todavía.')}${c.ejemplo ? `<br><span>Prueba: ${esc(c.ejemplo)}</span>` : ''}</div>`;
      return `
        <section class="cb-cat${cerradas.has(c.id) ? ' cerrada' : ''}${n ? '' : ' vacia'}" data-cat="${esc(c.id)}" style="--cb-color:${inf.color}">
          <button type="button" class="cb-cat-cab" aria-expanded="${!cerradas.has(c.id)}">
            <span class="cb-cat-icono"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${inf.icono}</svg></span>
            <span class="cb-cat-nombre">${esc(c.nombre)}</span>
            <span class="cb-n">${n}</span>
            <svg class="cb-flecha" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 9l6 6 6-6"/></svg>
          </button>
          <div class="cb-cat-items">${cuerpo}</div>
        </section>`;
    }).join('');
    lista.querySelectorAll('.cb-cat-cab').forEach((b) => b.addEventListener('click', () => {
      const sec = b.parentElement;
      sec.classList.toggle('cerrada');
      b.setAttribute('aria-expanded', String(!sec.classList.contains('cerrada')));
      const s = new Set(JSON.parse(localStorage.getItem('cb_cerradas2') || '[]'));
      if (sec.classList.contains('cerrada')) s.add(sec.dataset.cat); else s.delete(sec.dataset.cat);
      localStorage.setItem('cb_cerradas2', JSON.stringify([...s]));
    }));

  }

  function pintarGestion(r) {
    const t = r.totales || {};
    const ruta = $('cbRuta');
    if (ruta) ruta.textContent = r.ruta || 'datos/memoria.db';
    const tam = $('cbTam');
    if (tam) tam.textContent = `${kb(t.bytes || 0)} · copia diaria ${kb(t.bytes_copias || 0)}`;
    const hist = $('cbLimpiarHist');
    const viejas = (t.frases || 0) + (t.acciones || 0);
    if (hist) {
      hist.hidden = viejas === 0;
      hist.textContent = `Borrar historial antiguo (${t.frases || 0} frases)`;
    }
  }

  function borrarDato(id, clave) {
    confirmar('¿Olvidar este recuerdo?', `«${clave}» se borrará de la memoria de VIERNES para siempre.`, async () => {
      const a = api();
      const r = a && a.cerebro_borrar_dato ? await a.cerebro_borrar_dato(id) : null;
      if (window.mostrarToast) window.mostrarToast(r && r.ok ? `«${clave}»` : 'No se pudo borrar', r && r.ok ? 'success' : 'error', r && r.ok ? 'Recuerdo olvidado' : 'Error');
      cargarLateral();
      if (red.abierta) cargarRed();
    }, 'Olvidar');
  }

  function limpiar(que) {
    const t = (_datos && _datos.totales) || {};
    const textos = que === 'todo'
      ? ['¿Vaciar la memoria de VIERNES?', `Se borrarán ${t.datos || 0} recuerdos, el historial antiguo y las copias de seguridad. VIERNES quedará como nuevo. No se puede deshacer.`, 'Vaciar']
      : ['¿Borrar el historial antiguo?', `Se borrarán ${t.frases || 0} frases de conversaciones guardadas antes y su copia de seguridad. Tus recuerdos se conservan.`, 'Borrar'];
    confirmar(textos[0], textos[1], async () => {
      const a = api();
      const r = a && a.cerebro_limpiar ? await a.cerebro_limpiar(que) : null;
      if (window.mostrarToast) window.mostrarToast(r && r.ok ? 'La memoria quedó limpia.' : ((r && r.error) || 'No se pudo limpiar'),
        r && r.ok ? 'success' : 'error', r && r.ok ? 'Listo' : 'Error');
      cargarLateral();
      if (red.abierta) cargarRed();
    }, textos[2]);
  }

  // La barra lateral NO reacciona a lo que VIERNES piensa o busca (ni avisos, ni tarjetas que se abren, ni
  // desplazamientos): solo se actualiza en silencio cuando cambia lo guardado. La actividad se ve en la red.
  function mostrarActividad() {}

  // ================================================================ RED NEURONAL (cápsula 2D)
  // Todo lo de la memoria queda «encapsulado» dentro de una membrana circular. Núcleo en el centro, categorías
  // (hexágonos) en el anillo interior, recuerdos (neuronas) en el exterior. Nada se mueve solo: lo que arrastras
  // se queda donde lo sueltas (se recuerda entre sesiones). Las animaciones solo cuentan lo que de verdad pasa.
  const R_CAT = 170, R_MEM = 300, R_MEMB = 390;
  const MONO = '"JetBrains Mono", "Cascadia Mono", Consolas, monospace';
  const CLAVE_POS = 'cb_pos_v2';
  const red = {
    nodos: [], porId: new Map(), enlaces: [], vecinos: new Map(), porPar: new Map(),
    viajes: [], ondas: [], barridos: [], registro: [],
    cam: { x: 0, y: 0, z: 1 }, w: 0, h: 0, dpr: 1, abierta: false, raf: 0,
    hover: null, sel: null, arrastre: null, cargando: false, pendientes: [],
    pensando: 0, buscando: null, membrana: 0, ajustada: false,
  };
  const leerPos = () => { try { return JSON.parse(localStorage.getItem(CLAVE_POS) || '{}'); } catch (e) { return {}; } };
  const guardarPos = () => {
    const p = {};
    red.nodos.forEach((n) => { if (n.movido) p[n.id] = [Math.round(n.x), Math.round(n.y)]; });
    localStorage.setItem(CLAVE_POS, JSON.stringify(p));
  };

  function construir(g) {
    const viejos = red.porId, pos = leerPos();
    red.nodos = []; red.porId = new Map(); red.enlaces = []; red.vecinos = new Map(); red.porPar = new Map();
    // Neurona «Chats»: no es un tema de la memoria; al tocarla se abren los chats guardados.
    g = Object.assign({}, g, { nodos: (g.nodos || []).concat([{ id: 'chats', tipo: 'categoria', cat: 'chats', label: 'Chats' }]),
      enlaces: (g.enlaces || []).concat([['nucleo', 'chats']]) });
    (g.nodos || []).forEach((n) => {
      const prev = viejos.get(n.id);
      const nodo = Object.assign({}, n, {
        x: NaN, y: NaN, act: prev ? prev.act : 0, nace: prev ? 1 : (viejos.size ? 0 : 1), movido: false,
        color: n.tipo === 'nucleo' ? NUCLEO : infoCat(n.cat).color,
      });
      if (prev && prev.movido) { nodo.x = prev.x; nodo.y = prev.y; nodo.movido = true; }
      else if (pos[n.id]) { nodo.x = pos[n.id][0]; nodo.y = pos[n.id][1]; nodo.movido = true; }
      red.nodos.push(nodo); red.porId.set(n.id, nodo); red.vecinos.set(n.id, []);
    });
    (g.enlaces || []).forEach(([a, b]) => {
      const A = red.porId.get(a), B = red.porId.get(b);
      const k = a < b ? a + '|' + b : b + '|' + a;
      if (!A || !B || red.porPar.has(k)) return;
      const e = { a: A, b: B, asoc: A.tipo === 'dato' && B.tipo === 'dato', act: 0 };
      red.enlaces.push(e); red.porPar.set(k, e);
      red.vecinos.get(a).push(b); red.vecinos.get(b).push(a);
      if (B.tipo === 'dato' && A.tipo === 'categoria') B.padre = A;
    });
    colocar(false);
    if (!viejos.size) encuadrar();                     // primera carga: que todo quepa en pantalla
    if (red.sel) red.sel = red.porId.get(red.sel.id) || null;
    pintarLado();
  }

  // ---------------------------------------------------------------- disposición SIN SOLAPES
  // Cada nodo ocupa una «caja» que incluye su círculo y su etiqueta (medida de verdad con measureText).
  // Los recuerdos llevan la etiqueta hacia fuera (a la derecha o a la izquierda según su lado), así crecen
  // hacia el espacio libre en vez de amontonarse debajo. Tras colocar, una relajación separa cualquier caja que
  // aún se toque. Las etiquetas escalan con el zoom, así que lo que no se pisa a un zoom no se pisa a ninguno.
  const FUENTE_DATO = '11.5px Inter, "Segoe UI", sans-serif';
  const FUENTE_CAT = `600 10px ${MONO}`;
  const _medidor = document.createElement('canvas').getContext('2d');
  const _anchos = new Map();
  function ancho(txt, fuente) {
    const k = fuente + '|' + txt;
    if (!_anchos.has(k)) { _medidor.font = fuente; _anchos.set(k, _medidor.measureText(txt).width); }
    return _anchos.get(k);
  }
  function textoNodo(n) {
    let t = n.tipo === 'nucleo' ? 'V.I.E.R.N.E.S' : (n.label || '');
    if (n.tipo === 'dato') t = t.charAt(0).toUpperCase() + t.slice(1);
    else t = t.toUpperCase();
    return t.length > 34 ? t.slice(0, 33) + '…' : t;
  }
  const radioBase = (n) => (n.tipo === 'nucleo' ? 15 : n.tipo === 'categoria' ? 10 : 7 + Math.min(3, Math.sqrt(n.peso || 0)));
  const ladoDerecho = (n) => n.x >= 0;               // los recuerdos de la mitad derecha llevan la etiqueta a la derecha

  // Caja en coordenadas del mundo (a zoom 1 coincide con píxeles de pantalla).
  function caja(n) {
    const r = radioBase(n);
    if (n.tipo === 'nucleo') return [n.x - 48, n.y - 48, n.x + 48, n.y + 56];
    if (n.tipo === 'categoria') {
      const w = Math.max(2 * r, ancho(textoNodo(n), FUENTE_CAT)) / 2 + 4;
      return [n.x - w, n.y - r - 4, n.x + w, n.y + r + 24];
    }
    const w = ancho(textoNodo(n), FUENTE_DATO), h = Math.max(r, 9) + 3;
    return ladoDerecho(n) ? [n.x - r - 4, n.y - h, n.x + r + 8 + w + 4, n.y + h]
                          : [n.x - r - 8 - w - 4, n.y - h, n.x + r + 4, n.y + h];
  }

  const R_CAT2 = 200;
  // Pseudoazar estable (0..1) a partir de un texto: la nube es irregular pero no cambia cada vez que abres.
  function azar(id, sal) {
    let h = 2166136261 ^ sal;
    for (const ch of String(id)) { h ^= ch.charCodeAt(0); h = Math.imul(h, 16777619); }
    h ^= h >>> 13; h = Math.imul(h, 0x5bd1e995); h ^= h >>> 15;
    return (h >>> 0) / 4294967296;
  }
  function colocar(todo) {
    const nuc = red.porId.get('nucleo');
    if (nuc) { nuc.x = 0; nuc.y = 0; }
    const cats = red.nodos.filter((n) => n.tipo === 'categoria');
    // Cada tema recibe un sector proporcional a cuántos recuerdos tiene: los grandes no se aprietan.
    const pesos = cats.map((c) => Math.max(1.6, red.nodos.filter((h) => h.padre === c).length));
    const total = pesos.reduce((s, p) => s + p, 0) || 1;
    let a0 = -Math.PI / 2 - (pesos[0] / total) * Math.PI;
    cats.forEach((c, i) => {
      const sector = (pesos[i] / total) * Math.PI * 2, ang = a0 + sector / 2;
      a0 += sector;
      c.ang = ang;
      if (todo || isNaN(c.x)) {
        // el tema también, algo fuera de su sitio exacto (solo al colocarlo, nunca al recargar)
        const R0 = R_CAT2 + (azar(c.id, 3) - 0.5) * 50, a0 = ang + (azar(c.id, 4) - 0.5) * 0.25;
        c.x = Math.cos(a0) * R0; c.y = Math.sin(a0) * R0;
        if (todo) c.movido = false;
      }
      const hijos = red.nodos.filter((h) => h.padre === c && (todo || isNaN(h.x)));
      // Nube orgánica: cada recuerdo cae en un punto «al azar» (pero siempre el mismo: se deriva de su id)
      // dentro de una mancha alrededor de su tema. Más recuerdos → mancha más profunda. Después la relajación
      // separa lo que se toque, así que queda desordenado como un cerebro pero sin textos encimados.
      const todos = red.nodos.filter((h) => h.padre === c).length;
      const fondo = 110 + todos * 16;
      hijos.forEach((h) => {
        const r1 = azar(h.id, 1), r2 = azar(h.id, 2);
        const a = ang + (r1 - 0.5) * sector * 0.9;
        const R = R_CAT2 + 70 + Math.sqrt(r2) * fondo;          // sqrt: reparto uniforme en el área
        h.x = c.x + Math.cos(a) * R - Math.cos(ang) * R_CAT2;
        h.y = c.y + Math.sin(a) * R - Math.sin(ang) * R_CAT2;
        if (todo) h.movido = false;
      });
    });
    red.nodos.forEach((n) => { if (isNaN(n.x)) { n.x = 0; n.y = 0; } });
    relajar(400);
    red.nodos.forEach((n) => { n.tx = undefined; });
  }

  // Separa las cajas que se tocan. Lo que el usuario movió a mano y el núcleo no se mueven: los demás se apartan.
  function relajar(iter) {
    const N = red.nodos, PAD = 6;
    for (let it = 0; it < iter; it++) {
      let choques = 0;
      const B = N.map(caja);
      for (let i = 0; i < N.length; i++) {
        for (let j = i + 1; j < N.length; j++) {
          const a = B[i], b = B[j];
          const ox = Math.min(a[2], b[2]) - Math.max(a[0], b[0]) + PAD;
          const oy = Math.min(a[3], b[3]) - Math.max(a[1], b[1]) + PAD;
          if (ox <= 0 || oy <= 0) continue;
          choques++;
          const fijoI = N[i].tipo === 'nucleo' || N[i].movido, fijoJ = N[j].tipo === 'nucleo' || N[j].movido;
          if (fijoI && fijoJ) continue;
          const cxA = (a[0] + a[2]) / 2, cyA = (a[1] + a[3]) / 2, cxB = (b[0] + b[2]) / 2, cyB = (b[1] + b[3]) / 2;
          // Se empuja por el eje de menor solape (lo más corto para dejar de tocarse); en empate o centros
          // iguales se usa el azar estable para no apilar todo en una línea recta.
          let dx = 0, dy = 0;
          const sx = cxB === cxA ? (azar(N[j].id, it) < 0.5 ? -1 : 1) : (cxB > cxA ? 1 : -1);
          const sy = cyB === cyA ? (azar(N[j].id, it + 7) < 0.5 ? -1 : 1) : (cyB > cyA ? 1 : -1);
          if (oy < ox) dy = sy * oy; else dx = sx * ox;
          const ri = fijoI ? 0 : fijoJ ? 1 : (N[i].tipo === 'categoria' ? 0.25 : 0.5);
          const rj = fijoJ ? 0 : 1 - ri;
          N[i].x -= dx * ri * 0.6; N[i].y -= dy * ri * 0.6;
          N[j].x += dx * rj * 0.6; N[j].y += dy * rj * 0.6;
          B[i] = caja(N[i]); B[j] = caja(N[j]);
        }
      }
      if (!choques) break;
    }
  }

  // Tras soltar un nodo: los demás se apartan con una transición suave (no a saltos).
  function relajarSuave() {
    const antes = red.nodos.map((n) => [n.x, n.y]);
    relajar(120);
    red.nodos.forEach((n, i) => {
      n.tx = n.x; n.ty = n.y;
      [n.x, n.y] = antes[i];
    });
  }

  function encuadrar() {
    if (!red.w || !red.h || !red.nodos.length) { red.cam = { x: 0, y: 0, z: 1 }; return; }
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    red.nodos.forEach((n) => { const b = caja(n); x0 = Math.min(x0, b[0]); y0 = Math.min(y0, b[1]); x1 = Math.max(x1, b[2]); y1 = Math.max(y1, b[3]); });
    // Margen abajo para la línea de ayuda: nada queda debajo de ella al abrir.
    const z = Math.max(0.5, Math.min(1.25, (red.w - 80) / (x1 - x0), (red.h - 120) / (y1 - y0)));
    red.cam = { x: (x0 + x1) / 2, y: (y0 + y1) / 2 + 14 / z, z };
  }

  const aPant = (x, y) => [(x - red.cam.x) * red.cam.z + red.w / 2, (y - red.cam.y) * red.cam.z + red.h / 2];
  const aMundo = (px, py) => [(px - red.w / 2) / red.cam.z + red.cam.x, (py - red.h / 2) / red.cam.z + red.cam.y];

  // ---------------------------------------------------------------- animaciones (solo eventos reales)
  const SEG = 380, PAUSA = 520;
  function ruta(destino) {
    const n = red.porId.get(destino);
    if (!n || destino === 'nucleo') return null;
    const c = [red.porId.get('nucleo')];
    if (n.tipo === 'dato' && n.padre) c.push(n.padre);
    c.push(n);
    return c;
  }
  function onda(n, color, fuerza) { red.ondas.push({ n, t0: performance.now(), color, f: fuerza || 1 }); }

  // Ida (núcleo → categoría → recuerdo), el recuerdo «responde», y vuelta con la información al núcleo.
  function viaje(destinos, opt) {
    const ahora = performance.now();
    destinos.forEach((id, k) => {
      const c = ruta(id);
      if (!c) return;
      red.viajes.push({ ruta: c, t0: ahora + k * 220, vuelta: opt.vuelta !== false, color: opt.color,
        colorVuelta: opt.colorVuelta || '#ffffff', alLlegar: opt.alLlegar, alVolver: opt.alVolver });
    });
    const nuc = red.porId.get('nucleo');
    if (nuc) { nuc.act = 1; onda(nuc, opt.color, 1.4); }
    red.membrana = 1;
  }

  function avanzarViajes(ahora, ctx) {
    red.viajes = red.viajes.filter((v) => {
      const L = v.ruta.length - 1, ida = L * SEG, total = ida + (v.vuelta ? PAUSA + ida : 0);
      const t = ahora - v.t0;
      if (t < 0) return true;
      // El camino recorrido queda encendido mientras dura el viaje.
      for (let i = 0; i < L; i++) {
        const hecho = t > (i + 1) * SEG || (v.vuelta && t > ida + PAUSA + (L - 1 - i) * SEG);
        if (t > i * SEG) { const e = par(v.ruta[i], v.ruta[i + 1]); if (e) e.act = Math.max(e.act, hecho ? 0.85 : 0.5); }
      }
      if (t > total) {
        if (v.vuelta && !v.volvio) {
          v.volvio = true;
          const nuc = v.ruta[0]; nuc.act = 1; onda(nuc, v.colorVuelta, 1.8); red.membrana = 1;
          if (v.alVolver) v.alVolver(v.ruta[L]);
        }
        return false;
      }
      let A, B, k, color, grande = false;
      if (t <= ida) {
        const s = Math.min(L - 1, Math.floor(t / SEG)); k = (t - s * SEG) / SEG;
        A = v.ruta[s]; B = v.ruta[s + 1]; color = v.color;
        if (k > 0.92 && !B._toc) { B._toc = ahora; B.act = 1; onda(B, v.color, s === L - 1 ? 2 : 1); }
        if (s === L - 1 && k > 0.92 && !v.llego) { v.llego = true; if (v.alLlegar) v.alLlegar(B); }
      } else if (t <= ida + PAUSA) {
        const B2 = v.ruta[L]; B2.act = 1;                            // el recuerdo «responde»: late
        if (!v.latio && t > ida + PAUSA * 0.45) { v.latio = true; onda(B2, '#ffffff', 1.6); }
        return true;
      } else {
        const t2 = t - ida - PAUSA, s = Math.min(L - 1, Math.floor(t2 / SEG)); k = (t2 - s * SEG) / SEG;
        A = v.ruta[L - s]; B = v.ruta[L - s - 1]; color = v.colorVuelta; grande = true;   // paquete con la respuesta
        if (k > 0.92) B.act = 1;
      }
      v.ruta.forEach((n) => { n._toc = n._toc && ahora - n._toc < 300 ? n._toc : 0; });
      cometa(ctx, A, B, k, color, grande);
      return true;
    });
  }
  const par = (A, B) => red.porPar.get(A.id < B.id ? A.id + '|' + B.id : B.id + '|' + A.id);

  function cometa(ctx, A, B, k, color, paquete) {
    const [ax, ay] = aPant(A.x, A.y), [bx, by] = aPant(B.x, B.y);
    const hx = ax + (bx - ax) * k, hy = ay + (by - ay) * k;
    const kt = Math.max(0, k - 0.45), tx = ax + (bx - ax) * kt, ty = ay + (by - ay) * kt;
    ctx.save();
    ctx.globalCompositeOperation = 'lighter';
    const g = ctx.createLinearGradient(tx, ty, hx, hy);
    g.addColorStop(0, rgba(color, 0)); g.addColorStop(1, rgba(color, 1));
    ctx.strokeStyle = g; ctx.lineCap = 'round';
    ctx.lineWidth = 7; ctx.globalAlpha = 0.25; ctx.beginPath(); ctx.moveTo(tx, ty); ctx.lineTo(hx, hy); ctx.stroke();
    ctx.lineWidth = 2.6; ctx.globalAlpha = 1; ctx.beginPath(); ctx.moveTo(tx, ty); ctx.lineTo(hx, hy); ctx.stroke();
    const R = paquete ? 22 : 16;
    const h = ctx.createRadialGradient(hx, hy, 0, hx, hy, R);
    h.addColorStop(0, rgba(color, 1)); h.addColorStop(0.3, rgba(color, 0.5)); h.addColorStop(1, rgba(color, 0));
    ctx.fillStyle = h; ctx.beginPath(); ctx.arc(hx, hy, R, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = '#ffffff'; ctx.beginPath(); ctx.arc(hx, hy, paquete ? 3.4 : 2.6, 0, Math.PI * 2); ctx.fill();
    ctx.restore();
  }

  // Barrido tipo radar desde el núcleo: «está pensando / buscando».
  function barrido(dur, color) { red.barridos.push({ t0: performance.now(), dur: dur || 1400, color: color || NUCLEO }); }

  function anotar(html, color) {
    red.registro.unshift({ html, t: new Date(), color: color || NUCLEO });
    red.registro = red.registro.slice(0, 7);
    const box = $('cbRegistro');
    if (box) box.innerHTML = red.registro.map((r) => `
      <div class="cb-act"><i style="background:${r.color}"></i><div><span>${r.html}</span>
      <time>${r.t.toLocaleTimeString('es-ES', { hour: '2-digit', minute: '2-digit', second: '2-digit' })}</time></div></div>`).join('');
  }
  let _estadoTimer = null;
  function estado(html, ms) {
    const el = $('cbEstado');
    if (!el) return;
    el.innerHTML = html;
    el.classList.add('visible');
    clearTimeout(_estadoTimer);
    _estadoTimer = setTimeout(() => el.classList.remove('visible'), ms || 4000);
  }

  // ---------------------------------------------------------------- dibujo
  function hexagono(ctx, x, y, r) {
    ctx.beginPath();
    for (let i = 0; i < 6; i++) {
      const a = Math.PI / 6 + i * Math.PI / 3;
      i ? ctx.lineTo(x + r * Math.cos(a), y + r * Math.sin(a)) : ctx.moveTo(x + r * Math.cos(a), y + r * Math.sin(a));
    }
    ctx.closePath();
  }

  function dibujar() {
    const cv = $('cerebroCanvas');
    if (!cv) return;
    const ctx = cv.getContext('2d');
    const ahora = performance.now(), t = ahora / 1000, z = red.cam.z;
    red.nodos.forEach((n) => {                         // transición hacia el sitio que dejó libre la relajación
      if (n.tx === undefined) return;
      n.x += (n.tx - n.x) * 0.18; n.y += (n.ty - n.y) * 0.18;
      if (Math.abs(n.tx - n.x) + Math.abs(n.ty - n.y) < 0.3) { n.x = n.tx; n.y = n.ty; n.tx = undefined; }
    });
    ctx.setTransform(red.dpr, 0, 0, red.dpr, 0, 0);
    ctx.clearRect(0, 0, red.w, red.h);
    const [cx, cy] = aPant(0, 0);
    const foco = red.sel ? new Set([red.sel.id, ...(red.vecinos.get(red.sel.id) || [])]) : null;
    red.membrana *= 0.97;
    red.pensando *= 0.985;

    // --- Fondo: solo un brillo suave alrededor del núcleo (sin anillo exterior: los recuerdos no quedan «encerrados»).
    const RM = R_MEMB * z;
    const acento = colorTema();
    const fondo = ctx.createRadialGradient(cx, cy, 0, cx, cy, RM * 1.1);
    fondo.addColorStop(0, `rgba(14,60,78,${0.28 + red.pensando * 0.25 + red.membrana * 0.12})`);
    fondo.addColorStop(0.5, 'rgba(24,24,25,0.14)');
    fondo.addColorStop(1, 'rgba(14,14,14,0)');
    ctx.fillStyle = fondo; ctx.fillRect(0, 0, red.w, red.h);

    // --- Barridos de radar (pensando / buscando).
    red.barridos = red.barridos.filter((b) => {
      const k = (ahora - b.t0) / b.dur;
      if (k > 1) return false;
      const a0 = -Math.PI / 2 + k * Math.PI * 2, al = Math.sin(k * Math.PI);
      // El barrido se desvanece hacia fuera (sin borde duro), así no dibuja un círculo.
      ctx.save();
      const mascara = ctx.createRadialGradient(cx, cy, 0, cx, cy, RM);
      mascara.addColorStop(0, rgba(b.color, 0.24 * al)); mascara.addColorStop(1, rgba(b.color, 0));
      ctx.fillStyle = mascara;
      ctx.beginPath(); ctx.moveTo(cx, cy); ctx.arc(cx, cy, RM, a0 - 0.55, a0); ctx.closePath(); ctx.fill();
      const linea = ctx.createLinearGradient(cx, cy, cx + Math.cos(a0) * RM, cy + Math.sin(a0) * RM);
      linea.addColorStop(0, rgba(b.color, 0.8 * al)); linea.addColorStop(1, rgba(b.color, 0));
      ctx.strokeStyle = linea; ctx.lineWidth = 1.4;
      ctx.beginPath(); ctx.moveTo(cx, cy); ctx.lineTo(cx + Math.cos(a0) * RM, cy + Math.sin(a0) * RM); ctx.stroke();
      ctx.restore();
      return true;
    });
    if (red.buscando && ahora - red.buscando.t0 < 6000 && !red.barridos.length) barrido(1300);

    // --- Enlaces.
    red.enlaces.forEach((e) => {
      const [x1, y1] = aPant(e.a.x, e.a.y), [x2, y2] = aPant(e.b.x, e.b.y);
      const enFoco = foco && foco.has(e.a.id) && foco.has(e.b.id);
      let a = e.asoc ? 0.18 : 0.2, w = 1, col = acento;
      if (foco) { a = enFoco ? 0.75 : 0.05; if (enFoco) { col = red.sel.color; w = 1.5; } }
      if (e.act > 0.02) { a = Math.max(a, 0.3 + e.act * 0.7); w = Math.max(w, 1.2 + e.act * 1.8); col = acento; }
      e.act *= 0.985;
      a *= Math.min(e.a.nace, e.b.nace);
      ctx.strokeStyle = rgba(col, a); ctx.lineWidth = w;
      if (e.asoc && e.act < 0.02 && !enFoco) ctx.setLineDash([3, 5]);
      ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
      ctx.setLineDash([]);
    });

    avanzarViajes(ahora, ctx);

    // --- Ondas.
    ctx.save(); ctx.globalCompositeOperation = 'lighter';
    red.ondas = red.ondas.filter((o) => {
      const k = (ahora - o.t0) / 1100;
      if (k > 1) return false;
      const [ox, oy] = aPant(o.n.x, o.n.y);
      ctx.strokeStyle = rgba(o.color, (1 - k) * 0.9); ctx.lineWidth = 2 * (1 - k) + 0.6;
      ctx.beginPath(); ctx.arc(ox, oy, (10 + k * 34 * o.f) * Math.max(0.7, z), 0, Math.PI * 2); ctx.stroke();
      return true;
    });
    ctx.restore();

    // --- Nodos.
    const zs = Math.max(0.5, Math.min(2, z));
    red.nodos.forEach((n) => {
      n.nace = Math.min(1, n.nace + 0.035);
      const [x, y] = aPant(n.x, n.y);
      const al = (foco && !foco.has(n.id) ? 0.25 : 1) * n.nace;
      const marcado = n === red.sel || n === red.hover;
      ctx.globalAlpha = al;
      if (n.tipo === 'nucleo') {
        const R = 15 * zs * (1 + Math.sin(t * 2) * 0.04 + n.act * 0.3 + red.pensando * 0.15);
        const g = ctx.createRadialGradient(x, y, 0, x, y, R * 4.5);
        g.addColorStop(0, rgba(NUCLEO, 0.55 + n.act * 0.3)); g.addColorStop(0.3, rgba(NUCLEO, 0.14 + n.act * 0.2)); g.addColorStop(1, rgba(NUCLEO, 0));
        ctx.fillStyle = g; ctx.beginPath(); ctx.arc(x, y, R * 4.5, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = '#f0feff'; ctx.beginPath(); ctx.arc(x, y, R * 0.55, 0, Math.PI * 2); ctx.fill();
        const vel = 0.7 + red.pensando * 3;
        ctx.strokeStyle = rgba(NUCLEO, 0.85); ctx.lineWidth = 2;
        ctx.beginPath(); ctx.arc(x, y, R * 1.25, t * vel, t * vel + Math.PI * 1.1); ctx.stroke();
        ctx.strokeStyle = rgba(NUCLEO, 0.45); ctx.lineWidth = 1.4;
        ctx.beginPath(); ctx.arc(x, y, R * 1.75, -t * vel * 0.7, -t * vel * 0.7 + Math.PI * 0.8); ctx.stroke();
        ctx.strokeStyle = rgba(NUCLEO, 0.18); ctx.lineWidth = 1;
        ctx.beginPath(); ctx.arc(x, y, R * 2.3, 0, Math.PI * 2); ctx.stroke();
      } else if (n.tipo === 'categoria') {
        const R = 10 * zs * (1 + n.act * 0.25);
        if (n.act > 0.03 || marcado) {
          const g = ctx.createRadialGradient(x, y, 0, x, y, R * 3.5);
          g.addColorStop(0, rgba(n.color, 0.45 * Math.max(n.act, marcado ? 0.5 : 0))); g.addColorStop(1, rgba(n.color, 0));
          ctx.fillStyle = g; ctx.beginPath(); ctx.arc(x, y, R * 3.5, 0, Math.PI * 2); ctx.fill();
        }
        hexagono(ctx, x, y, R); ctx.fillStyle = '#141415'; ctx.fill();
        ctx.strokeStyle = n.color; ctx.lineWidth = marcado ? 2 : 1.5; ctx.stroke();
        hexagono(ctx, x, y, R * 0.42); ctx.fillStyle = n.color; ctx.fill();
      } else {
        const R = (7 + Math.min(3, Math.sqrt(n.peso || 0))) * zs * (1 + n.act * 0.45);
        if (n.act > 0.03 || marcado) {
          const g = ctx.createRadialGradient(x, y, 0, x, y, R * 4);
          g.addColorStop(0, rgba(n.color, 0.6 * Math.max(n.act, marcado ? 0.45 : 0))); g.addColorStop(1, rgba(n.color, 0));
          ctx.fillStyle = g; ctx.beginPath(); ctx.arc(x, y, R * 4, 0, Math.PI * 2); ctx.fill();
        }
        ctx.fillStyle = '#18181a'; ctx.beginPath(); ctx.arc(x, y, R, 0, Math.PI * 2); ctx.fill();
        ctx.strokeStyle = rgba(n.color, 0.55 + n.act * 0.45 + (marcado ? 0.3 : 0)); ctx.lineWidth = 1.4;
        ctx.beginPath(); ctx.arc(x, y, R, 0, Math.PI * 2); ctx.stroke();
        ctx.fillStyle = n.act > 0.3 || marcado ? '#ffffff' : n.color;
        ctx.beginPath(); ctx.arc(x, y, R * 0.36, 0, Math.PI * 2); ctx.fill();
      }
      ctx.globalAlpha = 1;
      n.act *= 0.982;
    });

    // --- Etiquetas.
    // Mismas fuentes y posiciones que usa `caja()` (escaladas con el zoom): así lo que la disposición separó,
    // en pantalla tampoco se pisa. Lo destacado cambia de COLOR, no de grosor (el ancho del texto no varía).
    ctx.lineJoin = 'round';
    red.nodos.forEach((n) => {
      const [x, y] = aPant(n.x, n.y);
      const txt = textoNodo(n);
      const destaca = n.act > 0.25 || n === red.sel || n === red.hover;
      ctx.globalAlpha = (foco && !foco.has(n.id) ? 0.3 : 1) * n.nace;
      ctx.strokeStyle = 'rgba(10,10,10,0.95)'; ctx.lineWidth = 4;
      if (n.tipo === 'dato') {
        const r = radioBase(n) * zs;
        ctx.font = `${11.5 * zs}px Inter, "Segoe UI", sans-serif`;
        ctx.textBaseline = 'middle';
        const der = ladoDerecho(n);
        ctx.textAlign = der ? 'left' : 'right';
        const lx = der ? x + r + 8 * zs : x - r - 8 * zs;
        ctx.fillStyle = destaca ? '#ffffff' : 'rgba(186,214,224,0.85)';
        ctx.strokeText(txt, lx, y); ctx.fillText(txt, lx, y);
      } else {
        ctx.font = `600 ${(n.tipo === 'nucleo' ? 11 : 10) * zs}px ${MONO}`;
        ctx.textAlign = 'center'; ctx.textBaseline = 'top';
        const dy = y + (n.tipo === 'nucleo' ? 40 : 15) * zs;
        ctx.fillStyle = n.tipo === 'nucleo' ? '#d7fbff' : rgba(n.color, destaca ? 1 : 0.9);
        ctx.strokeText(txt, x, dy); ctx.fillText(txt, x, dy);
      }
      ctx.globalAlpha = 1;
    });

    red.raf = requestAnimationFrame(dibujar);
  }

  // ---------------------------------------------------------------- panel lateral de la ventana
  function pintarLado() {
    const datos = red.nodos.filter((n) => n.tipo === 'dato');
    const cats = red.nodos.filter((n) => n.tipo === 'categoria' && n.id !== 'chats');
    const set = (id, v) => { const el = $(id); if (el) el.textContent = v; };
    set('cbHudRecuerdos', datos.length);
    set('cbHudConexiones', red.enlaces.length);
    set('cbHudCategorias', cats.filter((c) => datos.some((d) => d.padre === c)).length);
    const temas = $('cbTemas');
    if (temas) {
      temas.innerHTML = cats.map((c) => {
        const n = datos.filter((d) => d.padre === c).length;
        return `<button type="button" class="cb-tema${red.sel === c ? ' activo' : ''}" data-id="${esc(c.id)}">
          <i style="background:${c.color};box-shadow:0 0 8px ${c.color}"></i><span>${esc(c.label)}</span><b>${n}</b></button>`;
      }).join('');
      temas.querySelectorAll('.cb-tema').forEach((b) => b.addEventListener('click', () => seleccionar(red.porId.get(b.dataset.id), true)));
    }
    const vacio = $('cbCargando');
    if (vacio) {
      vacio.style.display = datos.length ? 'none' : 'flex';
      vacio.textContent = 'Todavía no hay recuerdos. Cuéntale algo a VIERNES y aparecerá aquí.';
    }
    pintarDetalle();
  }

  function pintarDetalle() {
    const box = $('cbDetalle');
    if (!box) return;
    const n = red.sel;
    if (!n || n.tipo === 'nucleo') { box.hidden = true; return; }
    const vec = (red.vecinos.get(n.id) || []).map((id) => red.porId.get(id)).filter((v) => v && v.tipo !== 'nucleo');
    const filas = n.tipo === 'dato'
      ? `<div class="cb-det-fila"><span>Tema</span><b>${esc(n.padre ? n.padre.label : '')}</b></div>
         <div class="cb-det-fila"><span>Guardado</span><b>${esc(n.fecha || '')}</b></div>
         <div class="cb-det-fila"><span>Consultado</span><b>${n.peso || 0} ${n.peso === 1 ? 'vez' : 'veces'}</b></div>` : '';
    box.hidden = false;
    box.innerHTML = `
      <div class="cb-det-cab">
        <span class="cb-det-tipo" style="color:${n.color}">${n.tipo === 'dato' ? 'Recuerdo' : 'Tema'}</span>
        <button type="button" class="cb-det-cerrar" aria-label="Cerrar detalle">&times;</button>
      </div>
      <div class="cb-det-titulo">${esc(n.label)}</div>
      ${n.detalle ? `<div class="cb-det-valor">${esc(n.detalle)}</div>` : ''}
      ${filas}
      ${vec.length ? `<div class="cb-det-sub">${n.tipo === 'dato' ? 'Conectado con' : 'Recuerdos'}</div><div class="cb-det-vecinos">${vec.map((v) => `
        <button type="button" data-id="${esc(v.id)}"><i style="background:${v.color}"></i>${esc(v.label)}</button>`).join('')}</div>` : ''}
      ${n.tipo === 'dato' ? '<button type="button" class="cb-det-olvidar">Olvidar este recuerdo</button>' : ''}`;
    box.querySelector('.cb-det-cerrar').addEventListener('click', () => seleccionar(null));
    box.querySelectorAll('.cb-det-vecinos button').forEach((b) => b.addEventListener('click', () => seleccionar(red.porId.get(b.dataset.id), true)));
    const olv = box.querySelector('.cb-det-olvidar');
    if (olv) olv.addEventListener('click', () => borrarDato(+n.id.slice(2), n.label));
  }

  function seleccionar(n, iluminar) {
    if (n && n.id === 'chats') { onda(n, n.color, 1.2); abrirChats(); return; }
    red.sel = n || null;
    if (n && iluminar) { n.act = 1; onda(n, n.color, 1.2); }
    pintarLado();
  }

  function nodoEn(px, py) {
    let mejor = null, md = Infinity;
    const zs = Math.max(0.5, Math.min(2, red.cam.z));
    red.nodos.forEach((n) => {
      const [x, y] = aPant(n.x, n.y);
      const d = Math.hypot(x - px, y - py), lim = (n.tipo === 'nucleo' ? 26 : 15) * zs;
      if (d < lim && d < md) { md = d; mejor = n; }
    });
    return mejor;
  }

  // ---------------------------------------------------------------- ventana
  function ajustarLienzo() {
    const cv = $('cerebroCanvas');
    if (!cv) return;
    red.dpr = window.devicePixelRatio || 1;
    red.w = cv.clientWidth; red.h = cv.clientHeight;      // tamaño de maquetación (sin la escala de la animación)
    cv.width = Math.max(1, Math.round(red.w * red.dpr));
    cv.height = Math.max(1, Math.round(red.h * red.dpr));
    if (!red.ajustada && red.w) { encuadrar(); red.ajustada = true; }
  }

  async function cargarRed() {
    const a = api();
    if (!a || !a.cerebro_grafo || red.cargando) return;
    red.cargando = true;
    try {
      const g = await a.cerebro_grafo();
      if (g && g.ok) {
        construir(g);
        const pend = red.pendientes; red.pendientes = [];
        pend.forEach(aplicarPulso);
      }
    } catch (e) { /* se reintenta al reabrir */ }
    red.cargando = false;
  }

  function abrirRed() {
    const ov = $('cerebroOverlay');
    if (!ov) return;
    ov.classList.remove('hidden');
    red.abierta = true;
    ajustarLienzo();
    if (!red.raf) red.raf = requestAnimationFrame(dibujar);
    cargarRed();
  }
  function alCerrarRed() {
    red.abierta = false;
    if (red.raf) cancelAnimationFrame(red.raf);
    red.raf = 0;
  }

  // ================================================================ CHATS (carpetas General y Diario)
  const CH = { carpeta: 'general', lista: [], abierto: null };
  const ROL = { usuario: 'Tú', viernes: 'VIERNES', herramienta: '' };

  async function abrirChats() {
    const box = $('cbChats');
    if (!box) return;
    box.hidden = false;
    await cargarChats();
    cargarLocales();
  }
  async function cargarChats() {
    const a = api();
    if (!a || !a.chats_lista) return;
    let lista = [];
    try { const r = await a.chats_lista(); lista = (r && r.ok && r.chats) || []; } catch (e) { /* vacío */ }
    const firma = (l) => l.map((c) => c.id + ':' + c.mensajes).join(',');
    if (CH.lista.length && firma(lista) === firma(CH.lista)) return;      // nada nuevo: no repintar
    const antes = CH.lista.find((x) => x.id === CH.abierto), ahora = lista.find((x) => x.id === CH.abierto);
    CH.lista = lista;
    pintarChats();
    if (ahora && antes && ahora.mensajes !== antes.mensajes) abrirChat(ahora.id);
  }
  // Rutas (C:\...\index.html) y localhost de los mensajes se vuelven links que abre VIERNES.
  const RE_LINK = /https?:\/\/(?:localhost|127\.0\.0\.1)(?::\d+)?[^\s<>"']*|[A-Za-z]:\\(?:[^\s<>"|?*\\]+(?: [^\s<>"|?*\\]+)*\\)*[^\s<>"|?*\\]*/g;
  function conLinks(html) {
    return html.replace(RE_LINK, (m) => {
      const t = m.replace(/[.,;:)]+$/, ''), resto = m.slice(t.length);
      return `<a href="#" class="cbc-link" data-ir="${t}">${t}</a>${resto}`;
    });
  }
  function pintarChats() {
    document.querySelectorAll('#cbChats .cbc-carpetas button').forEach((b) => b.classList.toggle('activa', b.dataset.carpeta === CH.carpeta));
    const nota = $('cbcNota');
    if (nota) nota.textContent = CH.carpeta === 'diario'
      ? 'La plática del día a día. Cada chat se borra solo 24 h después de crearse.'
      : 'Lo que le pediste crear o trabajar. Se guarda completo y no se borra solo.';
    const items = CH.lista.filter((c) => c.carpeta === CH.carpeta);
    const cont = $('cbcItems');
    if (!cont) return;
    cont.innerHTML = items.length ? items.map((c) => `
      <button type="button" class="cbc-item${CH.abierto === c.id ? ' activa' : ''}" data-id="${c.id}">
        <span class="cbc-it-tit">${esc(c.titulo || 'Chat')}</span>
        <span class="cbc-it-meta">${esc(c.fecha)} · ${c.mensajes} mensajes · ${esc(c.modelo || 'Gemini Live')}${
          c.borra_en_h != null ? ` · se borra en ${c.borra_en_h} h` : ''}</span>
      </button>`).join('') : '<div class="cbc-vacio">Todavía no hay chats aquí.</div>';
    cont.querySelectorAll('.cbc-item').forEach((b) => b.addEventListener('click', () => abrirChat(+b.dataset.id)));
  }
  async function abrirChat(id) {
    const a = api(), v = $('cbcVista');
    if (!a || !a.chat_abrir || !v) return;
    CH.abierto = id; pintarChats();
    const c = CH.lista.find((x) => x.id === id) || {};
    let msgs = [];
    try { const r = await a.chat_abrir(id); msgs = (r && r.ok && r.mensajes) || []; } catch (e) { /* vacío */ }
    v.innerHTML = `
      <div class="cbc-vcab">
        <div><b>${esc(c.titulo || 'Chat')}</b>
          <span>${esc(c.fecha || '')} · Responde: ${esc(c.modelo || 'Gemini Live')}${
            (c.herramientas || []).length ? ' · Herramientas: ' + esc(c.herramientas.join(', ')) : ''}</span></div>
        ${c.puente ? '<button type="button" class="cbc-borrar cbc-abrir">Seguir en la app</button>' : ''}
        <button type="button" class="cbc-borrar">Borrar chat</button>
      </div>
      <div class="cbc-msgs">${msgs.map((m) => m.rol === 'herramienta'
        ? `<div class="cbc-tool"><i></i>${conLinks(esc(m.texto))}</div>`
        : `<div class="cbc-msg ${m.rol === 'usuario' ? 'yo' : 'ia'}">
             <div class="cbc-quien">${ROL[m.rol] || esc(m.rol)} · ${esc(m.hora)}${m.modelo && m.rol !== 'usuario' ? ' · ' + esc(m.modelo) : ''}</div>
             <div class="cbc-txt">${conLinks(esc(m.texto))}</div></div>`).join('')}</div>`;
    v.querySelectorAll('.cbc-link').forEach((l) => l.addEventListener('click', async (ev) => {
      ev.preventDefault();
      try { const r = await a.abrir_enlace(l.dataset.ir); if (r && !r.ok) l.title = r.error || 'No se pudo abrir'; }
      catch (e) { /* nada */ }
    }));
    const lst = v.querySelector('.cbc-msgs'); if (lst) lst.scrollTop = lst.scrollHeight;
    const ab = v.querySelector('.cbc-abrir');
    if (ab) ab.addEventListener('click', async () => {
      try { const r = await a.chat_externo(id); if (r && !r.ok) ab.textContent = r.error || 'No se pudo abrir'; }
      catch (e) { ab.textContent = 'No se pudo abrir'; }
    });
    v.querySelector('.cbc-borrar:not(.cbc-abrir)').addEventListener('click', () => confirmar('Borrar chat',
      c.puente ? 'Se borra la copia de VIERNES. El trabajo y la sesión siguen en ' + ((c.modelo || '').split(' · ')[0] || 'la app') + '.'
               : 'Se borra este chat completo y no se puede recuperar.', async () => {
        try { await a.chat_borrar(id); } catch (e) { /* nada */ }
        CH.abierto = null; v.innerHTML = '<div class="cbc-vacio">Elige un chat</div>'; cargarChats();
      }));
  }
  async function cargarLocales() {
    const a = api(), box = $('cbcLocales');
    if (!a || !a.herramientas_locales || !box) return;
    let l = [];
    try { const r = await a.herramientas_locales(false); l = (r && r.ok && r.lista) || []; } catch (e) { /* nada */ }
    box.innerHTML = l.map((h) => `<div class="cbc-local${h.instalado ? ' si' : ''}"><i></i><span>${esc(h.nombre)}</span><em>${
      h.instalado ? esc(h.version || 'instalado') : 'no detectado'}</em></div>`).join('');
  }

  function enganchar() {
    const ov = $('cerebroOverlay'), cv = $('cerebroCanvas');
    ['cbBtnRed', 'btnCerebroSidebar'].forEach((id) => { const b = $(id); if (b) b.addEventListener('click', abrirRed); });
    if (ov) new MutationObserver(() => { if (ov.classList.contains('hidden') && red.abierta) alCerrarRed(); })
      .observe(ov, { attributes: true, attributeFilter: ['class'] });
    const bch = $('cbBtnChats');
    if (bch) bch.addEventListener('click', abrirChats);
    // En vivo: mientras Chats está abierto, revisa cada 3 s si hay mensajes nuevos (una consulta local, sin IA).
    setInterval(() => { const b = $('cbChats'); if (b && !b.hidden && !document.hidden) cargarChats(); }, 3000);
    const cx = $('cbcCerrar');
    if (cx) cx.addEventListener('click', () => { $('cbChats').hidden = true; });
    document.querySelectorAll('#cbChats .cbc-carpetas button').forEach((b) => b.addEventListener('click', () => {
      CH.carpeta = b.dataset.carpeta; pintarChats();
    }));
    const reorg = $('cbReorganizar');
    if (reorg) reorg.addEventListener('click', () => {
      localStorage.removeItem(CLAVE_POS);
      red.nodos.forEach((n) => { n.movido = false; if (n.tipo !== 'nucleo') { n.x = NaN; n.y = NaN; } });
      colocar(true); encuadrar();
    });
    const rec = $('cbRecargar');
    if (rec) rec.addEventListener('click', () => {
      cargarRed(); cargarLateral();
      const b = $('cbChats');
      if (b && !b.hidden) { CH.lista = []; cargarChats().then(() => { if (CH.abierto) abrirChat(CH.abierto); }); }
    });
    const carpeta = $('cbAbrirCarpeta');
    if (carpeta) carpeta.addEventListener('click', () => { const a = api(); if (a && a.cerebro_abrir_carpeta) a.cerebro_abrir_carpeta(); });
    const hist = $('cbLimpiarHist');
    if (hist) hist.addEventListener('click', () => limpiar('conversaciones'));
    const vaciar = $('cbVaciar');
    if (vaciar) vaciar.addEventListener('click', () => limpiar('todo'));

    if (!cv) return;
    const pos = (e) => {
      const r = cv.getBoundingClientRect();
      return [(e.clientX - r.left) * (red.w / (r.width || 1)), (e.clientY - r.top) * (red.h / (r.height || 1))];
    };
    if (window.ResizeObserver) new ResizeObserver(() => { if (red.abierta) ajustarLienzo(); }).observe(cv);
    cv.addEventListener('mousedown', (e) => {
      const [x, y] = pos(e), n = nodoEn(x, y);
      // Al arrastrar una categoría se lleva sus recuerdos: el grupo se mueve junto.
      const grupo = n && n.tipo === 'categoria' ? red.nodos.filter((h) => h.padre === n) : [];
      red.arrastre = { nodo: n && n.tipo !== 'nucleo' ? n : null, grupo, sobre: n, x, y, ux: x, uy: y, movio: false };
    });
    window.addEventListener('mouseup', () => {
      const a = red.arrastre;
      if (!a) return;
      red.arrastre = null;
      cv.classList.remove('arrastrando');
      if (a.movio && a.nodo) { guardarPos(); relajarSuave(); }    // se queda donde lo soltaste; los demás se apartan
      if (!a.movio) seleccionar(a.sobre && a.sobre.tipo !== 'nucleo' && red.sel !== a.sobre ? a.sobre : null, true);
    });
    cv.addEventListener('mousemove', (e) => {
      const [x, y] = pos(e), a = red.arrastre;
      if (a) {
        if (Math.abs(x - a.x) + Math.abs(y - a.y) > 3) { a.movio = true; cv.classList.add('arrastrando'); }
        if (a.movio) {
          const dx = (x - a.ux) / red.cam.z, dy = (y - a.uy) / red.cam.z;
          if (a.nodo) {
            [a.nodo, ...a.grupo].forEach((n) => { n.x += dx; n.y += dy; n.movido = true; });
          } else { red.cam.x -= dx; red.cam.y -= dy; }
        }
        a.ux = x; a.uy = y;
      }
      red.hover = nodoEn(x, y);
      if (!a) cv.style.cursor = red.hover ? (red.hover.tipo === 'nucleo' ? 'default' : 'pointer') : 'grab';
    });
    cv.addEventListener('mouseleave', () => { red.hover = null; });
    cv.addEventListener('dblclick', () => encuadrar());
    cv.addEventListener('wheel', (e) => {
      e.preventDefault();
      const [px, py] = pos(e), [mx, my] = aMundo(px, py);
      const z = Math.min(3, Math.max(0.35, red.cam.z * (e.deltaY < 0 ? 1.1 : 1 / 1.1)));
      red.cam.z = z;
      red.cam.x = mx - (px - red.w / 2) / z;
      red.cam.y = my - (py - red.h / 2) / z;
    }, { passive: false });
  }

  // ================================================================ EVENTOS EN VIVO
  function aplicarPulso(ev) {
    const dest = (ev.datos || []).map((i) => 'h:' + i).filter((id) => red.porId.has(id));
    const nuc = red.porId.get('nucleo');
    if (ev.tipo === 'pensando') {
      red.pensando = 1; red.membrana = 0.6; barrido(1100);
      if (nuc) { nuc.act = 1; onda(nuc, NUCLEO, 1.2); }
    } else if (ev.tipo === 'consultando') {
      red.buscando = { t0: performance.now() }; red.pensando = 1; barrido(1300);
      estado(`Buscando en la memoria <b>«${esc(ev.consulta || '')}»</b>`, 6000);
      red.nodos.filter((n) => n.tipo === 'categoria').forEach((c, i) => setTimeout(() => {
        c.act = Math.max(c.act, 0.5); const e = par(nuc, c); if (e) e.act = 0.6;
      }, i * 90));
    } else if (ev.tipo === 'busqueda' || ev.tipo === 'asociacion' || ev.tipo === 'reforzado') {
      red.buscando = null;
      if (!dest.length) {
        if (ev.tipo === 'busqueda') estado(`Sin recuerdos sobre <b>«${esc(ev.consulta || '')}»</b>`, 3000);
        return;
      }
      const morado = ev.tipo === 'asociacion';
      viaje(dest.slice(0, 6), {
        color: morado ? '#a78bfa' : '#667085', colorVuelta: '#ffffff',
        alLlegar: (n) => estado(`Recuerdo encontrado: <b>${esc(n.label)}</b>`, 2400),
        alVolver: (n) => estado(`Información enviada a VIERNES: <b>${esc(n.detalle || n.label)}</b>`, 3000),
      });
    } else if (ev.tipo === 'guardado') {
      estado(`Nuevo recuerdo: <b>${esc(ev.clave || '')}</b>`, 3500);
      viaje(dest, { color: '#34d399', vuelta: false, alLlegar: (n) => onda(n, '#34d399', 2.2) });
    }
  }

  const TEXTOS = {
    pensando: () => null,
    consultando: (ev) => [`Buscando en la memoria: «${ev.consulta || ''}»`, `Buscando <b>«${esc(ev.consulta || '')}»</b>`, NUCLEO],
    busqueda: (ev) => [`Consulta: «${ev.consulta || ''}»`, `Consulta <b>«${esc(ev.consulta || '')}»</b> · ${ev.n || 0} ${ev.n === 1 ? 'resultado' : 'resultados'}`, NUCLEO],
    asociacion: (ev) => ['Relacionando con lo que dijiste', `Asociado: <b>${esc((ev.datos || []).map((i) => (red.porId.get('h:' + i) || {}).label).filter(Boolean).join(', ') || 'recuerdo')}</b>`, '#a78bfa'],
    guardado: (ev) => [`Nuevo recuerdo: ${ev.clave || ''}`, `Guardado <b>${esc(ev.clave || '')}</b>`, '#34d399'],
    reforzado: () => ['Recuerdo confirmado', 'Confirmado un recuerdo que ya tenía', NUCLEO],
    olvidado: () => ['Recuerdo olvidado', 'Olvidado un recuerdo', '#f87171'],
    cambio: () => ['Memoria actualizada', 'Memoria actualizada', '#94a3b8'],
  };

  window.cerebroPulso = function (ev) {
    if (!ev || !ev.tipo) return;
    if (ev.tipo === 'asociacion' && !(ev.datos || []).length) return;
    const f = TEXTOS[ev.tipo];
    const r = f ? f(ev) : null;
    if (r) mostrarActividad(r[0], ev.datos || []);
    if (['guardado', 'olvidado', 'cambio', 'reforzado'].includes(ev.tipo)) recargarLateralPronto();
    if (!red.abierta) return;
    if (r) anotar(r[1], r[2]);
    const faltan = (ev.datos || []).some((i) => !red.porId.has('h:' + i));
    if (['guardado', 'olvidado', 'cambio'].includes(ev.tipo) || faltan) { red.pendientes.push(ev); cargarRed(); }
    else aplicarPulso(ev);
  };

  function iniciar() {
    enganchar();
    if (window.pywebview && window.pywebview.api) cargarLateral();
    else window.addEventListener('pywebviewready', cargarLateral);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', iniciar);
  else iniciar();
})();
