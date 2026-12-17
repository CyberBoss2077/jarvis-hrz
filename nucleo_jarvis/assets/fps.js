// Sin GPU cada fotograma lo pinta el procesador: se limita a ~30 fps todo lo animado.
(function () {
  var pedir = window.requestAnimationFrame.bind(window), cancelar = window.cancelAnimationFrame.bind(window);
  var vivos = new Map(), n = 0;
  window.requestAnimationFrame = function (cb) {
    var id = ++n, p = { raf: 0 };
    p.t = setTimeout(function () { p.raf = pedir(function (ts) { vivos.delete(id); cb(ts); }); }, 25);
    vivos.set(id, p);
    return id;
  };
  window.cancelAnimationFrame = function (id) {
    var p = vivos.get(id);
    if (p) { clearTimeout(p.t); cancelar(p.raf); vivos.delete(id); }
  };
})();
