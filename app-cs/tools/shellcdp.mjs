/* shellcdp.mjs —— 钻进**壳里那一份** WebView2 页面（不是另开一个像它的浏览器）。
 * ============================================================================
 * 为什么要这个：
 *   壳里的页面跑在 WebView2 里，外面看不见 DOM。要确认"这个坐标上到底是哪个元素"
 *   "这条消息页面到底发没发"，以前只有两条歪路：
 *     · 改页面加日志再赌一把（改的是发给主人的那一份）；
 *     · 用 Supermium 另开一份"像但不是同一份"的页面去推测。
 *   两条都会给出*看起来像结论*的东西。这里直接连壳的调试端口问本人。
 *
 * 前置：壳要带调试口起 —— 设环境变量 ADOFAI_SHELL_CDP=9222（默认不开，故意）。
 *
 * 用法：
 *   node app-cs/tools/shellcdp.mjs --list
 *   node app-cs/tools/shellcdp.mjs --eval "document.title"
 *   node app-cs/tools/shellcdp.mjs --file /tmp/probe.js          # 表达式太长就写文件
 *   node app-cs/tools/shellcdp.mjs --click 1488 20 --right       # 让**页面**收到一次右键
 *   node app-cs/tools/shellcdp.mjs --port 9223 --eval "1+1"
 *
 * 🔴 --click 走的是 CDP 的 Input 域（浏览器进程直接喂给渲染器），它**绕过**了
 *    WebView2 自己的非客户区判定。所以它只回答"页面侧监听器有没有接住"，
 *    不回答"真鼠标点下来系统会不会转交"。后者只能靠 wininteract-probe.py 的真鼠标。
 * ============================================================================
 */
const argv = process.argv.slice(2);
function opt(name, def) {
  const i = argv.indexOf('--' + name);
  return i >= 0 ? argv[i + 1] : def;
}
const has = (n) => argv.includes('--' + n);

const PORT = opt('port', '9222');
const RIGHT = has('right');

async function targets() {
  const r = await fetch(`http://127.0.0.1:${PORT}/json/list`);
  return await r.json();
}

let seq = 0;
const pending = new Map();

async function connect() {
  let list;
  try {
    list = await targets();
  } catch (e) {
    console.error(`✗ 连不上调试端口 ${PORT} —— 壳没起？忘了设 ADOFAI_SHELL_CDP？`);
    process.exit(2);
  }
  // 挑页面目标：壳里可能还有 devtools / service worker 之类
  const page = list.find((t) => t.type === 'page' && /^https?:/.test(t.url || ''))
            || list.find((t) => t.type === 'page');
  if (!page) {
    console.error('✗ 没找到 page 目标。现有目标：');
    for (const t of list) console.error(`   ${t.type}  ${t.url}`);
    process.exit(2);
  }
  if (has('list')) {
    console.log(`目标 ${list.length} 个，选用：${page.type}  ${page.url}`);
    for (const t of list) console.log(`   ${t.type}  ${t.url}`);
    process.exit(0);
  }
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((res, rej) => {
    ws.onopen = res;
    ws.onerror = () => rej(new Error('WebSocket 打不开 ' + page.webSocketDebuggerUrl));
  });
  ws.onmessage = (ev) => {
    let m;
    try { m = JSON.parse(ev.data); } catch (_) { return; }
    if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
  };
  const send = (method, params) => new Promise((res) => {
    const id = ++seq;
    pending.set(id, res);
    ws.send(JSON.stringify({ id, method, params: params || {} }));
  });
  ws.addEventListener('close', () => { });
  return { ws, send, page };
}

function showEval(m) {
  if (m.error) { console.log('✗ CDP 错误: ' + JSON.stringify(m.error)); return 1; }
  const r = m.result || {};
  if (r.exceptionDetails) {
    console.log('✗ 页面里抛异常: ' + (r.exceptionDetails.exception?.description
      || r.exceptionDetails.text));
    return 1;
  }
  const v = r.result || {};
  // returnByValue 时 value 是 JSON 化的值；字符串直接原样打，别套引号
  if (typeof v.value === 'string') console.log(v.value);
  else console.log(JSON.stringify(v.value, null, 2));
  return 0;
}

const { send, page } = await connect();
console.log(`# 目标: ${page.url}  (${page.webSocketDebuggerUrl.split('/').pop().slice(0, 24)}…)`);

let code = 0;
if (has('eval') || has('file')) {
  const expr = has('file')
    ? (await import('node:fs')).readFileSync(opt('file'), 'utf8')
    : opt('eval');
  const m = await send('Runtime.evaluate', {
    expression: expr, returnByValue: true, awaitPromise: true, userGesture: true,
  });
  code = showEval(m);
} else if (has('click')) {
  const i = argv.indexOf('--click');
  const x = Number(argv[i + 1]), y = Number(argv[i + 2]);
  const btn = RIGHT ? 'right' : 'left';
  const buttons = RIGHT ? 2 : 1;
  for (const type of ['mousePressed', 'mouseReleased']) {
    await send('Input.dispatchMouseEvent', { type, x, y, button: btn, buttons, clickCount: 1 });
    await new Promise((r) => setTimeout(r, 60));
  }
  const m = await send('Runtime.evaluate', {
    expression: `(function(){var e=document.elementFromPoint(${x},${y});` +
      `return '点(' + ${x} + ',' + ${y} + ')底下是 ' + (e ? (e.id||e.className||e.tagName) : 'null');})()`,
    returnByValue: true,
  });
  console.log('已发送页面级' + (RIGHT ? '右' : '左') + '键');
  showEval(m);
} else {
  console.log('用法：--list | --eval "<js>" | --file x.js | --click x y [--right]');
  code = 1;
}
process.exit(code);
