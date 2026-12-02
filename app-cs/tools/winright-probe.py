# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
"""winright-probe.py —— 「右键窗口按钮 → 系统原生菜单」这条路的**记账式**实测。

为什么不是 wininteract-probe.py 那条就够了：
    它给出的是"没有"，但没有**归因**——"页面没收到右键"和"右键落到了别的元素上"
    在它的读数里长得一模一样（只数宿主日志的条数，看不出这一下落在谁身上）。

这个探针把三侧证据摆在一起，能对上号才算数：
    · 页面侧：用壳的调试口（ADOFAI_SHELL_CDP）往**壳里那份**页面装事件记录器，
      记下每个 mousedown / mouseup / contextmenu 的目标元素与坐标。
      （不是另开一个"像它"的浏览器 —— 测的和给的要同一份。）
    · 系统侧：ctypes 移动真鼠标注入左右键，读宿主日志。
    · 系统侧（独立于我们的日志）：枚举窗口找 `#32768` —— 系统菜单弹窗的类名。
      它出现了，就是"Windows 真的弹了自己那份菜单"的**直接**证据，
      不依赖我们自己的 Log.Write 有没有写对。
    · 对照组：同一坐标先左键一下（已知能成）再右键。左键能记到、右键记不到，
      才能说是"右键这条路的问题"，而不是"这个坐标根本没人收"。

🔴 前置：**壳必须是前台**。真人是先点窗口再右键的，前台锁会改变点击的投递语义
    （对非前台窗口的第一下点击可能被"激活"吃掉）。所以探针会先自己抢前台（借前台
    线程的输入队列，和壳里 ShowSystemMenu 用的是同一招），抢不到就拒绝给结论。

用法：<REPO>/python313/python.exe app-cs/tools/winright-probe.py
前置：壳要带 ADOFAI_SHELL_CDP=9222 起（默认不开调试口，这是故意的）。
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
LOG = os.path.join(REPO, "logs", "app.log")
TITLE = "ADOFAI Studio"
CDP_PORT = os.environ.get("ADOFAI_SHELL_CDP", "9222")

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
try:
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))     # PER_MONITOR_AWARE_V2
except Exception:
    user32.SetProcessDPIAware()

# ---- ctypes 原型：x64 上 HWND 必须 c_void_p，否则 -1 会被截成 32 位（踩过）----
user32.FindWindowW.restype = ctypes.c_void_p
user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
user32.ClientToScreen.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.POINT)]
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.WindowFromPoint.restype = ctypes.c_void_p
user32.WindowFromPoint.argtypes = [wt.POINT]
user32.GetAncestor.restype = ctypes.c_void_p
user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
user32.GetForegroundWindow.restype = ctypes.c_void_p
user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
user32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.RECT)]
kernel32.GetCurrentThreadId.restype = wt.DWORD

SWP_NOSIZE, SWP_NOZORDER, SWP_NOACTIVATE = 0x0001, 0x0004, 0x0010
SW_RESTORE = 9
user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
user32.IsZoomed.argtypes = [ctypes.c_void_p]
user32.IsZoomed.restype = wt.BOOL

PROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
user32.EnumWindows.argtypes = [PROC, ctypes.c_void_p]

MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
KEYEVENTF_KEYUP = 0x0002
VK_ESCAPE = 0x1B
MENU_CLASS = "#32768"          # 系统菜单弹窗的窗口类名（与颜色无关，就是它）


def log_lines():
    try:
        with open(LOG, encoding="utf-8", errors="replace") as f:
            return f.read().splitlines()
    except FileNotFoundError:
        return []


def cdp(expr=None, js_file=None):
    cmd = ["node", os.path.join(HERE, "shellcdp.mjs"),
           "--port", str(CDP_PORT)] + (["--file", js_file] if js_file else ["--eval", expr])
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return (r.stdout or "") + (r.stderr or "")


def menu_windows():
    """属于壳这个进程的 #32768 菜单弹窗（可见的才算）。直接证据，不靠日志。"""
    pid = wt.DWORD()
    hwnd = user32.FindWindowW(None, TITLE)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    found = []

    def cb(h, _):
        p = wt.DWORD()
        user32.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid.value:
            c = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(h, c, 64)
            if c.value == MENU_CLASS and user32.IsWindowVisible(h):
                found.append(h)
        return True

    user32.EnumWindows(PROC(cb), None)
    return found


def force_foreground(hwnd):
    """尽力把壳弄到前台。成不成都返回，不把它当成硬门槛 —— 真人的第一下点击本身就会
    激活窗口，所以真正的判据是"对照组点完之后它是前台"（见 main 里的硬门）。"""
    if user32.GetForegroundWindow() == hwnd:
        return True
    # 经典解锁手法：先敲一下 Alt，前台锁就会放行紧接着的 SetForegroundWindow
    user32.keybd_event(0x12, 0, 0, 0)          # VK_MENU
    time.sleep(0.02)
    user32.keybd_event(0x12, 0, KEYEVENTF_KEYUP, 0)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.35)
    if user32.GetForegroundWindow() == hwnd:
        return True
    fg = user32.GetForegroundWindow()
    tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    me = kernel32.GetCurrentThreadId()
    attached = bool(tid and tid != me and user32.AttachThreadInput(me, tid, True))
    try:
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.4)
        return user32.GetForegroundWindow() == hwnd
    finally:
        if attached:
            user32.AttachThreadInput(me, tid, False)


def fg_desc(hwnd=None):
    h = hwnd or user32.GetForegroundWindow()
    if not h:
        return "（无）"
    c = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(h, c, 64)
    t = ctypes.create_unicode_buffer(128)
    user32.GetWindowTextW(h, t, 128)
    return f"0x{h:X} {c.value} {t.value!r}"


def press(vk):
    user32.keybd_event(vk, 0, 0, 0)
    time.sleep(0.05)
    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
    time.sleep(0.8)


def click(x, y, right):
    user32.SetCursorPos(x, y)
    time.sleep(0.25)
    dn, up = ((MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP) if right
              else (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP))
    user32.mouse_event(dn, 0, 0, 0, 0)
    time.sleep(0.06)
    user32.mouse_event(up, 0, 0, 0, 0)
    time.sleep(1.0)


def ev_json():
    raw = cdp("JSON.stringify(window.__EV)").strip().splitlines()
    for l in reversed(raw):
        if l.strip().startswith("["):
            try:
                return json.loads(l)
            except Exception:
                pass
    return []


def win_rect(hwnd):
    r = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return (r.left, r.top, r.right - r.left, r.bottom - r.top)


def move_win(hwnd, x, y):
    user32.SetWindowPos(hwnd, None, x, y, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
    time.sleep(0.5)


def page_origin():
    """页面自己认为的窗口原点（设备像素）。

    🔴 实测发现：**WebView2 里的 window.screenX/screenY 更新得很慢** —— 把窗口从
       (110,58) 挪到 (80,60) 之后，它连着 4 秒还咬着旧值 110,58（再下一轮跑才跟上）。
       所以这个数**只能当参考**，绝不能拿去算坐标 —— 探针第一版就栽在这：
       壳已经被挪走了，页面还报旧位置，算出来的屏幕点落到别的元素上，
       看起来就像"右键没人管"。算坐标一律用：
       系统侧 ClientToScreen + 页面自报的 getBoundingClientRect。
    """
    raw = cdp("JSON.stringify([window.screenX,window.screenY,devicePixelRatio])")
    for l in reversed(raw.splitlines()):
        if l.strip().startswith("["):
            try:
                sx, sy, dpr = json.loads(l)
                return int(round(sx * dpr)), int(round(sy * dpr))
            except Exception:
                pass
    return None


def settle(hwnd, tries=6):
    """等窗口别再动了（连续两次量到的客户区原点一致）。

    🔴 必须等：刚 ShowWindow/SetWindowPos 完，系统侧的位置和页面里的布局还没对齐，
       这时候量出来的点会落到别的元素上。
    """
    last = None
    for i in range(tries):
        pt = wt.POINT(0, 0)
        user32.ClientToScreen(hwnd, ctypes.byref(pt))
        now = (pt.x, pt.y)
        if last == now:
            return True, now, i
        last = now
        time.sleep(0.4)
    return False, last, tries


def bar_point(hwnd):
    """顶栏上一块**空白**处的屏幕点（用来"点一下把窗口弄到前台"）。

    🔴 为什么激活要专门找一块空白点：对非前台的窗口，第一下点击会被"激活"吃掉，
       页面收不到 —— 这会让人误以为"按钮点不动"。而点顶栏空白是安全的：
       winbar-probe.py 已经验过"纯单击顶栏空白不会移动窗口"，只会让窗口到前台。
    """
    raw = cdp("(function(){var t=document.getElementById('titlebar')||document.getElementById('top');"
              "if(!t)return 'NOBAR';var r=t.getBoundingClientRect();"
              "return JSON.stringify({dpr:devicePixelRatio,x:r.left+150,y:r.top+r.height/2,id:t.id})})()")
    line = [l for l in raw.splitlines() if l.strip().startswith("{")]
    if not line:
        return None
    m = json.loads(line[-1])
    pt = wt.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    return int(round(pt.x + m["x"] * m["dpr"])), int(round(pt.y + m["y"] * m["dpr"])), m["id"]


def activate(hwnd, tries=3):
    """把壳弄到"能收输入"的前台状态。返回 (是否前台, 说明)。"""
    for i in range(tries):
        if force_foreground(hwnd):
            return True, f"第 {i + 1} 轮：抢到前台"
        bp = bar_point(hwnd)
        if not bp:
            return False, "连顶栏都找不到"
        cdp("window.__EV=[];'清空'")
        click(bp[0], bp[1], right=False)          # 拿一下点击把窗口激活
        got_click = any(e.get("type") in ("mousedown", "click") for e in ev_json())
        if user32.GetForegroundWindow() == hwnd:
            return True, f"第 {i + 1} 轮：点顶栏空白激活成功（页面收到点击={got_click}）"
        if not got_click:
            print(f"  （第 {i + 1} 轮：点顶栏页面也没收到 —— 这一下被别的窗口吃了）")
    return False, "点了几轮都没变成前台"


def btn_point(hwnd, label=""):
    """问**壳里那份页面**按钮现在在哪，配上系统侧客户区原点换回屏幕设备像素。

    🔴 每次点击前都要重新问：最大化/还原之后客户区尺寸变了，按钮跟着动；更要紧的是
       上一次点击万一落到标题栏，宿主会走系统拖动循环，**整个窗口都可能被挪走** ——
       这时任何"算好的坐标"都是过期的。踩过一次：右键落到了 page-head 上，
       看起来像"右键没人管"，其实是窗口早被挪走了。
    """
    raw = cdp("(function(){var b=document.getElementById('maxBtn')||document.getElementById('win-max');"
              "if(!b)return 'NOBTN';var r=b.getBoundingClientRect();"
              "return JSON.stringify({dpr:devicePixelRatio,"
              "cx:r.left+r.width/2,cy:r.top+r.height/2,id:b.id,w:innerWidth})})()")
    line = [l for l in raw.splitlines() if l.strip().startswith("{")]
    if not line:
        raise RuntimeError("页面没给出按钮坐标：" + raw[:200])
    m = json.loads(line[-1])
    pt = wt.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    px = int(round(pt.x + m["cx"] * m["dpr"]))
    py = int(round(pt.y + m["cy"] * m["dpr"]))
    under = user32.GetAncestor(user32.WindowFromPoint(wt.POINT(px, py)), 2)
    m.update(px=px, py=py, org=(pt.x, pt.y), on_shell=(under == hwnd))
    if label:
        print(f"  [{label}] 页面 #{m['id']} 中心 CSS={m['cx']:.1f},{m['cy']:.1f} "
              f"客户区宽={m['w']:.0f} + 客户区原点{pt.x},{pt.y} → 屏幕点 {px},{py}"
              f" {'✓ 底下是壳' if m['on_shell'] else '✗ 被别的窗口压着'}")
    return m


def main():
    if menu_windows():
        print("⚠ 屏幕上还挂着上次没关掉的系统菜单 —— 先手动点掉它（或关了壳重开）再跑")
        return 2

    hwnd = user32.FindWindowW(None, TITLE)
    if not hwnd:
        print(f"✗ 找不到「{TITLE}」窗口 —— 先把壳起起来")
        return 1
    print(f"✓ 壳 hwnd=0x{hwnd:X}")
    home = win_rect(hwnd)
    zoomed0 = bool(user32.IsZoomed(hwnd))
    print(f"  窗口原位 = {home} {'（最大化中）' if zoomed0 else ''}（结束会放回去）")

    try:
        if zoomed0:
            # 最大化时窗口尺寸/按钮位置/拖动语义都不一样，先还原成普通窗口再测
            print("  → 先还原成普通窗口（不然后面量的都是最大化的几何）")
            user32.ShowWindow(hwnd, SW_RESTORE)
            time.sleep(1.0)
        if home[0] < 0 or home[1] < 0:
            move_win(hwnd, 80, 60)
        ok, org, waited = settle(hwnd)
        print(f"  等待页面跟上窗口位置：{'✓' if ok else '✗'} 系统客户区原点={org}（等了 {waited} 轮）")
        return run(hwnd)
    finally:
        if zoomed0:
            user32.ShowWindow(hwnd, 3)      # SW_MAXIMIZE：把最大化状态也还回去
            time.sleep(0.4)
        else:
            move_win(hwnd, home[0], home[1])
        print(f"\n（已把壳放回原位 {home[0]},{home[1]}{'，并恢复最大化' if zoomed0 else ''}）")


def run(hwnd):

    # ---------------- 1. 往**壳里那一份**页面装事件记录器 ----------------
    print("\n==== ① 记录器装进壳内页面（不是另开浏览器） ====")
    out = cdp(js_file=os.path.join(HERE, "_evrec.js")).strip()
    print("  " + out.replace("\n", "\n  "))
    if "记录器已就位" not in out:
        print("✗ 记录器没装上（调试口没开？）—— 后面任何结论都不作数")
        return 2

    # 首次测量：顺便把"页面自报的窗口原点"跟系统侧对一下 —— 对不上不是错，
    # 而是印证了 WebView2 那个 screenX 不更新的事实，所以坐标一律走系统侧。
    m0 = btn_point(hwnd, "首次测量")
    po = page_origin()
    if po:
        pt = wt.POINT(0, 0)
        user32.ClientToScreen(hwnd, ctypes.byref(pt))
        delta = "一致" if abs(po[0] - pt.x) <= 2 and abs(po[1] - pt.y) <= 2 else "不一致（页面 screenX 是加载时的旧值）"
        print(f"  参考：页面 screenX 换算 = {po} vs 系统客户区原点 = {pt.x},{pt.y} → {delta}")
    if not m0["on_shell"]:
        print("✗ 按钮底下不是壳（被别的窗口压着）—— 测不了")
        return 2

    # ---------------- 2. 前台前提 ----------------
    # 🔴 这里的判据**不是**"前台窗口是壳"，而是"页面真的收到了输入"。
    #    原因：在开着别的应用的机器上，前台可能被别人锁住、甚至在我们点完立刻又被抢回去
    #    （实测：七种激活手法——SetForegroundWindow / Alt 解锁 / AttachThreadInput /
    #     SwitchToThisWindow / TOPMOST 往返 / BringWindowToTop——全部无效，前台始终是
    #     另一个 Chrome 窗口）。但**页面收没收到输入**这个事实骗不了人，
    #    它才是"窗口此刻能不能被操作"的判据。
    print("\n==== ② 前提：壳此刻能不能收输入 ====")
    print(f"  当前前台 = {fg_desc()}（只作参考：别的应用可能锁着前台，甚至点完又被抢回去）")

    # ---------------- 3. 对照组：左键 ----------------
    print("\n==== ③ 对照组：同一个点先左键一下（已知能成） ====")
    got_ctrl = False
    for attempt in range(1, 3):
        activate(hwnd, tries=1)
        cdp("window.__EV=[];'清空'")
        mark = len(log_lines())
        m1 = btn_point(hwnd, "点前")
        click(m1["px"], m1["py"], right=False)
        ev, hits = ev_json(), [l for l in log_lines()[mark:] if "← 页面:" in l]
        got_ctrl = any("winmaximize" in h for h in hits)
        print(f"  第 {attempt} 轮：页面记录器 {json.dumps(ev, ensure_ascii=False)[:200]}")
        print(f"          宿主日志：{' / '.join(h.strip() for h in hits) if hits else '（无）'}")
        if got_ctrl:
            break
        print("          → 这一下没到页面（窗口没在前台/被别的窗口压着），先把窗口弄到前台再来一次")
    if not got_ctrl:
        print("  ✗ 左键这条链路不通，右键的结论不能算。")
        print("    请手动点一下壳窗口（把挡着它的窗口挪开），再跑一遍 —— "
              "对非前台的窗口，第一下点击会被「激活」吃掉，这正是「按钮点不动」最像的原因。")
        return 2
    print("  → ✓ 左键通，说明这个点确实有人收")
    print(f"  点完之后前台 = {fg_desc()}（若不是壳也不影响结论：页面确实收到了输入）")

    # 还原：必须**重新量**按钮 —— 最大化之后它已经不在原地了（点空就会拖窗口）
    settle(hwnd)
    m2 = btn_point(hwnd, "还原前")
    mark = len(log_lines())
    click(m2["px"], m2["py"], right=False)
    time.sleep(1.0)
    back = [l for l in log_lines()[mark:] if "窗口状态广播 zoomed=False" in l]
    print(f"  还原那一下：宿主广播 zoomed=False {len(back)} 条"
          f" → {'✓ 已还原' if back else '✗ 没还原（后面长度变化会带偏坐标）'}")

    # ---------------- 4. 正题：右键 ----------------
    print("\n==== ④ 正题：同一个点右键一下 ====")
    cdp("window.__EV=[];'清空'")
    mark = len(log_lines())
    settle(hwnd)
    m3 = btn_point(hwnd, "右键前")
    click(m3["px"], m3["py"], right=True)
    # 系统菜单弹窗出现 = Windows 真的弹了它自己那份（不依赖我们的日志）
    menus = menu_windows()
    print(f"  系统侧：屏幕上 #32768 系统菜单窗口 = {len(menus)} 个 "
          f"→ {'✓ 系统真的弹出菜单了' if menus else '✗ 没弹出来'}")
    ev = ev_json()
    hits = [l for l in log_lines()[mark:] if "← 页面:" in l]
    print("  页面记录器：" + json.dumps(ev, ensure_ascii=False)[:420])
    print("  宿主日志：" + (" / ".join(h.strip() for h in hits) if hits else "（无）"))
    md = [e for e in ev if e.get("type") == "mousedown"]
    ctx = [e for e in ev if e.get("type") == "contextmenu"]
    print(f"  其中 mousedown {len(md)} 条（目标 {[e['tgt'] for e in md]}）"
          f" / contextmenu {len(ctx)} 条（目标 {[e['tgt'] for e in ctx]}）")

    if menus:
        ok, why = True, "系统弹出了它自己那份 #32768 菜单"
    elif any("sysmenu" in h for h in hits):
        ok, why = False, "页面报了 sysmenu，但系统菜单窗口没出现 —— 查 GetSystemMenu/TrackPopupMenu"
    elif md and md[0]["tgt"] not in ("maxBtn", "win-max"):
        ok, why = False, f"右键的 mousedown 落在 {md[0]['tgt']} 上（不是按钮）—— 坐标被谁挪走了"
    elif not ctx:
        ok, why = False, "页面根本没收到 contextmenu —— 这一下在非客户区就被吃掉了"
    else:
        ok, why = False, "页面收到了 contextmenu 却没报 sysmenu —— 监听器没接住"

    # ---------------- 5. 收菜单 + 验证"收得掉" ----------------
    print("\n==== ⑤ 模态菜单收得掉吗（收不掉 = 壳假死，这是真 bug） ====")
    if menus:
        press(VK_ESCAPE)
        left = menu_windows()
        print(f"  Esc 之后还剩 {len(left)} 个系统菜单窗口 → "
              f"{'✓ 收掉了' if not left else '✗ 收不掉（前台没抢到？）'}")
        if left:
            ok = False
            why += "；但菜单收不掉（点了没反应那种假死）"
        tail = [l for l in log_lines() if "已弹出系统原生菜单" in l]
        if tail:
            print("  " + tail[-1].strip())
    else:
        print("  （没弹出菜单，无需收）")

    print("\n==== 汇总 ====")
    print(f"  {'PASS' if ok else 'FAIL'}  右键按钮 → 系统原生菜单  —— {why}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
