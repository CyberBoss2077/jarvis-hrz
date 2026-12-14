// ============ Paneles de Clima y Sismos (estética HUD, ver clima_sismos.css) ============
// Datos: pywebview.api.clima_get / clima_recalcular_ubicacion (actions/clima_panel.py)
//        pywebview.api.sismos_get / sismos_config_set / sismos_probar /
//        sismos_vigilancia_get / sismos_vigilancia_set (actions/sismos_panel.py)
// El backend llama a window.sismoAlerta(d) y window.recargarSismos() cuando el
// vigilante de fondo detecta un sismo.

(function () {
  'use strict';

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    })[c]);
  }
  function api() { return (window.pywebview && window.pywebview.api) || null; }
  function toast(msg, tipo, titulo) { if (window.mostrarToast) window.mostrarToast(msg, tipo, titulo); }

  const ICO = {
    recargar: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 0 1 9-9 9 9 0 0 1 6.7 3H21"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9 9 0 0 1-6.7-3H3"/><path d="M3 21v-5h5"/></svg>',
    pin: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 10c0 6-8 12-8 12s-8-6-8-12a8 8 0 0 1 16 0z"/><circle cx="12" cy="10" r="3"/></svg>',
    consejo: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18h6"/><path d="M10 22h4"/><path d="M12 2a7 7 0 0 0-4 12.7V17h8v-2.3A7 7 0 0 0 12 2z"/></svg>',
    gota: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2.7s-6 6.4-6 11a6 6 0 0 0 12 0c0-4.6-6-11-6-11z"/></svg>',
    viento: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9.6 4.6A2 2 0 1 1 11 8H2"/><path d="M12.6 19.4A2 2 0 1 0 14 16H2"/><path d="M17.5 8a2.5 2.5 0 1 1 2 4H2"/></svg>',
    sol: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>',
    lluvia: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 16.6A5 5 0 0 0 18 7h-1.3A8 8 0 1 0 4 15.3"/><path d="M8 19v2M8 13v2M16 19v2M16 13v2M12 21v2M12 15v2"/></svg>',
    presion: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="m12 12 4-4"/><path d="M12 6v1M6 12h1M17 12h1"/></svg>',
    ojo: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>',
    altavoz: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M11 5 6 9H2v6h4l5 4V5z"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/><path d="M19 5a9 9 0 0 1 0 14"/></svg>',
    cerrar: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M18 6 6 18M6 6l12 12"/></svg>',
    onda: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12h3l2-6 3 12 3-9 2 5 2-2h5"/></svg>',
  };

  // =====================================================================
  //  CLIMA
  // =====================================================================

  // Iconos SVG animados según el tipo de clima.
  function iconoClima(anim, esDia, size) {
    const s = size || 84;
    const sol = '<circle class="wx-sol" cx="32" cy="32" r="12" fill="#fbbf24"/>' +
      '<g class="wx-sol" stroke="#fbbf24" stroke-width="2.5" stroke-linecap="round">' +
      '<line x1="32" y1="6" x2="32" y2="14"/><line x1="32" y1="50" x2="32" y2="58"/>' +
      '<line x1="6" y1="32" x2="14" y2="32"/><line x1="50" y1="32" x2="58" y2="32"/>' +
      '<line x1="13" y1="13" x2="19" y2="19"/><line x1="45" y1="45" x2="51" y2="51"/>' +
      '<line x1="13" y1="51" x2="19" y2="45"/><line x1="45" y1="19" x2="51" y2="13"/></g>';
    const luna = '<path class="wx-nube" d="M40 32a14 14 0 1 1-14-16 11 11 0 0 0 14 16z" fill="#e2e8f0"/>';
    const nube = '<path class="wx-nube" d="M20 44h26a11 11 0 0 0 1-22 15 15 0 0 0-28 5 9 9 0 0 0 1 17z" fill="#cbd5e1"/>';
    const nubeGris = '<path class="wx-nube" d="M20 44h26a11 11 0 0 0 1-22 15 15 0 0 0-28 5 9 9 0 0 0 1 17z" fill="#94a3b8"/>';
    const gotas = '<g stroke="#667085" stroke-width="3" stroke-linecap="round">' +
      '<line class="wx-gota" x1="22" y1="50" x2="20" y2="58"/>' +
      '<line class="wx-gota g2" x1="32" y1="50" x2="30" y2="58"/>' +
      '<line class="wx-gota g3" x1="42" y1="50" x2="40" y2="58"/></g>';
    const rayo = '<polygon class="wx-rayo" points="32,48 26,58 31,58 28,64 38,52 33,52 36,48" fill="#fbbf24"/>';
    const copos = '<g fill="#e2e8f0"><circle class="wx-copo" cx="22" cy="54" r="2.5"/>' +
      '<circle class="wx-copo c2" cx="32" cy="54" r="2.5"/><circle class="wx-copo c3" cx="42" cy="54" r="2.5"/></g>';
    let inner;
    switch (anim) {
      case 'soleado': inner = esDia ? sol : luna; break;
      case 'nube-sol': inner = (esDia ? sol.replace(/cx="32" cy="32" r="12"/, 'cx="24" cy="24" r="9"') : luna) + nube; break;
      case 'nublado': inner = nubeGris; break;
      case 'lluvia': inner = nube + gotas; break;
      case 'lluvia-fuerte': inner = nubeGris + gotas; break;
      case 'tormenta': inner = nubeGris + rayo; break;
      case 'nieve': inner = nube + copos; break;
      case 'niebla': inner = nubeGris + '<g stroke="#cbd5e1" stroke-width="2.5" stroke-linecap="round" class="wx-nube"><line x1="16" y1="50" x2="44" y2="50"/><line x1="20" y1="56" x2="48" y2="56"/></g>'; break;
      default: inner = nube;
    }
    return '<svg viewBox="0 0 64 64" width="' + s + '" height="' + s + '" aria-hidden="true">' + inner + '</svg>';
  }

  function minutos(hhmm) {
    const m = /^(\d{1,2}):(\d{2})/.exec(String(hhmm || ''));
    return m ? (parseInt(m[1], 10) * 60 + parseInt(m[2], 10)) : null;
  }

  // Arco del sol entre amanecer y atardecer, con la posición actual.
  function arcoSol(amanecer, atardecer, horaLocal) {
    const a = minutos(amanecer), b = minutos(atardecer);
    let n = minutos(horaLocal);
    if (n == null) { const d = new Date(); n = d.getHours() * 60 + d.getMinutes(); }
    let p = (a != null && b != null && b > a) ? (n - a) / (b - a) : null;
    const W = 200, H = 64, cx = W / 2, r = 84, base = 60, ctrl = base - 2 * (H - 10);
    let punto = '';
    if (p != null) {
      // Punto sobre la misma curva cuadrática que dibuja el arco.
      const t = Math.max(0, Math.min(1, p)), u = 1 - t;
      const x = u * u * (cx - r) + 2 * u * t * cx + t * t * (cx + r);
      const y = u * u * base + 2 * u * t * ctrl + t * t * base;
      const visible = p >= 0 && p <= 1;
      punto = '<circle cx="' + x.toFixed(1) + '" cy="' + y.toFixed(1) + '" r="5" class="cl-sol-punto' + (visible ? '' : ' noche') + '"/>';
    }
    const arco = 'M ' + (cx - r) + ' ' + base + ' Q ' + cx + ' ' + ctrl + ' ' + (cx + r) + ' ' + base;
    return '<svg class="cl-sol-arco" viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="xMidYMid meet" aria-hidden="true">' +
      '<line x1="4" y1="' + base + '" x2="' + (W - 4) + '" y2="' + base + '" class="cl-sol-horizonte"/>' +
      '<path d="' + arco + '" class="cl-sol-ruta"/>' + punto + '</svg>';
  }

  function metricaClima(ico, label, valor, sub, extra) {
    return '<div class="cl-met">' +
      '<div class="cl-met-cab">' + ico + '<span>' + esc(label) + '</span></div>' +
      '<div class="cl-met-valor">' + valor + '</div>' +
      (extra || '') +
      (sub ? '<div class="cl-met-sub">' + sub + '</div>' : '') +
    '</div>';
  }

  function barra(pct, clase) {
    const p = Math.max(0, Math.min(100, pct || 0));
    return '<div class="cl-barra ' + (clase || '') + '"><i style="width:' + p.toFixed(0) + '%"></i></div>';
  }

  function graficaHoras(horas) {
    if (!horas || !horas.length) return '';
    const paso = 62, H = 74, pad = 22;   // pad arriba deja sitio a la etiqueta de la temperatura más alta
    const W = paso * horas.length;
    const ts = horas.map(h => h.temp);
    const tmin = Math.min.apply(null, ts), tmax = Math.max.apply(null, ts);
    const rango = Math.max(1, tmax - tmin);
    const pts = horas.map((h, i) => {
      const x = i * paso + paso / 2;
      const y = pad + (1 - (h.temp - tmin) / rango) * (H - pad * 2);
      return [x, y];
    });
    const linea = pts.map((p, i) => (i ? 'L' : 'M') + p[0].toFixed(1) + ' ' + p[1].toFixed(1)).join(' ');
    const area = linea + ' L ' + pts[pts.length - 1][0].toFixed(1) + ' ' + H + ' L ' + pts[0][0].toFixed(1) + ' ' + H + ' Z';
    const etiquetas = pts.map((p, i) =>
      '<circle cx="' + p[0].toFixed(1) + '" cy="' + p[1].toFixed(1) + '" r="' + (i === 0 ? 4 : 2.6) + '" class="cl-g-punto' + (i === 0 ? ' ahora' : '') + '"/>' +
      '<text x="' + p[0].toFixed(1) + '" y="' + (p[1] - 8).toFixed(1) + '" class="cl-g-temp">' + esc(horas[i].temp) + '°</text>'
    ).join('');
    const celdas = horas.map((h, i) =>
      '<div class="cl-hora' + (i === 0 ? ' ahora' : '') + '">' +
        '<div class="cl-hora-ico">' + iconoClima(h.anim, h.es_dia, 28) + '</div>' +
        '<div class="cl-hora-lluvia' + ((h.prob_lluvia || 0) >= 40 ? ' alta' : '') + '">' +
          (h.prob_lluvia != null ? ICO.gota + h.prob_lluvia + '%' : '') + '</div>' +
        '<div class="cl-hora-t">' + esc(h.hora) + '</div>' +
      '</div>').join('');
    return '<div class="cl-horas-pista" style="width:' + W + 'px">' +
      '<svg class="cl-grafica" width="' + W + '" height="' + H + '" viewBox="0 0 ' + W + ' ' + H + '" aria-hidden="true">' +
        '<defs><linearGradient id="clGradTemp" x1="0" y1="0" x2="0" y2="1">' +
          '<stop offset="0%" stop-color="#667085" stop-opacity=".28"/><stop offset="100%" stop-color="#667085" stop-opacity="0"/>' +
        '</linearGradient></defs>' +
        '<path d="' + area + '" fill="url(#clGradTemp)"/>' +
        '<path d="' + linea + '" class="cl-g-linea"/>' + etiquetas +
      '</svg>' +
      '<div class="cl-horas-celdas">' + celdas + '</div>' +
    '</div>';
  }

  function filasDias(dias, tempActual) {
    if (!dias || !dias.length) return '';
    const minS = Math.min.apply(null, dias.map(d => d.min));
    const maxS = Math.max.apply(null, dias.map(d => d.max));
    const r = Math.max(1, maxS - minS);
    return dias.map((d, i) => {
      const izq = ((d.min - minS) / r) * 100;
      const ancho = Math.max(4, ((d.max - d.min) / r) * 100);
      let marca = '';
      if (i === 0 && tempActual != null) {
        const pos = Math.max(0, Math.min(100, ((tempActual - minS) / r) * 100));
        marca = '<b style="left:' + pos.toFixed(1) + '%" title="Ahora ' + esc(tempActual) + '°"></b>';
      }
      return '<div class="cl-dia' + (i === 0 ? ' hoy' : '') + '">' +
        '<div class="cl-dia-nombre"><b>' + esc(d.dia) + '</b><span>' + esc(d.fecha || '') + '</span></div>' +
        '<div class="cl-dia-ico" title="' + esc(d.cond) + '">' + iconoClima(d.anim, true, 30) + '</div>' +
        '<div class="cl-dia-cond">' + esc(d.cond) + '</div>' +
        '<div class="cl-dia-lluvia' + ((d.prob_lluvia || 0) >= 40 ? ' alta' : '') + '">' +
          (d.prob_lluvia != null ? ICO.gota + d.prob_lluvia + '%' : '') + '</div>' +
        '<div class="cl-dia-min">' + esc(d.min) + '°</div>' +
        '<div class="cl-dia-rango"><i style="left:' + izq.toFixed(1) + '%;width:' + ancho.toFixed(1) + '%"></i>' + marca + '</div>' +
        '<div class="cl-dia-max">' + esc(d.max) + '°</div>' +
      '</div>';
    }).join('');
  }

  function uvClase(uv) {
    if (uv == null) return '';
    if (uv < 3) return 'uv-bajo';
    if (uv < 6) return 'uv-mod';
    if (uv < 8) return 'uv-alto';
    if (uv < 11) return 'uv-muyalto';
    return 'uv-ext';
  }

  function renderClima(d) {
    const cont = document.getElementById('climaContenido');
    const sub = document.getElementById('climaSub');
    if (!cont) return;
    if (!d || !d.ok) {
      if (sub) sub.textContent = 'Sin datos';
      cont.innerHTML = '<div class="hud-vacio">' + ICO.lluvia +
        '<p>' + esc((d && d.error) || 'No se pudo obtener el clima.') + '</p>' +
        '<button class="hud-btn" id="btnRecalcularClima">' + ICO.recargar + 'Recalcular mi ubicación</button></div>';
      wireRecalcular();
      return;
    }
    if (sub) sub.textContent = (d.ciudad || 'Tu ubicación') + ' · actualizado ' + (d.actualizado || '');

    const cielo = 'cielo-' + (d.anim || 'nube-sol') + (d.es_dia ? '' : ' noche');
    const vientoFlecha = (d.viento_dir != null)
      ? '<span class="cl-brujula" title="Viene del ' + esc(d.viento_dir_txt) + '"><i style="transform:rotate(' + ((d.viento_dir + 180) % 360) + 'deg)"></i></span>'
      : '';
    const metricas =
      metricaClima(ICO.gota, 'Humedad', d.humedad != null ? d.humedad + '<small>%</small>' : '--',
        d.punto_rocio != null ? 'Punto de rocío ' + esc(d.punto_rocio) + '°' : '', barra(d.humedad, 'b-cian')) +
      metricaClima(ICO.viento, 'Viento', (d.viento != null ? d.viento + '<small> km/h</small>' : '--') + vientoFlecha,
        [d.viento_dir_txt ? 'Desde el ' + esc(d.viento_dir_txt) : '', d.rafagas != null ? 'Ráfagas ' + esc(d.rafagas) + ' km/h' : '']
          .filter(Boolean).join(' · ')) +
      metricaClima(ICO.sol, 'Índice UV', d.uv != null ? esc(d.uv) : '--',
        d.uv_txt ? '<span class="cl-uv-txt ' + uvClase(d.uv) + '">' + esc(d.uv_txt) + '</span>' : '',
        '<div class="cl-uv-escala"><i style="left:' + Math.min(100, ((d.uv || 0) / 11) * 100).toFixed(0) + '%"></i></div>') +
      metricaClima(ICO.lluvia, 'Lluvia', d.prob_lluvia != null ? d.prob_lluvia + '<small>%</small>' : '--',
        'Probabilidad esta hora', barra(d.prob_lluvia, 'b-azul')) +
      metricaClima(ICO.presion, 'Presión', d.presion != null ? d.presion + '<small> hPa</small>' : '--',
        d.nubes != null ? 'Nubosidad ' + esc(d.nubes) + '%' : '') +
      metricaClima(ICO.ojo, 'Visibilidad', d.visibilidad_km != null ? d.visibilidad_km + '<small> km</small>' : '--',
        d.visibilidad_km != null ? (d.visibilidad_km >= 10 ? 'Despejada' : (d.visibilidad_km >= 4 ? 'Buena' : 'Reducida')) : '');

    const recs = (d.recomendaciones || []).map(r =>
      '<li>' + ICO.consejo + '<span>' + esc(r) + '</span></li>').join('');

    cont.innerHTML =
      '<div class="cl-layout">' +
        '<section class="cl-actual ' + cielo + '">' +
          '<div class="cl-actual-cab">' +
            '<span class="cl-lugar">' + ICO.pin + esc(d.ciudad) + '</span>' +
            '<span class="cl-hora-local">' + esc(d.hora_local || d.actualizado || '') + (d.zona_horaria ? ' · ' + esc(d.zona_horaria) : '') + '</span>' +
          '</div>' +
          '<div class="cl-actual-main">' +
            '<div class="cl-actual-ico">' + iconoClima(d.anim, d.es_dia, 118) + '</div>' +
            '<div class="cl-actual-txt">' +
              '<div class="cl-temp">' + (d.temp != null ? esc(d.temp) + '<sup>°C</sup>' : '--') + '</div>' +
              '<div class="cl-cond">' + esc(d.condicion) + '</div>' +
              '<div class="cl-sens">' +
                (d.sensacion != null ? 'Sensación ' + esc(d.sensacion) + '°' : '') +
                (d.max_hoy != null ? '<span>Máx ' + esc(d.max_hoy) + '°</span><span>Mín ' + esc(d.min_hoy) + '°</span>' : '') +
              '</div>' +
            '</div>' +
          '</div>' +
          ((d.amanecer && d.atardecer) ?
            '<div class="cl-sol">' +
              '<div class="cl-sol-dato"><span>Amanecer</span><b>' + esc(d.amanecer) + '</b></div>' +
              arcoSol(d.amanecer, d.atardecer, d.hora_local) +
              '<div class="cl-sol-dato der"><span>Atardecer</span><b>' + esc(d.atardecer) + '</b></div>' +
            '</div>' : '') +
        '</section>' +

        '<section class="cl-metricas">' + metricas + '</section>' +

        ((d.por_hora && d.por_hora.length) ?
          '<section class="cl-bloque cl-full">' +
            '<h3 class="hud-titulo">Próximas 24 horas</h3>' +
            '<div class="cl-horas">' + graficaHoras(d.por_hora) + '</div>' +
          '</section>' : '') +

        '<section class="cl-bloque">' +
          '<h3 class="hud-titulo">Próximos ' + ((d.pronostico || []).length || 7) + ' días</h3>' +
          '<div class="cl-dias">' + filasDias(d.pronostico, d.temp) + '</div>' +
        '</section>' +

        '<section class="cl-bloque cl-lado">' +
          '<h3 class="hud-titulo">Recomendaciones</h3>' +
          (recs ? '<ul class="hud-recs">' + recs + '</ul>' : '<p class="hud-nota">Sin recomendaciones por ahora.</p>') +
          '<button class="hud-btn" id="btnRecalcularClima">' + ICO.recargar + 'Recalcular mi ubicación</button>' +
          '<p class="hud-nota">Datos de Open-Meteo para la ubicación detectada. Si no es la correcta, recalcúlala con el GPS del equipo.</p>' +
        '</section>' +
      '</div>';
    wireRecalcular();
  }

  function wireRecalcular() {
    const btn = document.getElementById('btnRecalcularClima');
    if (!btn) return;
    btn.addEventListener('click', async () => {
      if (!api()) return;
      btn.classList.add('girando');
      btn.disabled = true;
      let lat = '', lon = '';
      try {
        if (navigator.geolocation) {
          const pos = await new Promise((res, rej) =>
            navigator.geolocation.getCurrentPosition(res, rej, { enableHighAccuracy: true, timeout: 10000, maximumAge: 0 }));
          lat = String(pos.coords.latitude); lon = String(pos.coords.longitude);
        }
      } catch (e) { /* sin GPS: IP o configuración */ }
      try {
        const r = (lat && lon) ? await api().clima_recalcular_ubicacion(lat, lon) : await api().clima_get(true);
        renderClima(r);
      } catch (e) {
        toast('No se pudo actualizar el clima.', 'error', 'Clima');
        btn.classList.remove('girando');
        btn.disabled = false;
      }
    });
  }

  async function cargarClima() {
    const cont = document.getElementById('climaContenido');
    if (cont && !cont.querySelector('.cl-layout')) {
      cont.innerHTML = '<div class="hud-cargando"><i></i><span>Consultando el clima…</span></div>';
    }
    if (!api()) return;
    try {
      renderClima(await api().clima_get(false));
    } catch (e) {
      renderClima({ ok: false, error: 'Error al cargar el clima.' });
    }
  }

  // =====================================================================
  //  SISMOS
  // =====================================================================

  const NIVEL_TXT = { verde: 'Leve', amarilla: 'Moderado', naranja: 'Considerable', roja: 'Fuerte' };
  let diasSismos = 7;
  let filtroSismos = 'todos';
  let ultimoSismos = null;
  let refrescoSismos = null;

  function pistaMag(v) {
    const m = parseFloat(v);
    if (m <= 2.5) return 'Muy sensible: incluso los que nadie siente.';
    if (m <= 3.5) return 'Micro-sismos incluidos. Vas a escuchar avisos seguidos.';
    if (m <= 4.5) return 'Los que suelen sentirse. Equilibrio recomendado.';
    if (m <= 5.5) return 'Solo los que se sienten claramente.';
    if (m <= 6.5) return 'Solo sismos capaces de causar daños.';
    return 'Solo terremotos graves.';
  }

  function pintarSlider(el) {
    if (!el) return;
    const min = parseFloat(el.min), max = parseFloat(el.max), v = parseFloat(el.value);
    const pct = (isFinite(min) && isFinite(max) && max !== min) ? ((v - min) / (max - min)) * 100 : 0;
    el.style.setProperty('--pct', pct.toFixed(2) + '%');
  }

  function campoSlider(id, label, valor, min, max, paso, textoVal, pista, minTxt, maxTxt) {
    return '<div class="sis-campo">' +
      '<div class="sis-campo-cab"><label for="' + id + '">' + esc(label) + '</label>' +
        '<span class="sis-campo-val" id="' + id + 'Val">' + esc(textoVal) + '</span></div>' +
      '<input type="range" class="hud-range" id="' + id + '" min="' + min + '" max="' + max + '" step="' + paso + '" value="' + esc(valor) + '" />' +
      '<div class="sis-campo-escala"><span>' + esc(minTxt) + '</span><span>' + esc(maxTxt) + '</span></div>' +
      (pista != null ? '<div class="sis-campo-pista" id="' + id + 'Pista">' + esc(pista) + '</div>' : '') +
    '</div>';
  }

  function interruptor(id, titulo, sub, marcado) {
    return '<label class="hud-switch">' +
      '<span class="hud-switch-txt">' + esc(titulo) + '<small>' + sub + '</small></span>' +
      '<input type="checkbox" id="' + id + '"' + (marcado ? ' checked' : '') + ' />' +
      '<span class="hud-switch-pista" aria-hidden="true"></span>' +
    '</label>';
  }

  // Rumbo (0° = norte) desde el usuario hasta el epicentro.
  function rumbo(lat1, lon1, lat2, lon2) {
    const r = Math.PI / 180;
    const p1 = lat1 * r, p2 = lat2 * r, dl = (lon2 - lon1) * r;
    const y = Math.sin(dl) * Math.cos(p2);
    const x = Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(dl);
    return Math.atan2(y, x);
  }

  // Radar: el usuario en el centro, cada sismo a su distancia y rumbo reales.
  function radar(d) {
    const cfg = d.config || {};
    const radio = Math.max(50, parseFloat(cfg.radio_km) || 500);
    const S = 280, c = S / 2, R = c - 18;
    const ulat = parseFloat(d.lat), ulon = parseFloat(d.lon);
    const anillos = [0.25, 0.5, 0.75, 1].map(f =>
      '<circle cx="' + c + '" cy="' + c + '" r="' + (R * f).toFixed(1) + '" class="sis-r-anillo"/>' +
      '<text x="' + (c + 4) + '" y="' + (c - R * f + 11).toFixed(1) + '" class="sis-r-km">' + Math.round(radio * f) + ' km</text>'
    ).join('');
    let puntos = '';
    if (isFinite(ulat) && isFinite(ulon)) {
      // Los más grandes al final para que queden encima.
      const lista = (d.sismos || []).filter(s => s.lat != null && s.lon != null && s.distancia_km != null)
        .slice().sort((a, b) => (a.magnitud || 0) - (b.magnitud || 0));
      puntos = lista.map(s => {
        const ang = rumbo(ulat, ulon, parseFloat(s.lat), parseFloat(s.lon));
        const f = Math.min(1, s.distancia_km / radio);
        const x = c + Math.sin(ang) * R * f, y = c - Math.cos(ang) * R * f;
        const rr = Math.max(2.5, Math.min(11, (s.magnitud || 1) * 1.6));
        return '<circle cx="' + x.toFixed(1) + '" cy="' + y.toFixed(1) + '" r="' + rr.toFixed(1) +
          '" class="sis-r-ev n-' + esc(s.nivel) + (s.notificable === false ? ' muda' : '') + '" data-id="' + esc(s.id) + '">' +
          '<title>M ' + esc(s.magnitud) + ' · ' + esc(s.lugar) + ' · ' + Math.round(s.distancia_km) + ' km · ' + esc(s.hace) + '</title></circle>';
      }).join('');
    }
    return '<svg class="sis-radar-svg" viewBox="0 0 ' + S + ' ' + S + '" role="img" aria-label="Radar de sismos alrededor de tu ubicación">' +
      '<defs><radialGradient id="sisRadarFondo"><stop offset="0%" stop-color="#667085" stop-opacity=".10"/><stop offset="100%" stop-color="#667085" stop-opacity="0"/></radialGradient>' +
      '<linearGradient id="sisBarrido" x1="0" y1="0" x2="1" y2="0"><stop offset="0%" stop-color="#667085" stop-opacity="0"/><stop offset="100%" stop-color="#667085" stop-opacity=".35"/></linearGradient></defs>' +
      '<circle cx="' + c + '" cy="' + c + '" r="' + R + '" fill="url(#sisRadarFondo)"/>' +
      anillos +
      '<line x1="' + (c - R) + '" y1="' + c + '" x2="' + (c + R) + '" y2="' + c + '" class="sis-r-eje"/>' +
      '<line x1="' + c + '" y1="' + (c - R) + '" x2="' + c + '" y2="' + (c + R) + '" class="sis-r-eje"/>' +
      '<text x="' + c + '" y="11" class="sis-r-card">N</text>' +
      '<text x="' + c + '" y="' + (S - 3) + '" class="sis-r-card">S</text>' +
      '<text x="' + (S - 6) + '" y="' + (c + 4) + '" class="sis-r-card">E</text>' +
      '<text x="6" y="' + (c + 4) + '" class="sis-r-card">O</text>' +
      '<g class="sis-r-barrido" style="transform-origin:' + c + 'px ' + c + 'px"><path d="M' + c + ' ' + c + ' L' + (c + R) + ' ' + c + ' A' + R + ' ' + R + ' 0 0 0 ' + (c + R * Math.cos(Math.PI / 5)).toFixed(1) + ' ' + (c - R * Math.sin(Math.PI / 5)).toFixed(1) + ' Z" fill="url(#sisBarrido)"/></g>' +
      puntos +
      '<circle cx="' + c + '" cy="' + c + '" r="9" class="sis-r-yo-pulso"/>' +
      '<circle cx="' + c + '" cy="' + c + '" r="4.5" class="sis-r-yo"/>' +
    '</svg>';
  }

  function itemSismo(s) {
    const dist = (s.distancia_km != null) ? Math.round(s.distancia_km) + ' km' : '';
    const prof = (s.profundidad_km != null) ? Math.round(s.profundidad_km) + ' km prof.' : '';
    const muda = (s.notificable === false);
    return '<li class="sis-ev n-' + esc(s.nivel) + (muda ? ' muda' : '') + '" data-id="' + esc(s.id) + '">' +
      '<div class="sis-ev-mag"><b>' + esc(Number(s.magnitud).toFixed(1)) + '</b><span>MAG</span></div>' +
      '<div class="sis-ev-info">' +
        '<div class="sis-ev-lugar" title="' + esc(s.lugar) + '">' + esc(s.lugar) + '</div>' +
        '<div class="sis-ev-meta">' +
          (dist ? '<span>' + ICO.pin + esc(dist) + '</span>' : '') +
          (prof ? '<span>' + esc(prof) + '</span>' : '') +
          '<span>' + esc(s.hace) + ' · ' + esc(s.hora) + (s.fecha ? ' ' + esc(s.fecha) : '') + '</span>' +
        '</div>' +
      '</div>' +
      '<div class="sis-ev-tags">' +
        '<span class="hud-tag t-' + esc(s.nivel) + '">' + esc(s.etiqueta || NIVEL_TXT[s.nivel] || '') + '</span>' +
        (s.sensible ? '<span class="hud-tag t-info">Se sintió</span>' : '') +
        (s.tsunami ? '<span class="hud-tag t-roja">Tsunami</span>' : '') +
        (muda ? '<span class="hud-tag t-muda">Sin voz</span>' : '') +
        (s.fuente ? '<span class="sis-ev-fuente">' + esc(s.fuente) + '</span>' : '') +
      '</div>' +
    '</li>';
  }

  function filtrar(lista) {
    if (filtroSismos === 'aviso') return lista.filter(s => s.notificable);
    if (filtroSismos === 'cerca') return lista.filter(s => s.distancia_km != null && s.distancia_km <= 150);
    if (filtroSismos === 'sentidos') return lista.filter(s => s.sensible);
    return lista;
  }

  function pintarLista() {
    const ul = document.getElementById('sisLista');
    if (!ul || !ultimoSismos) return;
    const lista = filtrar(ultimoSismos.sismos || []);
    ul.innerHTML = lista.length ? lista.map(itemSismo).join('')
      : '<li class="sis-vacio">No hay eventos con este filtro en el período elegido.</li>';
    document.querySelectorAll('.sis-filtro').forEach(b => b.classList.toggle('activo', b.dataset.f === filtroSismos));
  }

  function pintarVigilancia(v, alertas) {
    const chip = document.getElementById('sismosVigilancia');
    if (!chip) return;
    chip.hidden = false;
    const activa = !!(v && v.activa) && alertas !== false;
    chip.classList.toggle('on', activa);
    chip.classList.toggle('error', !!(v && v.error));
    const txt = chip.querySelector('span');
    if (txt) txt.textContent = activa ? ('En vivo · cada ' + ((v && v.intervalo_s) || 45) + ' s') : 'Vigilancia apagada';
    chip.title = activa
      ? ('Revisando USGS y EMSC en segundo plano.' + (v.ultima_revision ? ' Última revisión: ' + v.ultima_revision + '.' : ''))
      : 'VIERNES no está vigilando en segundo plano: no habrá avisos automáticos.';
  }

  function renderSismos(d) {
    const cont = document.getElementById('sismosContenido');
    if (!cont) return;
    const elFuente = document.getElementById('sismosFuente');
    const sub = document.getElementById('sismosSub');

    if (!d || !d.ok) {
      if (elFuente) elFuente.hidden = true;
      cont.innerHTML = '<div class="hud-vacio">' + ICO.onda +
        '<p>' + esc((d && d.error) || 'No se pudo obtener la actividad sísmica.') + '</p>' +
        '<button class="hud-btn" id="btnSismosRecargar">' + ICO.recargar + 'Reintentar</button></div>';
      wireSismos(d);
      return;
    }
    ultimoSismos = d;
    if (elFuente) { elFuente.hidden = !d.fuentes; elFuente.textContent = d.fuentes || ''; }
    if (sub) sub.textContent = (d.ciudad || 'Tu ubicación') + ' · actualizado ' + (d.actualizado || '');

    const cfg = d.config || {};
    const v = d.vigilancia || null;
    pintarVigilancia(v, cfg.alertas);
    const nivel = d.mayor_nivel || 'verde';
    const vigActiva = !!(v && v.activa) && !!cfg.alertas;
    const opcionesDias = [1, 7, 30].map(n =>
      '<option value="' + n + '"' + (n === (d.dias || 7) ? ' selected' : '') + '>' +
      (n === 1 ? 'Últimas 24 h' : 'Últimos ' + n + ' días') + '</option>').join('');
    const recs = (d.recomendaciones || []).map(r => '<li>' + ICO.consejo + '<span>' + esc(r) + '</span></li>').join('');
    const met = (label, val, extra) => '<div class="sis-met"><span>' + esc(label) + '</span><b>' + val + '</b>' + (extra ? '<small>' + extra + '</small>' : '') + '</div>';

    cont.innerHTML =
      '<div class="sis-layout">' +

        // ── Columna 1: estado + radar ──
        '<div class="sis-col">' +
          '<section class="sis-estado n-' + esc(nivel) + '">' +
            '<div class="sis-estado-cab"><h3 class="hud-titulo">Mayor magnitud</h3>' +
              '<span class="hud-tag t-' + esc(nivel) + '">' + esc(NIVEL_TXT[nivel] || 'Leve') + '</span></div>' +
            '<div class="sis-estado-mag">' + (d.mayor_magnitud != null ? esc(Number(d.mayor_magnitud).toFixed(1)) : '--') + '</div>' +
            '<div class="sis-estado-lugar" title="' + esc(d.mayor_lugar) + '">' + (d.mayor_lugar ? esc(d.mayor_lugar) : 'Sin eventos en el período') + '</div>' +
            (d.mayor_hace ? '<div class="sis-estado-hace">' + esc(d.mayor_hace) + '</div>' : '') +
          '</section>' +
          '<section class="sis-bloque sis-radar">' +
            '<div class="sis-bloque-cab"><h3 class="hud-titulo">Radar · ' + esc(cfg.radio_km || 500) + ' km</h3>' +
              '<button class="hud-btn-ico" id="btnSismosRecargar" title="Actualizar ahora" aria-label="Actualizar ahora">' + ICO.recargar + '</button></div>' +
            radar(d) +
            '<div class="sis-leyenda">' +
              '<span><i class="n-verde"></i>Leve</span><span><i class="n-amarilla"></i>Moderado</span>' +
              '<span><i class="n-naranja"></i>Considerable</span><span><i class="n-roja"></i>Fuerte</span>' +
            '</div>' +
          '</section>' +
          '<section class="sis-metricas">' +
            met('Registrados', d.total != null ? esc(d.total) : '--') +
            met('Últimas 24 h', d.ultimas_24h != null ? esc(d.ultimas_24h) : '--') +
            met('Con aviso', d.notificables != null ? esc(d.notificables) : '--', 'desde M ' + esc(cfg.mag_voz)) +
            met('Más cercano', d.mas_cercano_km != null ? esc(Math.round(d.mas_cercano_km)) + '<small> km</small>' : '--') +
          '</section>' +
        '</div>' +

        // ── Columna 2: eventos ──
        '<div class="sis-col sis-col-eventos">' +
          '<section class="sis-bloque sis-eventos">' +
            '<div class="sis-bloque-cab"><h3 class="hud-titulo">Eventos detectados</h3>' +
              '<select id="sismoDias" class="hud-select" aria-label="Período">' + opcionesDias + '</select></div>' +
            '<div class="sis-filtros" role="group" aria-label="Filtrar eventos">' +
              ['todos:Todos', 'aviso:Con aviso', 'cerca:A menos de 150 km', 'sentidos:Se sintieron'].map(x => {
                const p = x.split(':');
                return '<button type="button" class="sis-filtro" data-f="' + p[0] + '">' + esc(p[1]) + '</button>';
              }).join('') +
            '</div>' +
            '<p class="sis-resumen">' + esc(d.resumen) + '</p>' +
            '<ul class="sis-lista" id="sisLista"></ul>' +
          '</section>' +
        '</div>' +

        // ── Columna 3: alertas, prueba y consejos ──
        '<div class="sis-col">' +
          '<section class="sis-bloque">' +
            '<h3 class="hud-titulo">Alertas en tiempo real</h3>' +
            '<div class="sis-vig ' + (vigActiva ? 'on' : 'off') + '" id="sisVigEstado">' +
              '<i></i><div><b>' + (vigActiva ? 'Vigilando ahora' : 'Vigilancia apagada') + '</b>' +
              '<span>' + (vigActiva
                ? ('Revisa cada ' + esc(v.intervalo_s) + ' s y anuncia lo ocurrido en los últimos ' + esc(v.frescura_min) + ' min.' +
                   (v.ultima_revision ? ' Última revisión ' + esc(v.ultima_revision) + '.' : ' Primera revisión en unos segundos.'))
                : 'Enciéndela para que VIERNES te avise en voz alta apenas se registre un sismo.') +
              (v && v.error ? '<em>Último error: ' + esc(v.error) + '</em>' : '') + '</span></div>' +
            '</div>' +
            interruptor('sismoAlertasOn', 'Avisarme en voz alta', 'Tono de emergencia + aviso hablado de VIERNES', vigActiva || (!v && cfg.alertas)) +
            interruptor('sismoSonidoTodos', 'Tono suave en los menores', 'Un clic discreto en los que no llegan al umbral', cfg.sonido_todos) +
            campoSlider('sismoMagVoz', 'Avisar desde magnitud', cfg.mag_voz != null ? cfg.mag_voz : 4, 2, 8, 0.5,
              'M ' + (cfg.mag_voz != null ? cfg.mag_voz : 4), pistaMag(cfg.mag_voz != null ? cfg.mag_voz : 4), 'M 2', 'M 8') +
            campoSlider('sismoRadio', 'Radio de vigilancia', cfg.radio_km != null ? cfg.radio_km : 500, 100, 2000, 50,
              (cfg.radio_km != null ? cfg.radio_km : 500) + ' km', null, '100 km', '2000 km') +
            campoSlider('sismoMagGlobal', 'Terremotos en el mundo', cfg.mag_global != null ? cfg.mag_global : 7, 0, 9, 0.5,
              (cfg.mag_global > 0 ? 'M ' + cfg.mag_global : 'Desactivado'), 'Avisos de terremotos grandes en cualquier país.', 'Off', 'M 9') +
          '</section>' +
          '<section class="sis-bloque">' +
            '<h3 class="hud-titulo">Probar la alerta</h3>' +
            '<p class="hud-nota">Simulación completa: tono, aviso en pantalla y voz. No registra nada.</p>' +
            '<div class="sis-prueba">' +
              '<select id="sismoNivelPrueba" class="hud-select" aria-label="Nivel de la prueba">' +
                '<option value="leve">Leve · M 3.2</option>' +
                '<option value="moderado" selected>Moderado · M 5.1</option>' +
                '<option value="fuerte">Fuerte · M 6.5</option>' +
                '<option value="severo">Severo · M 7.6</option>' +
              '</select>' +
              '<button class="hud-btn hud-btn-prim" id="btnSismoPrueba">' + ICO.altavoz + 'Probar</button>' +
            '</div>' +
          '</section>' +
          (recs ? '<section class="sis-bloque"><h3 class="hud-titulo">Recomendaciones</h3><ul class="hud-recs">' + recs + '</ul></section>' : '') +
        '</div>' +

      '</div>';

    pintarLista();
    wireSismos(d);
  }

  function wireSismos(d) {
    const btnRec = document.getElementById('btnSismosRecargar');
    if (btnRec) {
      btnRec.addEventListener('click', () => {
        btnRec.classList.add('girando');
        Promise.resolve(cargarSismos(true)).then(() => btnRec.classList.remove('girando'));
      });
    }
    if (!d || !d.ok) return;

    const sel = document.getElementById('sismoDias');
    if (sel) sel.addEventListener('change', () => { diasSismos = parseInt(sel.value, 10) || 7; cargarSismos(false); });

    document.querySelectorAll('.sis-filtro').forEach(b => b.addEventListener('click', () => {
      filtroSismos = b.dataset.f || 'todos';
      pintarLista();
    }));

    // Clic en un punto del radar: resalta el evento en la lista.
    document.querySelectorAll('.sis-r-ev').forEach(p => p.addEventListener('click', () => {
      const id = p.getAttribute('data-id');
      if (filtroSismos !== 'todos') { filtroSismos = 'todos'; pintarLista(); }
      const li = Array.from(document.querySelectorAll('#sisLista .sis-ev')).find(x => x.getAttribute('data-id') === id);
      if (!li) return;
      li.scrollIntoView({ block: 'center', behavior: 'smooth' });
      li.classList.remove('resaltado'); void li.offsetWidth; li.classList.add('resaltado');
    }));

    const magVoz = document.getElementById('sismoMagVoz');
    if (magVoz) {
      magVoz.addEventListener('input', () => {
        document.getElementById('sismoMagVozVal').textContent = 'M ' + magVoz.value;
        const p = document.getElementById('sismoMagVozPista'); if (p) p.textContent = pistaMag(magVoz.value);
        pintarSlider(magVoz);
      });
      magVoz.addEventListener('change', () => guardarCfg({ mag_voz: parseFloat(magVoz.value) }, true));
    }
    const radio = document.getElementById('sismoRadio');
    if (radio) {
      radio.addEventListener('input', () => { document.getElementById('sismoRadioVal').textContent = radio.value + ' km'; pintarSlider(radio); });
      radio.addEventListener('change', () => guardarCfg({ radio_km: parseInt(radio.value, 10) }, true));
    }
    const magG = document.getElementById('sismoMagGlobal');
    if (magG) {
      magG.addEventListener('input', () => {
        const val = parseFloat(magG.value);
        document.getElementById('sismoMagGlobalVal').textContent = val > 0 ? 'M ' + val : 'Desactivado';
        pintarSlider(magG);
      });
      magG.addEventListener('change', () => guardarCfg({ mag_global: parseFloat(magG.value) }));
    }
    ['sismoMagVoz', 'sismoRadio', 'sismoMagGlobal'].forEach(id => pintarSlider(document.getElementById(id)));

    // Interruptor principal: enciende la vigilancia de fondo Y el aviso por voz.
    const sw = document.getElementById('sismoAlertasOn');
    if (sw) sw.addEventListener('change', async () => {
      const a = api(); if (!a) return;
      sw.disabled = true;
      try {
        if (typeof a.sismos_vigilancia_set === 'function') {
          const r = await a.sismos_vigilancia_set(sw.checked);
          if (!sw.checked) await a.sismos_config_set(false, null, null, null, null);
          if (r && r.ok) {
            toast(sw.checked
              ? 'Vigilancia encendida. Te avisaré en voz alta desde magnitud ' + ((r.config || {}).mag_voz || '') + '.'
              : 'Vigilancia pausada. El panel sigue mostrando el historial.', 'success', 'Sismos');
          } else {
            toast((r && r.error) || 'No se pudo cambiar la vigilancia.', 'error', 'Sismos');
          }
          await cargarSismos(false);
        } else {
          await guardarCfg({ alertas: sw.checked }, true);
        }
      } catch (e) {
        toast('No se pudo cambiar la vigilancia.', 'error', 'Sismos');
      }
      sw.disabled = false;
    });

    const swTodos = document.getElementById('sismoSonidoTodos');
    if (swTodos) swTodos.addEventListener('change', () => guardarCfg({ sonido_todos: swTodos.checked }));

    const btnPrueba = document.getElementById('btnSismoPrueba');
    const selNivel = document.getElementById('sismoNivelPrueba');
    if (btnPrueba) btnPrueba.addEventListener('click', async () => {
      const a = api(); if (!a) return;
      btnPrueba.disabled = true;
      btnPrueba.classList.add('sonando');
      try {
        const r = await a.sismos_probar((selNivel && selNivel.value) || 'moderado');
        if (r && r.ok === false) toast(r.error || 'No se pudo lanzar la prueba.', 'error', 'Sismos');
      } catch (e) {
        toast('No se pudo lanzar la prueba.', 'error', 'Sismos');
      }
      setTimeout(() => { btnPrueba.disabled = false; btnPrueba.classList.remove('sonando'); }, 2500);
    });
  }

  async function guardarCfg(campos, recargar) {
    const a = api(); if (!a) return;
    try {
      const r = await a.sismos_config_set(
        campos.alertas != null ? campos.alertas : null,
        campos.mag_voz != null ? campos.mag_voz : null,
        campos.radio_km != null ? campos.radio_km : null,
        campos.mag_global != null ? campos.mag_global : null,
        campos.sonido_todos != null ? campos.sonido_todos : null
      );
      if (r && r.ok) {
        const c = r.config || {};
        let msg = 'Configuración guardada.';
        if (campos.alertas != null) msg = c.alertas ? 'Te avisaré en voz alta desde magnitud ' + c.mag_voz + '.' : 'Alertas por voz desactivadas.';
        else if (campos.mag_voz != null) msg = 'Ahora te aviso desde magnitud ' + c.mag_voz + '.';
        else if (campos.radio_km != null) msg = 'Vigilando ' + c.radio_km + ' km a la redonda.';
        toast(msg, 'success', 'Sismos');
        if (recargar) cargarSismos(false);
      }
    } catch (e) {
      toast('No se pudo guardar la configuración.', 'error', 'Sismos');
    }
  }

  async function cargarSismos(forzar) {
    const cont = document.getElementById('sismosContenido');
    if (cont && !cont.querySelector('.sis-layout')) {
      cont.innerHTML = '<div class="hud-cargando"><i></i><span>Consultando USGS y EMSC…</span></div>';
    }
    const a = api(); if (!a) return;
    try {
      renderSismos(await a.sismos_get(diasSismos, !!forzar));
    } catch (e) {
      renderSismos({ ok: false, error: 'Error al cargar la actividad sísmica.' });
    }
  }

  // ---- Aviso en pantalla cuando el vigilante detecta un sismo (o en la prueba) ----
  let bannerTimer = null;
  function cerrarBanner() {
    const b = document.getElementById('sismoBanner');
    if (b) { b.classList.remove('visible'); setTimeout(() => { if (!b.classList.contains('visible')) b.hidden = true; }, 350); }
    if (bannerTimer) { clearTimeout(bannerTimer); bannerTimer = null; }
  }

  window.sismoAlerta = function (d) {
    if (!d) return;
    let b = document.getElementById('sismoBanner');
    if (!b) {
      b = document.createElement('div');
      b.id = 'sismoBanner';
      b.className = 'sismo-banner';
      b.setAttribute('role', 'alert');
      b.setAttribute('aria-live', 'assertive');
      document.body.appendChild(b);
    }
    const mag = Number(d.magnitud || 0);
    const nivel = d.nivel || (mag >= 7 ? 'roja' : mag >= 6 ? 'naranja' : mag >= 5 ? 'amarilla' : 'verde');
    const titulo = d.es_prueba ? 'Prueba de alerta · simulación' : (d.global ? 'Terremoto en el mundo' : 'Alerta sísmica');
    const chips = [
      d.distancia_km != null ? 'A ' + Math.round(d.distancia_km) + ' km de ti' : '',
      d.profundidad_km != null ? 'Profundidad ' + Math.round(d.profundidad_km) + ' km' : '',
      d.hace ? d.hace + (d.hora ? ' · ' + d.hora : '') : '',
      d.fuente || '',
    ].filter(Boolean).map(t => '<span>' + esc(t) + '</span>').join('');
    b.className = 'sismo-banner n-' + nivel + (d.es_prueba ? ' prueba' : '');
    b.innerHTML =
      '<div class="sb-onda" aria-hidden="true"><i></i><i></i><i></i>' + ICO.onda + '</div>' +
      '<div class="sb-cuerpo">' +
        '<div class="sb-titulo">' + esc(titulo) + (d.etiqueta ? '<em>' + esc(d.etiqueta) + '</em>' : '') + '</div>' +
        '<div class="sb-principal"><b>M ' + esc(mag.toFixed(1)) + '</b><span>' + esc(d.lugar || '') + '</span></div>' +
        '<div class="sb-chips">' + chips +
          (d.sensible ? '<span class="aviso">Probablemente se sintió donde estás</span>' : '') +
          (d.tsunami ? '<span class="peligro">Aviso de tsunami</span>' : '') +
        '</div>' +
        (mag >= 6 && !d.es_prueba ? '<div class="sb-consejo">Aléjate de ventanas y objetos que puedan caer. Si estás adentro, quédate protegido hasta que pase.</div>' : '') +
      '</div>' +
      '<div class="sb-acciones">' +
        '<button type="button" class="sb-ver">Ver monitor</button>' +
        '<button type="button" class="sb-cerrar" aria-label="Cerrar aviso">' + ICO.cerrar + '</button>' +
      '</div>';
    b.hidden = false;
    void b.offsetWidth;
    b.classList.add('visible');
    b.querySelector('.sb-cerrar').addEventListener('click', cerrarBanner);
    b.querySelector('.sb-ver').addEventListener('click', () => {
      cerrarBanner();
      const o = document.getElementById('sismosOverlay');
      if (o) { o.classList.remove('hidden'); cargarSismos(false); }
    });
    if (bannerTimer) clearTimeout(bannerTimer);
    // Un sismo fuerte real se queda hasta que el usuario lo cierre.
    if (d.es_prueba || mag < 6) bannerTimer = setTimeout(cerrarBanner, d.es_prueba ? 14000 : 30000);
  };

  window.recargarSismos = function () {
    const o = document.getElementById('sismosOverlay');
    if (o && !o.classList.contains('hidden')) cargarSismos(false);
  };

  // ---- Clima pedido por voz ----
  // Python (actions/weather_report.py) manda los mismos datos de obtener_clima() y se abre el panel del clima
  // mientras VIERNES lo cuenta. Se cierra solo unos segundos después de que VIERNES termina de hablar, salvo que
  // el usuario lo toque (entonces se queda hasta que lo cierre él).
  // Cierre: abierta mientras VIERNES habla o piensa; cuando calla, se cierra a los CLIMA_CIERRE_MS. Si se abrió con
  // VIERNES ya callado, a los CLIMA_SIN_HABLA_MS. Siempre se ve al menos CLIMA_MIN_MS; tocarla da CLIMA_LEYENDO_MS más.
  let climaVoz = null;          // {t0, hablo, toque, t, tope}
  let estadoEsfera = '';
  const CLIMA_CIERRE_MS = 2000, CLIMA_SIN_HABLA_MS = 15000, CLIMA_MIN_MS = 8000, CLIMA_LEYENDO_MS = 25000, CLIMA_MAX_MS = 120000;
  window.climaMostrar = function (d) {
    const o = document.getElementById('climaOverlay');
    if (!o) return;
    o.classList.remove('hidden');
    renderClima(d);
    if (climaVoz) { clearTimeout(climaVoz.t); clearTimeout(climaVoz.tope); }
    climaVoz = { t0: Date.now(), hablo: false, toque: 0, t: null, tope: setTimeout(cerrarClimaVoz, CLIMA_MAX_MS) };
    vigilarClima();
  };
  function vigilarClima() {
    const v = climaVoz;
    if (!v) return;
    clearTimeout(v.t); v.t = null;
    if (estadoEsfera === 'SPEAKING' || estadoEsfera === 'THINKING') { v.hablo = true; return; }
    const ahora = Date.now();
    const espera = Math.max(v.hablo ? CLIMA_CIERRE_MS : CLIMA_SIN_HABLA_MS, CLIMA_MIN_MS - (ahora - v.t0),
                            v.toque ? CLIMA_LEYENDO_MS - (ahora - v.toque) : 0);
    v.t = setTimeout(cerrarClimaVoz, espera);
  }
  function cerrarClimaVoz() {
    const o = document.getElementById('climaOverlay');
    if (climaVoz) { clearTimeout(climaVoz.t); clearTimeout(climaVoz.tope); }
    if (o && climaVoz) o.classList.add('hidden');
    climaVoz = null;
  }
  // El usuario interrumpió a VIERNES: el clima abierto por voz se cierra ya (el abierto a mano, climaVoz = null, no).
  window.climaCerrarAuto = function () { if (climaVoz) cerrarClimaVoz(); };
  window.climaEstado = function (nombre) {
    estadoEsfera = String(nombre || '');
    vigilarClima();
  };

  // ---- Apertura de los paneles ----
  document.addEventListener('DOMContentLoaded', () => {
    const ov = document.getElementById('climaOverlay');
    if (ov) ov.addEventListener('pointerdown', () => { if (climaVoz) { climaVoz.toque = Date.now(); vigilarClima(); } });
    const btnClima = document.getElementById('btnClimaSidebar');
    const climaOverlay = document.getElementById('climaOverlay');
    if (btnClima && climaOverlay) {
      btnClima.addEventListener('click', () => {
        if (climaVoz) { clearTimeout(climaVoz.t); clearTimeout(climaVoz.tope); }
        climaVoz = null;                                   // abierto a mano: no se cierra solo
        climaOverlay.classList.remove('hidden'); cargarClima();
      });
    }

    const btnSismos = document.getElementById('btnSismosSidebar');
    const sismosOverlay = document.getElementById('sismosOverlay');
    if (btnSismos && sismosOverlay) {
      btnSismos.addEventListener('click', () => {
        sismosOverlay.classList.remove('hidden');
        cargarSismos(false);
        // Mientras el panel esté abierto se refresca solo cada minuto y medio.
        if (refrescoSismos) clearInterval(refrescoSismos);
        refrescoSismos = setInterval(() => {
          if (sismosOverlay.classList.contains('hidden')) { clearInterval(refrescoSismos); refrescoSismos = null; return; }
          cargarSismos(false);
        }, 90000);
      });
    }
  });
})();
