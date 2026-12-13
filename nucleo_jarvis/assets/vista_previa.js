/* [MEJORA] Ventanita flotante "VIERNES está viendo": muestra en vivo la pantalla
   o la cámara mientras la vista en vivo está activa. Se puede arrastrar,
   agrandar con doble clic y cerrar con la X (apaga la vista en vivo). */
(function () {
  if (window.jvPipFrame) return;
  var css = `
  #jv-pip{position:fixed;right:18px;bottom:18px;width:300px;z-index:99999;
    background:rgba(4,14,24,.88);border:1px solid rgba(102,112,133,.55);border-radius:12px;
    box-shadow:0 0 18px rgba(102,112,133,.25),0 8px 28px rgba(0,0,0,.55);overflow:hidden;
    font-family:'Rajdhani','Segoe UI',sans-serif;color:#cffafe;user-select:none;
    opacity:0;transform:translateY(12px) scale(.96);transition:opacity .25s,transform .25s,width .2s;}
  #jv-pip.on{opacity:1;transform:none}
  #jv-pip.grande{width:520px}
  #jv-pip .bar{display:flex;align-items:center;gap:8px;padding:6px 10px;cursor:move;
    background:linear-gradient(90deg,rgba(102,112,133,.16),rgba(102,112,133,.03));
    border-bottom:1px solid rgba(102,112,133,.25);font-size:12px;letter-spacing:1.5px;text-transform:uppercase}
  #jv-pip .dot{width:8px;height:8px;border-radius:50%;background:#ef4444;box-shadow:0 0 8px #ef4444;
    animation:jvpulse 1.2s infinite}
  @keyframes jvpulse{50%{opacity:.35}}
  #jv-pip .txt{flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  #jv-pip .prof{display:none;font-size:10px;padding:1px 6px;border-radius:6px;
    background:rgba(250,204,21,.18);color:#fde68a;border:1px solid rgba(250,204,21,.4)}
  #jv-pip.profesor .prof{display:inline}
  #jv-pip button{background:none;border:0;color:#67e8f9;font-size:16px;cursor:pointer;padding:0 2px;line-height:1}
  #jv-pip button:hover{color:#fff}
  #jv-pip .vis{position:relative;background:#000;aspect-ratio:16/9}
  #jv-pip img{display:block;width:100%;height:100%;object-fit:contain}
  #jv-pip .vis::after{content:"";position:absolute;inset:0;pointer-events:none;
    background:repeating-linear-gradient(0deg,rgba(102,112,133,.05) 0 1px,transparent 1px 3px)}
  #jv-pip .esp{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;
    font-size:12px;color:#67e8f9;letter-spacing:1px}`;
  var st = document.createElement('style'); st.textContent = css;
  document.head.appendChild(st);

  var el = null, img = null, esp = null, txt = null, ocultarT = null;
  var TXT = { pantalla: 'Viendo su pantalla', camara: 'Viendo su c\u00e1mara' };

  function crear() {
    el = document.createElement('div'); el.id = 'jv-pip';
    el.innerHTML = '<div class="bar"><span class="dot"></span><span class="txt"></span>' +
      '<span class="prof">Profesor</span>' +
      '<button class="gr" title="Agrandar / achicar">&#x2922;</button>' +
      '<button class="x" title="Dejar de ver">&#x2715;</button></div>' +
      '<div class="vis"><img alt=""><div class="esp">CONECTANDO\u2026</div></div>';
    document.body.appendChild(el);
    img = el.querySelector('img'); esp = el.querySelector('.esp'); txt = el.querySelector('.txt');
    el.querySelector('.gr').onclick = function () { el.classList.toggle('grande'); };
    el.querySelector('.vis').ondblclick = function () { el.classList.toggle('grande'); };
    el.querySelector('.x').onclick = function () {
      try { window.pywebview.api.cerrar_vista_en_vivo(); } catch (e) {}
      window.jvPipOcultar();
    };
    // Arrastrar
    var bar = el.querySelector('.bar'), dx = 0, dy = 0, mov = false;
    bar.addEventListener('mousedown', function (e) {
      if (e.target.tagName === 'BUTTON') return;
      mov = true; var r = el.getBoundingClientRect(); dx = e.clientX - r.left; dy = e.clientY - r.top;
      e.preventDefault();
    });
    window.addEventListener('mousemove', function (e) {
      if (!mov) return;
      var x = Math.max(0, Math.min(window.innerWidth - el.offsetWidth, e.clientX - dx));
      var y = Math.max(0, Math.min(window.innerHeight - 40, e.clientY - dy));
      el.style.left = x + 'px'; el.style.top = y + 'px'; el.style.right = 'auto'; el.style.bottom = 'auto';
    });
    window.addEventListener('mouseup', function () { mov = false; });
  }

  window.jvPipMostrar = function (modo, profesor) {
    if (!el) crear();
    clearTimeout(ocultarT);
    el.style.display = '';
    txt.textContent = TXT[modo] || 'Viendo';
    el.classList.toggle('profesor', !!profesor);
    if (!img.getAttribute('src')) esp.style.display = '';
    requestAnimationFrame(function () { el.classList.add('on'); });
  };
  window.jvPipFrame = function (dataUrl, modo, profesor) {
    if (!el || !el.classList.contains('on')) window.jvPipMostrar(modo, profesor);
    else el.classList.toggle('profesor', !!profesor);
    img.src = dataUrl; esp.style.display = 'none';
  };
  window.jvPipOcultar = function () {
    if (!el) return;
    el.classList.remove('on');
    ocultarT = setTimeout(function () {
      el.style.display = 'none'; img.removeAttribute('src'); esp.style.display = '';
    }, 300);
  };
})();
