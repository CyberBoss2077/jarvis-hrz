// ============================================================
//  Configuración: inicio y buscador, Apariencia, Agentes y el
//  popover «Uso». Solo ventana principal.
// ============================================================
document.addEventListener('DOMContentLoaded', function () {
  'use strict';
  var DS = window.ViernesDS;
  var $ = function (id) { return document.getElementById(id); };
  var api = function () { return window.pywebview && window.pywebview.api; };
  var aviso = function (m, t) { if (window.mostrarToast) window.mostrarToast(m, t || 'error'); };
  function el(tag, clase, texto) {
    var e = document.createElement(tag);
    if (clase) e.className = clase;
    if (texto !== undefined) e.textContent = texto;
    return e;
  }
  /** Llama al puente y avisa si falla. Devuelve null en ese caso. */
  async function llamar(metodo) {
    var a = api();
    if (!a || !a[metodo]) return null;
    try {
      var r = await a[metodo].apply(a, Array.prototype.slice.call(arguments, 1));
      if (r && r.ok === false) { aviso(r.error || 'No se pudo completar.'); return null; }
      return r;
    } catch (e) { aviso(e.message); return null; }
  }

  // ---------------- Apariencia ----------------
  var prefs = { tema: 'grafito', fuente: 'sistema', texto: 'normal', fondo: 'liso', velo: 55, desenfoque: 0, colores: {} };

  var GRUPOS = [
    ['Principales', [['fondo', 'Fondo'], ['islas', 'Islas y barras'], ['texto', 'Texto principal']]],
    ['Secundarios', [['tarjetas', 'Tarjetas'], ['menus', 'Menús'], ['bordes', 'Bordes'], ['texto2', 'Texto secundario']]],
    ['Estados', [['ok', 'En curso y éxito'], ['aviso', 'Espera y advertencias'], ['error', 'Errores']]]
  ];

  function pintarControles() {
    var c = DS.colores(prefs), mio = prefs.colores[prefs.tema] || {};
    document.querySelectorAll('.ap-tema').forEach(function (b) {
      b.setAttribute('aria-checked', String(b.dataset.tema === prefs.tema));
    });
    document.querySelectorAll('.ap-fuente').forEach(function (b) {
      b.setAttribute('aria-checked', String(b.dataset.fuente === prefs.fuente));
    });
    document.querySelectorAll('[data-ds-pref] button').forEach(function (b) {
      b.setAttribute('aria-checked', String(b.dataset.valor === prefs[b.parentNode.dataset.dsPref]));
    });
    document.querySelectorAll('.ap-color[data-clave]').forEach(function (fila) {
      var k = fila.dataset.clave;
      fila.querySelector('input[type=color]').value = c[k];
      var hex = fila.querySelector('input[type=text]');
      if (document.activeElement !== hex) hex.value = c[k];
      fila.querySelector('button').disabled = !mio[k];
    });
    $('apRestaurarTodo').disabled = !Object.keys(mio).length;
    $('apPersonalizado').hidden = !Object.keys(mio).length;
    ['velo', 'desenfoque'].forEach(function (k) {
      $('ap_' + k).value = prefs[k];
      $('ap_' + k + '_v').textContent = prefs[k] + (k === 'velo' ? '%' : ' px');
    });
  }

  function mostrar() { DS.aplicar(prefs); pintarControles(); }

  async function guardar(cambios) {
    var antes = JSON.parse(JSON.stringify(prefs));
    Object.assign(prefs, cambios);
    mostrar();
    if (!api()) return;
    if (!(await llamar('save_ui_prefs', cambios))) { prefs = antes; mostrar(); }
  }

  function ponerColor(clave, valor, persistir) {
    var colores = JSON.parse(JSON.stringify(prefs.colores));
    var mapa = colores[prefs.tema] || (colores[prefs.tema] = {});
    if (valor) mapa[clave] = valor.toLowerCase(); else delete mapa[clave];
    if (!Object.keys(mapa).length) delete colores[prefs.tema];
    if (persistir) return guardar({ colores: colores });
    DS.aplicar(Object.assign({}, prefs, { colores: colores }));   // vista previa mientras se arrastra
  }

  function construirApariencia() {
    var temas = $('apTemas');
    Object.keys(DS.TEMAS).forEach(function (k) {
      var t = DS.TEMAS[k], b = el('button', 'ap-tema');
      b.type = 'button'; b.dataset.tema = k; b.setAttribute('role', 'radio');
      var m = el('span', 'ap-mini');
      m.style.background = t.c.fondo;
      m.innerHTML = '<i></i><i></i><i></i>';
      var barras = m.querySelectorAll('i');
      barras[0].style.background = t.c.texto2; barras[1].style.background = t.c.tarjetas; barras[2].style.background = t.c.islas;
      b.append(m, el('span', '', t.nombre));
      b.addEventListener('click', function () { guardar({ tema: k }); });
      temas.appendChild(b);
    });

    var fuentes = $('apFuentes');
    Object.keys(DS.FUENTES).forEach(function (k) {
      var f = DS.FUENTES[k], b = el('button', 'ap-fuente');
      b.type = 'button'; b.dataset.fuente = k; b.setAttribute('role', 'radio');
      var aa = el('strong', '', 'Aa');
      aa.style.fontFamily = f.chat || f.pila;
      b.append(aa, el('span', '', f.nombre));
      b.addEventListener('click', function () { guardar({ fuente: k }); });
      fuentes.appendChild(b);
    });

    var cont = $('apColores');
    GRUPOS.forEach(function (g) {
      var caja = el('fieldset', 'ap-grupo');
      caja.appendChild(el('legend', '', g[0]));
      g[1].forEach(function (par) {
        var fila = el('div', 'ap-color');
        fila.dataset.clave = par[0];
        var pick = el('input'), hex = el('input'), rest = el('button', 'ap-btn', 'Restaurar');
        pick.type = 'color'; pick.setAttribute('aria-label', par[1] + ': selector');
        hex.type = 'text'; hex.maxLength = 7; hex.spellcheck = false; hex.setAttribute('aria-label', par[1] + ': código hex');
        rest.type = 'button';
        pick.addEventListener('input', function () { hex.value = pick.value; ponerColor(par[0], pick.value, false); });
        pick.addEventListener('change', function () { ponerColor(par[0], pick.value, true); });
        hex.addEventListener('change', function () {
          var v = hex.value.trim();
          if (v[0] !== '#') v = '#' + v;
          if (/^#[0-9a-f]{6}$/i.test(v)) ponerColor(par[0], v, true);
          else { aviso('Usa un color como #1a2b3c.'); hex.value = DS.colores(prefs)[par[0]]; }
        });
        rest.addEventListener('click', function () { ponerColor(par[0], '', true); });
        fila.append(el('span', '', par[1]), pick, hex, rest);
        caja.appendChild(fila);
      });
      cont.appendChild(caja);
    });
    $('apRestaurarTodo').addEventListener('click', function () {
      var colores = Object.assign({}, prefs.colores);
      delete colores[prefs.tema];
      guardar({ colores: colores });
    });

    document.querySelectorAll('[data-ds-pref]').forEach(function (grupo) {
      grupo.addEventListener('click', function (e) {
        var b = e.target.closest('button[data-valor]');
        if (!b) return;
        var cambio = {}; cambio[grupo.dataset.dsPref] = b.dataset.valor;
        guardar(cambio);
        if (b.dataset.valor === 'imagen' && $('apQuitarImg').hidden) $('apArchivo').click();
      });
    });
    ['velo', 'desenfoque'].forEach(function (k) {
      var r = $('ap_' + k);
      r.addEventListener('input', function () {
        var p = Object.assign({}, prefs); p[k] = +r.value;
        DS.aplicar(p);
        $('ap_' + k + '_v').textContent = r.value + (k === 'velo' ? '%' : ' px');
      });
      r.addEventListener('change', function () { var c = {}; c[k] = +r.value; guardar(c); });
    });

    $('apElegirImg').addEventListener('click', function () { $('apArchivo').click(); });
    $('apArchivo').addEventListener('change', async function () {
      var archivo = this.files[0];
      this.value = '';
      if (!archivo) return;
      try {
        // Se reduce a 1920 px y se recodifica: pesa poco y descarta lo que no sea imagen.
        var bmp = await createImageBitmap(archivo);
        var k = Math.min(1, 1920 / Math.max(bmp.width, bmp.height));
        var lienzo = el('canvas');
        lienzo.width = Math.round(bmp.width * k); lienzo.height = Math.round(bmp.height * k);
        lienzo.getContext('2d').drawImage(bmp, 0, 0, lienzo.width, lienzo.height);
        var url = lienzo.toDataURL('image/jpeg', 0.85);
        if (api() && !(await llamar('save_fondo_imagen', url))) return;
        DS.aplicar(null, url);
        $('apQuitarImg').hidden = false;
        guardar({ fondo: 'imagen' });
      } catch (e) { aviso('No pude abrir esa imagen.'); }
    });
    $('apQuitarImg').addEventListener('click', async function () {
      if (api() && !(await llamar('save_fondo_imagen', ''))) return;
      DS.aplicar(null, '');
      this.hidden = true;
      guardar({ fondo: 'liso' });
    });

    document.querySelectorAll('.ap-tabs button').forEach(function (b) {
      b.addEventListener('click', function () {
        document.querySelectorAll('.ap-tabs button').forEach(function (x) { x.setAttribute('aria-selected', String(x === b)); });
        document.querySelectorAll('[data-ap-panel]').forEach(function (p) { p.hidden = p.dataset.apPanel !== b.dataset.tab; });
      });
    });

    // Acento libre: comparte guardado con la paleta de colores de la esfera.
    var pick = $('apAcento'), hex = $('apAcentoHex');
    pick.addEventListener('input', function () { hex.value = pick.value; window.aplicarTemaEsfera(pick.value); });
    pick.addEventListener('change', function () { window.elegirAcento(pick.value); });
    hex.addEventListener('change', function () {
      var v = hex.value.trim();
      if (v[0] !== '#') v = '#' + v;
      if (/^#[0-9a-f]{6}$/i.test(v)) window.elegirAcento(v.toLowerCase());
      else aviso('Usa un color como #1a2b3c.');
    });

    $('apVolver').addEventListener('click', async function () {
      if (!(await llamar('volver_look'))) return;
      await cargar();
      if (window.recargarAcento) window.recargarAcento();
      aviso('Listo, volvió tu look anterior.', 'success');
    });
  }

  async function cargar() {
    var r = await llamar('get_ui_prefs');
    var img = await llamar('get_fondo_imagen');
    if (r && r.prefs) prefs = r.prefs;
    var url = (img && img.imagen) || '';
    $('apQuitarImg').hidden = !url;
    DS.aplicar(prefs, url);
    pintarControles();
  }

  construirApariencia();
  pintarControles();
  if (window.pywebview) cargar(); else window.addEventListener('pywebviewready', cargar);

  // ---------------- Inicio y buscador ----------------
  var menu = $('cfgMenu'), buscar = $('cfgBuscar'), inicio = $('cfgInicio');
  var norm = function (t) { return t.toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, ''); };

  function pintarInicio() {
    var q = norm(buscar.value.trim()), hay = false, grupo = null, lista = null;
    inicio.textContent = '';
    menu.querySelectorAll('.cfg-menu-titulo, .cfg-menu-item').forEach(function (n) {
      if (n.classList.contains('cfg-menu-titulo')) { grupo = n.textContent; lista = null; return; }
      var sec = n.dataset.seccion;
      if (sec === 'inicio') return;
      var panel = document.querySelector('.cfg-seccion[data-seccion="' + sec + '"]');
      var coincide = !q || norm(n.textContent + ' ' + n.dataset.desc + ' ' + panel.textContent).indexOf(q) >= 0;
      n.classList.toggle('sin-coincidencia', !coincide);
      if (!coincide || n.style.display === 'none') return;   // oculta por el plan
      hay = true;
      if (!lista) {
        lista = el('div', 'ini-grupo');
        lista.appendChild(el('h4', '', grupo));
        inicio.appendChild(lista);
      }
      var b = el('button', 'ini-item');
      b.type = 'button';
      var ico = el('span', 'ini-ico');
      ico.appendChild(n.querySelector('svg').cloneNode(true));
      var txt = el('span', 'ini-txt');
      txt.append(el('strong', '', n.querySelector('span').textContent), el('small', '', n.dataset.desc));
      b.append(ico, txt);
      b.addEventListener('click', function () { n.click(); });
      lista.appendChild(b);
    });
    if (!hay) inicio.appendChild(el('p', 'ini-vacio', 'Ninguna sección coincide.'));
  }

  buscar.addEventListener('input', function () {
    window._mostrarSeccionConfig('inicio');
    pintarInicio();
  });
  buscar.addEventListener('keydown', function (e) {
    if (e.key === 'Enter') { var b = inicio.querySelector('.ini-item'); if (b) b.click(); }
    if (e.key === 'Escape' && buscar.value) { e.stopPropagation(); buscar.value = ''; pintarInicio(); }
  });

  // La navegación vive en interfaz.html: aquí solo se reacciona a la sección visible.
  document.addEventListener('cfg:seccion', function (e) {
    if (e.detail === 'agentes') pintarPlanes($('agUso'));
    menu.parentNode.classList.toggle('en-inicio', e.detail === 'inicio');
    if (e.detail === 'inicio') pintarInicio();
    if (e.detail === 'apariencia') {
      DS.cargarGoogle(Object.keys(DS.FUENTES).map(function (k) { return DS.FUENTES[k].google; }).filter(Boolean));
      // Una sola foto por apertura de Configuración.
      if (!window._lookRecordado) { window._lookRecordado = true; llamar('recordar_look'); }
    }
    if (e.detail === 'agentes') cargarAgentes(false);
  });
  document.addEventListener('cfg:abrir', function () { buscar.value = ''; window._lookRecordado = false; pintarInicio(); });

  // ---------------- Agentes ----------------
  var ESTADOS = { listo: 'Listo', instalado: 'Instalado', falta: 'No instalado' };

  async function cargarAgentes(forzar) {
    var cont = $('agLista');
    cont.textContent = 'Buscando en tu PC...';
    var r = await llamar('get_agentes', forzar);
    cont.textContent = '';
    if (!r) { cont.textContent = 'No pude revisar los agentes.'; return; }
    r.lista.forEach(function (a) {
      var fila = el('div', 'fila-limpia');
      var txt = el('div', 'fila-txt');
      txt.append(el('strong', '', a.nombre), el('small', '', a.desc + (a.version ? ' · ' + a.version : '')));
      var estado = el('span', 'pill pill-' + a.estado, ESTADOS[a.estado]);
      fila.append(txt, estado);
      if (a.estado === 'falta') {
        var b = el('button', 'ap-btn', 'Instalar');
        b.type = 'button';
        b.addEventListener('click', function () {
          $('agNombre').textContent = a.nombre;
          $('agComando').textContent = a.comando;
          $('agDialogo').dataset.id = a.id;
          $('agDialogo').returnValue = '';
          $('agDialogo').showModal();
        });
        fila.appendChild(b);
      }
      if (a.sesion) {
        var s = el('button', 'ap-btn', 'Iniciar sesión');
        s.type = 'button';
        s.addEventListener('click', async function () {
          if (await llamar('iniciar_sesion_agente', a.id)) aviso('Se abrió una terminal para iniciar sesión.', 'success');
        });
        fila.appendChild(s);
      }
      cont.appendChild(fila);
    });
  }
  $('agRevisar').addEventListener('click', function () { cargarAgentes(true); });
  $('agDialogo').addEventListener('close', async function () {
    if (this.returnValue !== 'ok') return;
    if (await llamar('instalar_agente', this.dataset.id)) {
      aviso('Se abrió una terminal. Al terminar pulsa «Volver a revisar» (si no aparece, reinicia VIERNES).', 'success');
    }
  });

  // ---------------- Conector Spotify ----------------
  var spReloj = 0;

  async function pintarSpotify() {
    clearTimeout(spReloj);
    if ($('spotifyOverlay').classList.contains('hidden')) return;
    var s = await llamar('get_spotify');
    var estado = !s ? 'Estado desconocido.' : !s.abierto ? 'Spotify está cerrado.'
      : s.sonando ? 'Reproduciendo' : s.titulo ? 'En pausa' : 'Abierto, sin nada cargado.';
    $('spEstado').textContent = estado;
    $('spDot').style.background = s && s.sonando ? 'var(--ds-ok)' : s && s.abierto ? 'var(--ds-aviso)' : 'var(--ds-texto-3)';
    $('spTitulo').textContent = (s && s.titulo) || 'Sin canción';
    $('spArtista').textContent = (s && s.artista) || '';
    $('spPlay').dataset.sp = s && s.sonando ? 'pause' : 'play';
    var rotulo = s && s.sonando ? 'Pausar' : 'Reproducir';
    $('spPlay').title = rotulo;
    $('spPlay').setAttribute('aria-label', rotulo);
    $('spPlay').querySelector('path').setAttribute('d', s && s.sonando ? 'M7 5h4v14H7zM13 5h4v14h-4z' : 'M8 5v14l11-7z');
    document.querySelectorAll('[data-sp]').forEach(function (b) { b.disabled = !(s && s.sesion); });
    clearTimeout(spReloj);
    spReloj = setTimeout(pintarSpotify, 3000);   // se apaga solo al cerrar la ventana
  }

  $('btnSpotifySidebar').addEventListener('click', function () {
    $('spotifyOverlay').classList.remove('hidden');
    pintarSpotify();
  });
  document.querySelectorAll('[data-sp]').forEach(function (b) {
    b.addEventListener('click', async function () {
      await llamar('spotify_orden', b.dataset.sp);
      pintarSpotify();
    });
  });
  $('spAbrir').addEventListener('click', async function () {
    await llamar('abrir_spotify');
    setTimeout(pintarSpotify, 1500);
  });

  // ---------------- Popover «Uso» ----------------
  var boton = $('btnUso'), pop = $('usoPop');
  var fmt = function (n) { return Number(n || 0).toLocaleString('es-MX'); };

  async function pintarUso() {
    pop.textContent = 'Cargando...';
    var u = await llamar('get_model_usage', 30), a = await llamar('get_actividad');
    pop.textContent = '';
    var planes = el('div');
    pop.appendChild(planes);
    pintarPlanes(planes);
    pop.appendChild(el('h4', '', 'Uso · últimos 30 días'));
    var provs = (u && u.proveedores) || [];
    var max = Math.max.apply(null, provs.map(function (p) { return p.entrada + p.salida; }).concat(1));
    if (!provs.length) pop.appendChild(el('p', 'uso-nota', u ? 'Sin dato: todavía no hay uso registrado.' : 'Sin dato.'));
    provs.forEach(function (p) {
      var fila = el('div', 'uso-fila'), cab = el('div', 'uso-cab'), total = p.entrada + p.salida;
      cab.append(el('strong', '', (u.nombres && u.nombres[p.proveedor]) || p.proveedor), el('span', '', fmt(total) + ' tokens'));
      var barra = el('div', 'uso-barra'), i = el('i');
      i.style.width = (100 * total / max).toFixed(1) + '%';
      barra.appendChild(i);
      fila.append(cab, barra, el('small', '', 'Hoy ' + fmt(p.hoy) + ' · ' + fmt(p.llamadas) + ' llamadas'));
      pop.appendChild(fila);
    });
    if (provs.length) pop.appendChild(el('p', 'uso-nota', 'Las barras comparan proveedores entre sí; no son tu cuota.'));
    if (!a) return;
    pop.appendChild(el('h4', '', 'Conectores'));
    a.conectores.forEach(function (c) {
      var fila = el('div', 'uso-cab');
      fila.append(el('span', '', c.nombre), el('span', '', c.estado));
      pop.appendChild(fila);
    });
    pop.appendChild(el('h4', '', 'En curso'));
    (a.tareas.length ? a.tareas : ['Nada en segundo plano']).forEach(function (t) { pop.appendChild(el('p', 'uso-nota', t)); });
  }

  async function pintarPlanes(cont) {
    cont.appendChild(el('p', 'uso-nota', 'Consultando tus planes...'));
    var r = await llamar('get_planes');
    cont.textContent = '';
    cont.appendChild(el('h4', '', 'Uso restante'));
    var planes = (r && r.planes) || [];
    if (!planes.length) cont.appendChild(el('p', 'uso-nota', 'Sin dato de Claude Code ni Codex en esta PC.'));
    planes.forEach(function (p) {
      var caja = el('div', 'plan');
      p.ventanas.forEach(function (v, n) {
        var poco = v.restante <= 10, barra = el('div', 'uso-barra'), i = el('i');
        i.style.width = v.restante + '%';
        barra.appendChild(i);
        var fila = el('div', 'plan-fila' + (poco ? ' poco' : ''));
        fila.append(el('strong', n ? '' : 'con-ico ico-' + p.nombre.split(' ')[0].toLowerCase(), n ? '' : p.nombre), el('span', '', v.nombre), barra,
          el('b', '', v.restante + '%'), el('small', '', v.reinicia || ''));
        caja.appendChild(fila);
      });
      cont.appendChild(caja);
    });
    // Los de API key no publican cuánto queda: se enseña lo gastado.
    var u = await llamar('get_model_usage', 30);
    ((u && u.proveedores) || []).forEach(function (p) {
      if (p.proveedor === 'claude' || p.proveedor === 'codex') return;
      var fila = el('div', 'plan uso-cab');
      fila.append(el('strong', 'con-ico ico-' + p.proveedor, ((u.nombres && u.nombres[p.proveedor]) || p.proveedor)),
        el('span', '', 'hoy ' + fmt(p.hoy) + ' · 30 días ' + fmt(p.entrada + p.salida) + ' tokens'));
      cont.appendChild(fila);
    });
  }

  // El porcentaje siempre a la vista en el botón de la cabecera.
  async function rotularUso() {
    if (document.hidden) return;
    var r = await llamar('get_planes');
    var partes = ((r && r.planes) || []).map(function (p) {
      var v = p.ventanas[p.ventanas.length - 1];
      return p.nombre.split(' ')[0] + ' ' + v.restante + '%';
    });
    if (partes.length) $('btnUso').textContent = partes.join(' · ');
  }
  window.addEventListener('pywebviewready', rotularUso);
  setTimeout(rotularUso, 4000);
  setInterval(rotularUso, 600000);

  function cerrarUso() { pop.hidden = true; boton.setAttribute('aria-expanded', 'false'); }
  boton.addEventListener('click', function () {
    if (!pop.hidden) return cerrarUso();
    pop.hidden = false;
    boton.setAttribute('aria-expanded', 'true');
    pintarUso();
  });
  document.addEventListener('click', function (e) { if (!pop.hidden && !pop.contains(e.target) && !boton.contains(e.target)) cerrarUso(); });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && !pop.hidden) { cerrarUso(); boton.focus(); } });
});
