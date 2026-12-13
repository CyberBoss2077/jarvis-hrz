/* Teléfono — panel para emparejar VIERNES con el móvil (motor/telefono.py). Python avisa con window.telefonoRefrescar(). */
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const api = () => (window.pywebview && window.pywebview.api) || null;
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  let _abierto = false, _datos = null, _t = null, _cuenta = null;

  // Cómo va la preparación del acceso por internet (Tailscale Funnel), estado a estado.
  const PASOS = {
    instalando: { sub: 'Preparando la conexión (solo la primera vez)…', girar: true },
    sesion: { sub: 'Paso 1 de 2 · conecta tu cuenta (gratis)', girar: true, enlace: true, boton: 'Iniciar sesión', accion: 'enlace' },
    iniciando: { sub: 'Abriendo el acceso…', girar: true },
    habilitar: { sub: 'Paso 2 de 2 · da el permiso en tu cuenta', girar: true, enlace: true, boton: 'Dar el permiso', accion: 'enlace' },
    activo: { sub: 'Dirección fija · segura · instalable', girar: false },
    apagado: { sub: 'Sin preparar', girar: false, boton: 'Activar', accion: 'publicar' },
    error: { sub: 'No se pudo abrir', girar: false, boton: 'Reintentar', accion: 'publicar' },
  };

  function nota(t, error) { const n = $('telNota'); n.textContent = t || ''; n.className = 'tel-nota' + (error ? ' error' : ''); }

  // Resultado de la comprobación desde internet (motor/telefono.py · probar_publico): el PC abre su propia dirección
  // como lo haría el teléfono. Así «Activo» ya no significa solo que Tailscale aceptó la orden.
  const VERIF = {
    verificando: { sub: 'Comprobando desde internet…', nota: 'Comprobando desde internet…' },
    ok: { sub: 'Comprobado desde internet ✓' },
    dns: { sub: 'Publicándose en internet…', nota: 'Publicando la dirección… espera unos minutos antes de escanear.' },
    reparando: { sub: 'Reparando la conexión…', nota: 'No respondía desde internet. Reparando…', error: true },
    fallo: { sub: 'No responde desde internet', error: true, boton: true },
    tls: { sub: 'No responde desde internet', error: true, boton: true },
    red: { sub: 'No responde desde internet', error: true, boton: true },
    reenvio: { sub: 'No responde desde internet', error: true, boton: true },
    http: { sub: 'No responde desde internet', error: true, boton: true },
  };

  async function cargar(nuevo) {
    const a = api();
    if (!a || !a.telefono_estado) return;
    _datos = nuevo ? await a.telefono_nuevo_codigo() : await a.telefono_estado();
    if (!_datos || !_datos.ok) { nota((_datos && _datos.error) || 'No disponible.', true); return; }
    $('telBadge').hidden = !(_datos.conectados || []).length;
    if (!_abierto) return;
    pintar();
  }

  function pintar() {
    const d = _datos;
    $('telSilenciar').checked = !!d.silenciar_pc;
    const net = d.internet || {};
    const paso = PASOS[net.estado] || PASOS.apagado;
    const listo = !!d.url;
    $('telConex').dataset.estado = listo ? 'activo' : net.estado || 'apagado';
    const ver = (net.verificacion || {});
    const v = listo ? VERIF[ver.estado] : null;
    $('telConexSub').textContent = listo ? (v ? v.sub : PASOS.activo.sub) : paso.sub;
    if (listo && v && v.error) $('telConex').dataset.estado = 'error';
    const btn = $('telAccion');
    btn.hidden = listo ? !(v && v.boton) : !paso.boton;
    if (listo && v && v.boton) { btn.textContent = 'Probar de nuevo'; btn.dataset.accion = 'verificar'; }
    else if (paso.boton) { btn.textContent = paso.boton; btn.dataset.accion = paso.accion || 'publicar'; }
    // Salida de emergencia: si el proveedor de identidad se niega a entrar dentro de una ventana de VIERNES.
    $('telNavegador').hidden = listo || !paso.enlace || !net.enlace;
    const espera = $('telQrEspera'), txt = $('telQrEsperaTxt');
    if (!listo && paso.enlace && net.qr_enlace) {
      // Tailscale pide aceptar algo en su web. Lo normal es el botón, que lo abre DENTRO de VIERNES; el QR está
      // aquí como segunda vía (hacerlo desde el teléfono) por si el proveedor de identidad lo bloquea.
      espera.hidden = true;
      if ($('telQr').getAttribute('src') !== net.qr_enlace) $('telQr').src = net.qr_enlace;
      $('telUrl').textContent = net.enlace;
    } else if (!listo) {
      espera.hidden = false;
      txt.textContent = net.aviso || paso.sub;
      espera.querySelector('i').hidden = !paso.girar;
      $('telUrl').textContent = '—';
    } else {
      espera.hidden = true;
      if ($('telQr').getAttribute('src') !== d.qr) $('telQr').src = d.qr;
      $('telUrl').textContent = d.url;
    }
    const extra = listo && net.aviso_nombre ? '\n' + net.aviso_nombre : '';
    if (d.error) nota(d.error, true);
    else if (!listo && paso.enlace && net.qr_enlace) nota('Pulsa el botón de abajo, o escanea este QR con el teléfono.');
    else if (listo && v && v.boton) nota('No responde desde internet. Pulsa «Probar de nuevo».' + extra, true);
    else if (listo && v && v.nota) nota(v.nota + extra, !!v.error);
    else nota(listo ? 'Funciona con datos móviles o cualquier Wi-Fi.' + extra : '');
    clearInterval(_cuenta);
    if (d.enlace) {
      let s = d.codigo_expira;
      const pie = () => { $('telSub').textContent = s > 0 ? `El código vence en ${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')} · un solo uso` : 'Código vencido: genera uno nuevo'; };
      pie(); _cuenta = setInterval(() => { s--; pie(); if (s <= 0) { clearInterval(_cuenta); cargar(); } }, 1000);
    }
    const on = new Set(d.conectados || []);
    const ICO = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><rect x="6" y="2" width="12" height="20" rx="2.5"/><path d="M11 18h2"/></svg>';
    $('telDisp').innerHTML = (d.dispositivos || []).map((x) => `
      <div class="tel-dev${on.has(x.id) ? ' on' : ''}"><span class="ico">${ICO}</span>
        <div><b>${esc(x.nombre)}</b><span>${on.has(x.id) ? 'Conectado ahora' : x.ultimo ? 'Última vez: ' + esc(x.ultimo) : 'Emparejado: ' + esc(x.creado)}</span></div>
        <button type="button" data-quitar="${esc(x.id)}" aria-label="Quitar ${esc(x.nombre)}">Quitar</button></div>`).join('')
      || '<div class="tel-vacio">Aún no hay teléfonos. Escanea el código para conectar el primero.</div>';
  }

  window.telefonoRefrescar = () => { clearTimeout(_t); _t = setTimeout(() => cargar(), 150); };

  function enganchar() {
    const ov = $('telefonoOverlay'), btn = $('btnTelefonoSidebar');
    if (!ov || !btn) return;
    btn.addEventListener('click', async () => {
      ov.classList.remove('hidden'); _abierto = true;
      const a = api();
      if (a && a.get_settings) { /* nada: la opción de silenciar viene del estado */ }
      await cargar();
    });
    new MutationObserver(() => { _abierto = !ov.classList.contains('hidden'); if (!_abierto) clearInterval(_cuenta); })
      .observe(ov, { attributes: true, attributeFilter: ['class'] });
    $('telAccion').addEventListener('click', async (e) => {
      const a = api();
      if (!a) return;
      if (e.currentTarget.dataset.accion === 'verificar') {
        nota('Comprobando desde internet…');
        const r = a.telefono_verificar ? await a.telefono_verificar() : null;
        if (r && !r.ok) nota(r.error || 'No se pudo comprobar.', true);
        cargar();
        return;
      }
      if (e.currentTarget.dataset.accion === 'enlace') {       // se abre dentro de VIERNES, sin salir de la app
        nota('Se abrió una ventana de Tailscale. Al terminar, ciérrala: VIERNES sigue solo.');
        const r = await a.telefono_abrir_enlace();
        if (r && !r.ok) nota(r.error || 'No pude abrir la ventana.', true);
        return;
      }
      nota('Preparando el acceso por internet…');
      const r = await a.telefono_publicar();
      if (r && !r.ok) nota(r.error || 'No se pudo preparar el acceso.', true);
      cargar();
    });
    $('telNavegador').addEventListener('click', () => api() && api().telefono_abrir_enlace(true));
    $('telNuevo').addEventListener('click', () => cargar(true));
    $('telCopiar').addEventListener('click', async () => {
      // Copia lo que está a la vista: el enlace de VIERNES, o el de Tailscale mientras falte aceptar algo.
      const url = (_datos && _datos.enlace) || ((_datos && _datos.internet || {}).enlace) || '';
      if (!url) return;
      try { await navigator.clipboard.writeText(url); nota(_datos.enlace ? 'Enlace copiado (incluye el código de un solo uso).' : 'Enlace de Tailscale copiado.'); } catch (e) { nota('No pude copiar.', true); }
    });
    $('telDisp').addEventListener('click', (e) => {
      const b = e.target.closest('[data-quitar]');
      if (!b) return;
      const fn = async () => { await api().telefono_quitar(b.dataset.quitar); cargar(); };
      if (window._mostrarConfirmacion) window._mostrarConfirmacion('¿Quitar este teléfono?', 'Dejará de poder hablar con VIERNES hasta que escanees el código otra vez.', fn, { okText: 'Quitar', okColor: '#dc2626' });
      else fn();
    });
    $('telSilenciar').addEventListener('change', (e) => api().telefono_silenciar_pc(e.target.checked));
    setTimeout(() => cargar(), 4000);                       // punto verde del botón si hay un teléfono conectado
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', enganchar); else enganchar();
})();
