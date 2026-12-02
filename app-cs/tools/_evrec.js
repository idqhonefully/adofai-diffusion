(function () {
  // 🔴 重装要先摘掉上一批监听器：探针跑第二遍时，旧监听器还挂在 document 上，
  //    一个点击会被记成两条（第一次实测就看到"一下点击 5 条 mousedown"），
  //    人会以为用户点了 5 下。同一份页面反复装记录器时这条必须做对。
  if (window.__EVH) {
    window.__EVH.forEach(function (h) { document.removeEventListener(h[0], h[1], true); });
  }
  window.__EVH = [];
  window.__EV = [];
  window.__MM = null;
  var t0 = performance.now();
  function rec(type) {
    return function (e) {
      window.__EV.push({
        t: Math.round(performance.now() - t0), type: type, btn: e.button,
        x: Math.round(e.clientX), y: Math.round(e.clientY),
        tgt: String((e.target && (e.target.id || e.target.className || e.target.tagName)) || '?'),
        def: !!e.defaultPrevented
      });
    };
  }
  ['mousedown', 'mouseup', 'contextmenu', 'click', 'dblclick', 'auxclick'].forEach(function (t) {
    var fn = rec(t);
    window.__EVH.push([t, fn]);
    document.addEventListener(t, fn, true);
  });
  var mm = function (e) {
    window.__MM = { x: Math.round(e.clientX), y: Math.round(e.clientY),
                    tgt: String((e.target && (e.target.id || e.target.tagName)) || '?') };
  };
  window.__EVH.push(['mousemove', mm]);
  document.addEventListener('mousemove', mm, true);
  return '记录器已就位（旧监听器已摘）| dpr=' + devicePixelRatio + ' inner=' + innerWidth + 'x' + innerHeight;
})()
