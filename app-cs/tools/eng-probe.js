// 真机（WebView2）里读"界面材质"下拉的每一项：名字 + 说明。
// 用途：档位名是**壳发过来的**，只有真机才能证明"到底显示的是英文还是中文"。
// 壳网关从磁盘读 gui/ ⇒ 前端说明表也是最新的那份。
// 用法：node app-cs/tools/shellcdp.mjs --file app-cs/tools/eng-probe.js
(async function () {
  var out = {};

  // ① 切到设置页（侧栏项由页面脚本绑 click；没绑上就报出来，别装死）
  var ns = document.querySelectorAll('#sidebar .nav');
  out.navCount = ns.length;
  var hit = false;
  for (var i = 0; i < ns.length; i++) {
    if (ns[i].getAttribute('data-page') === 'settings') { ns[i].click(); hit = true; break; }
  }
  out.clickedSettings = hit;
  await new Promise(function (r) { setTimeout(r, 700); });

  var act = document.querySelector('.page.active');
  out.activePage = act ? act.id : '(无)';

  // ② 触发器
  var t = document.getElementById('matSelect');
  out.triggerFound = !!t;
  if (!t) { out.bodyHead = document.body.textContent.slice(0, 200); return JSON.stringify(out); }

  out.triggerText = (t.textContent || '').trim();
  out.triggerTag = t.tagName;

  // ③ 展开，读每一项（label 取文本节点，别把说明也算进去）
  t.click();
  await new Promise(function (r) { setTimeout(r, 550); });
  var m = document.getElementById('matSelect-menu');
  out.menuFound = !!m;
  if (m) {
    out.menuOpen = !m.hidden;
    out.rows = [].map.call(m.querySelectorAll('.dd-opt'), function (o) {
      var tx = o.querySelector('.dd-tx'), h = o.querySelector('.dd-h');
      var lb = '';
      if (tx) {
        for (var k = 0; k < tx.childNodes.length; k++) {
          if (tx.childNodes[k].nodeType === 3) lb += tx.childNodes[k].textContent;
        }
      }
      return (lb.trim() || '(空名)') + ' ｜ ' + (h ? h.textContent : '(无说明)');
    });
    out.onRow = (function () {
      var on = m.querySelector('.dd-opt.on');
      return on ? (on.textContent || '').replace(/\s+/g, ' ').trim() : '(无选中项)';
    })();
  }

  // ④ 负判据：页面上**看得见的地方**不该再有旧中文档位名与「最省电」。
  // 🔴 不能用 `body.textContent` —— 它连 `<script>` / `<style>` 里的**注释文本**都算进去，
  //    而源码注释里正大光明写着这些旧名（作为"改过什么"的说明）⇒ 必报假阳性。
  //    我第一次就是这么被自己的探针骗的（读到 oldZhHit="亚克力"，逐节点一查在 <script> 里、页面上根本没有）。
  //    正确做法：TreeWalker 走文本节点，跳过 SCRIPT / STYLE / TEMPLATE。
  var RE = /亚克力|云母|标签页|纯色|最省电/;
  var hits = [];
  var walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, null, false);
  var nd;
  while ((nd = walker.nextNode())) {
    var p = nd.parentElement;
    var tag = p ? p.tagName : '';
    if (/^(SCRIPT|STYLE|TEMPLATE)$/.test(tag)) continue;      // 注释/样式不算"看得见"
    var s = nd.nodeValue || '';
    if (RE.test(s)) hits.push({ tag: tag, text: s.replace(/\s+/g, ' ').trim().slice(0, 60) });
  }
  out.visibleZhHits = hits;
  out.oldZhFound = hits.length > 0;
  out.oldZhHit = hits.length ? hits[0].text : null;

  return JSON.stringify(out, null, 1);
})()
