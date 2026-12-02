(function () {
  var out = {};
  var ns = document.querySelectorAll('#sidebar .nav');
  for (var i = 0; i < ns.length; i++) {
    if (ns[i].getAttribute('data-page') === 'settings') { ns[i].click(); break; }
  }
  return new Promise(function (res) {
    setTimeout(function () {
      function cs(el, pseudo) { return el ? getComputedStyle(el, pseudo) : null; }
      var t = document.getElementById('matSelect');
      var menu = document.getElementById('matSelect-menu');
      var a = document.getElementById('appearSelect');
      var am = document.getElementById('appearSelect-menu');
      function B(e) { if (!e) return null; var r = e.getBoundingClientRect();
        return [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)]; }
      var on = document.querySelector('#matSelect-menu .dd-opt.on');
      var tcs = cs(t);
      out.dpr = window.devicePixelRatio;
      out.viewport = [innerWidth, innerHeight];
      out.natSelects = document.querySelectorAll('#page-settings select').length;
      out.trig = { tag: t && t.tagName, cls: t && t.className, role: t && t.getAttribute('role'),
                   box: B(t), h: tcs ? Math.round(t.getBoundingClientRect().height) : -1,
                   radius: tcs && tcs.borderTopLeftRadius, outline: tcs && tcs.outlineStyle,
                   bg: tcs && tcs.backgroundColor, line: tcs && tcs.borderTopColor,
                   text: t && t.textContent, dataV: t && t.getAttribute('data-v') };
      out.menu = { inBody: !!menu && menu.parentNode === document.body,
                   pos: cs(menu) && cs(menu).position, z: cs(menu) && cs(menu).zIndex,
                   radius: cs(menu) && cs(menu).borderTopLeftRadius,
                   bg: cs(menu) && cs(menu).backgroundColor,
                   shadow: cs(menu) && cs(menu).boxShadow,
                   hidden: menu && menu.hidden, box: B(menu),
                   opts: menu ? menu.querySelectorAll('.dd-opt').length : -1,
                   vals: menu ? [].map.call(menu.querySelectorAll('.dd-opt'), function (o) { return o.getAttribute('data-v'); }) : null };
      out.sel = on ? { v: on.getAttribute('data-v'),
                       bar: cs(on.querySelector('.dd-bar')).backgroundColor,
                       barBox: B(on.querySelector('.dd-bar')) } : null;
      out.appear = { tag: a && a.tagName, box: B(a), dataV: a && a.getAttribute('data-v'),
                     opts: am ? am.querySelectorAll('.dd-opt').length : -1,
                     texts: am ? [].map.call(am.querySelectorAll('.dd-opt .dd-tx'), function (e) { return e.textContent; }) : null };
      out.theme = document.documentElement.getAttribute('data-theme');
      res(JSON.stringify(out, null, 1));
    }, 700);
  });
})()
