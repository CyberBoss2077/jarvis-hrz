/* ============================================================================
   WHATSAPP — panel con el estilo de WhatsApp (motor/whatsapp.py, docs/whatsapp.md).
   Estados que llegan de Python: apagado | iniciando | qr | cargando | conectado | error.
   Python avisa con:
     window.whatsappRefrescar()   -> cambió el estado, el QR, la lista de chats o las fotos
     window.whatsappNuevo([ids])  -> llegaron mensajes a esos chats (se repinta la conversación abierta si es una)
   Rendimiento: nada se consulta en bucle cuando está conectado; la multimedia se descarga SOLO al verse en pantalla
   y queda en caché; la lista solo se repinta si cambió.
   Todo texto de mensajes viene de otras personas: SIEMPRE se escapa antes de pintarlo.
   ============================================================================ */
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const api = () => (window.pywebview && window.pywebview.api) || null;
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  let _abierta = false, _datos = null, _chat = null, _n = 40, _filtro = 'todos', _busca = '';
  let _firmaLista = '', _firmaConv = '', _msgT = null, _pollT = null, _refT = null, _nuevoT = null, _cargando = false;
  let _adjunto = null;                         // {datos, nombre, mime, peso}
  const _media = new Map();                    // id de mensaje -> data URL (caché del lado de la interfaz)
  const _pidiendo = new Set();
  let _obs = null;

  // ------------------------------------------------------------ utilidades
  function msg(txt, tipo) {
    const el = $('waMsg');
    if (!el) return;
    el.textContent = txt || '';
    el.className = 'wa-msg' + (tipo ? ' ' + tipo : '');
    clearTimeout(_msgT);
    if (txt && tipo !== 'cargando') _msgT = setTimeout(() => { el.textContent = ''; }, 5000);
  }
  const COLORES = ['#e17076', '#7bc862', '#65aadd', '#a695e7', '#ee7aae', '#6ec9cb', '#faa774', '#53bdeb', '#d4a72c', '#06cf9c'];
  function color(s) { let h = 0; for (const c of String(s)) h = (h * 31 + c.charCodeAt(0)) | 0; return COLORES[Math.abs(h) % COLORES.length]; }
  function iniciales(n) {
    const p = String(n || '?').replace(/[^\p{L}\p{N} ]/gu, '').trim().split(/\s+/).filter(Boolean);
    return ((p[0] || '?')[0] + (p[1] ? p[1][0] : '')).toUpperCase();
  }
  const _fotos = new Map();                    // id de chat -> data URL de su foto de perfil
  function avatar(c) {
    const f = _fotos.get(c.id);
    if (f) return `<img src="${f}" alt="" decoding="async" />`;
    return `<span style="background:${color(c.id || c.nombre)}" class="wa-ini">${esc(iniciales(c.nombre))}</span>`;
  }
  // Las fotos vienen de la caché en disco de Python, en un solo viaje para todas las que falten.
  let _pidiendoFotos = false;
  async function cargarFotos(lista) {
    const faltan = (lista || (_datos && _datos.chats) || []).filter((c) => c.foto && !_fotos.has(c.id)).map((c) => c.id);
    if (!faltan.length || _pidiendoFotos || !api().whatsapp_fotos) return;
    _pidiendoFotos = true;
    try {
      const r = await api().whatsapp_fotos(faltan);
      if (r && r.ok) {
        for (const [id, d] of Object.entries(r.fotos || {})) if (d) _fotos.set(id, d);
        _firmaLista = '';
        if (_tab === 'estados') pintarEstados(); else if (_tab === 'canales') pintarCanales();
        else if (_tab === 'comunidades') pintarComunidades(); else pintarChats();
        if (_chat && faltan.includes(_chat)) pintarCabecera();
      }
    } finally { _pidiendoFotos = false; }
  }
  function hoyCero() { const d = new Date(); d.setHours(0, 0, 0, 0); return d.getTime(); }
  function horaCorta(t) { return new Date(t * 1000).toLocaleTimeString('es-CO', { hour: 'numeric', minute: '2-digit' }); }
  function fechaLista(t) {
    if (!t) return '';
    const ms = t * 1000, h0 = hoyCero();
    if (ms >= h0) return horaCorta(t);
    if (ms >= h0 - 864e5) return 'Ayer';
    if (ms >= h0 - 6 * 864e5) return new Date(ms).toLocaleDateString('es-CO', { weekday: 'long' });
    return new Date(ms).toLocaleDateString('es-CO', { day: '2-digit', month: '2-digit', year: '2-digit' });
  }
  function fechaDia(t) {
    const ms = t * 1000, h0 = hoyCero();
    if (ms >= h0) return 'Hoy';
    if (ms >= h0 - 864e5) return 'Ayer';
    return new Date(ms).toLocaleDateString('es-CO', { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
  }
  const ICO_PLAY = '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>';
  const ICO_PAUSA = '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M6 5h4v14H6zm8 0h4v14h-4z"/></svg>';
  const ICO_CARGA = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M12 3a9 9 0 1 0 9 9"/></svg>';
  function dur(s) { s = Math.max(0, Math.round(s || 0)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`; }

  // ---- Un solo <audio> para todo el panel (como WhatsApp: al darle play a otro, el anterior se pausa).
  const _player = new Audio();
  let _sonando = null;                          // el .wa-audio que suena
  function pintarAudio(el) {
    if (!el) return;
    const activo = el === _sonando;
    const d = (activo && isFinite(_player.duration) ? _player.duration : 0) || +el.dataset.dur || 0;
    const t = activo ? _player.currentTime : 0;
    const p = d ? t / d : 0;
    const barras = el.querySelectorAll('.wa-onda i');
    const hasta = Math.round(p * barras.length);
    barras.forEach((b, i) => b.classList.toggle('on', i < hasta));
    el.querySelector('.wa-onda').setAttribute('aria-valuenow', String(Math.round(p * 100)));
    el.querySelector('.wa-onda-punto').style.left = (p * 100).toFixed(2) + '%';
    // Una sola cifra: la duración total en reposo; la posición mientras suena (como WhatsApp).
    el.querySelector('.wa-audio-t').textContent = dur(activo && t ? t : d);
    el.classList.toggle('activo', activo && (t > 0 || !_player.paused));
    el.querySelector('.wa-play').innerHTML = activo && !_player.paused ? ICO_PAUSA : ICO_PLAY;
  }
  _player.addEventListener('timeupdate', () => pintarAudio(_sonando));
  _player.addEventListener('play', () => pintarAudio(_sonando));
  _player.addEventListener('pause', () => pintarAudio(_sonando));
  _player.addEventListener('ended', () => { const el = _sonando; _player.currentTime = 0; pintarAudio(el); });

  async function tocarAudio(el, posicion) {
    const id = el.dataset.audio;
    if (_sonando === el && posicion == null) { if (_player.paused) _player.play(); else _player.pause(); return; }
    let datos = _media.get(id);
    if (!datos) {
      const b = el.querySelector('.wa-play');
      b.classList.add('cargando'); b.innerHTML = ICO_CARGA;
      const r = await api().whatsapp_media(id);
      b.classList.remove('cargando');
      if (!r || !r.ok) { b.innerHTML = ICO_PLAY; msg((r && r.error) || 'No pude cargar el audio', 'error'); return; }
      datos = r.datos; _media.set(id, datos);
    }
    if (_sonando !== el) {
      const anterior = _sonando;
      _sonando = el;
      _player.src = datos;
      _player.playbackRate = parseFloat(el.querySelector('.wa-vel').textContent) || 1;
      pintarAudio(anterior);
      await new Promise((ok) => { _player.onloadedmetadata = ok; setTimeout(ok, 1500); });
    }
    if (posicion != null && isFinite(_player.duration)) _player.currentTime = posicion * _player.duration;
    _player.play().catch(() => {});
  }

  function peso(b) { return b > 1048576 ? (b / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(b / 1024)) + ' KB'; }
  function enlaces(html) {
    return html.replace(/(https?:\/\/[^\s<]+[^\s<.,;:!?)\]'"])/g, (u) => `<a href="#" class="wa-link" data-url="${u}">${u}</a>`);
  }
  const ACK = '<svg class="wa-ack{c}" viewBox="0 0 16 11" fill="currentColor" aria-hidden="true">{p}</svg>';
  const UNO = '<path d="M11.07.65 4.6 7.11 1.93 4.44.87 5.5 4.6 9.23 12.13 1.71z"/>';
  const DOS = '<path d="M11.07.65 4.6 7.11 1.93 4.44.87 5.5 4.6 9.23 12.13 1.71zM15.13.65 8.66 7.11l-.71-.7-1.06 1.06 1.77 1.76 7.53-7.52z"/>';
  function tick(ack) {
    if (!ack) return '<svg class="wa-ack" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-label="Enviando"><circle cx="8" cy="8" r="6"/><path d="M8 5v3l2 1"/></svg>';
    return ACK.replace('{c}', ack >= 3 ? ' leido' : '').replace('{p}', ack >= 2 ? DOS : UNO);
  }

  function pintarAvisos(v) {
    $('waAvisos').querySelectorAll('button[data-v]').forEach((b) => {
      const on = b.dataset.v === v;
      b.setAttribute('aria-checked', on ? 'true' : 'false');
      b.tabIndex = on ? 0 : -1;
    });
  }

  function mostrar(seccion) {
    ['waInicio', 'waEspera', 'waQrZona', 'waError', 'waApp'].forEach((id) => { $(id).hidden = id !== seccion; });
  }
  function insignia(chats) {
    const b = $('waBadge');
    if (!b) return;
    const n = (chats || []).filter((c) => !c.silenciado && !c.archivado).reduce((s, c) => s + (c.no_leidos || 0), 0);
    b.hidden = !n;
    b.textContent = n > 99 ? '99+' : String(n);
  }

  // ------------------------------------------------------------ lista de chats
  // Iconos (SVG, sin emojis) para la vista previa de cada chat según el tipo del último mensaje.
  const SV = (p, extra = '') => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" ${extra}>${p}</svg>`;
  const ICO = {
    ptt: SV('<rect x="9" y="2" width="6" height="12" rx="3"/><path d="M19 10a7 7 0 0 1-14 0M12 17v5"/>'),
    audio: SV('<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>'),
    image: SV('<rect x="3" y="5" width="18" height="15" rx="2"/><circle cx="12" cy="12.5" r="3.5"/><path d="M8 5l1.5-2h5L16 5"/>'),
    video: SV('<rect x="2" y="6" width="14" height="12" rx="2"/><path d="m16 10 6-3v10l-6-3z"/>'),
    sticker: SV('<path d="M21 12a9 9 0 1 1-9-9h9z"/><path d="M8 14s1.5 2 4 2 4-2 4-2M9 9h.01M15 9h.01"/>'),
    document: SV('<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/>'),
    location: SV('<path d="M20 10c0 6-8 12-8 12s-8-6-8-12a8 8 0 0 1 16 0z"/><circle cx="12" cy="10" r="3"/>'),
    vcard: SV('<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>'),
    check: SV('<path d="M20 6 9 17l-5-5"/>'),
    campana: SV('<path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/>'),
    archivo: SV('<rect x="2" y="3" width="20" height="5" rx="1"/><path d="M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8M10 12h4"/>'),
  };
  ICO.reenviar = SV('<path d="m15 17 5-5-5-5"/><path d="M4 18v-2a4 4 0 0 1 4-4h12"/>');
  ICO.responder = SV('<path d="m9 17-5-5 5-5"/><path d="M20 18v-2a4 4 0 0 0-4-4H4"/>');
  ICO.copiar = SV('<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>');
  ICO.bajar = SV('<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"/>');
  ICO.fijado = SV('<path d="M12 17v5M9 10.76V6h6v4.76l2 3.24H7z"/><path d="M8 2h8"/>');
  ICO.comunidad = SV('<circle cx="12" cy="7" r="3"/><circle cx="5" cy="15" r="2.5"/><circle cx="19" cy="15" r="2.5"/>');
  ICO.megafono = SV('<path d="M3 11v2a1 1 0 0 0 1 1h2l5 4V6L6 10H4a1 1 0 0 0-1 1z"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/>');
  const _porId = new Map();                      // id de mensaje -> datos (para el menú de cada mensaje)
  let _verArch = false;                         // true = viendo la carpeta de Archivados

  function nombreComunidad(id) {
    const k = _comunidades.find((x) => x.id === id) || ((_datos && _datos.chats) || []).find((x) => x.id === id);
    return (k && k.nombre) || 'Comunidad';
  }

  function vistaHtml(c) {
    const ic = ICO[c.tipo_vista];
    // Checks reales del último mensaje tuyo: reloj (enviando) · ✓ enviado · ✓✓ entregado · ✓✓ cian leído.
    const pre = (c.yo ? `<span class="wa-vico wa-vico-ack${(c.ack || 0) >= 3 ? ' leido' : ''}">${tick(c.ack || 0)}</span>` : '') +
                (ic ? `<span class="wa-vico${c.tipo_vista === 'ptt' ? ' voz' : ''}">${ic}</span>` : '');
    return pre + esc(c.vista);
  }

  function visibles() {
    const q = _busca.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
    return ((_datos && _datos.chats) || []).filter((c) => {
      // Buscando se ven todos (también archivados, como en WhatsApp); si no, cada carpeta lo suyo.
      if (c.tipo_grupo === 'comunidad') return false;   // el «grupo padre» no es un chat: se ve en Comunidades
      if (!q && !!c.archivado !== _verArch) return false;
      if (_verArch) return true;
      if (_filtro === 'noleidos' && !c.no_leidos) return false;
      if (_filtro === 'grupos' && !c.grupo) return false;
      if (_filtro === 'elegidos' && !c.avisa) return false;
      return !q || String(c.nombre).normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().includes(q);
    });
  }

  function pintarChats(forzar) {
    const cont = $('waChats');
    const lista = visibles();
    const arch = ((_datos && _datos.chats) || []).filter((c) => c.archivado);
    const conArch = !_verArch && !_busca && _filtro === 'todos' && arch.length;
    const firma = JSON.stringify([_chat, lista, _fotos.size, _verArch, conArch ? arch.map((c) => c.no_leidos) : 0]);
    if (!forzar && firma === _firmaLista) return;          // nada cambió: no se toca el DOM
    _firmaLista = firma;
    $('waArchCab').hidden = !_verArch || _tab !== 'chats';
    document.querySelector('.wa-filtros').hidden = _verArch || _tab !== 'chats';
    const nArch = arch.filter((c) => c.no_leidos && !c.silenciado).length;
    const filaArch = conArch ? `<button type="button" class="wa-arch-fila" id="waArchAbrir">${ICO.archivo}<span>Archivados</span>${nArch ? `<em>${nArch}</em>` : ''}</button>` : '';
    if (!lista.length) {
      cont.innerHTML = filaArch + `<div class="wa-vacio">${_busca ? 'Ningún chat coincide.' : _verArch ? 'No tienes chats archivados.' : _filtro === 'elegidos' ? 'Aún no elegiste chats. Abre uno y pulsa «Avisarme».' : 'Sin chats.'}</div>`;
      return;
    }
    cont.innerHTML = filaArch + lista.map((c) => `
      <button type="button" role="listitem" class="wa-chat${c.id === _chat ? ' activo' : ''}${c.no_leidos ? ' nuevo' : ''}${c.silenciado ? ' silenciado' : ''}" data-id="${esc(c.id)}">
        <span class="wa-avatar">${avatar(c)}</span>
        <span class="wa-chat-cuerpo">
          ${c.padre ? `<span class="wa-chat-com">${ICO.comunidad}${esc(nombreComunidad(c.padre))}</span>` : ''}
          <span class="wa-fila"><span class="wa-chat-nombre">${c.tipo_grupo === 'avisos' ? 'Avisos' : esc(c.nombre)}</span>
            ${c.fijado ? `<span class="wa-vico" title="Fijado">${ICO.fijado}</span>` : ''}<span class="wa-chat-hora">${esc(fechaLista(c.t))}</span></span>
          <span class="wa-fila">
            <span class="wa-chat-vista">${vistaHtml(c)}</span>
            ${c.archivado && _busca ? `<span class="wa-ico-aviso" style="color:var(--wa-sub)" title="Archivado">${ICO.archivo}</span>` : ''}
            ${c.elegido ? `<span class="wa-ico-aviso" title="VIERNES te avisa de este chat">${ICO.campana}</span>` : ''}
            ${c.no_leidos ? `<span class="wa-chat-n" aria-label="${c.no_leidos} sin leer">${c.no_leidos > 999 ? '999+' : c.no_leidos}</span>` : ''}
          </span>
        </span>
      </button>`).join('');
  }

  // ------------------------------------------------------------ pestañas: Chats / Estados / Canales
  let _tab = 'chats', _estados = [], _canales = [], _tEstados = 0, _tCanales = 0, _precarga = false;
  function cambiarTab(t) {
    _tab = t;
    document.querySelectorAll('.wa-tab').forEach((b) => {
      const on = b.dataset.tab === t;
      b.classList.toggle('activo', on);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    $('waChats').hidden = t !== 'chats';
    $('waEstadosLista').hidden = t !== 'estados';
    $('waCanalesLista').hidden = t !== 'canales';
    $('waComunidadesLista').hidden = t !== 'comunidades';
    if (t === 'comunidades') cargarComunidades(Date.now() - _tCom > 30000);
    document.querySelector('.wa-filtros').hidden = t !== 'chats' || _verArch;
    $('waArchCab').hidden = t !== 'chats' || !_verArch;
    $('waBuscar').placeholder = { chats: 'Buscar un chat', estados: 'Buscar un estado', canales: 'Buscar un canal', comunidades: 'Buscar una comunidad o grupo' }[t];
    if (t === 'estados') cargarEstados(Date.now() - _tEstados > 30000);
    if (t === 'canales') cargarCanales(Date.now() - _tCanales > 60000);
    if (t === 'chats') pintarChats(true);
  }
  const _norm = (s) => String(s || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();

  async function cargarEstados(pedir) {
    if (pedir || !_tEstados) {
      if (!_estados.length) $('waEstadosLista').innerHTML = '<div class="wa-vacio">Cargando estados…</div>';
      const r = await api().whatsapp_estados();
      if (r && r.ok) { _estados = r.estados || []; _tEstados = Date.now(); }
      else if (!_estados.length) { $('waEstadosLista').innerHTML = `<div class="wa-vacio">${esc((r && r.error) || 'No pude leer los estados')}</div>`; return; }
    }
    contadores();
    pintarEstados();
    cargarFotos(_estados);
  }
  async function cargarCanales(pedir) {
    if (pedir || !_tCanales) {
      if (!_canales.length) $('waCanalesLista').innerHTML = '<div class="wa-vacio">Cargando canales…</div>';
      const r = await api().whatsapp_canales();
      if (r && r.ok) { _canales = r.canales || []; _tCanales = Date.now(); }
      else if (!_canales.length) { $('waCanalesLista').innerHTML = `<div class="wa-vacio">${esc((r && r.error) || 'No pude leer los canales')}</div>`; return; }
    }
    contadores();
    pintarCanales();
    cargarFotos(_canales);
  }
  // ---- Comunidades: cada una con su grupo de avisos y sus grupos (como la pestaña de WhatsApp)
  let _comunidades = [], _tCom = 0;
  async function cargarComunidades(pedir) {
    if (pedir || !_tCom) {
      if (!_comunidades.length) $('waComunidadesLista').innerHTML = '<div class="wa-vacio">Cargando comunidades…</div>';
      const r = await api().whatsapp_comunidades();
      if (r && r.ok) { _comunidades = r.comunidades || []; _tCom = Date.now(); }
      else if (!_comunidades.length) { $('waComunidadesLista').innerHTML = `<div class="wa-vacio">${esc((r && r.error) || 'No pude leer las comunidades')}</div>`; return; }
    }
    contadores();
    pintarComunidades();
    cargarFotos(_comunidades.concat(...(_comunidades.map((c) => c.grupos))));
  }
  function pintarComunidades() {
    const q = _norm(_busca);
    const html = _comunidades.map((c) => {
      const grupos = c.grupos.filter((g) => !q || _norm(g.nombre).includes(q) || _norm(c.nombre).includes(q));
      if (!grupos.length && q && !_norm(c.nombre).includes(q)) return '';
      return `<section class="wa-com" aria-label="Comunidad ${esc(c.nombre)}">
        <header class="wa-com-cab"><span class="wa-avatar wa-com-av">${avatar(c)}</span>
          <span class="wa-com-tit"><b>${esc(c.nombre)}</b><span>${c.grupos.filter((g) => g.miembro).length} grupos${c.no_leidos ? ` · ${c.no_leidos} sin leer` : ''}</span></span></header>
        ${grupos.map((g) => `
          <button type="button" role="listitem" class="wa-chat wa-com-grupo${g.id === _chat ? ' activo' : ''}${g.no_leidos ? ' nuevo' : ''}${g.miembro ? '' : ' ajeno'}"
                  data-id="${esc(g.id)}" ${g.miembro ? '' : 'disabled aria-disabled="true"'}>
            <span class="wa-avatar">${g.avisos ? `<span class="wa-ini wa-avisos-ico">${ICO.megafono}</span>` : avatar(g)}</span>
            <span class="wa-chat-cuerpo">
              <span class="wa-fila"><span class="wa-chat-nombre">${g.avisos ? 'Avisos' : esc(g.nombre)}</span><span class="wa-chat-hora">${esc(fechaLista(g.t))}</span></span>
              <span class="wa-fila"><span class="wa-chat-vista">${g.miembro ? vistaHtml(g) : 'No eres miembro de este grupo'}</span>
                ${g.no_leidos ? `<span class="wa-chat-n">${g.no_leidos > 99 ? '99+' : g.no_leidos}</span>` : ''}</span>
            </span>
          </button>`).join('')}
      </section>`;
    }).join('');
    $('waComunidadesLista').innerHTML = html || `<div class="wa-vacio">${q ? 'Nada coincide.' : 'No perteneces a ninguna comunidad.'}</div>`;
  }

  function contadores() {
    const nCom = _comunidades.reduce((s, c) => s + (c.no_leidos ? 1 : 0), 0);
    if ($('waTabNComunidades')) { $('waTabNComunidades').hidden = !nCom; $('waTabNComunidades').textContent = nCom; }
    const chats = ((_datos && _datos.chats) || []).filter((c) => c.no_leidos && !c.archivado && !c.silenciado).length;
    const nc = _canales.filter((c) => c.no_leidos).length;
    $('waTabNChats').hidden = !chats; $('waTabNChats').textContent = chats > 99 ? '99+' : chats;
    $('waTabNCanales').hidden = !nc; $('waTabNCanales').textContent = nc;
    const nEst = _estados.filter((e) => !e.mio && e.no_vistos).length;   // contactos con estados sin ver
    $('waTabNEstados').hidden = !nEst;
    $('waTabNEstados').textContent = nEst > 99 ? '99+' : nEst;
  }

  function anillo(e) {
    const n = e.items.length, C = 2 * Math.PI * 24, hueco = n > 1 ? 4 : 0;
    const vistos = Math.max(0, n - (e.no_vistos || 0));
    let arcos = '';
    for (let i = 0; i < n; i++) {
      const largo = C / n - hueco;
      const visto = e.mio || i < vistos;
      arcos += `<circle cx="26" cy="26" r="24" fill="none" stroke-width="2.5" stroke-linecap="round"
        stroke="${visto ? 'rgba(125,154,168,.55)' : '#667085'}" stroke-dasharray="${largo.toFixed(2)} ${(C - largo).toFixed(2)}"
        stroke-dashoffset="${(-(C / n) * i - hueco / 2).toFixed(2)}" ${visto ? '' : 'style="filter:drop-shadow(0 0 3px #667085)"'}/>`;
    }
    return `<span class="wa-anillo"><svg class="aro" viewBox="0 0 52 52" aria-hidden="true">${arcos}</svg><span class="wa-avatar">${avatar(e)}</span></span>`;
  }

  // Hace cuánto (para estados): «hace 5 min», «hace 3 h», «ayer 9:15 p. m.»
  function hace(t) {
    if (!t) return '';
    const s = Date.now() / 1000 - t;
    if (s < 60) return 'ahora';
    if (s < 3600) return `hace ${Math.floor(s / 60)} min`;
    if (s * 1000 < Date.now() - hoyCero()) return `hace ${Math.floor(s / 3600)} h`;
    return 'ayer ' + horaCorta(t);
  }
  // Miniatura del último estado (foto/video: su vista previa; texto: su color y las primeras palabras).
  function previa(e) {
    const it = e.items[e.items.length - 1];
    if (it.miniatura) return `<span class="wa-est-previa"><img src="data:image/jpeg;base64,${it.miniatura}" alt="" />${it.tipo === 'video' ? `<i>${ICO.video}</i>` : ''}</span>`;
    if (it.tipo === 'chat') return `<span class="wa-est-previa texto" style="background:${esc(it.fondo || '#0e7490')}">${esc(it.texto.slice(0, 24))}</span>`;
    return `<span class="wa-est-previa">${ICO[it.tipo] || ''}</span>`;
  }

  function pintarEstados() {
    const q = _norm(_busca);
    const lista = _estados.filter((e) => !q || _norm(e.nombre).includes(q));
    const fila = (e) => {
      const n = e.items.length, nv = e.mio ? 0 : (e.no_vistos || 0);
      const detalle = nv ? `<b class="wa-est-nuevos">${nv} ${nv === 1 ? 'nuevo' : 'nuevos'}</b> · ${n} en total` : `${n} ${n === 1 ? 'actualización' : 'actualizaciones'}`;
      return `
      <button type="button" role="listitem" class="wa-chat wa-est${nv ? ' sin-ver' : ''}" data-estado="${esc(e.id)}">
        ${anillo(e)}
        <span class="wa-chat-cuerpo">
          <span class="wa-fila"><span class="wa-chat-nombre">${esc(e.nombre)}</span><span class="wa-chat-hora">${esc(hace(e.t))}</span></span>
          <span class="wa-chat-sub">${detalle}</span>
        </span>
        ${previa(e)}
      </button>`;
    };
    const mio = lista.filter((e) => e.mio), nuevos = lista.filter((e) => !e.mio && e.no_vistos), vistos = lista.filter((e) => !e.mio && !e.no_vistos);
    const sec = (t, l) => `<div class="wa-sec-tit"><span>${t}</span><em>${l.length}</em></div>` + l.map(fila).join('');
    let html = mio.map(fila).join('');
    if (nuevos.length) html += sec('Recientes', nuevos);
    if (vistos.length) html += sec('Vistos', vistos);
    $('waEstadosLista').innerHTML = html || `<div class="wa-vacio">${q ? 'Ningún estado coincide.' : 'Tus contactos no han publicado estados en las últimas 24 horas.'}</div>`;
  }

  function pintarCanales() {
    const q = _norm(_busca);
    const lista = _canales.filter((c) => !q || _norm(c.nombre).includes(q));
    const seg = (n) => n >= 1e6 ? (n / 1e6).toFixed(1).replace('.0', '').replace('.', ',') + ' M'
      : n >= 1e4 ? Math.round(n / 1e3) + ' mil' : n >= 1e3 ? (n / 1e3).toFixed(1).replace('.0', '').replace('.', ',') + ' mil' : String(n);
    $('waCanalesLista').innerHTML = lista.map((c) => `
      <button type="button" role="listitem" class="wa-chat${c.id === _chat ? ' activo' : ''}${c.no_leidos ? ' nuevo' : ''}" data-id="${esc(c.id)}" data-canal="1">
        <span class="wa-avatar" style="border-radius:14px">${avatar(c)}</span>
        <span class="wa-chat-cuerpo">
          <span class="wa-fila"><span class="wa-chat-nombre">${esc(c.nombre)}</span>${c.verificado ? `<span class="wa-verif" title="Verificado">${ICO.check}</span>` : ''}${c.admin ? '<span class="wa-propio">Tuyo</span>' : ''}<span class="wa-chat-hora">${esc(fechaLista(c.t))}</span></span>
          <span class="wa-fila"><span class="wa-chat-vista">${vistaHtml(c)}</span>
            ${c.no_leidos ? `<span class="wa-chat-n">${c.no_leidos > 99 ? '99+' : c.no_leidos}</span>` : ''}</span>
          ${c.seguidores ? `<span class="wa-canal-sub">${seg(c.seguidores)} seguidores</span>` : ''}
        </span>
      </button>`).join('') || `<div class="wa-vacio">${q ? 'Ningún canal coincide.' : 'No sigues ningún canal.'}</div>`;
  }

  // ------------------------------------------------------------ visor de estados
  const _hist = { e: -1, i: 0, t0: 0, dur: 5000, pausa: false, transcurrido: 0, raf: 0, lista: [] };
  const ICO_PAUSA_H = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M6 5h4v14H6zm8 0h4v14h-4z"/></svg>';
  const ICO_PLAY_H = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M8 5v14l11-7z"/></svg>';

  function abrirHistoria(id) {
    _hist.lista = _estados.slice();
    _hist.e = _hist.lista.findIndex((x) => x.id === id);
    if (_hist.e < 0) return;
    const e = _hist.lista[_hist.e];
    _hist.i = e.mio ? 0 : Math.max(0, Math.min(e.items.length - 1, e.items.length - (e.no_vistos || 0)));
    if (_hist.i >= e.items.length) _hist.i = 0;
    $('waHistoria').hidden = false;
    mostrarHistoria();
  }
  function cerrarHistoria() {
    cancelAnimationFrame(_hist.raf);
    $('waHistoria').hidden = true;
    $('waHistCont').innerHTML = '';
    if (_tab === 'estados') pintarEstados();
  }
  async function mostrarHistoria() {
    cancelAnimationFrame(_hist.raf);
    const e = _hist.lista[_hist.e];
    if (!e) { cerrarHistoria(); return; }
    const it = e.items[_hist.i];
    $('waHistAvatar').innerHTML = avatar(e);
    $('waHistNombre').textContent = e.nombre;
    $('waHistHora').textContent = it.t ? `${fechaLista(it.t)}${fechaLista(it.t).includes(':') ? '' : ' · ' + horaCorta(it.t)}` : '';
    $('waHistBarras').innerHTML = e.items.map((_, k) => `<i><b style="width:${k < _hist.i ? 100 : 0}%"></b></i>`).join('');
    $('waHistPie').textContent = it.tipo !== 'chat' ? (it.texto || '') : '';
    _hist.pausa = false; _hist.transcurrido = 0; _hist.dur = 5000;
    $('waHistPausa').innerHTML = ICO_PAUSA_H;
    const cont = $('waHistCont');
    if (it.tipo === 'chat') {
      cont.innerHTML = `<div class="wa-hist-texto" style="background:${esc(it.fondo || 'linear-gradient(135deg,#0e7490,#1e1b4b)')}">${esc(it.texto)}</div>`;
      _hist.dur = Math.min(12000, 4000 + it.texto.length * 45);
    } else {
      cont.innerHTML = it.miniatura ? `<img src="data:image/jpeg;base64,${it.miniatura}" alt="" style="filter:blur(8px)" />` : '<div class="wa-hist-cargando"></div>';
      _hist.pausa = true;                               // el contador espera a que cargue
      const r = await api().whatsapp_media_estado(it.id);
      if (_hist.lista[_hist.e] !== e || e.items[_hist.i] !== it || $('waHistoria').hidden) return;
      if (!r || !r.ok) {
        cont.innerHTML = `<div class="wa-hist-texto" style="font-size:15px;color:#7d9aa8">${esc((r && r.error) || 'No pude cargar este estado.')}</div>`;
      } else if (it.tipo === 'video' || (r.datos || '').startsWith('data:video')) {
        cont.innerHTML = `<video src="${r.datos}" autoplay playsinline></video>`;
        const v = cont.querySelector('video');
        await new Promise((ok) => { v.onloadedmetadata = ok; setTimeout(ok, 3000); });
        _hist.dur = (isFinite(v.duration) && v.duration > 0 ? v.duration : 15) * 1000;
      } else if (it.tipo === 'ptt' || it.tipo === 'audio') {
        cont.innerHTML = `<div class="wa-hist-texto" style="flex-direction:column;gap:18px">${ICO.ptt.replace('<svg', '<svg style="width:72px;height:72px;color:#667085"')}<audio src="${r.datos}" autoplay></audio></div>`;
        const a = cont.querySelector('audio');
        await new Promise((ok) => { a.onloadedmetadata = ok; setTimeout(ok, 3000); });
        _hist.dur = (isFinite(a.duration) && a.duration > 0 ? a.duration : 10) * 1000;
      } else cont.innerHTML = `<img src="${r.datos}" alt="Estado de ${esc(e.nombre)}" />`;
      _hist.pausa = false;
    }
    if (!e.mio && _hist.i >= e.items.length - (e.no_vistos || 0)) {   // marcar como visto (como en el teléfono)
      api().whatsapp_ver_estado(e.id, it.id);
      e.no_vistos = Math.max(0, e.items.length - _hist.i - 1);
      const orig = _estados.find((x) => x.id === e.id); if (orig) orig.no_vistos = e.no_vistos;
      contadores();
    }
    _hist.t0 = performance.now();
    const barra = () => $('waHistBarras').children[_hist.i]?.firstChild;
    const paso = (ahora) => {
      if (!_hist.pausa) _hist.transcurrido += ahora - _hist.t0;
      _hist.t0 = ahora;
      const p = Math.min(1, _hist.transcurrido / _hist.dur);
      const b = barra(); if (b) b.style.width = (p * 100).toFixed(1) + '%';
      if (p >= 1) { siguienteHistoria(1); return; }
      _hist.raf = requestAnimationFrame(paso);
    };
    _hist.raf = requestAnimationFrame(paso);
  }
  function siguienteHistoria(d) {
    const e = _hist.lista[_hist.e];
    if (!e) return cerrarHistoria();
    _hist.i += d;
    if (_hist.i >= e.items.length) { _hist.e += 1; _hist.i = 0; }
    else if (_hist.i < 0) { _hist.e -= 1; _hist.i = _hist.e >= 0 ? _hist.lista[_hist.e].items.length - 1 : 0; }
    if (_hist.e < 0 || _hist.e >= _hist.lista.length) return cerrarHistoria();
    mostrarHistoria();
  }
  function pausarHistoria(forzar) {
    _hist.pausa = forzar != null ? forzar : !_hist.pausa;
    $('waHistPausa').innerHTML = _hist.pausa ? ICO_PLAY_H : ICO_PAUSA_H;
    $('waHistPausa').setAttribute('aria-label', _hist.pausa ? 'Reanudar' : 'Pausar');
    const m = $('waHistCont').querySelector('video, audio');
    if (m) { if (_hist.pausa) m.pause(); else m.play().catch(() => {}); }
  }

  // ------------------------------------------------------------ conversación
  function chatActual() {
    return ((_datos && _datos.chats) || []).find((c) => c.id === _chat) || _canales.find((c) => c.id === _chat)
      || (() => { for (const k of _comunidades) { const g = k.grupos.find((x) => x.id === _chat); if (g) return { ...g, grupo: true, nombre: g.avisos ? `Avisos · ${k.nombre}` : g.nombre }; } return null; })();
  }

  function pintarCabecera() {
    const c = chatActual();
    if (!c) return;
    $('waConvAvatar').innerHTML = avatar(c);
    $('waConvTitulo').textContent = c.nombre;
    const b = $('waCampana');
    b.hidden = !!c.canal;
    if (c.canal) {
      $('waConvSub').textContent = 'Canal' + (c.seguidores ? ` · ${c.seguidores.toLocaleString('es-CO')} seguidores` : '');
      return;
    }
    $('waConvSub').textContent = c.grupo ? 'Grupo' : (c.avisa ? 'VIERNES te avisa de sus mensajes' : 'Pulsa «Avisarme» para que VIERNES te avise');
    b.setAttribute('aria-pressed', c.elegido ? 'true' : 'false');
    b.querySelector('span').textContent = c.elegido ? 'Avisando' : 'Avisarme';
  }

  function htmlMedia(m, meta) {
    const id = esc(m.id);
    const listo = _media.get(m.id);
    if (m.tipo === 'image') {
      const src = listo || (m.miniatura ? 'data:image/jpeg;base64,' + m.miniatura : '');
      // Tamaño como WhatsApp: ancho máx. 330 y alto máx. 360 SIN deformar ni dejar franjas negras.
      let prop = 'style="width:260px;height:200px"';
      if (m.ancho && m.alto) {
        const k = Math.min(330 / m.ancho, 360 / m.alto, 1.6);
        prop = `style="width:${Math.max(120, Math.round(m.ancho * k))}px;height:${Math.max(90, Math.round(m.alto * k))}px"`;
      }
      return `<span class="wa-media${listo ? '' : ' borroso'}" data-media="${id}" data-tipo="image" ${prop} role="button" tabindex="0" aria-label="Ver foto">
                ${src ? `<img src="${src}" alt="Foto" />` : ''}${listo ? '' : '<span class="wa-cargando-media"></span>'}</span>`;
    }
    if (m.tipo === 'sticker') {
      return `<span class="wa-sticker" data-media="${id}" data-tipo="sticker">${listo ? `<img src="${listo}" alt="Sticker" />` : '<img alt="Sticker" />'}</span>`;
    }
    if (m.tipo === 'video') {
      const poster = m.miniatura ? `data:image/jpeg;base64,${m.miniatura}` : '';
      return listo ? `<span class="wa-media"><video src="${listo}" controls preload="metadata"></video></span>`
        : `<span class="wa-media" data-media="${id}" data-tipo="video" data-bajo-pedido="1" role="button" tabindex="0" aria-label="Reproducir video">
             ${poster ? `<img src="${poster}" alt="" />` : '<span style="display:block;height:180px"></span>'}
             <span class="wa-cargando-media" style="background:rgba(0,0,0,.35)"></span></span>`;
    }
    if (m.tipo === 'ptt' || m.tipo === 'audio') {
      // Reproductor propio: el audio se descarga al pulsar ▶ (no al aparecer), así abrir un chat es instantáneo.
      let h = 0; for (const ch of String(m.id)) h = (h * 33 + ch.charCodeAt(0)) >>> 0;
      const barras = Array.from({ length: 34 }, (_, i) => {
        h = (h * 1103515245 + 12345) >>> 0;
        const alto = 18 + ((h >>> 16) % 70) * (0.55 + 0.45 * Math.sin(i / 3.2) ** 2);
        return `<i style="height:${Math.min(100, alto).toFixed(0)}%"></i>`;
      }).join('');
      // Como WhatsApp: [▶] [onda + punto] [foto con micrófono]; debajo: duración (una sola vez) y la hora/checks.
      // La velocidad solo aparece mientras suena, en el sitio de la foto.
      const quien = m.yo ? null : (chatActual() || {});
      const cara = m.tipo === 'ptt'
        ? `<span class="wa-audio-cara">${m.yo ? '<span class="wa-ini" style="background:#0e7490">Yo</span>' : avatar(quien.grupo ? { id: m.autor, nombre: m.autor } : quien)}
             <span class="wa-audio-mic" aria-hidden="true">${ICO.ptt}</span></span>`
        : `<span class="wa-audio-cara musica" aria-hidden="true">${ICO.audio}</span>`;
      return `<span class="wa-audio${m.tipo === 'ptt' ? ' ptt' : ''}" data-audio="${id}" data-dur="${m.dur || 0}">
                <span class="wa-audio-fila">
                  <button type="button" class="wa-play" aria-label="Reproducir ${m.tipo === 'ptt' ? 'nota de voz' : 'audio'}">${ICO_PLAY}</button>
                  <span class="wa-onda" role="slider" aria-label="Posición" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0" tabindex="0">${barras}<b class="wa-onda-punto"></b></span>
                  <span class="wa-audio-lado">${cara}<button type="button" class="wa-vel" aria-label="Velocidad de reproducción">1×</button></span>
                </span>
                <span class="wa-audio-pie"><span class="wa-audio-t">${dur(m.dur)}</span>${meta || ''}</span>
              </span>`;
    }
    if (m.tipo === 'document') {
      return `<button type="button" class="wa-doc" data-doc="${id}" data-nombre="${esc(m.archivo || 'documento')}" title="Guardar en Descargas y abrir">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/></svg>
                <span>${esc(m.archivo || 'Documento')}</span></button>`;
    }
    return '';
  }

  function pintarMensajes(r, mantener) {
    const caja = $('waMensajes');
    const firma = JSON.stringify(r.mensajes.map((m) => [m.id, m.ack, m.texto, m.reacciones]));
    if (firma === _firmaConv) return;
    _firmaConv = firma;
    const abajo = caja.scrollHeight - caja.scrollTop - caja.clientHeight < 80;
    const altoAntes = caja.scrollHeight;
    const grupo = chatActual() && chatActual().grupo;
    let dia = '', prev = null;
    const partes = [];
    if (r.mensajes.length >= _n) partes.push('<button type="button" class="wa-mas" id="waMas">Cargar mensajes anteriores</button>');
    for (const m of r.mensajes) {
      const d = m.t ? fechaDia(m.t) : '';
      if (d && d !== dia) { dia = d; partes.push(`<div class="wa-dia">${esc(d)}</div>`); prev = null; }
      const primero = !prev || prev.yo !== m.yo || prev.autor !== m.autor;
      prev = m;
      const autor = grupo && !m.yo && primero && m.autor ? `<span class="wa-autor" style="color:${color(m.autor)}">${esc(m.autor)}</span>` : '';
      const meta = `<span class="wa-meta">${m.t ? esc(horaCorta(m.t)) : ''}${m.yo ? tick(m.ack) : ''}</span>`;
      const texto = m.texto ? `<span class="wa-txt">${enlaces(esc(m.texto))}</span>` : '';
      const clase = `wa-burbuja ${m.yo ? 'yo' : 'otro'}${primero ? ' primero' : ''}${m.tipo === 'sticker' ? ' sticker' : ''}`;
      const audio = m.tipo === 'ptt' || m.tipo === 'audio';
      _porId.set(m.id, m);
      const reenv = m.reenviado ? `<span class="wa-reenv">${ICO.reenviar}Reenviado</span>` : '';
      const cita = m.cita ? `<button type="button" class="wa-cita en-burbuja" data-ir="${esc(m.cita.id)}">
          <b style="color:${m.cita.autor === 'Tú' ? 'var(--wa-cian-f)' : color(m.cita.autor || 'x')}">${esc(m.cita.autor || 'Mensaje')}</b>
          <span>${ICO[m.cita.tipo] ? `<span class="wa-vico">${ICO[m.cita.tipo]}</span>` : ''}${esc(m.cita.texto)}</span></button>` : '';
      const reac = (m.reacciones || []).length ? `<span class="wa-reacciones">${m.reacciones.map((x) => esc(x.e)).join('')}${
        m.reacciones.reduce((s, x) => s + x.n, 0) > 1 ? `<i>${m.reacciones.reduce((s, x) => s + x.n, 0)}</i>` : ''}</span>` : '';
      const flecha = `<button type="button" class="wa-msg-menu" data-menu="${esc(m.id)}" aria-label="Opciones del mensaje" title="Opciones">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="m6 9 6 6 6-6"/></svg></button>`;
      partes.push(`<div class="${clase}${audio ? ' con-audio' : ''}${reac ? ' con-reac' : ''}" data-msg="${esc(m.id)}">${flecha}${autor}${reenv}${cita}${m.media ? htmlMedia(m, audio ? meta : '') : ''}${texto}${audio ? '' : meta}${reac}</div>`);
    }
    caja.innerHTML = partes.join('') || '<div class="wa-vacio">Sin mensajes.</div>';
    if (_sonando) {                                 // el audio que suena sigue enlazado tras repintar
      const n = caja.querySelector(`[data-audio="${CSS.escape(_sonando.dataset.audio)}"]`);
      if (n) { n.querySelector('.wa-vel').textContent = _sonando.querySelector('.wa-vel').textContent; _sonando = n; pintarAudio(n); }
    }
    if (mantener === 'arriba') caja.scrollTop = caja.scrollHeight - altoAntes;
    else if (abajo || !mantener) caja.scrollTop = caja.scrollHeight;
    observarMedia();
  }

  async function abrirChat(id, mantener) {
    const nuevo = id !== _chat;
    _chat = id;
    if (nuevo) {
      _n = 40; _firmaConv = ''; quitarAdjunto(); quitarRespuesta(); cerrarMenuMsg();
      const ch = ((_datos && _datos.chats) || []).find((c) => c.id === id);
      if (ch && ch.no_leidos && api().whatsapp_marcar_leido) {     // abrirlo lo marca como leído (como WhatsApp)
        api().whatsapp_marcar_leido(id).then(() => { ch.no_leidos = 0; _firmaLista = ''; pintarChats(); insignia(_datos.chats); contadores(); });
      }
      if (_grab) { _grab.cancelado = true; _grab.rec.stop(); }
      if (_sonando) { _player.pause(); _sonando = null; }
    }
    $('waConvVacia').hidden = true;
    $('waConvCab').hidden = false;
    $('waMensajes').hidden = false;
    const canal = String(id).endsWith('@newsletter');
    $('waForm').hidden = canal;                                // en los canales solo se lee (como en WhatsApp)
    pintarCabecera();
    if (_tab === 'canales') pintarCanales(); else pintarChats();
    if (nuevo) { $('waMensajes').innerHTML = '<div class="wa-vacio">Cargando mensajes…</div>'; if (!canal) $('waTexto').focus(); }
    const r = await api().whatsapp_mensajes(id, _n);
    if (_chat !== id) return;                                // el usuario ya cambió de chat
    if (!r || !r.ok) { if (nuevo) $('waMensajes').innerHTML = `<div class="wa-vacio">${esc((r && r.error) || 'No pude abrir el chat')}</div>`; return; }
    pintarMensajes(r, mantener);
  }

  // Multimedia: se pide solo al entrar en pantalla (fotos, stickers, audios). Los videos, al pulsarlos.
  function observarMedia() {
    if (_obs) _obs.disconnect();
    _obs = new IntersectionObserver((ents) => {
      for (const e of ents) if (e.isIntersecting) { _obs.unobserve(e.target); cargarMedia(e.target); }
    }, { root: $('waMensajes'), rootMargin: '300px' });
    $('waMensajes').querySelectorAll('[data-media]:not([data-bajo-pedido])').forEach((el) => {
      if (!_media.has(el.dataset.media)) _obs.observe(el);
    });
  }

  async function cargarMedia(el) {
    const caja = $('waMensajes');
    const pegado = caja.scrollHeight - caja.scrollTop - caja.clientHeight < 80;   // si estaba abajo, que siga abajo
    try { await cargarMediaReal(el); } finally { if (pegado) caja.scrollTop = caja.scrollHeight; }
  }

  async function cargarMediaReal(el) {
    const id = el.dataset.media;
    if (!id || _pidiendo.has(id)) return;
    let datos = _media.get(id);
    if (!datos) {
      _pidiendo.add(id);
      const r = await api().whatsapp_media(id);
      _pidiendo.delete(id);
      if (!r || !r.ok) {
        el.querySelector('.wa-cargando-media')?.remove();
        el.classList.add('fallo');
        el.title = (r && r.error) || 'No se pudo cargar';
        if (!el.querySelector('.wa-reintentar')) el.insertAdjacentHTML('beforeend', `<span class="wa-reintentar">${ICO.bajar}<em>Toca para descargar</em></span>`);
        return;
      }
      el.classList.remove('fallo');
      el.querySelector('.wa-reintentar')?.remove();
      datos = r.datos;
      _media.set(id, datos);
      if (_media.size > 150) _media.delete(_media.keys().next().value);
    }
    const tipo = el.dataset.tipo;
    if (tipo === 'image' || tipo === 'sticker') {
      let img = el.querySelector('img');
      if (!img) { img = document.createElement('img'); img.alt = tipo === 'image' ? 'Foto' : 'Sticker'; el.prepend(img); }
      img.src = datos;
      el.classList.remove('borroso');
      el.querySelector('.wa-cargando-media')?.remove();
    } else if (tipo === 'audio') {
      const a = el.querySelector('audio');
      if (a) { a.src = datos; a.preload = 'metadata'; }
    } else if (tipo === 'video') {
      el.innerHTML = `<video src="${datos}" controls autoplay></video>`;
      el.removeAttribute('data-bajo-pedido');
    }
  }

  // ------------------------------------------------------------ adjuntos
  // _adjunto: lista de archivos listos para enviar [{datos, nombre, mime, peso}] (null = ninguno).
  // _comoDoc: el usuario eligió «Documento» en el clip -> se mandan como archivo, sin comprimir.
  let _comoDoc = false;
  function quitarAdjunto() {
    _adjunto = null;
    _comoDoc = false;
    $('waAdjunto').hidden = true;
    $('waArchivo').value = '';
    actualizarBoton();
  }

  function pintarAdjuntos() {
    const l = _adjunto || [];
    if (!l.length) { quitarAdjunto(); return; }
    $('waAdjLista').innerHTML = l.map((a, i) => {
      const v = _comoDoc ? ICO.document : a.mime.startsWith('image/') ? `<img src="${a.datos}" alt="" />`
        : a.mime.startsWith('video/') ? `<video src="${a.datos}" muted></video>` : a.mime.startsWith('audio/') ? ICO.audio : ICO.document;
      return `<span class="wa-adj-vista" title="${esc(a.nombre)}">${v}<button type="button" class="wa-adj-x" data-quitar="${i}" aria-label="Quitar ${esc(a.nombre)}">&times;</button></span>`;
    }).join('');
    const total = l.reduce((s, a) => s + a.peso, 0);
    $('waAdjNombre').textContent = l.length === 1 ? l[0].nombre : `${l.length} archivos`;
    $('waAdjPeso').textContent = `${peso(total)}${_comoDoc ? ' · como documento' : ''} · añade un texto (opcional) y pulsa enviar`;
    const unAudio = l.length === 1 && l[0].mime.startsWith('audio/') && !_comoDoc;
    $('waAdjVozFila').hidden = !unAudio;
    if (!unAudio) $('waAdjVoz').checked = false;
    $('waAdjunto').hidden = false;
    actualizarBoton();
  }

  function adjuntar(archivos, comoDoc) {
    const fs = [...(archivos || [])].filter(Boolean);
    if (!fs.length || !_chat) return;
    if (comoDoc != null) _comoDoc = !!comoDoc;
    const grandes = fs.filter((f) => f.size > 16 * 1048576);
    if (grandes.length) msg(`Máximo 16 MB por archivo (omití ${grandes.length}).`, 'error');
    const validos = fs.filter((f) => f.size <= 16 * 1048576).slice(0, 10 - ((_adjunto || []).length));
    Promise.all(validos.map((f) => new Promise((ok) => {
      const lector = new FileReader();
      lector.onload = () => ok({ datos: lector.result, nombre: f.name || `imagen-${Date.now()}.png`, mime: f.type || '', peso: f.size });
      lector.onerror = () => ok(null);
      lector.readAsDataURL(f);
    }))).then((leidos) => {
      _adjunto = (_adjunto || []).concat(leidos.filter(Boolean));
      pintarAdjuntos();
      $('waTexto').focus();
    });
  }

  // ---- Responder a un mensaje
  let _resp = null;                              // {id, autor, texto}
  function responderA(m) {
    _resp = m;
    $('waRespAutor').textContent = m.autor;
    $('waRespTexto').textContent = m.texto || '';
    $('waRespuesta').hidden = false;
    $('waTexto').focus();
  }
  function quitarRespuesta() { _resp = null; $('waRespuesta').hidden = true; }

  // ---- Menú de cada mensaje: reacciones rápidas + Responder / Copiar / Descargar
  const REACCIONES = ['👍', '❤️', '😂', '😮', '😢', '🙏'];
  let _menuMsg = null;
  function cerrarMenuMsg() { if (_menuMsg) { _menuMsg.remove(); _menuMsg = null; } }
  function abrirMenuMsg(boton) {
    cerrarMenuMsg();
    const id = boton.dataset.menu, m = _porId.get(id);
    if (!m) return;
    const canal = String(_chat).endsWith('@newsletter');
    const nombreTipo = { image: 'Foto', video: 'Video', ptt: 'Nota de voz', audio: 'Audio', sticker: 'Sticker', document: m.archivo || 'Documento' };
    const opciones = [];
    if (!canal) opciones.push(['responder', ICO.responder, 'Responder']);
    if (m.texto) opciones.push(['copiar', ICO.copiar, 'Copiar texto']);
    if (m.media) opciones.push(['bajar', ICO.bajar, 'Guardar en Descargas']);
    const el = document.createElement('div');
    el.className = 'wa-menu-msg';
    el.setAttribute('role', 'menu');
    el.innerHTML = (canal ? '' : `<div class="wa-menu-reac" role="group" aria-label="Reaccionar">${REACCIONES.map((r) =>
      `<button type="button" data-reac="${r}" aria-label="Reaccionar ${r}">${r}</button>`).join('')}</div>`) +
      opciones.map(([k, ico, t]) => `<button type="button" role="menuitem" data-acc="${k}">${ico}<span>${t}</span></button>`).join('');
    const conv = $('waConv');
    conv.appendChild(el);
    const rb = boton.getBoundingClientRect(), rc = conv.getBoundingClientRect();
    const ancho = el.offsetWidth, alto = el.offsetHeight;
    let x = (m.yo ? rb.right - ancho : rb.left) - rc.left, y = rb.bottom - rc.top + 4;
    if (y + alto > rc.height - 8) y = rb.top - rc.top - alto - 4;
    el.style.left = Math.max(8, Math.min(x, rc.width - ancho - 8)) + 'px';
    el.style.top = Math.max(8, y) + 'px';
    _menuMsg = el;
    el.querySelector('button')?.focus();
    el.addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.stopPropagation(); cerrarMenuMsg(); boton.focus(); } });
    el.addEventListener('click', async (e) => {
      const b = e.target.closest('button');
      if (!b) return;
      cerrarMenuMsg();
      if (b.dataset.reac) {
        const mia = m.reaccion_mia === b.dataset.reac;            // tocar la misma la quita (como WhatsApp)
        const r = await api().whatsapp_reaccionar(id, mia ? '' : b.dataset.reac);
        if (r && r.ok) { m.reaccion_mia = mia ? '' : b.dataset.reac; _firmaConv = ''; setTimeout(() => abrirChat(_chat, true), 700); }
        else msg((r && r.error) || 'No se pudo reaccionar', 'error');
      } else if (b.dataset.acc === 'responder') {
        responderA({ id, autor: m.yo ? 'Tú' : (m.autor || 'Mensaje'), texto: m.texto || nombreTipo[m.tipo] || '' });
      } else if (b.dataset.acc === 'copiar') {
        try { await navigator.clipboard.writeText(m.texto); msg('Texto copiado.', 'ok'); }
        catch (err) { msg('No pude copiar.', 'error'); }
      } else if (b.dataset.acc === 'bajar') {
        msg('Descargando…', 'cargando');
        const ext = { image: '.jpg', video: '.mp4', ptt: '.ogg', audio: '.ogg', sticker: '.webp' }[m.tipo] || '';
        const r = await api().whatsapp_guardar_archivo(id, m.archivo || `whatsapp-${m.t || Date.now()}${ext}`);
        msg(r && r.ok ? 'Guardado en Descargas.' : ((r && r.error) || 'No se pudo descargar'), r && r.ok ? 'ok' : 'error');
      }
    });
  }
  document.addEventListener('click', (e) => { if (_menuMsg && !_menuMsg.contains(e.target)) cerrarMenuMsg(); });

  // ---- Botón principal: micrófono si no hay nada escrito (graba nota de voz), avión de papel si hay texto/adjunto.
  function hayAlgo() { return !!($('waTexto').value.trim() || _adjunto); }
  function actualizarBoton() {
    const algo = hayAlgo() || !!_grab;
    $('waIcoMic').toggleAttribute('hidden', algo);         // en <svg>, `.hidden` no existe: hay que usar el atributo
    $('waIcoEnviar').toggleAttribute('hidden', !algo);
    $('waEnviar').setAttribute('aria-label', algo ? 'Enviar' : 'Grabar nota de voz');
    $('waEnviar').title = algo ? 'Enviar' : 'Grabar nota de voz';
    $('waJVoz').hidden = !!_grab || !!_adjunto;
  }

  // ---- Grabar nota de voz desde el panel (la convierte Python a OGG/Opus, el formato de WhatsApp).
  let _grab = null;                              // {rec, trozos, t0, timer, cancelado}
  async function grabar() {
    let flujo;
    try { flujo = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } }); }
    catch (e) { msg('No pude usar el micrófono: ' + (e.message || e.name), 'error'); return; }
    const tipo = ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus'].find((t) => window.MediaRecorder && MediaRecorder.isTypeSupported(t)) || '';
    const rec = new MediaRecorder(flujo, tipo ? { mimeType: tipo, audioBitsPerSecond: 32000 } : undefined);
    _grab = { rec, trozos: [], t0: Date.now(), cancelado: false };
    rec.ondataavailable = (e) => { if (e.data.size) _grab && _grab.trozos.push(e.data); };
    rec.onstop = async () => {
      flujo.getTracks().forEach((t) => t.stop());
      const g = _grab; _grab = null;
      clearInterval(g.timer);
      $('waGrabando').hidden = true; $('waCancelarGrab').hidden = true; $('waTexto').hidden = false; $('waAdjuntar').hidden = false;
      actualizarBoton();
      if (g.cancelado || Date.now() - g.t0 < 700) return;
      const blob = new Blob(g.trozos, { type: rec.mimeType || 'audio/webm' });
      const datos = await new Promise((ok) => { const r = new FileReader(); r.onload = () => ok(r.result); r.readAsDataURL(blob); });
      msg('Enviando nota de voz…', 'cargando');
      const r = await api().whatsapp_enviar_archivo(_chat, datos, 'nota.webm', '', true);
      msg(r && r.ok ? 'Nota de voz enviada.' : ((r && r.error) || 'No se pudo enviar'), r && r.ok ? 'ok' : 'error');
      if (r && r.ok) abrirChat(_chat, 'abajo');
    };
    rec.start(250);
    _grab.timer = setInterval(() => { $('waGrabT').textContent = dur((Date.now() - _grab.t0) / 1000); }, 250);
    $('waGrabT').textContent = '0:00';
    $('waGrabando').hidden = false; $('waCancelarGrab').hidden = false; $('waTexto').hidden = true; $('waAdjuntar').hidden = true;
    actualizarBoton();
  }

  // ---- Lo escrito, como nota de voz con la voz de VIERNES
  async function enviarVozJarvis() {
    const inp = $('waTexto'), texto = inp.value.trim();
    if (!_chat) return;
    if (!texto) { msg('Escribe lo que VIERNES dirá en el audio.', 'error'); inp.focus(); return; }
    const b = $('waJVoz');
    b.disabled = true; b.classList.add('trabajando');
    msg('VIERNES está grabando el audio con su voz…', 'cargando');
    const r = await api().whatsapp_enviar_voz(_chat, texto);
    b.disabled = false; b.classList.remove('trabajando');
    if (r && r.ok) { inp.value = ''; ajustarAlto(); actualizarBoton(); msg('Nota de voz de VIERNES enviada.', 'ok'); abrirChat(_chat, 'abajo'); }
    else msg((r && r.error) || 'No se pudo enviar', 'error');
  }

  async function enviar() {
    if (_grab) { _grab.rec.stop(); return; }
    if (!hayAlgo()) { if (_chat) grabar(); return; }
    const inp = $('waTexto'), texto = inp.value.trim();
    if ((!texto && !_adjunto) || !_chat) return;
    const b = $('waEnviar');
    b.disabled = true;
    const cita = _resp ? _resp.id : '';
    let r = { ok: true };
    if (_adjunto) {
      const lista = _adjunto.slice();
      for (let i = 0; i < lista.length; i++) {
        const a = lista[i];
        msg(lista.length > 1 ? `Enviando ${i + 1} de ${lista.length}…` : 'Enviando archivo…', 'cargando');
        // El texto va como pie del primero (como WhatsApp); la respuesta, también en el primero.
        r = await api().whatsapp_enviar_archivo(_chat, a.datos, a.nombre, i === 0 ? texto : '', $('waAdjVoz').checked, _comoDoc, i === 0 ? cita : '');
        if (!r || !r.ok) break;
        _adjunto = _adjunto.filter((x) => x !== a);
      }
    } else {
      msg('Enviando…', 'cargando');
      r = await api().whatsapp_enviar(_chat, texto, cita);
    }
    b.disabled = false;
    if (r && r.ok) { inp.value = ''; ajustarAlto(); quitarAdjunto(); quitarRespuesta(); actualizarBoton(); msg('Enviado.', 'ok'); abrirChat(_chat, 'abajo'); }
    else { if (_adjunto) pintarAdjuntos(); msg((r && r.error) || 'No se pudo enviar', 'error'); }
    inp.focus();
  }

  function ajustarAlto() {
    const t = $('waTexto');
    t.style.height = '42px';
    const h = Math.max(42, t.scrollHeight);
    t.style.height = Math.min(140, h) + 'px';
    t.style.overflowY = h > 140 ? 'auto' : 'hidden';      // la barra solo aparece si de verdad no cabe
  }

  // ------------------------------------------------------------ estado general
  async function cargar() {
    const a = api();
    if (!a || !a.whatsapp_estado || _cargando) return;
    _cargando = true;
    try { _datos = await a.whatsapp_estado(); } finally { _cargando = false; }
    if (!_datos || !_datos.ok) { mostrar('waError'); $('waErrorTxt').textContent = (_datos && _datos.error) || 'WhatsApp no está disponible.'; return; }
    insignia(_datos.chats);
    pintarAvisos(_datos.avisos || 'todos');
    $('waDesvincular').hidden = !_datos.vinculado;
    const e = _datos.estado;
    $('waPunto').className = 'wa-punto' + (e === 'conectado' ? ' on' : (e === 'apagado' || e === 'error') ? '' : ' espera');
    $('waPunto').title = { conectado: 'Conectado', qr: 'Esperando que escanees el QR', cargando: 'Sincronizando', iniciando: 'Abriendo', apagado: 'Apagado', error: 'Error' }[e] || e;
    const nAct = (_datos.chats || []).filter((c) => !c.archivado).length;
    $('waEstadoTxt').textContent = { conectado: `Conectado · ${nAct} chats`, qr: 'Esperando vinculación',
      cargando: 'Sincronizando…', iniciando: 'Iniciando…', apagado: 'Desconectado', error: 'Sin conexión' }[e] || e;
    $('waEstado').className = 'wa-estado' + (e === 'conectado' ? ' on' : (e === 'apagado' || e === 'error') ? '' : ' espera');
    clearTimeout(_pollT);
    if (e !== 'conectado' && e !== 'apagado' && e !== 'error') _pollT = setTimeout(cargar, _abierta ? 1500 : 5000);
    if (!_abierta) return;
    if (e === 'apagado') mostrar('waInicio');
    else if (e === 'iniciando' || e === 'cargando' || (e === 'qr' && !_datos.qr)) {
      mostrar('waEspera');
      $('waEsperaTxt').textContent = e === 'iniciando' ? 'Abriendo WhatsApp…' : e === 'qr' ? 'Generando el código QR…'
        : (_datos.vinculado ? 'Sincronizando tus chats…' : 'Conectando con WhatsApp…');
    } else if (e === 'qr') {
      mostrar('waQrZona');
      const img = $('waQr');
      if (img.getAttribute('src') !== _datos.qr) img.src = _datos.qr;
    } else if (e === 'error') {
      mostrar('waError');
      $('waErrorTxt').textContent = _datos.error || 'Algo falló.';
    } else if (e === 'conectado') {
      mostrar('waApp');
      pintarChats();
      if (_chat) pintarCabecera();
      cargarFotos();
      contadores();
      if (!_tEstados && !_precarga) {                     // para los contadores de las pestañas
        _precarga = true;
        setTimeout(() => { cargarEstados(true); cargarCanales(true); cargarComunidades(true); }, 2500);
      } else if (_tab === 'estados' && Date.now() - _tEstados > 10000) cargarEstados(true);
      else if (_tab === 'canales' && Date.now() - _tCanales > 15000) cargarCanales(true);
    }
  }

  // Python: cambió el estado, el QR, la lista o las fotos (agrupado para no repintar de más).
  window.whatsappRefrescar = () => { clearTimeout(_refT); _refT = setTimeout(cargar, 120); };
  // Python: llegaron mensajes a estos chats.
  window.whatsappNuevo = (ids) => {
    if (!_abierta || !_chat || !(ids || []).includes(_chat)) return;
    clearTimeout(_nuevoT);
    _nuevoT = setTimeout(() => abrirChat(_chat, 'abajo'), 250);
  };

  // ------------------------------------------------------------ eventos
  function enganchar() {
    const ov = $('whatsappOverlay'), btn = $('btnWhatsappSidebar');
    if (!ov || !btn) return;
    btn.addEventListener('click', () => { ov.classList.remove('hidden'); _abierta = true; _firmaLista = ''; cargar(); });
    new MutationObserver(() => {
      _abierta = !ov.classList.contains('hidden');
      if (!_abierta) {
        $('waVisor').hidden = true;
        if (!$('waHistoria').hidden) cerrarHistoria();
        _player.pause();
        if (_grab) { _grab.cancelado = true; _grab.rec.stop(); }
      }
    }).observe(ov, { attributes: true, attributeFilter: ['class'] });

    const conectar = async () => { mostrar('waEspera'); $('waEsperaTxt').textContent = 'Abriendo WhatsApp…'; await api().whatsapp_conectar(); cargar(); };
    $('waConectar').addEventListener('click', conectar);
    $('waReintentar').addEventListener('click', conectar);
    $('waQr').addEventListener('error', () => msg('El QR llegó dañado; pidiendo otro…', 'error'));

    $('waAvisos').addEventListener('click', async (e) => {
      const b = e.target.closest('button[data-v]');
      if (!b || b.getAttribute('aria-checked') === 'true') return;
      const v = b.dataset.v;
      pintarAvisos(v);                                    // respuesta inmediata; se confirma con Python
      const r = await api().whatsapp_avisos(v);
      const t = { todos: 'VIERNES te avisará de todos tus contactos.', seleccionados: 'Solo de los chats que elegiste.', nadie: 'Avisos por voz apagados.' };
      msg(r && r.ok ? t[v] : ((r && r.error) || 'No se pudo guardar'), r && r.ok ? 'ok' : 'error');
      cargar();
    });
    $('waAvisos').addEventListener('keydown', (e) => {   // flechas para moverse entre opciones (patrón radiogroup)
      const bs = [...$('waAvisos').querySelectorAll('button[data-v]')];
      const i = bs.indexOf(document.activeElement);
      if (i < 0 || !['ArrowLeft', 'ArrowRight'].includes(e.key)) return;
      e.preventDefault();
      const s = bs[(i + (e.key === 'ArrowRight' ? 1 : bs.length - 1)) % bs.length];
      s.focus(); s.click();
    });
    // ---- Configuración (engranaje): cada interruptor se guarda en config/motor.json al tocarlo
    const AJ_MSG = {
      confirmar_envio: ['Te pedirá confirmación antes de enviar mensajes.', 'Los mensajes por voz se envían sin preguntar.'],
      confirmar_audio: ['Te pedirá confirmación antes de enviar notas de voz.', 'Las notas de voz se envían sin preguntar.'],
      leer_contenido: ['Los avisos dirán de qué trata el mensaje.', 'Los avisos solo dirán quién te escribió.'],
      anunciar_grupos: ['También te avisará de los grupos.', 'Los grupos ya no se anuncian (salvo los elegidos).'],
      tono_aviso: ['Tono de aviso activado.', 'Tono de aviso apagado.'],
      avisar_en_reposo: ['Los avisos despiertan a VIERNES.', 'En reposo no te avisará.'],
      marcar_leido_al_abrir: ['Abrir un chat lo marca como leído.', 'Abrir un chat ya no lo marca como leído.'],
      marcar_estados_vistos: ['Tus contactos verán que viste su estado.', 'Ves los estados sin marcarlos como vistos.'],
      autoconectar: ['WhatsApp se conectará al arrancar VIERNES.', 'WhatsApp no se conectará solo al arrancar.'],
    };
    const ajPanel = $('waAjustes'), ajBtn = $('waAjustesBtn');
    const ajChecks = () => [...ajPanel.querySelectorAll('input[data-k]')];
    async function abrirAjustes() {
      ajPanel.hidden = false;
      ajBtn.setAttribute('aria-expanded', 'true');
      ajChecks().forEach((i) => { i.disabled = true; });
      const r = api() && api().whatsapp_ajustes ? await api().whatsapp_ajustes() : null;
      if (!r || !r.ok) { msg((r && r.error) || 'No pude leer la configuración', 'error'); return; }
      ajChecks().forEach((i) => { i.checked = !!r.ajustes[i.dataset.k]; i.disabled = false; });
      const p = ajChecks()[0]; if (p) p.focus({ preventScroll: true });
    }
    function cerrarAjustes(foco) {
      if (ajPanel.hidden) return;
      ajPanel.hidden = true;
      ajBtn.setAttribute('aria-expanded', 'false');
      if (foco) ajBtn.focus({ preventScroll: true });
    }
    ajBtn.addEventListener('click', () => { if (ajPanel.hidden) abrirAjustes(); else cerrarAjustes(true); });
    $('waAjustesCerrar').addEventListener('click', () => cerrarAjustes(true));
    ajPanel.addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.stopPropagation(); cerrarAjustes(true); } });
    document.addEventListener('pointerdown', (e) => {          // clic fuera: se cierra
      if (!ajPanel.hidden && !ajPanel.contains(e.target) && !ajBtn.contains(e.target)) cerrarAjustes(false);
    }, true);
    ajPanel.addEventListener('change', async (e) => {
      const i = e.target.closest('input[data-k]');
      if (!i) return;
      const k = i.dataset.k, v = i.checked;
      i.disabled = true;
      const r = await api().whatsapp_ajuste(k, v);
      i.disabled = false;
      if (r && r.ok) msg((AJ_MSG[k] || ['Guardado.', 'Guardado.'])[v ? 0 : 1], 'ok');
      else { i.checked = !v; msg((r && r.error) || 'No se pudo guardar', 'error'); }
    });
    new MutationObserver(() => { if (ov.classList.contains('hidden')) cerrarAjustes(false); })
      .observe(ov, { attributes: true, attributeFilter: ['class'] });

    $('waCampana').addEventListener('click', async () => {
      const c = chatActual();
      if (!c) return;
      const r = await api().whatsapp_elegir_chat(c.id, !c.elegido);
      if (r && r.ok) {
        c.elegido = !c.elegido;
        if (c.elegido && _datos.avisos === 'nadie') msg('Elegido, pero los avisos están en «nadie».', 'error');
        else msg(c.elegido ? `VIERNES te avisará de «${c.nombre}».` : `Ya no te avisa de «${c.nombre}».`, 'ok');
        cargar();
      } else msg((r && r.error) || 'No se pudo guardar', 'error');
    });
    $('waDesvincular').addEventListener('click', () => {
      const fn = async () => { _chat = null; await api().whatsapp_desvincular(); msg('Sesión cerrada en este equipo.', 'ok'); cargar(); };
      const txt = 'Se cierra la sesión de WhatsApp en VIERNES y se borra de este equipo.';
      if (window._mostrarConfirmacion) window._mostrarConfirmacion('¿Desvincular WhatsApp?', txt, fn, { okText: 'Desvincular', okColor: '#dc2626' });
      else if (confirm(txt)) fn();
    });

    // Lista: clic, búsqueda y filtros
    $('waChats').addEventListener('click', (e) => {
      if (e.target.closest('#waArchAbrir')) { _verArch = true; $('waChats').scrollTop = 0; pintarChats(); return; }
      const b = e.target.closest('.wa-chat'); if (b) abrirChat(b.dataset.id);
    });
    $('waArchVolver').addEventListener('click', () => { _verArch = false; pintarChats(); });
    let tBusca = null;
    $('waBuscar').addEventListener('input', (e) => {
      clearTimeout(tBusca);
      tBusca = setTimeout(() => {
        _busca = e.target.value.trim();
        if (_tab === 'estados') pintarEstados(); else if (_tab === 'canales') pintarCanales();
        else if (_tab === 'comunidades') pintarComunidades(); else pintarChats();
      }, 120);
    });
    document.querySelectorAll('.wa-tab').forEach((b) => b.addEventListener('click', () => cambiarTab(b.dataset.tab)));
    $('waEstadosLista').addEventListener('click', (e) => { const b = e.target.closest('[data-estado]'); if (b) abrirHistoria(b.dataset.estado); });
    $('waCanalesLista').addEventListener('click', (e) => { const b = e.target.closest('[data-id]'); if (b) abrirChat(b.dataset.id); });
    $('waComunidadesLista').addEventListener('click', (e) => { const b = e.target.closest('[data-id]:not([disabled])'); if (b) abrirChat(b.dataset.id); });
    $('waHistCerrar').addEventListener('click', cerrarHistoria);
    $('waHistAnt').addEventListener('click', () => siguienteHistoria(-1));
    $('waHistSig').addEventListener('click', () => siguienteHistoria(1));
    $('waHistPausa').addEventListener('click', () => pausarHistoria());
    $('waHistCont').addEventListener('mousedown', () => pausarHistoria(true));     // mantener pulsado = pausa
    $('waHistCont').addEventListener('mouseup', () => pausarHistoria(false));
    document.addEventListener('keydown', (e) => {
      if ($('waHistoria').hidden) return;
      if (e.key === 'Escape') { e.stopPropagation(); e.preventDefault(); cerrarHistoria(); }
      else if (e.key === 'ArrowRight') siguienteHistoria(1);
      else if (e.key === 'ArrowLeft') siguienteHistoria(-1);
      else if (e.key === ' ') { e.preventDefault(); pausarHistoria(); }
    }, true);
    document.querySelectorAll('.wa-filtro').forEach((f) => f.addEventListener('click', () => {
      document.querySelectorAll('.wa-filtro').forEach((x) => x.classList.toggle('activo', x === f));
      _filtro = f.dataset.f;
      pintarChats();
    }));
    // Fotos de perfil caídas (URL vencida): se dejan las iniciales.
    document.addEventListener('error', (e) => {
      const img = e.target;
      if (img && img.tagName === 'IMG' && img.closest('.wa-avatar')) {
        const cont = img.closest('.wa-avatar');
        const nombre = cont.closest('.wa-chat')?.querySelector('.wa-chat-nombre')?.textContent || $('waConvTitulo').textContent;
        cont.innerHTML = `<span>${esc(iniciales(nombre))}</span>`;
      }
    }, true);

    // Conversación: más mensajes, multimedia, enlaces, documentos
    $('waMensajes').addEventListener('click', async (e) => {
      if (e.target.id === 'waMas') { _n += 40; _firmaConv = ''; abrirChat(_chat, 'arriba'); return; }
      const link = e.target.closest('.wa-link');
      if (link) { e.preventDefault(); const a = api(); if (a && a.open_url_in_browser) a.open_url_in_browser(link.dataset.url); return; }
      const doc = e.target.closest('[data-doc]');
      if (doc) {
        msg('Descargando documento…', 'cargando');
        const r = await api().whatsapp_guardar_archivo(doc.dataset.doc, doc.dataset.nombre);
        msg(r && r.ok ? 'Guardado en Descargas.' : ((r && r.error) || 'No se pudo descargar'), r && r.ok ? 'ok' : 'error');
        return;
      }
      const aud = e.target.closest('.wa-audio');
      if (aud) {
        if (e.target.closest('.wa-vel')) {
          const v = { '1×': '1.5×', '1.5×': '2×', '2×': '1×' }[e.target.textContent] || '1×';
          e.target.textContent = v;
          if (_sonando === aud) _player.playbackRate = parseFloat(v);
        } else if (e.target.closest('.wa-onda')) {
          const r = aud.querySelector('.wa-onda').getBoundingClientRect();
          tocarAudio(aud, Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)));
        } else if (e.target.closest('.wa-play')) tocarAudio(aud);
        return;
      }
      const mm = e.target.closest('.wa-msg-menu');
      if (mm) { e.stopPropagation(); abrirMenuMsg(mm); return; }
      const ir = e.target.closest('[data-ir]');
      if (ir) {                                         // tocar una cita lleva al mensaje original (si está cargado)
        const dest = [...$('waMensajes').querySelectorAll('[data-msg]')].find((x) => x.dataset.msg.endsWith(ir.dataset.ir));
        if (dest) { dest.scrollIntoView({ block: 'center', behavior: 'smooth' }); dest.classList.add('resaltado'); setTimeout(() => dest.classList.remove('resaltado'), 1400); }
        return;
      }
      const med = e.target.closest('[data-media]');
      if (!med) return;
      if (med.classList.contains('fallo')) {            // reintentar la descarga
        med.querySelector('.wa-reintentar')?.remove();
        med.insertAdjacentHTML('beforeend', '<span class="wa-cargando-media"></span>');
        cargarMedia(med);
        return;
      }
      if (med.dataset.tipo === 'video' && med.dataset.bajoPedido) { cargarMedia(med); return; }
      if (med.dataset.tipo === 'image' && _media.has(med.dataset.media)) {
        $('waVisorImg').src = _media.get(med.dataset.media);
        $('waVisor').hidden = false;
      }
    });
    $('waMensajes').addEventListener('keydown', (e) => { if (e.key === 'Enter' && e.target.matches('[data-media]')) e.target.click(); });
    $('waVisor').addEventListener('click', () => { $('waVisor').hidden = true; });
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !$('waVisor').hidden) { e.stopPropagation(); $('waVisor').hidden = true; } }, true);

    // Redactar
    $('waForm').addEventListener('submit', (e) => { e.preventDefault(); enviar(); });
    $('waTexto').addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); enviar(); } });
    $('waTexto').addEventListener('input', () => { ajustarAlto(); actualizarBoton(); });
    $('waJVoz').addEventListener('click', enviarVozJarvis);
    $('waCancelarGrab').addEventListener('click', () => { if (_grab) { _grab.cancelado = true; _grab.rec.stop(); } });
    // Clip: menú Documento / Fotos y videos / Audio (cada uno abre el selector con su filtro).
    const menu = $('waMenuAdj');
    const cerrarMenu = () => { menu.hidden = true; $('waAdjuntar').setAttribute('aria-expanded', 'false'); };
    $('waAdjuntar').addEventListener('click', (e) => {
      e.stopPropagation();
      menu.hidden = !menu.hidden;
      $('waAdjuntar').setAttribute('aria-expanded', menu.hidden ? 'false' : 'true');
      if (!menu.hidden) menu.querySelector('button').focus();
    });
    document.addEventListener('click', (e) => { if (!menu.hidden && !menu.contains(e.target)) cerrarMenu(); });
    menu.addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.stopPropagation(); cerrarMenu(); $('waAdjuntar').focus(); } });
    const ACEPTA = { documento: '*/*', media: 'image/*,video/*', audio: 'audio/*' };
    let _modoAdj = 'media';
    menu.addEventListener('click', (e) => {
      const b = e.target.closest('[data-adj]');
      if (!b) return;
      _modoAdj = b.dataset.adj;
      const inp = $('waArchivo');
      inp.accept = ACEPTA[_modoAdj];
      inp.value = '';
      cerrarMenu();
      inp.click();
    });
    $('waArchivo').addEventListener('change', (e) => adjuntar(e.target.files, _modoAdj === 'documento'));
    $('waAdjQuitar').addEventListener('click', quitarAdjunto);
    $('waAdjLista').addEventListener('click', (e) => {
      const q = e.target.closest('[data-quitar]');
      if (q) { _adjunto.splice(+q.dataset.quitar, 1); pintarAdjuntos(); }
    });
    $('waRespQuitar').addEventListener('click', quitarRespuesta);
    // Pegar (Ctrl+V) una imagen o archivo: en WebView2 la captura llega en `items`, no siempre en `files`.
    const pegar = (e) => {
      if (!_chat || !$('waApp') || $('waApp').hidden) return;
      const cd = e.clipboardData;
      if (!cd) return;
      let fs = [...(cd.files || [])];
      if (!fs.length) fs = [...(cd.items || [])].filter((it) => it.kind === 'file').map((it) => it.getAsFile()).filter(Boolean);
      if (fs.length) { e.preventDefault(); adjuntar(fs, false); }
    };
    $('waTexto').addEventListener('paste', pegar);
    $('whatsappOverlay').addEventListener('paste', (e) => { if (e.target !== $('waTexto') && e.target !== $('waBuscar')) pegar(e); });
    // Arrastrar y soltar sobre la conversación
    const conv = $('waConv');
    let prof = 0;
    conv.addEventListener('dragenter', (e) => { if (_chat && e.dataTransfer.types.includes('Files')) { prof++; $('waSoltar').hidden = false; } });
    conv.addEventListener('dragleave', () => { if (--prof <= 0) { prof = 0; $('waSoltar').hidden = true; } });
    conv.addEventListener('dragover', (e) => { if (_chat) e.preventDefault(); });
    conv.addEventListener('drop', (e) => { e.preventDefault(); prof = 0; $('waSoltar').hidden = true; adjuntar(e.dataTransfer.files, false); });

    actualizarBoton();
    // Insignia de no leídos aunque el panel esté cerrado (WhatsApp se conecta solo al arrancar).
    setTimeout(cargar, 2500);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', enganchar);
  else enganchar();
})();
