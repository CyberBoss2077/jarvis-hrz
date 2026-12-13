// ============ JARVIS-HRZ - Solo interfaz (sin funcionalidades) ============
// Este archivo contiene unicamente comportamiento visual: toggles, abrir/cerrar
// modales, autoajuste del textarea y mostrar/ocultar contrasenas.
// No hace peticiones de red ni guarda datos.

document.addEventListener('DOMContentLoaded', () => {

  // ----- Sidebar: expandir / contraer -----
  const sidebar = document.getElementById('sidebar');
  const btnExpand = document.getElementById('btnExpandSidebar');
  if (btnExpand && sidebar) {
    btnExpand.addEventListener('click', () => {
      sidebar.classList.toggle('expanded');
    });
  }

  const btnMenuMobile = document.getElementById('toggleSidebarMobile');
  if (btnMenuMobile && sidebar) {
    btnMenuMobile.addEventListener('click', () => {
      sidebar.classList.toggle('expanded');
    });
  }

  // ----- Botón cerrar de los modales: la "×" de texto pasa a la X en SVG del estilo HUD -----
  const _svgCerrar = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>';
  document.querySelectorAll('.panel-cerrar').forEach(b => {
    if (b.querySelector('svg')) return;
    b.innerHTML = _svgCerrar;
    if (!b.getAttribute('aria-label')) b.setAttribute('aria-label', 'Cerrar');
    if (!b.getAttribute('type')) b.setAttribute('type', 'button');
  });

  // ----- Apertura de modales desde la sidebar / header -----
  const aperturas = [
    { btn: 'btnConfigIconSidebar', overlay: 'configOverlay' },
    { btn: 'btnTelegramIconSidebar', overlay: 'telegramOverlay' },
    { btn: 'btnGoogle', overlay: 'googleOverlay' },
    { btn: 'btnSkills', overlay: 'skillsOverlay' },
    { btn: 'btnModoAcciones', overlay: 'accionesOverlay' },
  ];
  aperturas.forEach(({ btn, overlay }) => {
    const b = document.getElementById(btn);
    const o = document.getElementById(overlay);
    if (b && o) {
      b.addEventListener('click', () => o.classList.remove('hidden'));
    }
  });

  // ----- Cierre de modales (X, botones data-close, click fuera, ESC) -----
  document.querySelectorAll('[data-close]').forEach(btn => {
    btn.addEventListener('click', () => {
      const id = btn.getAttribute('data-close');
      const o = document.getElementById(id);
      if (o) o.classList.add('hidden');
    });
  });

  document.querySelectorAll('.overlay').forEach(overlay => {
    overlay.addEventListener('click', e => {
      if (e.target === overlay) overlay.classList.add('hidden');
    });
  });

  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    // Cierra SOLO el modal de encima (el de mayor z-index). Así, si hay un
    // modal anidado abierto (ej: gestor de API keys sobre Configuración), ESC
    // vuelve al de abajo en lugar de cerrar todo de golpe.
    const abiertos = Array.from(document.querySelectorAll('.overlay:not(.hidden)'));
    if (!abiertos.length) return;
    let arriba = abiertos[0];
    let mayor = -Infinity;
    abiertos.forEach(o => {
      const z = parseInt(window.getComputedStyle(o).zIndex, 10) || 0;
      if (z >= mayor) { mayor = z; arriba = o; }
    });
    arriba.classList.add('hidden');
  });

  // ----- Boton busqueda web (estado activo visual) -----
  const btnWeb = document.getElementById('btnBusquedaWeb');
  if (btnWeb) {
    btnWeb.addEventListener('click', () => btnWeb.classList.toggle('activo'));
  }

  // ----- Boton charla por voz (estado activo visual) -----
  const btnCharla = document.getElementById('voiceCharlaBtn');
  if (btnCharla) {
    btnCharla.addEventListener('click', () => btnCharla.classList.toggle('activo'));
  }

  // ----- Boton voz (rec visual) -----
  const btnVoz = document.getElementById('voiceBtn');
  if (btnVoz) {
    btnVoz.addEventListener('click', () => btnVoz.classList.toggle('recording'));
  }

  // ----- Autoajuste del textarea -----
  const userInput = document.getElementById('userInput');
  if (userInput) {
    userInput.addEventListener('input', () => {
      userInput.style.height = 'auto';
      userInput.style.height = Math.min(userInput.scrollHeight, 140) + 'px';
    });
  }

  // ----- Mostrar / ocultar contrasenas en los campos con icono ojo -----
  document.querySelectorAll('.btn-toggle-ojo').forEach(btn => {
    btn.addEventListener('click', () => {
      const wrap = btn.closest('.campo-token-con-ojo');
      if (!wrap) return;
      const input = wrap.querySelector('input');
      const ojoVer = btn.querySelector('.icono-ojo-ver');
      const ojoOcultar = btn.querySelector('.icono-ojo-ocultar');
      if (!input) return;
      const visible = input.type === 'text';
      input.type = visible ? 'password' : 'text';
      if (ojoVer) ojoVer.classList.toggle('hidden', !visible);
      if (ojoOcultar) ojoOcultar.classList.toggle('hidden', visible);
    });
  });

  // ----- Filtrado visual de la lista de skills -----
  const buscadorSkills = document.getElementById('busquedaSkills');
  if (buscadorSkills) {
    buscadorSkills.addEventListener('input', () => {
      const q = buscadorSkills.value.toLowerCase().trim();
      document.querySelectorAll('#skillsLista .skill-item').forEach(item => {
        const nombre = (item.dataset.skillName || '').toLowerCase();
        item.style.display = nombre.includes(q) ? '' : 'none';
      });
    });
  }

});

// ============ Tareas (gestión: crear, listar, completar, eliminar) ============
document.addEventListener('DOMContentLoaded', () => {
  const tareasOverlay = document.getElementById('tareasOverlay');
  const btnTareas = document.getElementById('btnTareasSidebar');

  function _escapeHtml(str) {
    return String(str || '').replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    })[c]);
  }

  function _formatearHora12h(hora) {
    // 'HH:MM' (24h) -> '9:20 pm'
    const m = /^(\d{1,2}):(\d{2})/.exec(hora || '');
    if (!m) return hora;
    let h = parseInt(m[1], 10);
    const min = m[2];
    const suf = h < 12 ? 'am' : 'pm';
    h = h % 12; if (h === 0) h = 12;
    return min === '00' ? (h + ' ' + suf) : (h + ':' + min + ' ' + suf);
  }

  function _formatearCuandoTarea(fecha, hora) {
    const partes = [];
    if (fecha) {
      try {
        const d = new Date(fecha + 'T00:00:00');
        // Si la fecha no es válida, mostrar el texto crudo sin romper la interfaz.
        if (isNaN(d.getTime())) {
          partes.push(fecha);
          if (hora) partes.push(_formatearHora12h(hora));
          return partes.join(' · ');
        }
        const hoy = new Date(); hoy.setHours(0, 0, 0, 0);
        const diff = Math.round((d - hoy) / 86400000);
        // Fecha completa: "domingo, 28 de junio"
        const fechaLarga = d.toLocaleDateString('es-ES', { weekday: 'long', day: 'numeric', month: 'long' });
        // Etiqueta relativa
        let etiqueta = '';
        if (diff === 0) etiqueta = 'Hoy';
        else if (diff === 1) etiqueta = 'Mañana';
        else if (diff === -1) etiqueta = 'Ayer';
        else if (diff >= 2 && diff <= 7) etiqueta = 'Próximo';
        if (etiqueta && diff >= 2 && diff <= 7) {
          // "Próximo jueves, 2 de julio"
          partes.push(etiqueta + ' ' + fechaLarga);
        } else if (etiqueta) {
          // "Hoy · domingo, 28 de junio"
          partes.push(etiqueta + ' · ' + fechaLarga);
        } else {
          partes.push(fechaLarga);
        }
      } catch (e) { partes.push(fecha); }
    }
    if (hora) partes.push(_formatearHora12h(hora));
    return partes.join(' · ');
  }

  // ----- Cambio de pestañas (Crear tarea / Mis tareas) -----
  function activarTab(nombre) {
    document.querySelectorAll('.tareas-tab').forEach(t => {
      t.classList.toggle('activa', t.dataset.tab === nombre);
    });
    document.querySelectorAll('.tareas-panel').forEach(p => {
      p.classList.toggle('activa', p.dataset.panel === nombre);
    });
    if (nombre === 'lista') recargarTareas();
  }
  document.querySelectorAll('.tareas-tab').forEach(tab => {
    tab.addEventListener('click', () => {
      // Al ir manualmente a "Crear tarea", limpiar cualquier edición en curso
      if (tab.dataset.tab === 'crear' && typeof _resetFormularioTarea === 'function') {
        _resetFormularioTarea();
      }
      activarTab(tab.dataset.tab);
    });
  });

  async function recargarTareas() {
    const cont = document.getElementById('tareasLista');
    if (!cont || !window.pywebview || !window.pywebview.api) return;
    try {
      const res = await window.pywebview.api.tareas_list();
      if (!res || !res.ok) { cont.innerHTML = '<div style="font-size:13px;color:var(--text-muted);">No se pudieron cargar las tareas.</div>'; return; }
      const items = (res.tareas || []).filter(t => !t.done);
      if (!items.length) {
        cont.innerHTML = '<div style="font-size:13px;color:var(--text-muted);">No tienes tareas pendientes.</div>';
        return;
      }
      cont.innerHTML = '';
      items.forEach(t => {
        const cuando = _formatearCuandoTarea(t.date, t.time);
        const row = document.createElement('div');
        row.className = 'tarea-item';
        row.innerHTML =
          '<div style="flex:1;min-width:0;">' +
            '<div style="font-size:14px;color:var(--text);overflow-wrap:anywhere;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;">' + _escapeHtml(t.description) + '</div>' +
            (cuando ? '<div style="font-size:12px;color:var(--text-muted);margin-top:2px;">' + _escapeHtml(cuando) + '</div>' : '') +
          '</div>' +
          '<button class="tarea-btn tarea-edit" title="Editar" style="color:#60a5fa;">' +
            '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/></svg>' +
          '</button>' +
          '<button class="tarea-btn tarea-done" title="Completar" style="color:#22c55e;">' +
            '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>' +
          '</button>' +
          '<button class="tarea-btn tarea-del" title="Eliminar" style="color:#ef4444;">' +
            '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18M19 6v14a2 2 0 01-2 2H7a2 2 0 01-2-2V6m3 0V4a2 2 0 012-2h4a2 2 0 012 2v2"/></svg>' +
          '</button>';
        row.querySelector('.tarea-edit').addEventListener('click', () => abrirEdicion(t));
        row.querySelector('.tarea-done').addEventListener('click', () => {
          const confirmar = window._mostrarConfirmacion;
          const accion = async () => {
            const r = await window.pywebview.api.tareas_complete(t.id);
            recargarTareas();
            if (window.mostrarToast) {
              const ok = r && r.ok;
              window.mostrarToast(
                ok ? '"' + t.description + '"' : (r && r.error) || 'No se pudo completar',
                ok ? 'success' : 'error',
                ok ? 'Tarea completada' : 'Error'
              );
            }
          };
          if (confirmar) {
            confirmar('¿Completar esta tarea?', '"' + t.description + '"', accion,
              { okText: 'Completar', okColor: '#16a34a' });
          } else {
            accion();
          }
        });
        row.querySelector('.tarea-del').addEventListener('click', () => {
          const confirmar = window._mostrarConfirmacion;
          const accion = async () => {
            const r = await window.pywebview.api.tareas_delete(t.id);
            recargarTareas();
            if (window.mostrarToast) {
              const ok = r && r.ok;
              window.mostrarToast(
                ok ? '"' + t.description + '"' : (r && r.error) || 'No se pudo eliminar',
                ok ? 'success' : 'error',
                ok ? 'Tarea eliminada' : 'Error'
              );
            }
          };
          if (confirmar) {
            confirmar('¿Eliminar esta tarea?', '"' + t.description + '" se eliminará de forma permanente.', accion,
              { okText: 'Eliminar', okColor: '#dc2626' });
          } else {
            accion();
          }
        });
        cont.appendChild(row);
      });
    } catch (e) {
      cont.innerHTML = '<div style="font-size:13px;color:var(--text-muted);">Error al cargar tareas.</div>';
    }
  }
  // Exponer para que el backend pueda refrescar la lista tras comandos de voz
  window.recargarTareas = recargarTareas;

  // Estado de edición: null = creando, o el id de la tarea en edición
  let _tareaEditandoId = null;

  function _resetFormularioTarea() {
    _tareaEditandoId = null;
    const desc = document.getElementById('tareaDesc');
    const fecha = document.getElementById('tareaFecha');
    const hora = document.getElementById('tareaHora');
    const titulo = document.getElementById('tareaFormTitulo');
    const btnCancelar = document.getElementById('btnCancelarEdicion');
    const btnAgregar = document.getElementById('btnAgregarTarea');
    if (desc) desc.value = '';
    if (fecha) fecha.value = '';
    if (hora) hora.value = '';
    if (titulo) titulo.style.display = 'none';
    if (btnCancelar) btnCancelar.style.display = 'none';
    if (btnAgregar) btnAgregar.textContent = 'Agregar tarea';
    // Reflejar los campos vacíos en los botones de fecha/hora.
    if (window._sincronizarTriggersTarea) window._sincronizarTriggersTarea();
  }

  function abrirEdicion(t) {
    _tareaEditandoId = t.id;
    const desc = document.getElementById('tareaDesc');
    const fecha = document.getElementById('tareaFecha');
    const hora = document.getElementById('tareaHora');
    const titulo = document.getElementById('tareaFormTitulo');
    const btnCancelar = document.getElementById('btnCancelarEdicion');
    const btnAgregar = document.getElementById('btnAgregarTarea');
    if (desc) desc.value = t.description || '';
    if (fecha) fecha.value = t.date || '';
    if (hora) hora.value = t.time || '';
    if (titulo) { titulo.textContent = 'Editando tarea'; titulo.style.display = 'block'; }
    if (btnCancelar) btnCancelar.style.display = 'inline-block';
    if (btnAgregar) btnAgregar.textContent = 'Guardar cambios';
    // Mostrar la fecha/hora de la tarea en los botones selectores.
    if (window._sincronizarTriggersTarea) window._sincronizarTriggersTarea();
    // Cambiar a la pestaña de formulario sin resetear
    document.querySelectorAll('.tareas-tab').forEach(tb => tb.classList.toggle('activa', tb.dataset.tab === 'crear'));
    document.querySelectorAll('.tareas-panel').forEach(p => p.classList.toggle('activa', p.dataset.panel === 'crear'));
    if (desc) desc.focus();
  }
  window.abrirEdicion = abrirEdicion;

  if (btnTareas && tareasOverlay) {
    btnTareas.addEventListener('click', () => {
      tareasOverlay.classList.remove('hidden');
      _resetFormularioTarea();
      activarTab('crear');
    });
  }

  const btnCancelarEdicion = document.getElementById('btnCancelarEdicion');
  if (btnCancelarEdicion) {
    btnCancelarEdicion.addEventListener('click', () => {
      _resetFormularioTarea();
      activarTab('lista');
    });
  }

  const btnAgregarTarea = document.getElementById('btnAgregarTarea');
  if (btnAgregarTarea) {
    btnAgregarTarea.addEventListener('click', async () => {
      const desc = document.getElementById('tareaDesc');
      const fecha = document.getElementById('tareaFecha');
      const hora = document.getElementById('tareaHora');
      const msg = document.getElementById('tareasMsg');
      const texto = (desc.value || '').trim();
      if (!texto) {
        if (window.mostrarToast) {
          window.mostrarToast('Escribe una descripción para la tarea.', 'error', 'Falta la descripción');
        }
        if (desc) desc.focus();
        return;
      }
      if (!fecha.value) {
        if (window.mostrarToast) {
          window.mostrarToast('Debes elegir una fecha para la tarea.', 'error', 'La fecha es obligatoria');
        }
        // El input es oculto: enfocar el botón selector, no el input.
        const trig = document.getElementById('tareaFechaTrigger');
        if (trig) trig.focus();
        return;
      }
      if (!window.pywebview || !window.pywebview.api) return;
      try {
        let r;
        const editando = _tareaEditandoId !== null;
        if (editando) {
          r = await window.pywebview.api.tareas_update(_tareaEditandoId, texto, fecha.value, hora.value || '');
        } else {
          r = await window.pywebview.api.tareas_add(texto, fecha.value, hora.value || '');
        }
        if (r && r.ok) {
          _resetFormularioTarea();
          activarTab('lista');
          if (window.mostrarToast) {
            window.mostrarToast('"' + texto + '"', 'success', editando ? 'Tarea actualizada' : 'Tarea agregada');
          }
        } else if (msg) {
          msg.style.color = '#ef4444'; msg.textContent = (r && r.error) || 'No se pudo guardar.';
        }
      } catch (e) {
        if (msg) { msg.style.color = '#ef4444'; msg.textContent = 'Error al guardar.'; }
      }
    });
  }

  // Enter en el campo de descripción agrega la tarea
  const tareaDescInput = document.getElementById('tareaDesc');
  if (tareaDescInput) {
    tareaDescInput.addEventListener('keydown', e => {
      if (e.key === 'Enter') { e.preventDefault(); if (btnAgregarTarea) btnAgregarTarea.click(); }
    });
  }
});

// ============ Recordatorios / Alarmas (crear, listar, editar, eliminar) ============
document.addEventListener('DOMContentLoaded', () => {
  const recOverlay = document.getElementById('recordatoriosOverlay');
  const btnRec = document.getElementById('btnRecordatoriosSidebar');

  // Recordatorios y alarmas viven en UNA sola sección: el tipo se elige en el formulario
  // (selector «Recordatorio / Alarma») y la lista muestra los dos juntos.
  // Tipo del formulario: 'reminder' (recordatorio) o 'alarm' (alarma).
  let _recModo = 'reminder';
  // Filtro de la lista «Programados»: 'todos' | 'reminder' | 'alarm'.
  let _recFiltro = 'todos';
  document.querySelectorAll('.rec-filtro').forEach((b) => b.addEventListener('click', () => {
    _recFiltro = b.dataset.filtro;
    document.querySelectorAll('.rec-filtro').forEach((x) => {
      const on = x === b; x.classList.toggle('activo', on); x.setAttribute('aria-pressed', String(on));
    });
    recargarRecordatorios();
  }));

  // Ajusta etiquetas y campos del formulario según el tipo elegido.
  function _aplicarModo(modo) {
    _recModo = (modo === 'alarm') ? 'alarm' : 'reminder';
    const esAlarma = _recModo === 'alarm';
    const tipo = document.getElementById('recTipo');
    if (tipo) tipo.value = _recModo;
    document.querySelectorAll('#recTipoSelector .rec-tipo-chip').forEach(ch => {
      ch.classList.toggle('activo', ch.dataset.tipo === _recModo);
    });
    const setText = (id, txt) => { const el = document.getElementById(id); if (el) el.textContent = txt; };
    setText('recDescLabel', esAlarma ? 'Nombre de la alarma' : '¿Qué debo recordarte?');
    const desc = document.getElementById('recDesc');
    if (desc) desc.placeholder = esAlarma ? 'Ej: despertar, salir al gimnasio...' : 'Ej: tomarme la pastilla';
    // El campo de acción es OPCIONAL y está disponible en ambos modos.
    const accionGrupo = document.getElementById('recAccionGrupo');
    if (accionGrupo) accionGrupo.style.display = 'block';
    const accionLabel = document.getElementById('recAccionLabel');
    if (accionLabel) {
      accionLabel.innerHTML = (esAlarma
        ? '¿Qué debe hacer JARVIS al sonar?'
        : '¿Qué debe hacer JARVIS al recordártelo?') +
        ' <span style="font-size:11px;color:var(--text-muted);">(opcional)</span>';
    }
    const accionTa = document.getElementById('recAccion');
    if (accionTa) {
      accionTa.placeholder = esAlarma
        ? 'Ej: dime la hora y léeme las noticias de deportes, abre Spotify...'
        : 'Ej: abre WhatsApp, léeme mi correo, pon música relajante... (déjalo vacío si solo quieres el aviso)';
    }
    const btnAgregar = document.getElementById('btnAgregarRec');
    if (btnAgregar && _recEditandoId === null) btnAgregar.textContent = esAlarma ? 'Crear alarma' : 'Crear recordatorio';
    // Opciones de repetición según el modo:
    // - Alarma: solo "Una vez" o "Se repite" (elige días).
    // - Recordatorio: Una vez / Cada día / Cada semana / Días específicos.
    const rep = document.getElementById('recRepetir');
    if (rep) {
      if (esAlarma) {
        rep.innerHTML =
          '<option value="none">Una vez</option>' +
          '<option value="weekdays">Se repite (elige días)</option>';
      } else {
        rep.innerHTML =
          '<option value="none">Una vez</option>' +
          '<option value="daily">Cada día</option>' +
          '<option value="weekly">Cada semana</option>' +
          '<option value="weekdays">Días específicos…</option>';
      }
      rep.value = 'none';
    }
    _actualizarVisibilidadDias();
  }

  function _escapeHtmlR(str) {
    return String(str || '').replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    })[c]);
  }

  function _formatearCuandoRec(iso) {
    // iso = 'YYYY-MM-DDTHH:MM:SS' -> 'Mañana · 5 de julio · 10:00 am'
    try {
      const d = new Date(iso);
      if (isNaN(d.getTime())) return iso;
      const hoy = new Date(); hoy.setHours(0, 0, 0, 0);
      const soloFecha = new Date(d); soloFecha.setHours(0, 0, 0, 0);
      const diff = Math.round((soloFecha - hoy) / 86400000);
      const fechaLarga = d.toLocaleDateString('es-ES', { weekday: 'long', day: 'numeric', month: 'long' });
      let h = d.getHours();
      const min = String(d.getMinutes()).padStart(2, '0');
      const suf = h < 12 ? 'am' : 'pm';
      h = h % 12; if (h === 0) h = 12;
      const horaTxt = (min === '00' ? h : h + ':' + min) + ' ' + suf;
      let etiqueta = '';
      if (diff === 0) etiqueta = 'Hoy';
      else if (diff === 1) etiqueta = 'Mañana';
      else if (diff >= 2 && diff <= 7) etiqueta = 'Próximo';
      const partes = [];
      if (etiqueta) partes.push(etiqueta);
      partes.push(fechaLarga);
      partes.push(horaTxt);
      return partes.join(' · ');
    } catch (e) { return iso; }
  }

  function _recTabActivar(nombre) {
    document.querySelectorAll('.rec-tab').forEach(t => {
      t.classList.toggle('activa', t.dataset.rectab === nombre);
    });
    document.querySelectorAll('.rec-panel').forEach(p => {
      p.classList.toggle('activa', p.dataset.recpanel === nombre);
    });
    if (nombre === 'lista') recargarRecordatorios();
  }
  document.querySelectorAll('.rec-tab').forEach(tab => {
    tab.addEventListener('click', () => {
      if (tab.dataset.rectab === 'crear') _resetFormularioRec();
      _recTabActivar(tab.dataset.rectab);
    });
  });

  async function recargarRecordatorios() {
    const cont = document.getElementById('recLista');
    if (!cont || !window.pywebview || !window.pywebview.api) return;
    try {
      // Sin filtro: recordatorios y alarmas juntos, los más próximos primero.
      const res = await window.pywebview.api.recordatorios_list(null);
      if (!res || !res.ok) { cont.innerHTML = '<div style="font-size:13px;color:var(--text-muted);">No se pudieron cargar.</div>'; return; }
      const todos = res.recordatorios || [];
      // Cuántos hay de cada tipo (se ven en los botones del filtro aunque estén vacíos).
      // Contadores: solo lo PENDIENTE (lo que ya sonó queda abajo como historial, sin contar).
      const pend = todos.filter((r) => !r.fired && r.enabled !== false);
      const nAl = pend.filter((r) => r.kind === 'alarm').length;
      const setN = (id, n) => { const el = document.getElementById(id); if (el) el.textContent = n ? ' ' + n : ''; };
      setN('recCuentaTodos', pend.length); setN('recCuentaReminder', pend.length - nAl); setN('recCuentaAlarm', nAl);
      const items = _recFiltro === 'todos' ? todos : todos.filter((r) => (r.kind === 'alarm') === (_recFiltro === 'alarm'));
      if (!items.length) {
        const vacio = _recFiltro === 'alarm' ? 'No tienes alarmas programadas.'
          : _recFiltro === 'reminder' ? 'No tienes recordatorios pendientes.' : 'No tienes recordatorios ni alarmas programados.';
        cont.innerHTML = '<div style="font-size:13px;color:var(--text-muted);">' + vacio + '</div>';
        return;
      }
      cont.innerHTML = '';
      items.forEach(r => {
        const cuando = _formatearCuandoRec(r.trigger_at);
        const esAlarma = r.kind === 'alarm';
        const activa = r.enabled !== false;
        const iconoColor = !activa ? 'var(--text-muted)' : (esAlarma ? '#f87171' : '#f59e0b');
        let repTxt = '';
        if (r.recurrence === 'daily') repTxt = ' · cada día';
        else if (r.recurrence === 'weekly') repTxt = ' · cada semana';
        else if (r.recurrence === 'weekdays' && Array.isArray(r.weekdays) && r.weekdays.length) {
          const _nd = ['Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb', 'Dom'];
          repTxt = ' · ' + r.weekdays.slice().sort((a, b) => a - b).map(d => _nd[d]).join(', ');
        }
        // Icono SVG (sin emojis): reloj de alarma o campana según el tipo.
        const svgAlarma = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="13" r="8"/><path d="M12 9v4l2 2"/><path d="M5 3 2 6"/><path d="m22 6-3-3"/><path d="M6.38 18.7 4 21"/><path d="M17.64 18.67 20 21"/></svg>';
        const svgCampana = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg>';
        const row = document.createElement('div');
        row.className = 'tarea-item' + (activa ? '' : ' rec-desactivada');
        const accionTxt = r.action_prompt ? r.action_prompt : '';
        const accionPrefijo = esAlarma ? 'Al sonar: ' : 'Al recordar: ';
        // Interruptor de activación (solo para alarmas, estilo teléfono).
        const toggleHtml = esAlarma
          ? '<label class="rec-switch" title="' + (activa ? 'Desactivar' : 'Activar') + '">' +
              '<input type="checkbox" class="rec-toggle"' + (activa ? ' checked' : '') + ' />' +
              '<span class="rec-switch-slider"></span>' +
            '</label>'
          : '';
        row.innerHTML =
          '<div style="flex:1;min-width:0;opacity:' + (activa ? '1' : '0.5') + ';">' +
            '<div style="font-size:14px;color:var(--text);overflow-wrap:anywhere;display:flex;align-items:center;gap:6px;">' +
              '<span style="color:' + iconoColor + ';flex-shrink:0;display:inline-flex;">' + (esAlarma ? svgAlarma : svgCampana) + '</span>' +
              '<span style="overflow-wrap:anywhere;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;">' + _escapeHtmlR(r.message) + '</span></div>' +
            '<div style="font-size:12px;color:var(--text-muted);margin-top:2px;">' + _escapeHtmlR(cuando + repTxt) +
              (activa ? '' : (r.fired ? (esAlarma ? ' · ya sonó' : ' · ya avisado') : ' · desactivada')) + '</div>' +
            (accionTxt ? '<div style="font-size:11px;color:var(--text-muted);margin-top:3px;font-style:italic;overflow-wrap:anywhere;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;">' + accionPrefijo + _escapeHtmlR(accionTxt) + '</div>' : '') +
          '</div>' +
          toggleHtml +
          '<button class="tarea-btn rec-edit" title="Editar" style="color:#60a5fa;">' +
            '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/></svg>' +
          '</button>' +
          '<button class="tarea-btn rec-del" title="Eliminar" style="color:#ef4444;">' +
            '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18M19 6v14a2 2 0 01-2 2H7a2 2 0 01-2-2V6m3 0V4a2 2 0 012-2h4a2 2 0 012 2v2"/></svg>' +
          '</button>';
        // Interruptor: activar/desactivar sin borrar.
        const toggleEl = row.querySelector('.rec-toggle');
        if (toggleEl) {
          toggleEl.addEventListener('change', async () => {
            const rr = await window.pywebview.api.recordatorios_toggle(r.id, toggleEl.checked);
            if (window.mostrarToast) {
              const ok = rr && rr.ok;
              window.mostrarToast(
                toggleEl.checked ? 'Alarma activada' : 'Alarma desactivada',
                ok ? 'success' : 'error',
                ok ? ('"' + r.message + '"') : 'Error');
            }
            recargarRecordatorios();
          });
        }
        row.querySelector('.rec-edit').addEventListener('click', () => _abrirEdicionRec(r));
        row.querySelector('.rec-del').addEventListener('click', () => {
          const confirmar = window._mostrarConfirmacion;
          const palabra = esAlarma ? 'alarma' : 'recordatorio';
          const accion = async () => {
            const rr = await window.pywebview.api.recordatorios_delete(r.id);
            recargarRecordatorios();
            if (window.mostrarToast) {
              const ok = rr && rr.ok;
              window.mostrarToast(ok ? '"' + r.message + '"' : (rr && rr.error) || 'No se pudo eliminar',
                ok ? 'success' : 'error', ok ? (esAlarma ? 'Alarma eliminada' : 'Recordatorio eliminado') : 'Error');
            }
          };
          if (confirmar) {
            confirmar('¿Eliminar esta ' + palabra + '?', '"' + r.message + '" se eliminará de forma permanente.', accion,
              { okText: 'Eliminar', okColor: '#dc2626' });
          } else { accion(); }
        });
        cont.appendChild(row);
      });
    } catch (e) {
      cont.innerHTML = '<div style="font-size:13px;color:var(--text-muted);">Error al cargar recordatorios.</div>';
    }
  }
  window.recargarRecordatorios = recargarRecordatorios;

  let _recEditandoId = null;
  let _recDiasSel = []; // días de la semana seleccionados (0=lunes..6=domingo)

  // Muestra/oculta el selector de días según la opción de repetición.
  function _actualizarVisibilidadDias() {
    const rep = document.getElementById('recRepetir');
    const grupo = document.getElementById('recDiasGrupo');
    if (grupo) grupo.style.display = (rep && rep.value === 'weekdays') ? 'block' : 'none';
  }

  function _pintarDiasSel() {
    document.querySelectorAll('#recDiasSelector .dia-chip').forEach(chip => {
      const d = parseInt(chip.dataset.dia, 10);
      chip.classList.toggle('activo', _recDiasSel.includes(d));
    });
  }

  const recRepetirSel = document.getElementById('recRepetir');
  if (recRepetirSel) recRepetirSel.addEventListener('change', _actualizarVisibilidadDias);

  document.querySelectorAll('#recDiasSelector .dia-chip').forEach(chip => {
    chip.addEventListener('click', () => {
      const d = parseInt(chip.dataset.dia, 10);
      const i = _recDiasSel.indexOf(d);
      if (i >= 0) _recDiasSel.splice(i, 1); else _recDiasSel.push(d);
      _recDiasSel.sort();
      _pintarDiasSel();
    });
  });
  const _atajoEntre = document.getElementById('recDiasEntreSemana');
  const _atajoFinde = document.getElementById('recDiasFinde');
  const _atajoTodos = document.getElementById('recDiasTodos');
  if (_atajoEntre) _atajoEntre.addEventListener('click', () => { _recDiasSel = [0,1,2,3,4]; _pintarDiasSel(); });
  if (_atajoFinde) _atajoFinde.addEventListener('click', () => { _recDiasSel = [5,6]; _pintarDiasSel(); });
  if (_atajoTodos) _atajoTodos.addEventListener('click', () => { _recDiasSel = [0,1,2,3,4,5,6]; _pintarDiasSel(); });

  function _resetFormularioRec() {
    _recEditandoId = null;
    _recDiasSel = [];
    const desc = document.getElementById('recDesc');
    const fecha = document.getElementById('recFecha');
    const hora = document.getElementById('recHora');
    const rep = document.getElementById('recRepetir');
    const accion = document.getElementById('recAccion');
    const titulo = document.getElementById('recFormTitulo');
    const btnCancelar = document.getElementById('btnCancelarRec');
    const btnAgregar = document.getElementById('btnAgregarRec');
    if (desc) desc.value = '';
    if (fecha) fecha.value = '';
    if (hora) hora.value = '';
    if (rep) rep.value = 'none';
    if (accion) accion.value = '';
    if (titulo) titulo.style.display = 'none';
    if (btnCancelar) btnCancelar.style.display = 'none';
    if (btnAgregar) btnAgregar.textContent = (_recModo === 'alarm') ? 'Crear alarma' : 'Crear recordatorio';
    _pintarDiasSel();
    _actualizarVisibilidadDias();
    if (window._sincronizarTriggersRec) window._sincronizarTriggersRec();
  }

  function _abrirEdicionRec(r) {
    _recEditandoId = r.id;
    // La edición hereda el modo del elemento.
    _aplicarModo(r.kind === 'alarm' ? 'alarm' : 'reminder');
    const desc = document.getElementById('recDesc');
    const fecha = document.getElementById('recFecha');
    const hora = document.getElementById('recHora');
    const rep = document.getElementById('recRepetir');
    const accion = document.getElementById('recAccion');
    const titulo = document.getElementById('recFormTitulo');
    const btnCancelar = document.getElementById('btnCancelarRec');
    const btnAgregar = document.getElementById('btnAgregarRec');
    if (desc) desc.value = r.message || '';
    if (accion) accion.value = r.action_prompt || '';
    // Separar el ISO en fecha y hora para los inputs
    try {
      const d = new Date(r.trigger_at);
      if (!isNaN(d.getTime())) {
        const yyyy = d.getFullYear();
        const mm = String(d.getMonth() + 1).padStart(2, '0');
        const dd = String(d.getDate()).padStart(2, '0');
        const hh = String(d.getHours()).padStart(2, '0');
        const mi = String(d.getMinutes()).padStart(2, '0');
        if (fecha) fecha.value = `${yyyy}-${mm}-${dd}`;
        if (hora) hora.value = `${hh}:${mi}`;
      }
    } catch (e) {}
    if (rep) rep.value = r.recurrence || 'none';
    _recDiasSel = Array.isArray(r.weekdays) ? r.weekdays.slice() : [];
    _pintarDiasSel();
    _actualizarVisibilidadDias();
    if (window._sincronizarTriggersRec) window._sincronizarTriggersRec();
    if (titulo) { titulo.textContent = (r.kind === 'alarm' ? 'Editando alarma' : 'Editando recordatorio'); titulo.style.display = 'block'; }
    if (btnCancelar) btnCancelar.style.display = 'inline-block';
    if (btnAgregar) btnAgregar.textContent = 'Guardar cambios';
    document.querySelectorAll('.rec-tab').forEach(tb => tb.classList.toggle('activa', tb.dataset.rectab === 'crear'));
    document.querySelectorAll('.rec-panel').forEach(p => p.classList.toggle('activa', p.dataset.recpanel === 'crear'));
    if (desc) desc.focus();
  }

  // Selector de tipo dentro del formulario (Recordatorio / Alarma).
  document.querySelectorAll('#recTipoSelector .rec-tipo-chip').forEach(ch => {
    ch.addEventListener('click', () => {
      if (ch.dataset.tipo === _recModo) return;
      _aplicarModo(ch.dataset.tipo);
      if (_recEditandoId !== null) {
        const btnAgregar = document.getElementById('btnAgregarRec');
        if (btnAgregar) btnAgregar.textContent = 'Guardar cambios';
      }
    });
  });

  // Un solo botón en la barra lateral abre la sección (formulario como recordatorio por defecto).
  if (btnRec && recOverlay) {
    btnRec.addEventListener('click', () => {
      recOverlay.classList.remove('hidden');
      _aplicarModo('reminder');
      _resetFormularioRec();
      _recTabActivar('crear');
    });
  }

  // Al cerrar el modal de recordatorios (X, click fuera, ESC), ocultar también los pickers.
  const _cerrarRecBtn = recOverlay ? recOverlay.querySelector('[data-close="recordatoriosOverlay"]') : null;
  function _ocultarPickers() {
    const c = document.getElementById('recCalendario');
    const r = document.getElementById('recReloj');
    if (c) c.classList.add('hidden');
    if (r) r.classList.add('hidden');
  }
  if (_cerrarRecBtn) _cerrarRecBtn.addEventListener('click', _ocultarPickers);
  if (recOverlay) recOverlay.addEventListener('click', e => { if (e.target === recOverlay) _ocultarPickers(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') _ocultarPickers(); });

  // Lo mismo para el modal de tareas, que usa los mismos selectores.
  const _tareasOv = document.getElementById('tareasOverlay');
  if (_tareasOv) {
    _tareasOv.querySelectorAll('[data-close="tareasOverlay"]').forEach(b => {
      b.addEventListener('click', _ocultarPickers);
    });
    _tareasOv.addEventListener('click', e => { if (e.target === _tareasOv) _ocultarPickers(); });
  }

  const btnCancelarRec = document.getElementById('btnCancelarRec');
  if (btnCancelarRec) {
    btnCancelarRec.addEventListener('click', () => {
      _resetFormularioRec();
      _recTabActivar('lista');
    });
  }

  const btnAgregarRec = document.getElementById('btnAgregarRec');
  if (btnAgregarRec) {
    btnAgregarRec.addEventListener('click', async () => {
      const desc = document.getElementById('recDesc');
      const fecha = document.getElementById('recFecha');
      const hora = document.getElementById('recHora');
      const tipo = document.getElementById('recTipo');
      const rep = document.getElementById('recRepetir');
      const accion = document.getElementById('recAccion');
      const esAlarma = _recModo === 'alarm';
      const texto = (desc.value || '').trim();
      if (!texto) {
        if (window.mostrarToast) window.mostrarToast(
          esAlarma ? 'Ponle un nombre a la alarma.' : 'Escribe qué debo recordarte.',
          'error', 'Falta la descripción');
        if (desc) desc.focus();
        return;
      }
      if (!fecha.value || !hora.value) {
        if (window.mostrarToast) window.mostrarToast('Elige la fecha y la hora.', 'error', 'Faltan datos');
        if (!fecha.value && fecha) fecha.focus(); else if (hora) hora.focus();
        return;
      }
      if (!window.pywebview || !window.pywebview.api) return;
      const triggerAt = fecha.value + 'T' + hora.value + ':00';
      // Salvaguarda: no permitir programar en el pasado.
      const dtSel = new Date(triggerAt);
      if (!isNaN(dtSel.getTime()) && dtSel.getTime() < Date.now()) {
        if (window.mostrarToast) window.mostrarToast('Ese momento ya pasó. Elige una fecha y hora futuras.', 'error', 'Momento no válido');
        return;
      }
      const kind = esAlarma ? 'alarm' : 'reminder';
      // El prompt de acción es opcional y aplica tanto a alarmas como recordatorios.
      const actionPrompt = accion ? (accion.value || '').trim() : '';
      // Días de la semana solo si la repetición es 'weekdays'.
      const recurrencia = rep.value;
      const dias = recurrencia === 'weekdays' ? _recDiasSel.slice() : [];
      if (recurrencia === 'weekdays' && dias.length === 0) {
        if (window.mostrarToast) window.mostrarToast('Selecciona al menos un día de la semana.', 'error', 'Faltan días');
        return;
      }
      try {
        let r;
        const editando = _recEditandoId !== null;
        if (editando) {
          r = await window.pywebview.api.recordatorios_update(_recEditandoId, texto, triggerAt, recurrencia, kind, actionPrompt, dias);
        } else {
          r = await window.pywebview.api.recordatorios_add(texto, triggerAt, kind, recurrencia, actionPrompt, dias);
        }
        if (r && r.ok) {
          _resetFormularioRec();
          _recTabActivar('lista');
          if (window.mostrarToast) {
            const titulo = editando
              ? (esAlarma ? 'Alarma actualizada' : 'Recordatorio actualizado')
              : (esAlarma ? 'Alarma creada' : 'Recordatorio creado');
            window.mostrarToast('"' + texto + '"', 'success', titulo);
          }
        } else if (window.mostrarToast) {
          window.mostrarToast((r && r.error) || 'No se pudo guardar.', 'error', 'Error');
        }
      } catch (e) {
        if (window.mostrarToast) window.mostrarToast('Error al guardar.', 'error', 'Error');
      }
    });
  }

  const recDescInput = document.getElementById('recDesc');
  if (recDescInput) {
    recDescInput.addEventListener('keydown', e => {
      if (e.key === 'Enter') { e.preventDefault(); if (btnAgregarRec) btnAgregarRec.click(); }
    });
  }

  // ══════════════ Selectores de FECHA y HORA (compartidos) ══════════════
  // El calendario y el reloj son ÚNICOS y se reutilizan: los usan tanto
  // recordatorios/alarmas como tareas. Cada campo se registra con sus
  // elementos y el popup se engancha al campo que lo abrió.
  const _MESES_CAL = ['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio',
    'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre'];

  const calPop = document.getElementById('recCalendario');
  const relojPop = document.getElementById('recReloj');

  // Campos registrados y campo que tiene el popup abierto ahora.
  const _camposPicker = [];
  let _campoFechaActivo = null;
  let _campoHoraActivo = null;

  // Atajos al campo de fecha/hora en uso (los popups son compartidos).
  const _fechaEls = () => _campoFechaActivo || {};
  const _horaEls = () => _campoHoraActivo || {};

  let _calMes = new Date().getMonth();
  let _calAnio = new Date().getFullYear();
  let _fechaSel = null; // Date seleccionada

  // Mover los popups a <body> para escapar del overflow:hidden y del backdrop-filter
  // del panel (que rompen position:fixed y recortan el contenido).
  if (calPop && calPop.parentElement !== document.body) document.body.appendChild(calPop);
  if (relojPop && relojPop.parentElement !== document.body) document.body.appendChild(relojPop);

  // Posiciona un popup (position:fixed) justo debajo de su trigger, sin salirse de la pantalla.
  function _posicionarPopup(trigger, pop) {
    const r = trigger.getBoundingClientRect();
    pop.style.visibility = 'hidden';
    pop.classList.remove('hidden');
    const pw = pop.offsetWidth;
    const ph = pop.offsetHeight;
    let left = r.left;
    let top = r.bottom + 6;
    if (left + pw > window.innerWidth - 8) left = window.innerWidth - pw - 8;
    if (left < 8) left = 8;
    // Si no cabe abajo, mostrar arriba del trigger.
    if (top + ph > window.innerHeight - 8) {
      top = r.top - ph - 6;
      if (top < 8) top = 8;
    }
    pop.style.left = left + 'px';
    pop.style.top = top + 'px';
    pop.style.visibility = 'visible';
  }

  function _fmtFechaTexto(d) {
    return `${d.getDate()} de ${_MESES_CAL[d.getMonth()]} de ${d.getFullYear()}`;
  }
  function _isoFecha(d) {
    const mm = String(d.getMonth() + 1).padStart(2, '0');
    const dd = String(d.getDate()).padStart(2, '0');
    return `${d.getFullYear()}-${mm}-${dd}`;
  }

  function _renderCalendario() {
    const titulo = document.getElementById('calTitulo');
    const grid = document.getElementById('calGrid');
    if (!titulo || !grid) return;
    titulo.textContent = `${_MESES_CAL[_calMes]} ${_calAnio}`;
    grid.innerHTML = '';
    // getDay(): 0=domingo. Queremos semana empezando en Lunes.
    const primerDia = new Date(_calAnio, _calMes, 1);
    let offset = (primerDia.getDay() + 6) % 7; // lunes=0
    const diasEnMes = new Date(_calAnio, _calMes + 1, 0).getDate();
    const hoy = new Date(); hoy.setHours(0, 0, 0, 0);
    for (let i = 0; i < offset; i++) {
      const v = document.createElement('div');
      v.className = 'cal-celda vacia';
      grid.appendChild(v);
    }
    for (let dia = 1; dia <= diasEnMes; dia++) {
      const celda = document.createElement('button');
      celda.type = 'button';
      celda.className = 'cal-celda';
      celda.textContent = dia;
      const fechaCelda = new Date(_calAnio, _calMes, dia);
      if (fechaCelda.getTime() === hoy.getTime()) celda.classList.add('hoy');
      if (_fechaSel && fechaCelda.getTime() === new Date(_fechaSel).setHours(0, 0, 0, 0)) {
        celda.classList.add('seleccionado');
      }
      // Deshabilitar días anteriores a hoy (no se puede programar en el pasado).
      const esPasado = fechaCelda.getTime() < hoy.getTime();
      if (esPasado) {
        celda.classList.add('deshabilitado');
        celda.disabled = true;
      } else {
        celda.addEventListener('click', () => {
          _fechaSel = fechaCelda;
          _aplicarFecha(fechaCelda);
          calPop.classList.add('hidden');
        });
      }
      grid.appendChild(celda);
    }
  }

  // Escribe la fecha elegida en el campo activo (input oculto + texto visible).
  function _aplicarFecha(d) {
    const els = _fechaEls();
    if (els.input) els.input.value = _isoFecha(d);
    if (els.texto) {
      els.texto.textContent = _fmtFechaTexto(d);
      els.texto.classList.add('tiene-valor');
    }
  }

  if (calPop) {
    document.getElementById('calPrev').addEventListener('click', (e) => {
      e.stopPropagation();
      _calMes--; if (_calMes < 0) { _calMes = 11; _calAnio--; }
      _renderCalendario();
    });
    document.getElementById('calNext').addEventListener('click', (e) => {
      e.stopPropagation();
      _calMes++; if (_calMes > 11) { _calMes = 0; _calAnio++; }
      _renderCalendario();
    });
    document.getElementById('calHoy').addEventListener('click', (e) => {
      e.stopPropagation();
      const hoy = new Date();
      _fechaSel = hoy; _calMes = hoy.getMonth(); _calAnio = hoy.getFullYear();
      _aplicarFecha(hoy);
      calPop.classList.add('hidden');
    });
    calPop.addEventListener('click', e => e.stopPropagation());
  }

  // ══════════════ Selector de HORA (reloj profesional) ══════════════
  const relojEsfera = document.getElementById('relojEsfera');
  const relojManecilla = document.getElementById('relojManecilla');
  const relojHHel = document.getElementById('relojHH');
  const relojMMel = document.getElementById('relojMM');
  let _relojHora = 12;      // 1..12
  let _relojMin = 0;        // 0..59
  let _relojAMPM = 'AM';
  let _relojModo = 'hora';  // 'hora' | 'min'

  function _pintarDisplay() {
    if (relojHHel) relojHHel.textContent = String(_relojHora).padStart(2, '0');
    if (relojMMel) relojMMel.textContent = String(_relojMin).padStart(2, '0');
    if (relojHHel) relojHHel.classList.toggle('activo', _relojModo === 'hora');
    if (relojMMel) relojMMel.classList.toggle('activo', _relojModo === 'min');
    const amBtn = document.getElementById('relojAM');
    const pmBtn = document.getElementById('relojPM');
    if (amBtn) amBtn.classList.toggle('activo', _relojAMPM === 'AM');
    if (pmBtn) pmBtn.classList.toggle('activo', _relojAMPM === 'PM');
    // Si la fecha es hoy y ya es de tarde (PM), deshabilitar AM (está en el pasado).
    const lim = _limitesSiHoy();
    if (amBtn) amBtn.classList.toggle('deshabilitado', !!(lim && lim.h >= 12));
  }

  const relojMinGrid = document.getElementById('relojMinGrid');

  function _renderReloj() {
    const lim = _limitesSiHoy();

    if (_relojModo === 'hora') {
      // Modo HORA: rueda con las 12 horas.
      if (relojPop) relojPop.classList.remove('modo-min');
      if (relojEsfera) relojEsfera.style.display = '';
      if (relojMinGrid) relojMinGrid.classList.remove('activa');
      if (!relojEsfera) return;
      relojEsfera.querySelectorAll('.reloj-punto').forEach(p => p.remove());
      const radioBase = 78, centro = 100;
      for (let val = 1; val <= 12; val++) {
        const ang = ((val % 12) / 12) * 2 * Math.PI - Math.PI / 2;
        const x = centro + radioBase * Math.cos(ang);
        const y = centro + radioBase * Math.sin(ang);
        const punto = document.createElement('div');
        punto.className = 'reloj-punto';
        punto.style.left = x + 'px';
        punto.style.top = y + 'px';
        punto.textContent = val;
        if (val === _relojHora) punto.classList.add('activo');
        if (lim && _to24h(val, _relojAMPM) < lim.h) punto.classList.add('deshabilitado');
        punto.addEventListener('click', (e) => {
          e.stopPropagation();
          _relojHora = val; _relojModo = 'min';
          _pintarDisplay(); _renderReloj();
          if (_horaEls().trigger) _posicionarPopup(_horaEls().trigger, relojPop);
        });
        relojEsfera.appendChild(punto);
      }
      _actualizarManecilla();
    } else {
      // Modo MINUTOS: cuadrícula con números normales 00–59.
      if (relojPop) relojPop.classList.add('modo-min');
      if (relojEsfera) relojEsfera.style.display = 'none';
      if (!relojMinGrid) return;
      relojMinGrid.classList.add('activa');
      relojMinGrid.innerHTML = '';
      const h24 = _to24h(_relojHora, _relojAMPM);
      for (let m = 0; m < 60; m++) {
        const celda = document.createElement('button');
        celda.type = 'button';
        celda.className = 'reloj-min-celda';
        celda.textContent = String(m).padStart(2, '0');
        if (m === _relojMin) celda.classList.add('activo');
        if (lim && (h24 < lim.h || (h24 === lim.h && m < lim.m))) celda.classList.add('deshabilitado');
        celda.addEventListener('click', (e) => {
          e.stopPropagation();
          _relojMin = m;
          _pintarDisplay(); _renderReloj();
        });
        relojMinGrid.appendChild(celda);
      }
    }
  }

  function _actualizarManecilla() {
    if (!relojManecilla) return;
    const deg = (_relojHora % 12) * 30;   // solo aplica al modo hora
    relojManecilla.style.transform = `translate(-50%, -100%) rotate(${deg}deg)`;
  }

  function _to24h(h12, ampm) {
    let h = h12 % 12;
    if (ampm === 'PM') h += 12;
    return h;
  }

  // ¿La fecha elegida es HOY? (para no permitir horas pasadas ese día).
  // Mira el campo de fecha del MISMO formulario que abrió el reloj.
  function _fechaElegidaEsHoy() {
    const inpF = _horaEls().inputFecha;
    if (!inpF || !inpF.value) return false;
    const d = new Date(inpF.value + 'T00:00:00');
    if (isNaN(d.getTime())) return false;
    const hoy = new Date(); hoy.setHours(0, 0, 0, 0);
    return d.getTime() === hoy.getTime();
  }

  // Minutos mínimos permitidos para la hora actualmente seleccionada (si es hoy).
  function _limitesSiHoy() {
    if (!_fechaElegidaEsHoy()) return null;
    const ahora = new Date();
    return { h: ahora.getHours(), m: ahora.getMinutes() };
  }

  if (relojPop) {
    const _reposReloj = () => {
      if (_horaEls().trigger) _posicionarPopup(_horaEls().trigger, relojPop);
    };
    relojHHel.addEventListener('click', (e) => { e.stopPropagation(); _relojModo = 'hora'; _pintarDisplay(); _renderReloj(); _reposReloj(); });
    relojMMel.addEventListener('click', (e) => { e.stopPropagation(); _relojModo = 'min'; _pintarDisplay(); _renderReloj(); _reposReloj(); });
    document.getElementById('relojAM').addEventListener('click', (e) => { e.stopPropagation(); _relojAMPM = 'AM'; _pintarDisplay(); _renderReloj(); });
    document.getElementById('relojPM').addEventListener('click', (e) => { e.stopPropagation(); _relojAMPM = 'PM'; _pintarDisplay(); _renderReloj(); });
    document.getElementById('relojConfirmar').addEventListener('click', (e) => {
      e.stopPropagation();
      const h24 = _to24h(_relojHora, _relojAMPM);
      // Validación: no permitir una hora en el pasado si la fecha elegida es hoy.
      const lim = _limitesSiHoy();
      if (lim && (h24 < lim.h || (h24 === lim.h && _relojMin < lim.m))) {
        if (window.mostrarToast) {
          window.mostrarToast('Esa hora ya pasó hoy. Elige una hora futura.', 'error', 'Hora no válida');
        }
        return;
      }
      const els = _horaEls();
      const val = `${String(h24).padStart(2, '0')}:${String(_relojMin).padStart(2, '0')}`;
      if (els.input) els.input.value = val;
      if (els.texto) {
        const suf = _relojAMPM.toLowerCase();
        els.texto.textContent = `${_relojHora}:${String(_relojMin).padStart(2, '0')} ${suf}`;
        els.texto.classList.add('tiene-valor');
      }
      relojPop.classList.add('hidden');
    });
    relojPop.addEventListener('click', e => e.stopPropagation());
  }

  // Cerrar los popups al hacer clic fuera
  document.addEventListener('click', () => {
    if (calPop) calPop.classList.add('hidden');
    if (relojPop) relojPop.classList.add('hidden');
  });

  // ── Registro de campos que usan estos selectores ──────────────────────────
  // Cada formulario (recordatorios, tareas) registra sus ids y comparte los
  // mismos popups. Así ambos se ven y se comportan igual.
  function _registrarCampoFechaHora(cfg) {
    const campo = {
      input:      document.getElementById(cfg.inputFecha),
      texto:      document.getElementById(cfg.textoFecha),
      trigger:    document.getElementById(cfg.triggerFecha),
      inputHora:  document.getElementById(cfg.inputHora),
      textoHora:  document.getElementById(cfg.textoHora),
      triggerHora: document.getElementById(cfg.triggerHora),
    };
    if (!campo.trigger && !campo.triggerHora) return null;

    // Abrir el calendario enganchado a ESTE campo.
    if (campo.trigger && calPop) {
      campo.trigger.addEventListener('click', (e) => {
        e.stopPropagation();
        if (relojPop) relojPop.classList.add('hidden');
        const yaAbierto = !calPop.classList.contains('hidden') && _campoFechaActivo === campo;
        if (yaAbierto) { calPop.classList.add('hidden'); return; }
        _campoFechaActivo = campo;
        _fechaSel = null;
        if (campo.input && campo.input.value) {
          const d = new Date(campo.input.value + 'T00:00:00');
          if (!isNaN(d.getTime())) { _fechaSel = d; _calMes = d.getMonth(); _calAnio = d.getFullYear(); }
        } else {
          const hoy = new Date();
          _calMes = hoy.getMonth(); _calAnio = hoy.getFullYear();
        }
        _renderCalendario();
        _posicionarPopup(campo.trigger, calPop);
      });
    }

    // Abrir el reloj enganchado a ESTE campo.
    if (campo.triggerHora && relojPop) {
      campo.triggerHora.addEventListener('click', (e) => {
        e.stopPropagation();
        if (calPop) calPop.classList.add('hidden');
        const yaAbierto = !relojPop.classList.contains('hidden') && _campoHoraActivo === campo;
        if (yaAbierto) { relojPop.classList.add('hidden'); return; }
        // El reloj escribe en el input de hora y valida contra la fecha del mismo campo.
        _campoHoraActivo = {
          input: campo.inputHora,
          texto: campo.textoHora,
          trigger: campo.triggerHora,
          inputFecha: campo.input,
        };
        if (campo.inputHora && campo.inputHora.value) {
          const [hh, mm] = campo.inputHora.value.split(':').map(Number);
          _relojAMPM = hh < 12 ? 'AM' : 'PM';
          _relojHora = (hh % 12) || 12;
          _relojMin = mm || 0;
        } else {
          const ahora = new Date();
          const h = ahora.getHours();
          _relojAMPM = h < 12 ? 'AM' : 'PM';
          _relojHora = (h % 12) || 12;
          _relojMin = ahora.getMinutes();
        }
        _relojModo = 'hora';
        _pintarDisplay();
        _renderReloj();
        _posicionarPopup(campo.triggerHora, relojPop);
      });
    }

    // Refleja en los botones los valores actuales de los inputs ocultos.
    campo.sincronizar = function () {
      if (campo.input && campo.texto) {
        const v = campo.input.value;
        const d = v ? new Date(v + 'T00:00:00') : null;
        if (d && !isNaN(d.getTime())) {
          campo.texto.textContent = _fmtFechaTexto(d);
          campo.texto.classList.add('tiene-valor');
        } else {
          campo.texto.textContent = 'Elegir fecha';
          campo.texto.classList.remove('tiene-valor');
        }
      }
      if (campo.inputHora && campo.textoHora) {
        const v = campo.inputHora.value;
        if (v) {
          const [hh, mm] = v.split(':').map(Number);
          const ampm = hh < 12 ? 'am' : 'pm';
          const h12 = (hh % 12) || 12;
          campo.textoHora.textContent = `${h12}:${String(mm).padStart(2, '0')} ${ampm}`;
          campo.textoHora.classList.add('tiene-valor');
        } else {
          campo.textoHora.textContent = 'Elegir hora';
          campo.textoHora.classList.remove('tiene-valor');
        }
      }
    };

    _camposPicker.push(campo);
    return campo;
  }

  // Recordatorios / alarmas
  const _campoRec = _registrarCampoFechaHora({
    inputFecha: 'recFecha', textoFecha: 'recFechaTexto', triggerFecha: 'recFechaTrigger',
    inputHora: 'recHora', textoHora: 'recHoraTexto', triggerHora: 'recHoraTrigger',
  });

  // Tareas (mismos selectores visuales)
  const _campoTarea = _registrarCampoFechaHora({
    inputFecha: 'tareaFecha', textoFecha: 'tareaFechaTexto', triggerFecha: 'tareaFechaTrigger',
    inputHora: 'tareaHora', textoHora: 'tareaHoraTexto', triggerHora: 'tareaHoraTrigger',
  });

  window._sincronizarTriggersRec = function () {
    if (_campoRec) _campoRec.sincronizar();
  };
  window._sincronizarTriggersTarea = function () {
    if (_campoTarea) _campoTarea.sincronizar();
  };
});

// Los paneles de Clima y Sismos viven en clima_sismos.js.

/* ===== Tema claro/oscuro (rebrand uxdam) — bloque autocontenido añadido al final ===== */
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
      var b = document.getElementById('jarvis-tema-btn');
      if (b) b.textContent = (nuevo === 'claro') ? '☀' : '☾';
      return nuevo;
    };
    function montarBoton() {
      if (document.getElementById('jarvis-tema-btn')) return;
      var b = document.createElement('button');
      b.id = 'jarvis-tema-btn';
      b.type = 'button';
      b.title = 'Cambiar tema claro / oscuro';
      b.textContent = (localStorage.getItem(LLAVE) === 'claro') ? '☀' : '☾';
      b.style.cssText = 'position:fixed;left:14px;bottom:14px;z-index:99999;width:40px;height:40px;' +
        'border-radius:50%;border:1px solid var(--border-light,rgba(128,128,128,.4));' +
        'background:var(--panel,#202531);color:var(--text,#e8e8e8);font-size:18px;line-height:1;' +
        'cursor:pointer;display:flex;align-items:center;justify-content:center;opacity:.7;' +
        'box-shadow:0 2px 10px rgba(0,0,0,.4);';
      b.onmouseenter = function () { b.style.opacity = '1'; };
      b.onmouseleave = function () { b.style.opacity = '.7'; };
      b.onclick = window.cambiarTema;
      document.body.appendChild(b);
    }
    if (document.body) montarBoton();
    else document.addEventListener('DOMContentLoaded', montarBoton);
  } catch (e) {}
})();
