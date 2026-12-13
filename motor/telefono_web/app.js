/* JARVIS en el teléfono — app web instalable (PWA). Habla con motor/telefono.py por un WebSocket seguro.
   · Emparejar: el QR del PC abre esta página con #p=<código>; se cambia por una llave guardada en este teléfono.
     iPhone: la app de la pantalla de inicio no comparte datos con Safari; al instalar se pide un código de
     traspaso (?t=…) que la app instalada cambia por su propia llave, así queda conectada sin volver a escanear.
   · Tres modos:
       - Voz. «Continua» (por defecto): un toque abre la conversación y JARVIS escucha como en el PC (Gemini decide
         cuándo terminó cada frase); «Finalizar» la cierra. «Tocar y enviar»: toque para hablar y otra vez para
         enviar (o se envía solo al callarse). Si JARVIS piensa o habla, tocar el núcleo lo interrumpe.
       - Chat: conversación escrita con historial y tarjetas.
       - Panel: la pantalla del PC (al momento o en vivo), acciones rápidas y las tarjetas recientes.
   · Tarjetas: el clima, las noticias, los perfiles y la pantalla del PC llegan como {tipo:'tarjeta'} y se pintan con
     tarjetas.js (window.JT).
   · Oír: la voz de JARVIS llega como PCM 24 kHz. Sale por un <audio> (no directo de Web Audio) para que el
     cancelador de eco del navegador la reconozca y JARVIS no se escuche a sí mismo con el micrófono abierto. */
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const LLAVE = 'jarvis_llave', AJ = 'jarvis_ajustes', NO_INSTALAR = 'jarvis_instalar_no';
  const aj = Object.assign({ voz: true, texto: true, modo: 'voz', inicio: 'ultimo', forma: 'continua', auto: true, interrumpir: true,
                             vibrar: true, tonos: true, altavoz: true, pantalla: true, subs: true, letra: 'normal', vol: 100,
                             tarjetas: true, tarjetasGrande: false, pcCalidad: 'normal', pcCada: '2' },
                           JSON.parse(localStorage.getItem(AJ) || '{}'));
  const guardarAj = () => localStorage.setItem(AJ, JSON.stringify(aj));
  let ws = null, espera = 1000, vivo = { usuario: null, jarvis: null }, estadoPC = 'OFF';
  let grabando = false;                                     // micrófono abierto (sesión de voz)
  let micMudo = false;                                      // conversación abierta pero sin mandar audio
  const params = new URLSearchParams(location.search);

  // ------------------------------------------------------------ aviso flotante
  let tAviso = 0;
  function toast(t) {
    const a = $('avisoFlot');
    a.textContent = t; a.hidden = false;
    a.classList.remove('sale'); void a.offsetWidth; a.classList.add('entra');
    clearTimeout(tAviso);
    tAviso = setTimeout(() => { a.classList.remove('entra'); a.classList.add('sale'); setTimeout(() => { a.hidden = true; }, 300); }, 2600);
  }

  // ------------------------------------------------------------ emparejar
  async function canjear(cuerpo) {
    let r;
    try {
      r = await fetch('/api/emparejar', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(Object.assign({ nombre: nombreEquipo() }, cuerpo)) });
    } catch (e) { throw new Error('red'); }
    // Si lo que contesta no es JARVIS (página de error de Tailscale, 502…), no es «código vencido»: es que el PC no
    // está respondiendo detrás de su dirección.
    if (!(r.headers.get('content-type') || '').includes('json')) { const x = new Error('pc'); x.codigo = r.status; throw x; }
    return r.json();
  }
  // Antes todo fallo decía «No pude llegar al PC». Ahora se distingue sin internet / dirección inalcanzable / PC que no
  // contesta, y se dice qué probar (lo que más falla fuera de casa: DNS privado, VPN o bloqueadores en el teléfono).
  function mensajeFallo(e) {
    if (navigator.onLine === false) return 'El teléfono no tiene internet. Conéctese a una red y vuelva a intentarlo.';
    if (e && e.message === 'pc') {
      return 'Su PC no está contestando' + (e.codigo ? ' (código ' + e.codigo + ')' : '') + '. Compruebe que JARVIS esté ' +
        'abierto en el PC; en su panel «Teléfono» verá si la dirección funciona desde internet.';
    }
    return 'No llego a la dirección de su PC. Compruebe que JARVIS esté abierto. Si lo está: pruebe con datos móviles en ' +
      'vez de Wi-Fi (o al revés) y desactive DNS privado, VPN o bloqueadores de anuncios del teléfono. Si acaba de ' +
      'configurarlo, espere unos minutos: la dirección tarda en publicarse.';
  }
  async function arrancar() {
    const m = location.hash.match(/p=([\w-]+)/);
    const tras = params.get('t');
    if (m || tras) history.replaceState(null, '', location.pathname);   // ningún código queda en el historial
    try {
      if (m) {
        const d = await canjear({ codigo: m[1] });
        if (d.ok) localStorage.setItem(LLAVE, d.token);
        else mostrarEmparejar(d.error);
      } else if (tras && /^[\w-]{16,40}$/.test(tras) && !localStorage.getItem(LLAVE)) {
        // La app instalada en el iPhone abre con su código de traspaso: queda conectada sin escanear otra vez.
        const d = await canjear({ traspaso: tras });
        if (d.ok) localStorage.setItem(LLAVE, d.token);
        else mostrarEmparejar(d.error);
      }
    } catch (e) { mostrarEmparejar(mensajeFallo(e)); }
    if (!localStorage.getItem(LLAVE)) { if (!m && !tras) mostrarEmparejar(); return; }
    $('vEmparejar').hidden = true; $('vApp').hidden = false;
    conectar();
    setTimeout(pintarInstalar, 2500);                        // el aviso de instalar sube unos segundos después
  }
  function nombreEquipo() {
    const ua = navigator.userAgent;
    const m = ua.match(/\(([^)]+)\)/);
    const modelo = m ? (m[1].split(';').map((s) => s.trim()).find((s) => /SM-|Pixel|iPhone|iPad|Redmi|moto|Xiaomi|Huawei|OnePlus|Build/i.test(s)) || '') : '';
    return (/iPhone|iPad/.test(ua) ? 'iPhone' : /Android/.test(ua) ? 'Android' : 'Teléfono') + (modelo ? ' · ' + modelo.replace(/Build.*/, '').trim() : '');
  }
  function mostrarEmparejar(err) {
    $('vApp').hidden = true; $('vEmparejar').hidden = false;
    $('instalar').hidden = true;
    $('empError').textContent = err || '';
  }

  // ------------------------------------------------------------ escanear el QR desde la app
  // Sin llave (nunca se emparejó, o se desconectó por error) la app instalada escanea el QR del panel «Teléfono» con
  // su propia cámara: así la llave queda en la app y no en el navegador (en iPhone no comparten datos).
  // Lector: BarcodeDetector del navegador (Android/Chrome); si no lo hay (iPhone), jsqr.js, que solo se baja entonces.
  const codigoDe = (txt) => {
    txt = String(txt || '').trim();
    const m = txt.match(/[#?&]p=([\w-]{6,40})/);
    return m ? m[1] : /^[\w-]{6,40}$/.test(txt) ? txt : '';
  };
  // El QR lleva la dirección del PC. Si NO es la de esta app (el PC cambió de dirección: reinstalación, otra cuenta de
  // Tailscale, «jarvis-1»…), canjear el código aquí iría a la dirección vieja y fallaría siempre. Se va a la nueva.
  // Solo direcciones https de Tailscale (*.ts.net): un QR cualquiera no puede mandar a otra web.
  function direccionNueva(txt) {
    try {
      const u = new URL(String(txt || '').trim());
      if (u.protocol === 'https:' && /\.ts\.net$/i.test(u.hostname) && u.host !== location.host && /[#?&]p=/.test(u.hash + u.search)) return u.href;
    } catch (e) {}
    return '';
  }
  function irADireccionNueva(url) {
    $('empError').textContent = '';
    $('empTexto').textContent = 'Su PC tiene una dirección nueva. Abriéndola…';
    toast('Su PC cambió de dirección: abro la nueva. Después instale JARVIS otra vez desde ahí.');
    setTimeout(() => { location.href = url; }, 900);
  }
  async function emparejarCon(codigo) {
    $('empError').textContent = '';
    $('empTexto').textContent = 'Conectando con su PC…';
    try {
      const d = await canjear({ codigo });
      if (!d.ok) { restaurarTextoEmp(); $('empError').textContent = d.error || 'Ese código ya no vale. En el PC pida uno nuevo.'; return; }
      localStorage.setItem(LLAVE, d.token);
    } catch (e) { restaurarTextoEmp(); $('empError').textContent = mensajeFallo(e); return; }
    restaurarTextoEmp(); $('empManual').hidden = true; $('empCodigo').value = '';
    espera = 1000;
    await arrancar();
    toast('Teléfono conectado con JARVIS.');
  }
  const TEXTO_EMP = $('empTexto').innerHTML;
  const restaurarTextoEmp = () => { $('empTexto').innerHTML = TEXTO_EMP; };

  let escFlujo = null, escTimer = 0, detector = null;
  const lienzoQR = document.createElement('canvas');
  const ctxLienzo = lienzoQR.getContext('2d', { willReadFrequently: true });
  function cargarScript(src) {
    return new Promise((ok, mal) => { const s = document.createElement('script'); s.src = src; s.onload = ok; s.onerror = mal; document.head.appendChild(s); });
  }
  async function abrirEscaner() {
    if (!window.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      $('empManual').hidden = false; $('empCodigo').focus();
      $('empError').textContent = 'Aquí el navegador no deja usar la cámara (dirección no segura). Pegue el enlace que muestra el panel «Teléfono».';
      return;
    }
    $('empError').textContent = '';
    $('escTxt').textContent = 'Abriendo la cámara…';
    $('escaner').hidden = false;
    try {
      escFlujo = await navigator.mediaDevices.getUserMedia({ audio: false, video: { facingMode: { ideal: 'environment' }, width: { ideal: 1280 }, height: { ideal: 720 } } });
    } catch (e) {
      cerrarEscaner();
      $('empError').textContent = e && e.name === 'NotAllowedError'
        ? 'JARVIS no tiene permiso para la cámara. Actívelo en los ajustes del teléfono, o pegue el enlace del QR.'
        : 'No pude abrir la cámara. Pruebe a pegar el enlace del QR.';
      return;
    }
    if ($('escaner').hidden) { cerrarEscaner(); return; }   // canceló mientras se abría
    const v = $('escVideo');
    v.srcObject = escFlujo;
    await v.play().catch(() => {});
    if (!detector && 'BarcodeDetector' in window) {
      try { if ((await BarcodeDetector.getSupportedFormats()).indexOf('qr_code') >= 0) detector = new BarcodeDetector({ formats: ['qr_code'] }); } catch (e) {}
    }
    if (!detector && !window.jsQR) {
      try { await cargarScript('/jsqr.js'); } catch (e) { cerrarEscaner(); $('empError').textContent = 'No pude cargar el lector de QR. Pegue el enlace del QR.'; return; }
    }
    $('escTxt').textContent = 'Apunte al código QR del panel «Teléfono» en el PC.';
    buscarQR();
  }
  async function leerCuadro(v) {
    if (!v.videoWidth) return '';
    if (detector) { const r = await detector.detect(v); return r.length ? r[0].rawValue : ''; }
    const k = Math.min(1, 720 / Math.max(v.videoWidth, v.videoHeight));
    lienzoQR.width = Math.round(v.videoWidth * k); lienzoQR.height = Math.round(v.videoHeight * k);
    ctxLienzo.drawImage(v, 0, 0, lienzoQR.width, lienzoQR.height);
    const img = ctxLienzo.getImageData(0, 0, lienzoQR.width, lienzoQR.height);
    const r = window.jsQR(img.data, img.width, img.height, { inversionAttempts: 'attemptBoth' });
    return r ? r.data : '';
  }
  async function buscarQR() {
    if ($('escaner').hidden || !escFlujo) return;
    let txt = '';
    try { txt = await leerCuadro($('escVideo')); } catch (e) {}
    if (txt) {
      const c = codigoDe(txt);
      if (c) {
        if (aj.vibrar && navigator.vibrate) navigator.vibrate(60);
        cerrarEscaner();
        const nueva = direccionNueva(txt);
        if (nueva) irADireccionNueva(nueva); else emparejarCon(c);
        return;
      }
      $('escTxt').textContent = 'Ese QR no es el de conectar. Use el del panel «Teléfono» de JARVIS en el PC.';
    }
    escTimer = setTimeout(buscarQR, 180);
  }
  function cerrarEscaner() {
    clearTimeout(escTimer);
    if (escFlujo) escFlujo.getTracks().forEach((t) => t.stop());
    escFlujo = null;
    $('escVideo').srcObject = null;
    $('escaner').hidden = true;
  }
  $('btnEscanear').addEventListener('click', abrirEscaner);
  $('btnCerrarEsc').addEventListener('click', cerrarEscaner);
  $('btnManual').addEventListener('click', () => { $('empManual').hidden = !$('empManual').hidden; if (!$('empManual').hidden) $('empCodigo').focus(); });
  $('empManual').addEventListener('submit', (e) => {
    e.preventDefault();
    const c = codigoDe($('empCodigo').value);
    if (!c) { $('empError').textContent = 'No encuentro el código. Pegue el enlace completo que muestra el panel «Teléfono».'; return; }
    const nueva = direccionNueva($('empCodigo').value);
    if (nueva) irADireccionNueva(nueva); else emparejarCon(c);
  });
  document.addEventListener('visibilitychange', () => { if (document.hidden && !$('escaner').hidden) cerrarEscaner(); });   // no dejar la cámara encendida

  // ------------------------------------------------------------ diagnóstico de la voz
  // Cada 30 s (solo si hubo voz) el teléfono manda al PC cómo le llega el audio; queda en datos/metricas.jsonl como
  // «tel_diag»: ida y vuelta de la red, cortes, trozos, frecuencias reales y la ruta de salida. No incluye audio ni texto.
  const diag = { trozos: 0, bytes: 0, impares: 0, cortes: 0, micTirados: 0, bufMax: 0, rtt: [] };
  let tPing = 0;
  setInterval(() => { if (ws && ws.readyState === 1 && !document.hidden) { tPing = performance.now(); ws.send('{"tipo":"ping"}'); } }, 5000);
  setInterval(() => {
    if (!ws || ws.readyState !== 1 || (!diag.trozos && !grabando)) return;
    const pista = flujo && flujo.getAudioTracks()[0];
    const st = pista && pista.getSettings ? pista.getSettings() : {};
    const r = diag.rtt.slice().sort((a, b) => a - b);
    const ms = (x) => Math.round(x || 0);
    enviarWS({ tipo: 'diag', trozos: diag.trozos, ms_trozo: diag.trozos ? ms(diag.bytes / 48 / diag.trozos) : 0,
      impares: diag.impares, cortes: diag.cortes, colchon_ms: ms(colchon * 1000), mic_tirados: diag.micTirados, buf_max: diag.bufMax,
      rtt_med: ms(r[r.length >> 1]), rtt_max: ms(r[r.length - 1]), sr_salida: ctxSalida ? ctxSalida.sampleRate : 0,
      lat_salida_ms: ctxSalida ? ms(((ctxSalida.outputLatency || 0) + (ctxSalida.baseLatency || 0)) * 1000) : 0,
      ruta: typeof salidaDirecta === 'function' && salidaDirecta() ? 'altavoz' : 'llamada', sr_mic: ctxMic ? ctxMic.sampleRate : 0,
      sr_mic_real: st.sampleRate || 0, aec: !!st.echoCancellation, ns: !!st.noiseSuppression, agc: !!st.autoGainControl,
      grabando, vol: aj.vol, equipo: nombreEquipo() });
    Object.assign(diag, { trozos: 0, bytes: 0, impares: 0, cortes: 0, micTirados: 0, bufMax: 0, rtt: [] });
  }, 30000);

  // ------------------------------------------------------------ conexión
  function conectar() {
    pintarEstado('CONECTANDO');
    ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws');
    ws.binaryType = 'arraybuffer';
    ws.onopen = () => { espera = 1000; ws.send(JSON.stringify({ tipo: 'hola', token: localStorage.getItem(LLAVE), voz: aj.voz })); };
    ws.onmessage = (e) => {
      if (typeof e.data !== 'string') { if (aj.voz) sonar(e.data); return; }
      const d = JSON.parse(e.data);
      if (d.tipo === 'bienvenida') {
        $('infoDisp').textContent = d.nombre;
        $('optPC').checked = !!d.silenciar_pc;
        $('conv').querySelectorAll('.msg').forEach((x) => x.remove());
        vivo = { usuario: null, jarvis: null };
        recientes = [];
        const hist = (d.historial || []).slice(-30).map((x) => ({ t: x.t, h: x }))
          .concat((d.tarjetas || []).map((x) => ({ t: x.t, c: x }))).sort((a, b) => a.t - b.t);
        hist.forEach((x) => { if (x.h) burbuja(x.h.rol, x.h.texto, x.h.t); else tarjeta(x.c, true); });
        pintarRecientes();
        actividades.clear(); pintarTrabajo();
        pintarEstado(d.estado);
        if (compartido) { $('texto').value = compartido; compartido = ''; modo('chat'); alto(); pintarEnviar(); $('texto').focus(); }
      } else if (d.tipo === 'estado') { senal(); vozPC = d.voz || d.estado; pintarEstado(d.estado); vigilarCierre(); }
      else if (d.tipo === 'texto') { if (d.rol === 'jarvis') senal(); trozo(d.rol, d.trozo); }
      else if (d.tipo === 'fin_turno') cerrarVivo();
      else if (d.tipo === 'cortar_voz') cortarVoz();
      else if (d.tipo === 'cerrar_tarjetas') cerrarAuto();
      else if (d.tipo === 'tarjeta') tarjeta(d, false);
      else if (d.tipo === 'actividad') actividad(d);
      else if (d.tipo === 'traspaso') prepararTraspaso(d.codigo);
      else if (d.tipo === 'aviso') toast(d.texto || '');
      else if (d.tipo === 'pong') { if (tPing) diag.rtt.push(performance.now() - tPing); tPing = 0; }
      else if (d.tipo === 'error' && d.codigo === 'llave') { localStorage.removeItem(LLAVE); mostrarEmparejar(d.error); }
    };
    ws.onclose = (e) => {
      if (grabando) terminarVoz(true);
      pcPendiente = false;
      if (e.code === 4001) { localStorage.removeItem(LLAVE); mostrarEmparejar('Este teléfono fue desconectado desde el PC. Escanea el QR otra vez.'); return; }
      pintarEstado('OFF');
      if (++fallosSeguidos === 5) explicarSinConexion();
      setTimeout(conectar, espera);
      espera = Math.min(15000, espera * 1.7);
    };
    ws.addEventListener('open', () => { fallosSeguidos = 0; });
  }
  // Tras ~20 s sin conectar, decir POR QUÉ y qué hacer (antes solo «Sin conexión con el PC» para siempre). Si el PC
  // cambió de dirección, esta app apunta a la vieja: la salida es volver a escanear el QR.
  let fallosSeguidos = 0;
  async function explicarSinConexion() {
    let e = null;
    try {
      const r = await fetch('/api/salud', { cache: 'no-store' });
      if ((r.headers.get('content-type') || '').includes('json')) return;   // el PC sí contesta: es un corte pasajero
      e = new Error('pc'); e.codigo = r.status;
    } catch (x) { e = new Error('red'); }
    aviso(mensajeFallo(e) + ' Si reinstaló JARVIS en el PC, su dirección pudo cambiar: en Ajustes pulse «Desconectar ' +
      'este teléfono» y escanee el QR nuevo del panel «Teléfono».');
  }
  const enviarWS = (o) => { if (ws && ws.readyState === 1) { ws.send(typeof o === 'string' || o instanceof ArrayBuffer ? o : JSON.stringify(o)); return true; } return false; };
  document.addEventListener('visibilitychange', () => {
    if (document.hidden && grabando) terminarVoz(false);     // al salir de la app el micrófono se cierra
    if (!document.hidden && (!ws || ws.readyState > 1)) conectar();
    if (!document.hidden && pcVivo) pedirPantalla();
    pantallaEncendida();
  });

  const ETIQUETA = { LISTENING: 'Escuchando', ARMED: 'En línea', ASLEEP: 'En reposo', THINKING: 'Pensando…', SPEAKING: 'Hablando',
                     MUTED: 'Micrófono del PC apagado', OFF: 'Sin conexión con el PC', CONECTANDO: 'Conectando…' };
  function pintarEstado(e) {
    estadoPC = e;
    document.body.dataset.estado = e;
    $('estadoTxt').textContent = ETIQUETA[e] || e;
    $('estado').className = 'estado' + (e === 'OFF' ? '' : e === 'CONECTANDO' || e === 'THINKING' ? ' espera' : ' on');
    pintarVoz();
    pintarEnviar();
    pintarConexion();
  }
  const ocupado = () => estadoPC === 'SPEAKING' || estadoPC === 'THINKING' || fuentes.length > 0;

  // ------------------------------------------------------------ modos (voz / chat / panel)
  const MODOS = ['voz', 'chat', 'panel'];
  function modo(m) {
    if (MODOS.indexOf(m) < 0) m = 'voz';
    if (m !== 'voz' && grabando && aj.forma === 'tocar') terminarVoz(false);
    aj.modo = m; guardarAj();
    document.body.dataset.modo = m;
    $('pVoz').hidden = m !== 'voz';
    $('pChat').hidden = m !== 'chat';
    $('pPanel').hidden = m !== 'panel';
    for (const b of [$('tabVoz'), $('tabChat'), $('tabPanel')]) {
      if (b.dataset.modo === m) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
    }
    if (m === 'chat') abajo(); else if (m === 'voz') medirLienzo();
    if (m !== 'panel' && pcVivo && !visorPantalla()) vivoPC(false);
    pantallaEncendida();
  }
  $('tabVoz').addEventListener('click', () => modo('voz'));
  $('tabChat').addEventListener('click', () => modo('chat'));
  $('tabPanel').addEventListener('click', () => modo('panel'));

  // Reloj
  function reloj() {
    const d = new Date();
    $('relojH').textContent = String(d.getHours()).padStart(2, '0');
    $('relojM').textContent = String(d.getMinutes()).padStart(2, '0');
    $('relojDia').textContent = d.toLocaleDateString('es-CO', { weekday: 'long' });
    $('relojFecha').textContent = d.toLocaleDateString('es-CO', { day: 'numeric', month: 'short' }).replace(/\./g, '');
    if (grabando) {
      const s = Math.floor((Date.now() - tSesion) / 1000);
      $('sesionTiempo').textContent = String(Math.floor(s / 60)).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0');
    }
  }
  reloj(); setInterval(reloj, 1000);

  // ------------------------------------------------------------ conversación (chat + transcripción de voz)
  const hora = (t) => new Date((t || Date.now() / 1000) * 1000).toLocaleTimeString('es-CO', { hour: 'numeric', minute: '2-digit' });
  const ICO_COPIAR = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>';
  function burbuja(rol, texto, t, error) {
    if (rol === 'jarvis' && !aj.texto && !error) return null;
    $('bienvenida').hidden = true;
    const el = document.createElement('div');
    el.className = 'msg ' + rol + (error ? ' error' : '');
    const b = document.createElement('div');
    b.className = 'burbuja';
    b.appendChild(document.createTextNode(texto || ''));      // un solo nodo de texto: ahí se añaden los trozos
    const meta = document.createElement('div');
    meta.className = 'meta';
    const h = document.createElement('span'); h.textContent = hora(t);
    meta.appendChild(h);
    if (rol === 'jarvis' && !error) {
      const c = document.createElement('button');
      c.type = 'button'; c.className = 'copiar'; c.innerHTML = ICO_COPIAR + '<span>Copiar</span>';
      c.setAttribute('aria-label', 'Copiar respuesta');
      c.addEventListener('click', () => copiar(b.textContent, c));
      meta.appendChild(c);
    }
    el.appendChild(b); el.appendChild(meta);
    $('conv').appendChild(el);
    abajo();
    return el;
  }
  async function copiar(texto, boton) {
    try { await navigator.clipboard.writeText(texto); } catch (e) {
      const t = document.createElement('textarea'); t.value = texto; document.body.appendChild(t); t.select();
      try { document.execCommand('copy'); } catch (_) {} t.remove();
    }
    const s = boton.querySelector('span'); s.textContent = 'Copiado'; setTimeout(() => { s.textContent = 'Copiar'; }, 1400);
  }
  function trozo(rol, t) {
    if (rol === 'jarvis' && vivo.usuario) { vivo.usuario.classList.remove('vivo'); vivo.usuario = null; }
    subtitulo(rol, t);
    let el = vivo[rol];
    if (!el) { el = burbuja(rol, '', 0); if (!el) return; el.classList.add('vivo'); vivo[rol] = el; }
    const b = el.firstChild;
    b.firstChild.nodeValue = (b.firstChild.nodeValue || '') + t;
    abajo();
  }
  // Transcripción del modo voz: la última frase del usuario y la respuesta en curso, con quién habla
  let subNuevo = { usuario: true, jarvis: true };
  function subtitulo(rol, t) {
    const p = rol === 'usuario' ? $('subUsuario') : $('subJarvis');
    if (rol === 'usuario' && subNuevo.usuario) { $('subJarvis').textContent = ''; $('trJarvis').hidden = true; subNuevo.jarvis = true; }
    if (subNuevo[rol]) { p.textContent = ''; subNuevo[rol] = false; }
    p.textContent += t;
    (rol === 'usuario' ? $('trUsuario') : $('trJarvis')).hidden = false;
    $('transcripcion').classList.toggle('responde', rol === 'jarvis');
    $('transcripcion').scrollTop = $('transcripcion').scrollHeight;
  }
  function limpiarTranscripcion() {
    $('subUsuario').textContent = ''; $('subJarvis').textContent = '';
    $('trUsuario').hidden = true; $('trJarvis').hidden = true;
  }
  function cerrarVivo() {
    for (const k in vivo) { if (vivo[k]) vivo[k].classList.remove('vivo'); vivo[k] = null; }
    subNuevo = { usuario: true, jarvis: true };
  }
  function abajo() { const c = $('conv'); c.scrollTop = c.scrollHeight; }
  function aviso(t) {
    burbuja('jarvis', t, 0, true);
    $('subUsuario').textContent = ''; $('trUsuario').hidden = true;
    $('subJarvis').textContent = t; $('trJarvis').hidden = false;
  }

  // Chat: escribir y enviar
  function mandarTexto(t) {
    desbloquearAudio();
    if (!enviarWS({ tipo: 'texto', texto: t })) { aviso('Sin conexión con el PC.'); return false; }
    cerrarVivo();
    return true;
  }
  function enviarTexto() {
    const t = ($('texto').value || '').trim();
    if (!t || !mandarTexto(t)) return;
    $('texto').value = ''; alto(); pintarEnviar();
  }
  function alto() { const t = $('texto'); t.style.height = '42px'; t.style.height = Math.min(140, Math.max(42, t.scrollHeight)) + 'px'; }
  function pintarEnviar() {
    const hay = !!$('texto').value.trim(), parar = !hay && ocupado();
    $('btnEnviar').disabled = !hay && !parar;
    $('btnEnviar').classList.toggle('parar', parar);
    $('icoEnviar').hidden = parar; $('icoParar').hidden = !parar;
    $('btnEnviar').setAttribute('aria-label', parar ? 'Que JARVIS se detenga' : 'Enviar');
  }
  $('btnEnviar').addEventListener('click', () => { if ($('texto').value.trim()) enviarTexto(); else if (ocupado()) parar(); });
  $('texto').addEventListener('input', () => { alto(); pintarEnviar(); });
  $('texto').addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey && !/Android|iPhone/.test(navigator.userAgent)) { e.preventDefault(); enviarTexto(); } });
  function parar() { cortarVoz(); enviarWS({ tipo: 'parar' }); }

  // ------------------------------------------------------------ atajos (chat y panel)
  const SVG = (p) => '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' + p + '</svg>';
  const ATAJOS = [
    { id: 'clima', txt: 'Clima', orden: '¿Cómo está el clima hoy?', ico: SVG('<path d="M17.5 19H9a7 7 0 1 1 6.71-9h1.79a4.5 4.5 0 1 1 0 9z"/>') },
    { id: 'noticias', txt: 'Noticias', orden: 'Dame las noticias del día.', ico: SVG('<path d="M4 4h13a2 2 0 0 1 2 2v13a1 1 0 0 0 2 0V8"/><path d="M4 4v14a2 2 0 0 0 2 2h14"/><path d="M8 8h6M8 12h6M8 16h4"/>') },
    { id: 'agenda', txt: 'Mi agenda', orden: '¿Qué tengo hoy en mi calendario?', ico: SVG('<rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/>') },
    { id: 'correo', txt: 'Correos', orden: '¿Tengo correos nuevos importantes?', ico: SVG('<rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 6-10 7L2 6"/>') },
    { id: 'whatsapp', txt: 'WhatsApp', orden: '¿Tengo mensajes de WhatsApp sin leer?', ico: SVG('<path d="M21 11.5a8.4 8.4 0 0 1-12.4 7.4L3 21l2.1-5.5A8.4 8.4 0 1 1 21 11.5z"/>') },
    { id: 'recordatorios', txt: 'Recordatorios', orden: '¿Qué recordatorios tengo pendientes?', ico: SVG('<path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.7 21a2 2 0 0 1-3.4 0"/>') },
    { id: 'musica', txt: 'Música', orden: 'Pausa o reanuda la música.', ico: SVG('<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>') },
    { id: 'pestanas', txt: 'Pestañas', orden: '¿Qué pestañas tengo abiertas en el navegador?', ico: SVG('<rect x="2" y="4" width="20" height="16" rx="2"/><path d="M2 9h20M8 4v5"/>') },
    { id: 'mirar', txt: 'Mira mi PC', orden: 'Mira lo que estoy haciendo en el PC y dime qué ves.', ico: SVG('<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>') },
  ];
  function botonAtajo(a, cls) {
    const b = document.createElement('button');
    b.type = 'button'; b.className = cls; b.setAttribute('role', 'listitem');
    b.innerHTML = a.ico;                                     // íconos fijos de la app
    const s = document.createElement('span'); s.textContent = a.txt; b.appendChild(s);
    b.addEventListener('click', () => {
      if (!mandarTexto(a.orden)) return;
      burbuja('usuario', a.orden, 0);
      vibrar(10);
      if (aj.modo === 'panel') { toast('Pedido a JARVIS: ' + a.txt); }
      else abajo();
    });
    return b;
  }
  ATAJOS.forEach((a) => { $('rejilla').appendChild(botonAtajo(a, 'atajo')); });
  ATAJOS.slice(0, 6).forEach((a) => { $('atajosChat').appendChild(botonAtajo(a, 'chip-atajo')); });

  // ------------------------------------------------------------ lo que JARVIS está haciendo (herramientas)
  const actividades = new Map();
  function actividad(d) {
    if (d.estado === 'trabajando' && d.titulo) actividades.set(d.clave, d.titulo);
    else actividades.delete(d.clave);
    pintarTrabajo();
  }
  function pintarTrabajo() {
    const t = Array.from(actividades.values());
    $('trabajo').hidden = !t.length;
    $('trabajoTxt').textContent = t.length ? t[t.length - 1] + '…' : '';
  }

  // ------------------------------------------------------------ cierre automático de las tarjetas
  // La tarjeta que llegó sola (bajo el núcleo, o a pantalla completa si así se configuró) se cierra cuando JARVIS
  // termina de hablar: 2 s después de callar, o 15 s si llegó con JARVIS ya callado; nunca antes de 8 s, y 25 s
  // desde el último toque si el usuario la está mirando. Las que abre el usuario a mano no se cierran solas.
  // Sigue en el chat y en «Recientes» para volver a abrirla.
  const CIERRE_MS = 2000, SIN_HABLA_MS = 15000, MIN_MS = 8000, LEYENDO_MS = 25000;
  let vozPC = 'LISTENING', auto = null;                     // auto = {t0, hablo, toque, t, visor}
  // «Habla» si suena voz aquí, o si el PC dice que habla/piensa Y hay señales recientes (audio, texto o estado).
  // Así, si por la red se pierde el aviso de «terminé», la ventana no se queda abierta para siempre.
  let tSenal = 0;
  const senal = () => { tSenal = Date.now(); };
  const jarvisHabla = () => fuentes.length > 0 || ((vozPC === 'SPEAKING' || vozPC === 'THINKING') && Date.now() - tSenal < 10000);
  function autoCerrar(visor) {
    if (auto) clearTimeout(auto.t);
    auto = { t0: Date.now(), hablo: false, toque: 0, t: null, visor: !!visor };
    vigilarCierre();
  }
  function vigilarCierre() {
    const a = auto;
    if (!a) return;
    clearTimeout(a.t); a.t = null;
    if (jarvisHabla()) { a.hablo = true; a.t = setTimeout(vigilarCierre, 2000); return; }   // se revisa cada 2 s
    const ahora = Date.now();
    const espera = Math.max(a.hablo ? CIERRE_MS : SIN_HABLA_MS, MIN_MS - (ahora - a.t0), a.toque ? LEYENDO_MS - (ahora - a.toque) : 0);
    a.t = setTimeout(() => {
      if (auto !== a) return;
      auto = null;
      if (a.visor) { if (!$('visor').hidden) cerrarVisor(); }
      else quitarEscenario();
    }, espera);
  }
  // Interrupción confirmada en el PC: la tarjeta abierta por voz se quita ya (las abiertas a mano no tienen `auto`).
  function cerrarAuto() {
    const a = auto;
    if (!a) return;
    clearTimeout(a.t);
    auto = null;
    if (a.visor) { if (!$('visor').hidden) cerrarVisor(); }
    else quitarEscenario();
  }
  function tocada() { if (auto) { auto.toque = Date.now(); vigilarCierre(); } }
  $('escenario').addEventListener('pointerdown', tocada);
  $('visor').addEventListener('pointerdown', tocada);
  let sinScroll = 0;                                         // el salto al principio al abrir no cuenta como «leyendo»
  $('visorCuerpo').addEventListener('scroll', () => { if (Date.now() > sinScroll) tocada(); }, { passive: true });

  // ------------------------------------------------------------ tarjetas visuales
  let recientes = [], ultimaPantalla = null, enEscenario = null;
  function tarjeta(m, historial) {
    if (!window.JT || !m || !m.clase) return;
    if (m.clase === 'pantalla') { pantallaLlego(m); return; }
    recientes = recientes.filter((x) => !(x.clase === m.clase && JSON.stringify(x.datos) === JSON.stringify(m.datos)));
    recientes.unshift(m); recientes = recientes.slice(0, 8);
    pintarRecientes();
    tarjetaEnChat(m);
    if (historial || !aj.tarjetas) return;
    vibrar([8, 40, 8]);
    abrirVisor(m, { completo: aj.tarjetasGrande, sola: true }); autoCerrar(true);   // ventana encima de todo
  }
  const ETQ_CLASE = { clima: 'Clima', noticias: 'Diario', perfil: 'Perfil', pantalla: 'PC' };
  function tarjetaEnChat(m) {
    $('bienvenida').hidden = true;
    const fila = document.createElement('div');
    fila.className = 'msg jarvis tarjeta-msg';
    const b = document.createElement('button');             // una fila delgada: la tarjeta se ve en la ventana emergente
    b.type = 'button'; b.className = 'tj-chip';
    b.setAttribute('aria-label', 'Abrir ' + JT.titulo(m));
    const k = document.createElement('i'); k.textContent = ETQ_CLASE[m.clase] || 'Ver';
    const tx = document.createElement('span');
    const t = document.createElement('b'); t.textContent = JT.titulo(m);
    const r = document.createElement('small'); r.textContent = JT.resumen(m) || 'Toque para abrir';
    tx.appendChild(t); tx.appendChild(r);
    b.appendChild(k); b.appendChild(tx);
    b.insertAdjacentHTML('beforeend', '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 3h6v6M21 3l-7 7M9 21H3v-6M3 21l7-7"/></svg>');
    b.addEventListener('click', () => abrirVisor(m));
    fila.appendChild(b);
    // Si JARVIS está respondiendo, la tarjeta va ANTES de su burbuja en curso (así se lee en orden).
    if (vivo.jarvis && vivo.jarvis.parentNode === $('conv')) $('conv').insertBefore(fila, vivo.jarvis);
    else $('conv').appendChild(fila);
    abajo();
  }
  function ponerEscenario(m) {
    const n = JT.compacta(m);
    if (!n) return;
    const e = $('escenario');
    e.textContent = '';
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'tj-boton';
    b.setAttribute('aria-label', 'Abrir ' + JT.titulo(m));
    b.appendChild(n);
    b.addEventListener('click', () => abrirVisor(m));
    const x = document.createElement('button');
    x.type = 'button'; x.className = 'escenario-x'; x.setAttribute('aria-label', 'Quitar la tarjeta');
    x.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M18 6 6 18M6 6l12 12"/></svg>';
    x.addEventListener('click', () => { if (auto && !auto.visor) { clearTimeout(auto.t); auto = null; } quitarEscenario(); });
    e.appendChild(b); e.appendChild(x);
    e.hidden = false;
    e.classList.remove('entra'); void e.offsetWidth; e.classList.add('entra');
    document.body.classList.add('con-tarjeta');
    enEscenario = m;
  }
  function quitarEscenario() {
    $('escenario').hidden = true; $('escenario').textContent = '';
    document.body.classList.remove('con-tarjeta');
    enEscenario = null;
  }
  function pintarRecientes() {
    const c = $('recientes');
    c.textContent = '';
    recientes.forEach((m) => {
      const b = document.createElement('button');
      b.type = 'button'; b.className = 'reciente';
      const t = document.createElement('b'); t.textContent = JT.titulo(m);
      const s = document.createElement('span'); s.textContent = JT.resumen(m);
      const k = document.createElement('i'); k.textContent = { clima: 'Clima', noticias: 'Diario', perfil: 'Perfil' }[m.clase] || '';
      b.appendChild(k); b.appendChild(t); b.appendChild(s);
      b.addEventListener('click', () => abrirVisor(m));
      c.appendChild(b);
    });
    $('bloqueRecientes').hidden = !recientes.length;
  }

  // Visor a pantalla completa
  let visorMsg = null, focoVisor = null;
  const visorPantalla = () => !!visorMsg && visorMsg.clase === 'pantalla' && !$('visor').hidden;
  // Por defecto es una ventana emergente encima de todo (no empuja nada de la pantalla); ⤢ la pasa a pantalla completa.
  // opc.completo: abrir ya a pantalla completa · opc.sola: llegó sola (JARVIS), no roba el foco del teclado.
  function modoVisor(completo) {
    $('visor').classList.toggle('emergente', !completo);
    $('icoAmpliar').hidden = completo; $('icoReducir').hidden = !completo;
    $('btnAmpliarVisor').setAttribute('aria-label', completo ? 'Ver como ventana' : 'Ver a pantalla completa');
  }
  function abrirVisor(m, opc) {
    opc = opc || {};
    const n = JT.completa(m);
    if (!n) return;
    if (!$('visor').hidden && visorMsg && visorMsg.clase === m.clase && m.clase === 'pantalla') {
      $('visorCuerpo').replaceChildren(n);                // cuadro nuevo del visor en vivo: sin animar
      visorMsg = m; return;
    }
    if (auto && auto.visor) { clearTimeout(auto.t); auto = null; }   // abierto a mano: no se cierra solo
    const yaAbierto = !$('visor').hidden;
    modoVisor(!!opc.completo);
    visorMsg = m;
    if (!yaAbierto) focoVisor = document.activeElement;
    $('visorTit').textContent = JT.titulo(m);
    sinScroll = Date.now() + 500;
    $('visorCuerpo').replaceChildren(n);
    $('visorCuerpo').scrollTop = 0;
    $('visor').dataset.clase = m.clase;
    $('visor').hidden = false;
    $('visor').classList.remove('entra'); void $('visor').offsetWidth; $('visor').classList.add('entra');
    if (!(opc.sola && document.activeElement === $('texto'))) $('btnCerrarVisor').focus({ preventScroll: true });
  }
  function cerrarVisor() {
    if (auto && auto.visor) { clearTimeout(auto.t); auto = null; }
    $('visor').hidden = true; $('visorCuerpo').textContent = '';
    const eraPantalla = visorMsg && visorMsg.clase === 'pantalla';
    visorMsg = null;
    if (eraPantalla && pcVivo && aj.modo !== 'panel') vivoPC(false);
    try { focoVisor && focoVisor.focus({ preventScroll: true }); } catch (e) {}
  }
  $('btnCerrarVisor').addEventListener('click', cerrarVisor);
  $('btnAmpliarVisor').addEventListener('click', () => { modoVisor($('visor').classList.contains('emergente')); tocada(); });
  $('visor').addEventListener('click', (e) => { if (e.target === $('visor') && $('visor').classList.contains('emergente')) cerrarVisor(); });   // tocar fuera cierra

  // ------------------------------------------------------------ la pantalla del PC
  let pcVivo = false, pcPendiente = false, tPC = 0, pcMonitor = null;
  function pedirPantalla() {
    if (pcPendiente) return;
    if (!enviarWS({ tipo: 'pantalla', monitor: pcMonitor, calidad: aj.pcCalidad, vivo: pcVivo })) { toast('Sin conexión con el PC.'); return; }
    pcPendiente = true;
    $('pcVisor').classList.add('cargando');
    clearTimeout(tPC);
    tPC = setTimeout(() => { pcPendiente = false; $('pcVisor').classList.remove('cargando'); if (pcVivo) pedirPantalla(); }, 9000);
  }
  function pantallaLlego(m) {
    const d = m.datos || {};
    pcPendiente = false; clearTimeout(tPC);
    $('pcVisor').classList.remove('cargando');
    ultimaPantalla = m;
    if (/^data:image\/(jpeg|png);base64,/.test(d.img || '')) { $('pcImg').src = d.img; $('pcImg').hidden = false; $('pcVacio').hidden = true; }
    $('pcTitulo').textContent = d.titulo ? 'Ventana activa: ' + d.titulo : '';
    $('pcInfo').textContent = new Date().toLocaleTimeString('es-CO', { hour: 'numeric', minute: '2-digit', second: '2-digit' });
    pintarMonitores(d.monitores || 1, d.monitor || 1);
    if (visorPantalla()) abrirVisor(m);                    // el visor abierto se actualiza en vivo
    if (d.origen === 'jarvis') {                           // la pidió JARVIS por voz: se enseña aunque esté en otro modo
      vibrar([8, 40, 8]);
      abrirVisor(m, { completo: aj.tarjetasGrande, sola: true }); autoCerrar(true);
    }
    if (pcVivo && !document.hidden) tPC = setTimeout(pedirPantalla, Math.max(600, (+aj.pcCada || 2) * 1000));
  }
  function pintarMonitores(n, actual) {
    const c = $('pcMonitores');
    c.hidden = n < 2;
    if (n < 2 || c.childElementCount === n) {
      c.querySelectorAll('button').forEach((b) => b.setAttribute('aria-checked', String(+b.dataset.v === actual)));
      return;
    }
    c.textContent = '';
    for (let i = 1; i <= n; i++) {
      const b = document.createElement('button');
      b.type = 'button'; b.setAttribute('role', 'radio'); b.dataset.v = String(i); b.textContent = 'Pantalla ' + i;
      b.setAttribute('aria-checked', String(i === actual));
      b.addEventListener('click', () => { pcMonitor = i; pedirPantalla(); });
      c.appendChild(b);
    }
  }
  function vivoPC(on) {
    pcVivo = !!on;
    $('pcVivo').setAttribute('aria-pressed', String(pcVivo));
    $('pcVivo').classList.toggle('activo', pcVivo);
    $('pcVivoMarca').hidden = !pcVivo;
    if (pcVivo) pedirPantalla(); else clearTimeout(tPC);
  }
  $('pcAhora').addEventListener('click', pedirPantalla);
  $('pcVivo').addEventListener('click', () => vivoPC(!pcVivo));
  $('pcGrande').addEventListener('click', () => { if (ultimaPantalla) abrirVisor(ultimaPantalla, { completo: true }); else pedirPantalla(); });
  $('pcVisor').addEventListener('click', () => { if (ultimaPantalla) abrirVisor(ultimaPantalla, { completo: true }); else pedirPantalla(); });
  $('btnVerPC').addEventListener('click', () => { modo('panel'); pedirPantalla(); });

  // ------------------------------------------------------------ voz de JARVIS (PCM 24 kHz)
  let ctxSalida = null, analizador = null, ganancia = null, siguiente = 0, fuentes = [], colchon = 0.15, sobra = null;
  // Salida. «Siempre por el altavoz» (por defecto en Android): la voz va directo al sonido normal del teléfono
  // (canal multimedia: altavoz, calidad completa, igual que en el PC). La otra ruta, por un <audio> con MediaStream,
  // Android la trata como una LLAMADA mientras el micrófono está abierto: a veces sale por el auricular y con el
  // filtro de voz telefónica (suena distinta). En iPhone se mantiene la ruta de siempre.
  const esAndroid = /Android/i.test(navigator.userAgent);
  let destStream = null;
  const salidaDirecta = () => aj.altavoz && esAndroid;
  function rutaSalida() {
    if (!ganancia) return;
    try { ganancia.disconnect(); } catch (e) {}
    const s = $('salida');
    if (!salidaDirecta()) {
      try {                                                  // por un <audio>: así el cancelador de eco la conoce
        if (!destStream) destStream = ctxSalida.createMediaStreamDestination();
        ganancia.connect(destStream);
        if (s.srcObject !== destStream.stream) s.srcObject = destStream.stream;
        if (s.paused) s.play().catch(() => {});
        return;
      } catch (e) {}
    }
    s.pause(); s.srcObject = null;
    ganancia.connect(ctxSalida.destination);
  }
  function desbloquearAudio() {
    if (!ctxSalida) {
      // A 24 kHz, la frecuencia del audio de Gemini: los trozos suenan tal cual y el navegador convierte a la del
      // teléfono una sola vez a la salida (de calidad). A otra frecuencia cada trozo se estiraría con interpolación lineal.
      try { ctxSalida = new (window.AudioContext || window.webkitAudioContext)({ sampleRate: 24000, latencyHint: 'playback' }); }
      catch (e) { try { ctxSalida = new AudioContext({ sampleRate: 24000 }); } catch (e2) { ctxSalida = new AudioContext(); } }
      analizador = ctxSalida.createAnalyser(); analizador.fftSize = 256; analizador.smoothingTimeConstant = .6;
      ganancia = ctxSalida.createGain(); ganancia.gain.value = aj.vol / 100;
      analizador.connect(ganancia);
      rutaSalida();
    }
    if (ctxSalida.state === 'suspended') ctxSalida.resume();
    const s = $('salida'); if (s.srcObject && s.paused) s.play().catch(() => {});
  }
  function sonar(buf) {
    if (!ctxSalida) return;                                   // sin un toque previo el navegador no deja sonar
    // Muestras de 16 bits: si un trozo llega con un byte suelto, ese byte se une al siguiente (antes se perdía el trozo)
    let u8 = new Uint8Array(buf);
    if (sobra !== null) { const j = new Uint8Array(u8.length + 1); j[0] = sobra; j.set(u8, 1); u8 = j; sobra = null; }
    if (u8.length % 2) { sobra = u8[u8.length - 1]; u8 = u8.slice(0, u8.length - 1); diag.impares++; }
    if (!u8.length) return;
    diag.trozos++; diag.bytes += u8.length; senal();
    const i16 = new Int16Array(u8.buffer, u8.byteOffset, u8.length / 2), f = new Float32Array(i16.length);
    for (let i = 0; i < i16.length; i++) f[i] = i16[i] / 32768;
    const b = ctxSalida.createBuffer(1, f.length, 24000);
    b.copyToChannel(f, 0);
    const s = ctxSalida.createBufferSource();
    s.buffer = b; s.connect(analizador);
    // Colchón contra los tirones de la red (por internet el audio llega a ráfagas): si la voz se quedó sin audio a
    // mitad de frase, el colchón crece (hasta 0,4 s) para que no vuelva a cortarse; en cada frase nueva baja un poco.
    const ahora = ctxSalida.currentTime;
    if (siguiente < ahora) {
      const hueco = ahora - siguiente;
      if (siguiente > 0 && hueco < 0.8) { colchon = Math.min(0.4, colchon + 0.06); diag.cortes++; }   // corte a mitad de frase
      else if (hueco > 2) colchon = Math.max(0.12, colchon - 0.02);                    // frase nueva
      siguiente = ahora + colchon;
    }
    s.start(siguiente);
    siguiente += b.duration;
    fuentes.push(s);
    if (fuentes.length === 1) { pintarVoz(); vigilarCierre(); }
    s.onended = () => { fuentes = fuentes.filter((x) => x !== s); if (!fuentes.length) { pintarVoz(); pintarEnviar(); vigilarCierre(); } };
  }
  function cortarVoz() { fuentes.forEach((s) => { try { s.stop(); } catch (e) {} }); fuentes = []; siguiente = 0; sobra = null; pintarVoz(); vigilarCierre(); }
  function tono(subir) {                                     // aviso suave al abrir / cerrar el micrófono
    if (!aj.tonos || !ctxSalida) return;
    const t = ctxSalida.currentTime, o = ctxSalida.createOscillator(), g = ctxSalida.createGain();
    o.type = 'sine';
    o.frequency.setValueAtTime(subir ? 620 : 880, t); o.frequency.exponentialRampToValueAtTime(subir ? 880 : 560, t + .12);
    g.gain.setValueAtTime(0, t); g.gain.linearRampToValueAtTime(.18, t + .02); g.gain.exponentialRampToValueAtTime(.001, t + .2);
    o.connect(g); g.connect(ganancia || ctxSalida.destination); o.start(t); o.stop(t + .22);
  }
  const vibrar = (ms) => { if (aj.vibrar && navigator.vibrate) navigator.vibrate(ms); };

  // ------------------------------------------------------------ micrófono
  let ctxMic = null, flujo = null, nodo = null, fuenteMic = null, analMic = null, abriendo = false;
  let tLimite = 0, nivelMic = 0, tVoz = 0, huboVoz = false, tSesion = 0;
  const UMBRAL = 0.12;                                      // nivel (0..1) a partir del cual cuenta como voz
  const WORKLET = `class C extends AudioWorkletProcessor{constructor(){super();this.b=[];}process(i){const c=i[0]&&i[0][0];
    if(c){for(let k=0;k<c.length;k++)this.b.push(c[k]);if(this.b.length>=640){const o=new Int16Array(this.b.length);
    for(let k=0;k<o.length;k++){const v=Math.max(-1,Math.min(1,this.b[k]));o[k]=v<0?v*32768:v*32767;}
    this.port.postMessage(o.buffer,[o.buffer]);this.b=[];}}return true;}}registerProcessor('pcm16',C);`;

  async function empezarVoz() {
    if (grabando || abriendo) return;
    desbloquearAudio();
    if (!navigator.mediaDevices || !window.isSecureContext) { aviso('El micrófono necesita una conexión segura. Abra la app con el enlace del QR.'); return; }
    if (!ws || ws.readyState !== 1) { aviso('Sin conexión con el PC.'); return; }
    abriendo = true;
    try {
      if (!flujo || !flujo.active) flujo = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
      if (!ctxMic) {
        ctxMic = new AudioContext({ sampleRate: 16000 });
        await ctxMic.audioWorklet.addModule(URL.createObjectURL(new Blob([WORKLET], { type: 'text/javascript' })));
      }
      if (ctxMic.state === 'suspended') await ctxMic.resume();
    } catch (e) { abriendo = false; aviso('No pude usar el micrófono: ' + (e.message || e.name)); return; }
    abriendo = false;
    if (aj.forma === 'tocar') cortarVoz();
    fuenteMic = ctxMic.createMediaStreamSource(flujo);
    analMic = ctxMic.createAnalyser(); analMic.fftSize = 256; analMic.smoothingTimeConstant = .5;
    nodo = new AudioWorkletNode(ctxMic, 'pcm16');
    nodo.port.onmessage = (m) => {
      if (!grabando) return;
      if (micMudo) { nivelMic = 0; return; }                 // silenciado: no sale nada del teléfono
      const i16 = new Int16Array(m.data); let s = 0;
      for (let k = 0; k < i16.length; k += 4) s += i16[k] * i16[k];
      nivelMic = Math.min(1, Math.sqrt(s / (i16.length / 4)) / 6000);
      const ahora = performance.now();
      if (nivelMic > UMBRAL) { tVoz = ahora; huboVoz = true; }
      // Red atascada (más de ~1,5 s de audio esperando salir): no se apila más, o JARVIS le oiría cada vez más tarde
      if (ws) diag.bufMax = Math.max(diag.bufMax, ws.bufferedAmount);
      if (ws && ws.bufferedAmount > 48000) { diag.micTirados++; return; }
      // Sin «interrumpir hablando», mientras JARVIS suena aquí se manda silencio (no puede oírse a sí mismo)
      enviarWS(!aj.interrumpir && fuentes.length ? new ArrayBuffer(m.data.byteLength) : m.data);
      if (aj.forma === 'tocar') {
        if (aj.auto && huboVoz && ahora - tVoz > 1400) terminarVoz(false);          // se calló: enviar
      } else if (ahora - tVoz > 180000 && !ocupado()) terminarVoz(false);          // 3 min en silencio: cerrar
    };
    fuenteMic.connect(analMic);
    fuenteMic.connect(nodo);
    grabando = true; huboVoz = false; micMudo = false; tVoz = performance.now(); tSesion = Date.now();
    enviarWS({ tipo: 'hablar_ini' });
    limpiarTranscripcion();
    clearTimeout(tLimite);
    if (aj.forma === 'tocar') tLimite = setTimeout(() => terminarVoz(false), 60000);   // nunca se queda abierto
    tono(true); vibrar(15);
    reloj();
    pintarVoz();
  }
  function terminarVoz(cancelar) {
    if (!grabando) return;
    grabando = false; nivelMic = 0; micMudo = false;
    clearTimeout(tLimite);
    try { fuenteMic && fuenteMic.disconnect(); nodo && nodo.disconnect(); } catch (e) {}
    nodo = null; fuenteMic = null; analMic = null;
    if (cancelar) { cortarVoz(); enviarWS({ tipo: 'parar' }); }
    enviarWS({ tipo: 'hablar_fin' });
    if (flujo) { flujo.getTracks().forEach((t) => t.stop()); flujo = null; }   // el micrófono se suelta de verdad (se apaga el indicador)
    tono(false); vibrar(10);
    pintarVoz();
  }
  function silenciarMic() {
    if (!grabando) return;
    micMudo = !micMudo;
    if (micMudo) enviarWS({ tipo: 'hablar_fin' }); else { enviarWS({ tipo: 'hablar_ini' }); tVoz = performance.now(); }
    vibrar(8);
    pintarVoz();
  }

  // Controles del modo voz. Fuera de conversación: Ver mi PC · Hablar · Escribir.
  // En conversación: Silenciar · Detener (solo si JARVIS responde) · Finalizar.
  const ICO = {
    pc: SVG('<rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/>'),
    mic: SVG('<rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 10a7 7 0 0 0 14 0M12 17v4"/>'),
    micOff: SVG('<path d="M2 2l20 20"/><path d="M9 9v1a3 3 0 0 0 5.1 2.1M15 9.3V5a3 3 0 0 0-5.9-.7"/><path d="M19 10a7 7 0 0 1-1.2 3.9M5 10a7 7 0 0 0 11.1 5.7M12 17v4"/>'),
    teclado: SVG('<rect x="2" y="5" width="20" height="14" rx="2"/><path d="M6 9h.01M10 9h.01M14 9h.01M18 9h.01M6 13h.01M18 13h.01M8 16h8"/>'),
    detener: '<svg viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2.5"/></svg>',
    colgar: SVG('<path d="M10.7 13.3a16 16 0 0 0 3.4 2.6l1.3-1.3a2 2 0 0 1 2.1-.4c.9.3 1.8.5 2.7.6a2 2 0 0 1 1.8 2v3a2 2 0 0 1-2.2 2A19.8 19.8 0 0 1 3.2 4.2 2 2 0 0 1 5.2 2h3a2 2 0 0 1 2 1.7c.1.9.3 1.8.6 2.7a2 2 0 0 1-.5 2.1L9 9.8" transform="rotate(135 12 12)"/>'),
    enviar: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M2.01 21 23 12 2.01 3 2 10l15 2-15 2z"/></svg>',
  };
  function dock(id, ico, txt, cls, deshabilitado) {
    const b = $(id);
    $(id + 'Ico').innerHTML = ico;                           // íconos fijos de la app
    $(id + 'Txt').textContent = txt;
    b.className = 'dock-btn' + (id === 'dkMedio' ? ' medio' : '') + (cls ? ' ' + cls : '');
    b.setAttribute('aria-label', txt);
    b.disabled = !!deshabilitado;
  }
  function pintarDock() {
    const continua = aj.forma === 'continua';
    if (!grabando) {
      dock('dkIzq', ICO.pc, 'Ver mi PC');
      if (ocupado()) dock('dkMedio', ICO.detener, 'Detener', 'peligro');
      else dock('dkMedio', ICO.mic, continua ? 'Conversar' : 'Hablar', 'primario', estadoPC === 'OFF' || estadoPC === 'CONECTANDO');
      dock('dkDer', ICO.teclado, 'Escribir');
    } else {
      dock('dkIzq', micMudo ? ICO.micOff : ICO.mic, micMudo ? 'Activar mic' : 'Silenciar', micMudo ? 'aviso' : '');
      if (continua) dock('dkMedio', ICO.detener, 'Detener', ocupado() ? 'peligro' : '', !ocupado());
      else dock('dkMedio', ICO.enviar, 'Enviar', 'primario');
      dock('dkDer', ICO.colgar, continua ? 'Finalizar' : 'Cancelar', 'colgar');
    }
  }
  $('dkIzq').addEventListener('click', () => { if (grabando) silenciarMic(); else { modo('panel'); pedirPantalla(); } });
  $('dkMedio').addEventListener('click', () => {
    if (!grabando) { if (ocupado()) parar(); else empezarVoz(); return; }
    if (aj.forma === 'continua') { if (ocupado()) parar(); } else terminarVoz(false);
  });
  $('dkDer').addEventListener('click', () => { if (grabando) terminarVoz(aj.forma === 'tocar'); else { modo('chat'); $('texto').focus(); } });

  function pintarVoz() {
    const orbe = $('orbe'), continua = aj.forma === 'continua';
    document.body.classList.toggle('escuchando', grabando && !micMudo);
    document.body.classList.toggle('mic-mudo', grabando && micMudo);
    orbe.classList.toggle('activo', grabando);
    let txt, aria;
    if (grabando && micMudo) { txt = 'Micrófono en silencio · toque «Activar mic» para seguir'; aria = 'Interrumpir a JARVIS'; }
    else if (grabando && ocupado()) { txt = estadoPC === 'THINKING' ? 'Procesando…' : 'JARVIS responde · toque el núcleo para interrumpir'; aria = 'Interrumpir a JARVIS'; }
    else if (grabando) { txt = continua ? 'Le escucho · hable cuando quiera' : 'Le escucho… toque para enviar'; aria = continua ? 'Terminar la conversación' : 'Enviar lo que dije'; }
    else if (estadoPC === 'OFF' || estadoPC === 'CONECTANDO') { txt = ETIQUETA[estadoPC]; aria = txt; }
    else if (estadoPC === 'THINKING') { txt = 'Procesando… toque para interrumpir'; aria = 'Interrumpir a JARVIS'; }
    else if (ocupado()) { txt = 'JARVIS responde · toque para interrumpir'; aria = 'Interrumpir a JARVIS'; }
    else { txt = continua ? 'Toque el núcleo para conversar con JARVIS' : 'Toque el núcleo para hablar con JARVIS'; aria = 'Hablar con JARVIS'; }
    $('vozEstado').textContent = txt;
    orbe.setAttribute('aria-label', aria);
    $('sesion').hidden = !grabando;
    $('sesionTxt').textContent = micMudo ? 'Micrófono en silencio' : (continua ? 'En conversación' : 'Grabando');
    $('sesion').classList.toggle('mudo', micMudo);
    pintarDock();
  }
  $('orbe').addEventListener('click', () => {
    if (grabando) {
      if (ocupado()) parar();                                 // interrumpe y sigue escuchando
      else if (micMudo) silenciarMic();                       // vuelve a escuchar
      else terminarVoz(false);                                // continua: cierra la conversación · tocar: envía
    } else if (ocupado()) { parar(); empezarVoz(); }          // interrumpir y escuchar de inmediato
    else empezarVoz();
  });
  $('orbe').addEventListener('contextmenu', (e) => e.preventDefault());

  // ------------------------------------------------------------ animación del núcleo (lienzo)
  const lienzo = $('ondas'), g2 = lienzo.getContext('2d');
  const N = 72, barras = new Float32Array(N), frec = new Uint8Array(128), tiempo = new Uint8Array(256);
  let nivelVis = 0, ondas = [], tOnda = 0;
  function medirLienzo() {
    const r = lienzo.getBoundingClientRect(), dpr = Math.min(2, window.devicePixelRatio || 1);
    if (!r.width) return;
    lienzo.width = Math.round(r.width * dpr); lienzo.height = Math.round(r.height * dpr);
  }
  if (window.ResizeObserver) new ResizeObserver(medirLienzo).observe(lienzo); else window.addEventListener('resize', medirLienzo);
  function dibujar(ahora) {
    requestAnimationFrame(dibujar);
    if (aj.modo !== 'voz' || document.hidden) return;
    if (lienzo.width !== lienzo.height) { medirLienzo(); if (lienzo.width !== lienzo.height) return; }   // aún sin medir
    const W = lienzo.width, c = W / 2, R = W * 0.29;
    // ¿qué suena? el usuario (micrófono) o JARVIS (salida)
    let fuente = null, objetivo = 0;
    const hablaJarvis = analizador && fuentes.length;
    if (grabando && !micMudo && analMic && !(hablaJarvis && nivelMic < UMBRAL)) { fuente = analMic; objetivo = nivelMic; }
    else if (hablaJarvis) {
      fuente = analizador;
      analizador.getByteTimeDomainData(tiempo);
      let s = 0; for (let i = 0; i < tiempo.length; i++) { const v = (tiempo[i] - 128) / 128; s += v * v; }
      objetivo = Math.min(1, Math.sqrt(s / tiempo.length) * 4);
    }
    nivelVis += (objetivo - nivelVis) * 0.25;
    $('orbe').style.setProperty('--nivel', nivelVis.toFixed(3));
    if (fuente) fuente.getByteFrequencyData(frec); else frec.fill(0);
    g2.clearRect(0, 0, W, W);
    g2.save(); g2.translate(c, c);
    const piensa = estadoPC === 'THINKING' || actividades.size > 0;
    // anillo HUD de reposo (marcas que giran despacio)
    g2.rotate(ahora / 9000);
    g2.strokeStyle = 'rgba(102,112,133,.22)'; g2.lineWidth = W * 0.003;
    for (let i = 0; i < 60; i++) {
      const a = i / 60 * Math.PI * 2, l = i % 5 ? R * 0.03 : R * 0.07;
      g2.beginPath(); g2.moveTo(Math.cos(a) * R * 1.62, Math.sin(a) * R * 1.62); g2.lineTo(Math.cos(a) * (R * 1.62 - l), Math.sin(a) * (R * 1.62 - l)); g2.stroke();
    }
    g2.rotate(-ahora / 9000);
    // pensando: dos arcos que giran en sentidos opuestos
    if (piensa) {
      g2.lineCap = 'round'; g2.shadowColor = '#667085'; g2.shadowBlur = W * 0.02;
      g2.strokeStyle = 'rgba(102,112,133,.9)'; g2.lineWidth = W * 0.008;
      const a = ahora / 380;
      g2.beginPath(); g2.arc(0, 0, R * 1.14, a, a + 1.4); g2.stroke();
      g2.beginPath(); g2.arc(0, 0, R * 1.14, a + Math.PI, a + Math.PI + 1.4); g2.stroke();
      g2.strokeStyle = 'rgba(102,112,133,.45)'; g2.lineWidth = W * 0.004;
      g2.beginPath(); g2.arc(0, 0, R * 1.26, -a * .7, -a * .7 + 2.2); g2.stroke();
      g2.shadowBlur = 0;
    }
    // ondas expansivas mientras escucha (más rápidas cuanto más fuerte se habla)
    if (grabando && !micMudo) {
      if (ahora - tOnda > 900 - nivelVis * 600) { ondas.push({ t: ahora }); tOnda = ahora; }
    }
    ondas = ondas.filter((o) => ahora - o.t < 1800);
    for (const o of ondas) {
      const p = (ahora - o.t) / 1800;
      g2.strokeStyle = `rgba(102,112,133,${(1 - p) * 0.5})`; g2.lineWidth = W * 0.004;
      g2.beginPath(); g2.arc(0, 0, R * (1.05 + p * 0.6), 0, Math.PI * 2); g2.stroke();
    }
    // barras de frecuencia alrededor del núcleo
    const bins = fuente === analMic ? 40 : 48;
    let alguna = false;
    for (let i = 0; i < N; i++) {
      const k = i < N / 2 ? i : N - 1 - i;                   // espejo: simétrico arriba/abajo
      const v = frec[2 + Math.floor(k / (N / 2) * bins)] / 255;
      barras[i] += ((fuente ? v : 0) - barras[i]) * 0.35;
      if (barras[i] > 0.01) alguna = true;
    }
    if (alguna || (grabando && !micMudo)) {
      g2.lineCap = 'round'; g2.lineWidth = W * 0.007;
      g2.shadowColor = '#667085'; g2.shadowBlur = W * 0.015;
      for (let i = 0; i < N; i++) {
        const a = i / N * Math.PI * 2 - Math.PI / 2, v = barras[i];
        const r0 = R * 1.06, r1 = r0 + R * 0.04 + v * R * 0.5;
        g2.strokeStyle = `rgba(${grabando && fuente === analMic ? '102,112,133' : '180,190,205'},${0.35 + v * 0.65})`;
        g2.beginPath(); g2.moveTo(Math.cos(a) * r0, Math.sin(a) * r0); g2.lineTo(Math.cos(a) * r1, Math.sin(a) * r1); g2.stroke();
      }
      g2.shadowBlur = 0;
    }
    g2.restore();
  }
  requestAnimationFrame(dibujar);

  // Pantalla encendida en el modo voz
  let bloqueo = null;
  async function pantallaEncendida() {
    const quiero = aj.pantalla && (aj.modo === 'voz' || pcVivo) && !document.hidden && !$('vApp').hidden;
    try {
      if (quiero && !bloqueo && navigator.wakeLock) { bloqueo = await navigator.wakeLock.request('screen'); bloqueo.addEventListener('release', () => { bloqueo = null; }); }
      else if (!quiero && bloqueo) { await bloqueo.release(); bloqueo = null; }
    } catch (e) { bloqueo = null; }
  }

  // ------------------------------------------------------------ instalar como app
  // Android (Chrome, Edge, Samsung Internet): el navegador avisa con «beforeinstallprompt» y el botón «Instalar»
  // lo instala directamente (el sistema pide una sola confirmación). iPhone/iPad: Safari no deja instalar desde un
  // botón; se enseñan los dos toques (Compartir → Añadir a pantalla de inicio) y se prepara el traspaso de la llave.
  const esApp = () => matchMedia('(display-mode: standalone)').matches || matchMedia('(display-mode: fullscreen)').matches || navigator.standalone === true;
  const esIOS = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const esSafariIOS = esIOS && !/CriOS|FxiOS|EdgiOS|OPiOS/.test(navigator.userAgent);
  const esIP = /^\d+\.\d+\.\d+\.\d+$|^\[/.test(location.hostname);
  let instalar = null;
  function textoInstalar() {
    if (esApp()) return '';
    if (instalar) return 'Un toque y queda en su pantalla de inicio, como una app.';
    if (esIP) return 'Esta dirección es local y el navegador no deja instalarla. En el PC abra el panel Teléfono y escanee el QR de ahí.';
    if (esIOS && !esSafariIOS) return 'En iPhone se instala desde Safari: abra este enlace en Safari.';
    if (esIOS) return 'Dos toques: Compartir y «Añadir a pantalla de inicio».';
    return 'Menú del navegador (⋮) → «Instalar aplicación».';
  }
  function pintarInstalar() {
    const no = +localStorage.getItem(NO_INSTALAR) || 0;
    const puede = !!instalar || esSafariIOS;
    $('instalar').hidden = esApp() || esIP || Date.now() < no || $('vApp').hidden;
    document.body.classList.toggle('con-instalar', !$('instalar').hidden);
    $('instalarTxt').textContent = textoInstalar();
    // El contenido deja exactamente el alto del aviso para que no tape los controles
    requestAnimationFrame(() => { if (!$('instalar').hidden) document.body.style.setProperty('--alto-instalar', ($('instalar').offsetHeight + 14) + 'px'); });
    $('btnInstalar').textContent = puede ? 'Instalar' : 'Cómo';
    $('instTxt').textContent = esApp() ? 'Sí, abierta como app' : textoInstalar();
    $('btnInstalar2').hidden = esApp() || !puede;
  }
  async function pedirInstalar() {
    if (instalar) {
      instalar.prompt();
      const r = await instalar.userChoice.catch(() => null);
      instalar = null;
      if (r && r.outcome === 'accepted') toast('Instalando JARVIS…');
      pintarInstalar();
      return;
    }
    if (esSafariIOS) {
      if (!enviarWS({ tipo: 'traspaso' })) { toast('Sin conexión con el PC: no puedo preparar la instalación.'); return; }
      $('guiaNota').textContent = 'Preparando…';
      $('guiaIOS').hidden = false;
      $('btnGuiaOk').focus({ preventScroll: true });
      return;
    }
    toast(textoInstalar());
  }
  // El PC dio el código: la app que se añada a la pantalla de inicio abrirá con él y quedará conectada.
  function prepararTraspaso(codigo) {
    if (!/^[\w-]{16,40}$/.test(codigo || '')) return;
    $('manifiesto').href = '/manifest.webmanifest?t=' + encodeURIComponent(codigo);
    history.replaceState(null, '', '/?t=' + encodeURIComponent(codigo));
    $('guiaNota').textContent = 'Listo. Hágalo en los próximos 30 minutos; al abrir la app ya estará conectada.';
  }
  $('btnGuiaOk').addEventListener('click', () => { $('guiaIOS').hidden = true; });
  $('guiaIOS').addEventListener('click', (e) => { if (e.target === $('guiaIOS')) $('guiaIOS').hidden = true; });
  window.addEventListener('beforeinstallprompt', (e) => { e.preventDefault(); instalar = e; pintarInstalar(); });
  window.addEventListener('appinstalled', () => { instalar = null; localStorage.setItem(NO_INSTALAR, String(Date.now() + 365 * 864e5)); pintarInstalar(); toast('JARVIS quedó instalado en su teléfono.'); });
  $('btnInstalar').addEventListener('click', pedirInstalar);
  $('btnInstalar2').addEventListener('click', pedirInstalar);
  $('btnNoInstalar').addEventListener('click', () => { localStorage.setItem(NO_INSTALAR, String(Date.now() + 3 * 864e5)); pintarInstalar(); });
  if ('serviceWorker' in navigator && window.isSecureContext) navigator.serviceWorker.register('/sw.js').catch(() => {});

  // ------------------------------------------------------------ ajustes
  function pintarConexion() {
    const h = location.hostname;
    $('conTipo').textContent = /\.ts\.net$/.test(h) ? 'Internet · dirección fija y segura' : esIP ? 'Dirección local' : 'Conexión directa';
    $('conDir').textContent = location.host;
    const ok = estadoPC !== 'OFF' && estadoPC !== 'CONECTANDO';
    $('conEstado').textContent = ok ? 'Conectado' : ETIQUETA[estadoPC] || '—';
    $('conEstado').className = 'chip ' + (ok ? 'ok' : 'aviso');
  }
  function aplicarAjustes() {
    $('optVoz').checked = aj.voz;
    $('optPC').disabled = !aj.voz;
    $('optPC').closest('.fila').classList.toggle('apagada', !aj.voz);
    $('optVol').value = aj.vol; $('volTxt').textContent = aj.vol + ' %';
    if (ganancia) ganancia.gain.value = aj.vol / 100;
    $('optTonos').checked = aj.tonos;
    $('optAltavoz').checked = aj.altavoz;
    $('optAltavoz').closest('.fila').hidden = !esAndroid;   // en iPhone no aplica
    $('optAuto').checked = aj.auto; $('optAuto').disabled = aj.forma !== 'tocar';
    $('filaAuto').classList.toggle('apagada', aj.forma !== 'tocar');
    $('optInterrumpir').checked = aj.interrumpir;
    $('optVibrar').checked = aj.vibrar;
    $('optPantalla').checked = aj.pantalla;
    $('optSubs').checked = aj.subs;
    $('optTexto').checked = aj.texto;
    $('optTarjetas').checked = aj.tarjetas;
    $('optTarjetasGrande').checked = aj.tarjetasGrande;
    $('optTarjetasGrande').disabled = !aj.tarjetas;
    $('optTarjetasGrande').closest('.fila').classList.toggle('apagada', !aj.tarjetas);
    $('ayudaForma').textContent = aj.forma === 'continua'
      ? 'Toque el núcleo una vez y converse como con el PC. «Finalizar» cierra la conversación.'
      : 'Toque para hablar y otra vez para enviar.';
    document.querySelectorAll('.segm[data-opt]').forEach((s) => s.querySelectorAll('[data-v]').forEach((b) => b.setAttribute('aria-checked', String(String(aj[s.dataset.opt]) === b.dataset.v))));
    document.body.classList.toggle('sin-subs', !aj.subs);
    document.body.classList.toggle('letra-grande', aj.letra === 'grande');
    if (!aj.tarjetas) quitarEscenario();
    pintarConexion(); pintarInstalar(); pintarVoz();
  }
  const interruptor = (id, clave, despues) => $(id).addEventListener('change', (e) => { aj[clave] = e.target.checked; guardarAj(); if (despues) despues(); aplicarAjustes(); });
  interruptor('optVoz', 'voz', () => { if (!aj.voz) cortarVoz(); else desbloquearAudio(); enviarWS({ tipo: 'ajustes', voz: aj.voz }); });
  $('optPC').addEventListener('change', (e) => enviarWS({ tipo: 'ajustes', silenciar_pc: e.target.checked }));
  $('optVol').addEventListener('input', (e) => { aj.vol = +e.target.value; guardarAj(); aplicarAjustes(); });
  interruptor('optTonos', 'tonos');
  interruptor('optAltavoz', 'altavoz', rutaSalida);
  interruptor('optAuto', 'auto');
  interruptor('optInterrumpir', 'interrumpir');
  interruptor('optVibrar', 'vibrar');
  interruptor('optPantalla', 'pantalla', pantallaEncendida);
  interruptor('optSubs', 'subs');
  interruptor('optTexto', 'texto');
  interruptor('optTarjetas', 'tarjetas');
  interruptor('optTarjetasGrande', 'tarjetasGrande');
  document.querySelectorAll('.segm[data-opt]').forEach((s) => s.addEventListener('click', (e) => {
    const b = e.target.closest('[data-v]'); if (!b) return;
    if (s.dataset.opt === 'forma' && grabando) terminarVoz(false);
    aj[s.dataset.opt] = b.dataset.v; guardarAj(); aplicarAjustes();
  }));
  const abrirHoja = () => { aplicarAjustes(); $('hoja').hidden = false; $('btnCerrarHoja').focus(); };
  const cerrarHoja = () => { $('hoja').hidden = true; $('btnAjustes').focus(); };
  $('btnAjustes').addEventListener('click', abrirHoja);
  $('btnCerrarHoja').addEventListener('click', cerrarHoja);
  $('hoja').addEventListener('click', (e) => { if (e.target === $('hoja')) cerrarHoja(); });
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    if (!$('escaner').hidden) cerrarEscaner();
    else if (!$('visor').hidden) cerrarVisor();
    else if (!$('guiaIOS').hidden) $('guiaIOS').hidden = true;
    else if (!$('hoja').hidden) cerrarHoja();
  });
  $('btnBorrarChat').addEventListener('click', () => {
    $('conv').querySelectorAll('.msg').forEach((x) => x.remove());
    $('bienvenida').hidden = false;
    recientes = []; pintarRecientes(); quitarEscenario(); limpiarTranscripcion();
    toast('Conversación borrada de este teléfono.');
  });
  $('btnOlvidar').addEventListener('click', () => {
    if (!confirm('¿Desconectar este teléfono de JARVIS? Tendrá que escanear el QR de nuevo.')) return;
    localStorage.removeItem(LLAVE); if (ws) { ws.onclose = null; ws.close(); } mostrarEmparejar();
  });

  // Atajos del icono (manifest «shortcuts») y «Compartir con JARVIS» (share_target, Android)
  let compartido = [params.get('texto'), params.get('enlace')].filter(Boolean).join(' ').trim().slice(0, 3000);
  const abrir = params.get('abrir');
  if (abrir || compartido) history.replaceState(null, '', location.pathname);

  document.addEventListener('pointerdown', desbloquearAudio, { once: true });
  window.addEventListener('hashchange', () => { if (/p=/.test(location.hash)) { if (ws) { ws.onclose = null; ws.close(); } arrancar(); } });
  aplicarAjustes();
  modo(MODOS.indexOf(abrir) >= 0 ? abrir : aj.inicio === 'ultimo' ? aj.modo : aj.inicio);
  pintarEnviar();
  arrancar().then(() => { pantallaEncendida(); if (abrir === 'panel') pedirPantalla(); });
})();

/* ===== Tema claro/oscuro (rebrand uxdam) — autocontenido, respeta preferencia guardada ===== */
(function () {
  try {
    var raiz = document.documentElement, LLAVE = 'jarvis-tema';
    function aplicar(t) {
      if (t === 'claro') raiz.setAttribute('data-theme', 'light');
      else raiz.removeAttribute('data-theme');
    }
    aplicar(localStorage.getItem(LLAVE) || 'oscuro');
    window.cambiarTema = function () {
      var nuevo = (localStorage.getItem(LLAVE) === 'claro') ? 'oscuro' : 'claro';
      localStorage.setItem(LLAVE, nuevo);
      aplicar(nuevo);
      return nuevo;
    };
  } catch (e) {}
})();
