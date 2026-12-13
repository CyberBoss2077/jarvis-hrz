/* ============ Domótica: enchufes CozyLife por la red local ============
   Backend: motor/domotica.py (Domotica.panel_*), expuesto en motor/interfaz_v3.py como api.domotica_*.
   Todo el texto que viene del equipo o del usuario se pinta con textContent (nunca innerHTML). */
(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const api = () => (window.pywebview && window.pywebview.api) || null;

  const ICONOS = {
    enchufe: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 2v6M15 2v6"/><path d="M6 8h12v4a6 6 0 0 1-12 0z"/><path d="M12 18v4"/></svg>',
    interruptor: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="5" y="2" width="14" height="20" rx="3"/><rect x="9" y="6" width="6" height="7" rx="1.5"/><path d="M12 17h.01"/></svg>',
    luz: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 18h6M10 22h4"/><path d="M12 2a7 7 0 0 0-4 12.7c.6.5 1 1.3 1 2.1V18h6v-1.2c0-.8.4-1.6 1-2.1A7 7 0 0 0 12 2z"/></svg>',
    otro: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 2v10"/><path d="M18.4 6.6a9 9 0 1 1-12.8 0"/></svg>',
  };
  const ICO_EDITAR = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/></svg>';
  const ICO_BORRAR = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/></svg>';

  let TIPOS = { enchufe: 'Enchufe', interruptor: 'Interruptor', luz: 'Luz', otro: 'Otro' };
  let _equipos = [];
  let _cargando = false;
  let _editando = null;          // did del equipo con el formulario abierto (no se repinta encima)

  function el(tag, cls, txt) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (txt !== undefined && txt !== null) e.textContent = txt;
    return e;
  }

  function aviso(txt, tipo) {
    const m = $('domMsg');
    if (!m) return;
    m.textContent = txt || '';
    m.className = 'dom-msg' + (tipo ? ' ' + tipo : '');
  }

  async function llamar(metodo, ...args) {
    const a = api();
    if (!a || typeof a[metodo] !== 'function') return { ok: false, error: 'VIERNES todavía está iniciando. Prueba en unos segundos.' };
    try { return (await a[metodo](...args)) || { ok: false, error: 'Sin respuesta.' }; }
    catch (e) { return { ok: false, error: String((e && e.message) || e) }; }
  }

  function sitiosConocidos() {
    return [...new Set(_equipos.map(d => d.sitio).filter(Boolean))].sort((a, b) => a.localeCompare(b, 'es'));
  }

  // ---------- formulario en línea (editar un guardado / agregar uno encontrado) ----------
  function formulario(valores, alGuardar, alCancelar) {
    const f = el('form', 'dom-form');
    f.autocomplete = 'off';
    const lNombre = el('label', null, 'Nombre');
    const iNombre = el('input');
    iNombre.type = 'text'; iNombre.maxLength = 40; iNombre.required = true; iNombre.value = valores.nombre || '';
    iNombre.placeholder = 'p. ej. lámpara de la sala';
    lNombre.appendChild(iNombre);

    const lTipo = el('label', null, 'Tipo');
    const sTipo = el('select', 'hud-select');
    Object.entries(TIPOS).forEach(([k, v]) => {
      const o = el('option', null, v); o.value = k; if (k === (valores.tipo || 'enchufe')) o.selected = true; sTipo.appendChild(o);
    });
    lTipo.appendChild(sTipo);

    const lSitio = el('label', null, 'Sitio');
    const iSitio = el('input');
    iSitio.type = 'text'; iSitio.maxLength = 40; iSitio.value = valores.sitio || ''; iSitio.placeholder = 'sala, cuarto…';
    const dl = el('datalist'); dl.id = 'domSitios' + Math.random().toString(36).slice(2, 8);
    sitiosConocidos().forEach(s => { const o = el('option'); o.value = s; dl.appendChild(o); });
    iSitio.setAttribute('list', dl.id);
    lSitio.appendChild(iSitio); lSitio.appendChild(dl);

    const bot = el('div', 'dom-form-bot');
    const bOk = el('button', 'hud-btn hud-btn-prim', valores.textoOk || 'Guardar'); bOk.type = 'submit';
    const bNo = el('button', 'hud-btn', 'Cancelar'); bNo.type = 'button';
    bNo.addEventListener('click', alCancelar);
    bot.append(bOk, bNo);

    f.append(lNombre, lTipo, lSitio, bot);
    f.addEventListener('submit', async ev => {
      ev.preventDefault();
      const nombre = iNombre.value.trim();
      if (!nombre) { iNombre.focus(); return; }
      bOk.disabled = true;
      await alGuardar({ nombre, tipo: sTipo.value, sitio: iSitio.value.trim() });
      bOk.disabled = false;
    });
    setTimeout(() => iNombre.focus(), 0);
    return f;
  }

  // ---------- tarjeta de un equipo guardado ----------
  function tarjeta(d) {
    const on = d.encendido === true;
    const c = el('div', 'dom-eq' + (on ? ' on' : '') + (d.en_linea ? '' : ' fuera'));
    c.dataset.did = d.did;

    const ico = el('div', 'dom-eq-ico'); ico.innerHTML = ICONOS[d.tipo] || ICONOS.otro;

    const info = el('div', 'dom-eq-info');
    info.appendChild(el('div', 'dom-eq-nombre', d.nombre || '(sin nombre)'));
    const meta = el('div', 'dom-eq-meta');
    meta.appendChild(el('span', 'hud-tag t-info', TIPOS[d.tipo] || d.tipo || 'Enchufe'));
    if (d.sitio) meta.appendChild(el('span', 'hud-tag t-muda', d.sitio));
    const punto = el('span', 'dom-punto' + (d.en_linea ? ' vivo' : ''));
    punto.title = d.en_linea ? 'En línea' : 'No responde';
    meta.appendChild(punto);
    meta.appendChild(el('span', null, d.en_linea ? (on ? 'Encendido' : 'Apagado') : 'Sin conexión'));
    meta.appendChild(el('code', null, d.ip));
    info.appendChild(meta);

    const acc = el('div', 'dom-eq-acc');
    const sw = el('label', 'dom-switch');
    const chk = el('input'); chk.type = 'checkbox'; chk.checked = on; chk.disabled = !d.en_linea;
    chk.setAttribute('aria-label', (on ? 'Apagar ' : 'Encender ') + (d.nombre || 'equipo'));
    sw.append(chk, el('span', 'hud-switch-pista'));
    chk.addEventListener('change', async () => {
      const quiero = chk.checked;
      chk.disabled = true; sw.classList.add('ocupado');
      const r = await llamar('domotica_poner', d.did, quiero);
      sw.classList.remove('ocupado');
      if (r.ok) {
        d.encendido = quiero;
        aviso(`${d.nombre}: ${quiero ? 'encendido' : 'apagado'}.`, 'ok');
        c.replaceWith(tarjeta(d));
      } else {
        chk.checked = !quiero; chk.disabled = false;
        aviso(`No pude cambiar «${d.nombre}»: ${r.error || 'no responde'}.`, 'error');
      }
    });

    const bEd = el('button', 'hud-btn-ico'); bEd.type = 'button'; bEd.innerHTML = ICO_EDITAR;
    bEd.title = 'Editar nombre, tipo y sitio'; bEd.setAttribute('aria-label', 'Editar ' + (d.nombre || 'equipo'));
    bEd.addEventListener('click', () => {
      if (c.querySelector('.dom-form')) return;
      _editando = d.did;
      c.appendChild(formulario(d, async v => {
        const r = await llamar('domotica_editar', d.did, v.nombre, v.tipo, v.sitio);
        if (r.ok) { _editando = null; aviso('Cambios guardados.', 'ok'); cargar(false); }
        else aviso(r.error || 'No pude guardar.', 'error');
      }, () => { _editando = null; c.querySelector('.dom-form')?.remove(); }));
    });

    const bDel = el('button', 'hud-btn-ico peligro'); bDel.type = 'button'; bDel.innerHTML = ICO_BORRAR;
    bDel.title = 'Quitar de VIERNES'; bDel.setAttribute('aria-label', 'Eliminar ' + (d.nombre || 'equipo'));
    bDel.addEventListener('click', () => {
      const borrar = async () => {
        const r = await llamar('domotica_borrar', d.did);
        if (r.ok) { aviso(`«${d.nombre}» eliminado de VIERNES.`, 'ok'); cargar(false); }
        else aviso(r.error || 'No pude eliminarlo.', 'error');
      };
      const msg = `VIERNES dejará de controlar «${d.nombre}». El equipo sigue en la app CozyLife y puedes volver a agregarlo.`;
      if (typeof window._mostrarConfirmacion === 'function') window._mostrarConfirmacion('¿Eliminar equipo?', msg, borrar);
      else if (window.confirm(msg)) borrar();
    });

    acc.append(sw, bEd, bDel);
    c.append(ico, info, acc);
    return c;
  }

  function pintarLista() {
    const cont = $('domLista');
    if (!cont) return;
    cont.replaceChildren();
    $('domTotal').textContent = _equipos.length ? `(${_equipos.length})` : '';
    if (!_equipos.length) {
      const v = el('div', 'hud-vacio');
      v.innerHTML = ICONOS.enchufe;
      v.appendChild(el('p', null, 'Aún no hay equipos. Pulsa «Buscar en la red» o agrega uno por su IP.'));
      cont.appendChild(v);
      return;
    }
    // Agrupados por sitio (los que no tienen sitio, al final) y por nombre.
    const orden = [..._equipos].sort((a, b) => (!a.sitio - !b.sitio)
      || (a.sitio || '').localeCompare(b.sitio || '', 'es')
      || (a.nombre || '').localeCompare(b.nombre || '', 'es'));
    orden.forEach(d => cont.appendChild(tarjeta(d)));
  }

  async function cargar(conSpinner = true) {
    if (_cargando || _editando) return;
    _cargando = true;
    const btn = $('domRefrescar');
    btn && btn.classList.add('girando');
    if (conSpinner && !_equipos.length) $('domLista').innerHTML = '<div class="hud-cargando"><i></i>Consultando equipos…</div>';
    const r = await llamar('domotica_listar');
    btn && btn.classList.remove('girando');
    _cargando = false;
    if (!r.ok) {
      $('domLista').replaceChildren(el('div', 'hud-vacio', r.error || 'No pude leer los equipos.'));
      return;
    }
    if (r.tipos) TIPOS = r.tipos;
    _equipos = r.dispositivos || [];
    const vivos = _equipos.filter(d => d.en_linea).length;
    $('domSub').textContent = _equipos.length
      ? `${vivos} de ${_equipos.length} en línea · ${_equipos.filter(d => d.encendido).length} encendidos`
      : 'Equipos CozyLife en tu red local';
    pintarLista();
  }

  // ---------- búsqueda en la red ----------
  function pintarEncontrados(lista) {
    const zona = $('domEncontradosZona');
    const cont = $('domEncontrados');
    cont.replaceChildren();
    zona.hidden = false;
    if (!lista.length) {
      cont.appendChild(el('div', 'hud-vacio', 'No encontré equipos CozyLife. Revisa que estén enchufados, configurados en la app CozyLife y en la misma red WiFi que este PC. También puedes agregarlos por IP.'));
      return;
    }
    lista.forEach(e => {
      const c = el('div', 'dom-eq');
      const ico = el('div', 'dom-eq-ico'); ico.innerHTML = ICONOS.enchufe;
      const info = el('div', 'dom-eq-info');
      info.appendChild(el('div', 'dom-eq-nombre', e.guardado ? e.nombre : 'Equipo CozyLife nuevo'));
      const meta = el('div', 'dom-eq-meta');
      meta.appendChild(el('code', null, e.ip));
      if (e.mac) meta.appendChild(el('code', null, e.mac.replace(/(..)(?!$)/g, '$1:')));
      if (e.pid) meta.appendChild(el('span', 'hud-tag t-muda', 'Modelo ' + e.pid));
      info.appendChild(meta);
      const acc = el('div', 'dom-eq-acc');
      if (e.guardado) {
        acc.appendChild(el('span', 'hud-tag t-verde', 'Ya agregado'));
      } else {
        const b = el('button', 'hud-btn hud-btn-prim', 'Agregar'); b.type = 'button';
        b.addEventListener('click', () => {
          if (c.querySelector('.dom-form')) return;
          b.hidden = true;
          c.appendChild(formulario({ nombre: '', tipo: 'enchufe', sitio: '', textoOk: 'Agregar' }, async v => {
            const r = await llamar('domotica_agregar', e.did, '', v.nombre, v.tipo, v.sitio);
            if (r.ok) {
              aviso(`«${r.dispositivo.nombre}» agregado. Ya puedes pedírselo a VIERNES por voz.`, 'ok');
              e.guardado = true; e.nombre = r.dispositivo.nombre;
              pintarEncontrados(lista); cargar(false);
            } else aviso(r.error || 'No pude agregarlo.', 'error');
          }, () => { c.querySelector('.dom-form')?.remove(); b.hidden = false; }));
        });
        acc.appendChild(b);
      }
      c.append(ico, info, acc);
      cont.appendChild(c);
    });
  }

  async function buscar() {
    const b = $('domBuscar');
    b.disabled = true; b.classList.add('girando');
    b.querySelector('span').textContent = 'Buscando…';
    aviso('Buscando equipos CozyLife en la red…');
    const r = await llamar('domotica_buscar');
    b.disabled = false; b.classList.remove('girando');
    b.querySelector('span').textContent = 'Buscar en la red';
    if (!r.ok) { aviso(r.error || 'La búsqueda falló.', 'error'); return; }
    const lista = r.encontrados || [];
    const nuevos = lista.filter(e => !e.guardado).length;
    aviso(lista.length ? `Encontré ${lista.length} equipo(s)${nuevos ? `, ${nuevos} sin agregar` : ''}.` : '', lista.length ? 'ok' : '');
    pintarEncontrados(lista);
  }

  async function agregarIp(ev) {
    ev.preventDefault();
    const inp = $('domIp');
    const ip = inp.value.trim();
    if (!/^\d{1,3}(\.\d{1,3}){3}$/.test(ip)) { aviso('Escribe una IP válida, p. ej. 192.168.1.3.', 'error'); inp.focus(); return; }
    const b = $('domAgregarIp');
    b.disabled = true;
    aviso(`Preguntando a ${ip}…`);
    const r = await llamar('domotica_agregar', '', ip, '', 'enchufe', '');
    b.disabled = false;
    if (r.ok) { inp.value = ''; aviso(`«${r.dispositivo.nombre}» agregado. Puedes editarle el nombre y el sitio.`, 'ok'); cargar(false); }
    else aviso(r.error || 'No pude agregarlo.', 'error');
  }

  function enganchar() {
    const btn = $('btnDomoticaSidebar');
    const ov = $('domoticaOverlay');
    if (!btn || !ov) return;
    btn.addEventListener('click', () => {
      ov.classList.remove('hidden');
      aviso('');
      _editando = null;
      cargar(true);
    });
    $('domBuscar').addEventListener('click', buscar);
    $('domRefrescar').addEventListener('click', () => { _editando = null; cargar(false); });
    $('domFormIp').addEventListener('submit', agregarIp);
    // VIERNES cambió algo por voz (motor/nucleo.py → _domotica_cambio): repintar si el panel está abierto.
    let t = null;
    window.domoticaRefrescar = () => {
      if (ov.classList.contains('hidden')) return;
      clearTimeout(t); t = setTimeout(() => cargar(false), 250);
    };
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', enganchar);
  else enganchar();
})();
