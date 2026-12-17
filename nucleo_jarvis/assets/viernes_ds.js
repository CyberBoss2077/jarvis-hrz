// ============================================================
//  Aspecto de VIERNES: temas, colores propios, fuente y fondo.
//  Lo usan la ventana principal y el widget. Se guarda con
//  get_ui_prefs / save_ui_prefs (ui.py, core/apariencia.py).
//  El ACENTO no está aquí: es el de la esfera (temas_esfera.js).
// ============================================================
(function (global) {
  'use strict';

  var CLAVES = ['fondo', 'islas', 'texto', 'tarjetas', 'menus', 'bordes', 'texto2', 'ok', 'aviso', 'error'];
  var OSCURO = ['#3ccf8e', '#f5b83d', '#f0605d'], CLARO = ['#0f7a4d', '#8a5a00', '#bb2525'];
  function t(nombre, base, estados) {
    var c = {};
    base.concat(estados).forEach(function (v, i) { c[CLAVES[i]] = v; });
    return { nombre: nombre, c: c };
  }
  //                       fondo      islas      texto      tarjetas   menús      bordes     texto 2
  var TEMAS = {
    grafito: t('Grafito', ['#0f0f11', '#141416', '#ececef', '#19191c', '#1e1e22', '#26262b', '#a3a3ad'], OSCURO),
    clasico: t('Clásico', ['#000000', '#0a0a0a', '#e8e8e8', '#0e0e0e', '#121212', '#242424', '#8e8e93'], OSCURO),
    frio: t('Oscuro frío', ['#0a0e14', '#10151d', '#e2e8f0', '#151b25', '#19212c', '#263041', '#94a3b8'], OSCURO),
    calido: t('Oscuro cálido', ['#12100e', '#1a1714', '#ede6dd', '#211d19', '#26211c', '#352e27', '#a99e90'], OSCURO),
    dracula: t('Dracula', ['#282a36', '#21222c', '#f8f8f2', '#303241', '#343746', '#44475a', '#b4b8d0'], ['#50fa7b', '#f1fa8c', '#ff6e6e']),
    cyber: t('Cyber wave', ['#070312', '#0e0820', '#e6f7ff', '#150d2b', '#1a1033', '#33225c', '#a897d1'], OSCURO),
    claro: t('Claro suave', ['#f5f3ee', '#ebe8e1', '#24211d', '#fffdf9', '#ffffff', '#d8d3c8', '#5d574e'], CLARO),
    rosa: t('Pink city', ['#fbeef4', '#f6e2ec', '#3a1f2c', '#fff8fb', '#ffffff', '#ebc8d9', '#714c5d'], CLARO)
  };

  var SISTEMA = '"Segoe UI Variable Text", "Segoe UI", system-ui, sans-serif';
  // `google`: familia que se descarga solo si hace falta; si no hay red, cae al resto de la pila.
  var FUENTES = {
    sistema: { nombre: 'Sistema', pila: SISTEMA },
    tecnica: { nombre: 'Técnica', pila: 'Bahnschrift, ' + SISTEMA },
    serif: { nombre: 'Lectura (chat)', pila: SISTEMA, chat: 'Georgia, Cambria, serif' },
    bahnschrift: { nombre: 'Bahnschrift chat', pila: SISTEMA, chat: 'Bahnschrift, ' + SISTEMA },
    georgia: { nombre: 'Georgia', pila: 'Georgia, Cambria, serif' },
    cascadia: { nombre: 'Cascadia', pila: '"Cascadia Code", "Cascadia Mono", Consolas, monospace' },
    inter: { nombre: 'Inter', google: 'Inter' },
    plex: { nombre: 'IBM Plex Sans', google: 'IBM Plex Sans' },
    noto: { nombre: 'Noto Sans', google: 'Noto Sans' },
    jetbrains: { nombre: 'JetBrains Mono', google: 'JetBrains Mono' },
    nunito: { nombre: 'Nunito', google: 'Nunito' },
    lora: { nombre: 'Lora', google: 'Lora' }
  };
  Object.keys(FUENTES).forEach(function (k) {
    var f = FUENTES[k];
    if (f.google) f.pila = '"' + f.google + '", ' + SISTEMA;
  });
  var TAMANOS = { chico: '13px', normal: '14px', grande: '15.5px', enorme: '17px' };

  var html = document.documentElement;
  var actual = { tema: 'grafito', fuente: 'sistema', texto: 'normal', fondo: 'liso', velo: 55, desenfoque: 0, colores: {} };
  var imagen = '';

  function rgb(h) { return [1, 3, 5].map(function (i) { return parseInt(h.slice(i, i + 2), 16); }); }
  function mezcla(a, b, n) {
    var x = rgb(a), y = rgb(b);
    return '#' + x.map(function (v, i) { return ('0' + Math.round(v + (y[i] - v) * n).toString(16)).slice(-2); }).join('');
  }
  function esClaro(h) { var c = rgb(h); return 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2] > 140; }

  /** Colores efectivos: los del tema con lo que el usuario haya cambiado encima. */
  function colores(prefs) {
    var base = (TEMAS[prefs.tema] || TEMAS.grafito).c, mio = (prefs.colores || {})[prefs.tema] || {}, c = {};
    CLAVES.forEach(function (k) { c[k] = mio[k] || base[k]; });
    return c;
  }

  function cargarGoogle(familias) {
    familias.forEach(function (f) {
      var id = 'gf-' + f.replace(/ /g, '-');
      if (document.getElementById(id)) return;
      var l = document.createElement('link');
      l.id = id; l.rel = 'stylesheet';
      l.href = 'https://fonts.googleapis.com/css2?family=' + f.replace(/ /g, '+') + ':wght@400;600&display=swap';
      document.head.appendChild(l);
    });
  }

  function aplicar(prefs, img) {
    if (prefs) actual = prefs;
    if (img !== undefined) imagen = img;
    var p = actual, c = colores(p), claro = esClaro(c.fondo), f = FUENTES[p.fuente] || FUENTES.sistema;
    var vars = {
      '--ds-bg': c.fondo, '--ds-s1': c.islas, '--ds-s2': c.tarjetas, '--ds-menu': c.menus,
      '--ds-s3': mezcla(c.tarjetas, c.texto, 0.07), '--ds-s4': mezcla(c.tarjetas, c.texto, 0.13),
      '--ds-borde': c.bordes, '--ds-borde-2': mezcla(c.bordes, c.texto, 0.12),
      '--ds-texto': c.texto, '--ds-texto-2': c.texto2, '--ds-texto-3': mezcla(c.texto2, c.fondo, 0.18),
      '--ds-ok': c.ok, '--ds-aviso': c.aviso, '--ds-error': c.error,
      // Las reglas heredadas pintan velos con blanco translúcido: en claro se vuelven tinta negra.
      '--tinta': claro ? '0,0,0' : '255,255,255',
      '--fondo-rgb': rgb(c.islas).join(','),
      '--ds-mezcla': claro ? '65%' : '0%',
      '--ds-font': f.pila, '--ds-font-chat': f.chat || f.pila,
      '--ds-chat-size': TAMANOS[p.texto] || TAMANOS.normal,
      '--ds-fondo-img': imagen ? 'url("' + imagen + '")' : 'none',
      '--ds-velo': p.velo + '%', '--ds-blur': p.desenfoque + 'px'
    };
    Object.keys(vars).forEach(function (k) { html.style.setProperty(k, vars[k]); });
    html.classList.add('ds');
    html.classList.toggle('ds-claro', claro);
    html.dataset.dsTema = p.tema;
    html.dataset.dsFuente = p.fuente;
    html.dataset.dsFondo = p.fondo === 'imagen' && !imagen ? 'liso' : p.fondo;
    if (f.google) cargarGoogle([f.google]);
  }

  global.ViernesDS = {
    TEMAS: TEMAS, FUENTES: FUENTES, CLAVES: CLAVES,
    colores: colores, aplicar: aplicar, cargarGoogle: cargarGoogle
  };
  aplicar();
})(window);
