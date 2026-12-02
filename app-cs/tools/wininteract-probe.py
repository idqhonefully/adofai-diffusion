# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
"""wininteract-probe.py —— 拿真鼠标点这个壳，验证三件事（不靠猜、不靠"我觉得应该行"）。

  ① **Snap Layouts 那条路通不通**：系统要弹悬停面板，前提是窗口对最大化按钮那块矩形
     回 WM_NCHITTEST = HTMAXBUTTON。但 WebView2 铺满客户区，命中测试平时被它吃掉。
     这里把鼠标真移到几个位置，数宿主到底收到几条"落在窗口内"的命中测试。
  ② **右键标题栏能不能叫出系统原生菜单**：真右键一下，看宿主日志有没有
     「已弹出系统原生菜单」（TrackPopupMenu 是模态的，所以探针会补一发 Esc 收掉）。
  ③ **最大化/还原状态有没有双向同步**：真左键点最大化按钮，看宿主有没有广播
     「窗口状态广播 zoomed=True」；再点一次看有没有 False。这条直接决定页面上
     那个 ▢/❐ 字形会不会过期。

🔴 必须在碰任何坐标之前把本进程设成 DPI 感知，否则 GetWindowRect/ClientToScreen/SetCursorPos
   全在"缩放后的虚拟坐标系"里工作：150% 缩放下窗口 1560 会报成 1560（实际 2340），
   算出来的鼠标位置直接飘到窗口外 —— 第一版就栽在这，测出来"命中测试 0 次"是假结论。

用法：<REPO>/python313/python.exe app-cs/tools/wininteract-probe.py [--no-click]
前置：壳要开着。
"""
import ctypes
import re
import sys
import time

user32 = ctypes.windll.user32

try:
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))   # PER_MONITOR_AWARE_V2
except Exception:
    user32.SetProcessDPIAware()

LOG = r"<REPO>\app-cs\logs\app.log"
TITLE = "ADOFAI Studio"
NO_CLICK = "--no-click" in sys.argv

MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
VK_ESCAPE, VK_LWIN, VK_DOWN = 0x1B, 0x5B, 0x28
KEYEVENTF_KEYUP = 0x0002


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


# ------------------------------------------------------------------ ctypes 原型
#
# 🔴 这一段不是洁癖，是必须的 —— 少了它探针会给出**假结论**：
#    ctypes 不声明 argtypes 时按 32 位 int 传参，x64 上 HWND_TOPMOST(-1) 会变成
#    0x00000000FFFFFFFF 这种非法句柄，SetWindowPos 直接返回失败（没人检查返回值的话
#    就是静默无效）。于是"把窗口提到最前"没生效，鼠标点击全落到压在它上面的别的窗口上，
#    三项测试齐刷刷 FAIL —— 而壳其实一次输入都没收到。同理 restype 不声明成 c_void_p，
#    64 位 HWND 会被截断成 32 位。
user32.FindWindowW.restype = ctypes.c_void_p
user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(RECT)]
user32.ClientToScreen.argtypes = [ctypes.c_void_p, ctypes.POINTER(POINT)]
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
user32.WindowFromPoint.restype = ctypes.c_void_p
user32.WindowFromPoint.argtypes = [POINT]
user32.GetAncestor.restype = ctypes.c_void_p
user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
user32.SetWindowPos.restype = ctypes.c_int
user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_uint]
user32.SetForegroundWindow.restype = ctypes.c_int
user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
user32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]

WS_EX_TOPMOST = 0x00000008

# 🔴 窗口状态要先归一：**最大化**的窗口几何完全不一样 —— 它比屏幕还大（左右各探出约
#    8px，所以左上角是负坐标）、客户区宽度也不同，于是四个测试点里"上边缘 3px"会落到
#    屏幕外，"客户区正文"也在别处；更坑的是"点最大化按钮"那一下会变成**还原**，
#    读数看起来就像"状态没广播"（其实广播了，只是方向反了）。踩过，所以先还原再测。
SW_RESTORE, SW_MAXIMIZE = 9, 3
user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
user32.IsZoomed.argtypes = [ctypes.c_void_p]
user32.IsZoomed.restype = ctypes.c_int


def window_title(h):
    b = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(h, b, 256)
    return b.value


def is_topmost(h):
    return bool(user32.GetWindowLongPtrW(h, -20) & WS_EX_TOPMOST)


def read_log():
    try:
        with open(LOG, encoding="utf-8", errors="replace") as f:
            return f.read().splitlines()
    except FileNotFoundError:
        return []


def click(x, y, right=False):
    user32.SetCursorPos(x, y)
    time.sleep(0.2)
    dn, up = ((MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP) if right
              else (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP))
    user32.mouse_event(dn, 0, 0, 0, 0)
    time.sleep(0.06)
    user32.mouse_event(up, 0, 0, 0, 0)
    time.sleep(0.5)


def press_escape():
    user32.keybd_event(VK_ESCAPE, 0, 0, 0)
    time.sleep(0.05)
    user32.keybd_event(VK_ESCAPE, 0, KEYEVENTF_KEYUP, 0)
    time.sleep(0.6)


# ---------------------------------------------------------------- 前置条件自证
#
# 🔴 这一整段是版本二加的，因为版本一给出了**看起来很像结论的假结论**：
#    实测时前台是别的窗口（QQ 是 Chrome_WidgetWin_1，压在壳上面），
#    SetCursorPos 照样成功、GetCursorPos 也显示移动到了目标坐标，
#    但真正的鼠标点击落到了 QQ 身上，于是三项全"失败"—— 实际上壳根本没收过输入。
#    WindowFromPoint 一查就露馅。所以：**探针必须先证明测试点真的落在被测窗口上，
#    证不了就直接报"测不了"，绝不输出结论。**

SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
HWND_TOP, HWND_TOPMOST, HWND_NOTOPMOST = 0, -1, -2
GA_ROOT = 2


def root_of(h):
    if not h:
        return 0
    return user32.GetAncestor(h, GA_ROOT) or h


def who_is_at(x, y):
    h = user32.WindowFromPoint(POINT(x, y))
    return root_of(h), h


def raise_window(hwnd):
    """把壳临时提到最前（不改大小位置），否则它被别的窗口盖着就测不了。
    返回是否**真的**置顶成功 —— 拿不回这个信号就没法把"测不了"和"测出来是失败"分开。"""
    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.4)
    return is_topmost(hwnd)


def drop_window(hwnd):
    user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)


def precheck(hwnd, spots):
    """逐点确认"这个坐标底下确实是壳"。返回 (ok, 说明)。"""
    bad = []
    for name, x, y in spots:
        root, deep = who_is_at(x, y)
        if root != hwnd:
            bad.append(f"{name}({x},{y}) → 被 0x{root:X} 盖住")
    if bad:
        return False, "；".join(bad)
    return True, ""


def max_btn_rect():
    """从日志里读宿主量到的最大化按钮矩形（客户区、设备像素）。"""
    for l in reversed(read_log()):
        m = re.search(r"最大化按钮矩形（设备像素，客户区坐标）= (\d+),(\d+) (\d+)×(\d+)", l)
        if m:
            return tuple(int(v) for v in m.groups())
    return None


def origin(hwnd):
    p = POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(p))
    return p.x, p.y


def build_spots(rect, ox, oy, bx, by, bw, bh):
    return [
        ("最大化按钮正中", ox + bx + bw // 2, oy + by + bh // 2),
        ("标题栏空白处",   ox + 600,          oy + by + bh // 2),
        ("窗口上边缘 3px", ox + 600,          rect.top + 3),
        ("客户区正文",     ox + 600,          oy + 500),
    ]


# 试几个落点，专挑能把"窗口右上角"从屏幕右上角挪开的（QQ 那类浮窗常年挂在那儿）
CANDIDATE_POS = [(0, 0), (-400, 240), (-700, 420), (0, 320), (-200, 520), (-900, 160)]


def run(hwnd):
    orig = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(orig))

    rect = max_btn_rect()
    if not rect:
        print("✗ 日志里没有「最大化按钮矩形」—— 宿主没量到按钮，先确认页面已加载")
        return 1
    bx, by, bw, bh = rect
    print(f"✓ 宿主量到的最大化按钮矩形（客户区）= {bx},{by} {bw}×{bh}")

    # ---- 先找一个测试点不被别的窗口盖住的位置 ----
    print("\n前置条件：4 个测试点底下必须都是壳本人")
    placed, spots = None, None
    for cx, cy in [(orig.left, orig.top)] + CANDIDATE_POS:
        if (cx, cy) != (orig.left, orig.top):
            user32.SetWindowPos(hwnd, HWND_TOP, cx, cy, 0, 0, SWP_NOSIZE | SWP_NOACTIVATE)
            time.sleep(0.45)
        raise_window(hwnd)
        r = RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        ox, oy = origin(hwnd)
        try_spots = build_spots(r, ox, oy, bx, by, bw, bh)
        ok, why = precheck(hwnd, try_spots)
        print(f"  窗口在 ({r.left},{r.top}) 置顶={is_topmost(hwnd)} → "
              f"{'✓ 可用' if ok else '✗ ' + why}")
        if ok:
            placed, spots = (cx, cy), try_spots
            break

    if placed is None:
        print("\n✗ **测不了**：试了 %d 个位置，都有别的窗口压在测试点上。" % (1 + len(CANDIDATE_POS)))
        print("  请先把挡着壳的窗口挪开（或最小化），再跑一遍。")
        print("  ⚠ 这时出现的任何'失败'结论都不算数 —— 是假结论（版本一就栽在这）。")
        return 2

    results = []

    # ---------------------------------------------------------------- ① 命中测试
    print("\n==== ① WM_NCHITTEST：系统会不会为窗口内的坐标来问宿主 ====")
    mark = len(read_log())
    for name, x, y in spots:
        for dx in (0, -5, 5, 0):
            user32.SetCursorPos(x + dx, y)
            time.sleep(0.06)
        time.sleep(0.35)
        print(f"  已移到「{name}」({x},{y})")
    time.sleep(0.5)

    new = read_log()[mark:]
    inwin = [l for l in new if re.search(r"WM_NCHITTEST #\d+ 落在窗口内", l)]
    maxhit = [l for l in new if "命中最大化按钮" in l]
    print(f"  本轮落到窗口内的命中测试: {len(inwin)} 条 | HTMAXBUTTON 命中: {len(maxhit)} 条")
    if maxhit:
        results.append(("Snap Layouts（HTMAXBUTTON）", True,
                        "宿主能拿到最大化按钮的命中测试，悬停面板可期"))
    else:
        results.append(("Snap Layouts（HTMAXBUTTON）", False,
                        "WebView2 自己内部判定了命中测试、不转交父窗口 ⇒ 自定义按钮拿不到 "
                        "HTMAXBUTTON。改用系统自带的 Win+Z / 拖到屏幕边缘"))

    if NO_CLICK:
        print("\n（--no-click：跳过右键与点击验证）")
        return report(results)

    # ------------------------------------------------------------ ② 右键系统菜单
    print("\n==== ② 右键最大化按钮 → 系统原生菜单 ====")
    ox, oy = origin(hwnd)
    mark = len(read_log())
    click(ox + bx + bw // 2, oy + by + bh // 2, right=True)
    print("  已右键；菜单是模态的，补一发 Esc 收掉")
    press_escape()
    new = read_log()[mark:]
    menu = [l for l in new if "已弹出系统原生菜单" in l or "取系统菜单失败" in l]
    ctx = [l for l in new if "← 页面: sysmenu" in l]
    ok = any("已弹出系统原生菜单" in l for l in menu)
    print(f"  页面有没有报 sysmenu: {'有' if ctx else '没有'}  宿主有没有弹菜单: {'有' if menu else '没有'}")
    for l in menu:
        print("  " + l[:150])
    results.append(("右键 → 系统原生菜单", ok,
                    "页面报一句 → 宿主 TrackPopupMenu 弹系统那份" if ok
                    # 🔴 失败时别当结论：这条读数**没有归因** —— "页面没收到右键"
                    #    和"右键落到了别的元素上"在这里长得一模一样。历史真相是后者：
                    #    窗口被上一轮遗留的系统拖动循环挪走了，探针手上的坐标早过期。
                    #    要断这条，用 winright-probe.py：它同时记页面侧事件目标 +
                    #    系统侧 #32768 菜单窗口，还每次点击前重量坐标。
                    else "⚠ 无归因，别当结论 —— 改用 winright-probe.py 断这条"))

    # ------------------------------------------------------------ ③ 状态双向同步
    print("\n==== ③ 点最大化按钮 → 状态广播 → 再点还原 ====")
    r0 = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r0))
    mark = len(read_log())
    click(*spots[0][1:])
    time.sleep(1.2)
    new = read_log()[mark:]
    up = [l for l in new if "窗口状态广播 zoomed=True" in l]
    page_up = [l for l in new if "← 页面: winmaximize" in l]
    print(f"  第一下（应最大化）: 页面报 winmaximize {len(page_up)} 次 / 宿主广播 zoomed=True {len(up)} 条")

    # 最大化之后客户区尺寸变了，按钮位置跟着变 —— 必须重新定位，否则第二下点空
    # （宿主在 WM_SIZE 后延迟 400ms 才去量页面，所以这里等够再读）
    time.sleep(1.8)
    r_now = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r_now))
    grow = (r_now.right - r_now.left) - (r0.right - r0.left)
    rect2 = max_btn_rect()
    note = ""
    if grow > 8 and rect2 == (bx, by, bw, bh):
        # 宿主那条矩形日志没变 ⇒ 它量到的还是旧布局；按"按钮贴右边缘"自己推算
        rect2 = (bx + grow, by, bw, bh)
        note = f"（宿主矩形未更新，按右缘推算 x={rect2[0]}）"
    print(f"  客户区宽变化 {grow:+d}px，第二下按 {rect2} 定位 {note}")

    ox2, oy2 = origin(hwnd)
    mark = len(read_log())
    click(ox2 + rect2[0] + rect2[2] // 2, oy2 + rect2[1] + rect2[3] // 2)
    time.sleep(1.2)
    new = read_log()[mark:]
    down = [l for l in new if "窗口状态广播 zoomed=False" in l]
    print(f"  第二下（点按钮还原）: 宿主广播 zoomed=False {len(down)} 条")

    if not down:
        # 兜底：按钮没点中时，改用系统途径还原 —— 而这恰好正是当初那个 bug 的场景
        # （用 Win+↑ 这类系统操作改变状态时页面字形不更新），所以这条一定得测到。
        print("  按钮那下没点中 → 改用 Win+↓（系统途径还原）再验广播")
        mark = len(read_log())
        user32.keybd_event(VK_LWIN, 0, 0, 0)
        user32.keybd_event(VK_DOWN, 0, 0, 0)
        time.sleep(0.06)
        user32.keybd_event(VK_DOWN, 0, KEYEVENTF_KEYUP, 0)
        user32.keybd_event(VK_LWIN, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(1.4)
        new = read_log()[mark:]
        down = [l for l in new if "窗口状态广播 zoomed=False" in l]
        print(f"  Win+↓（系统途径还原）: 宿主广播 zoomed=False {len(down)} 条")
        note += "第二半由 Win+↓ 系统途径验证"

    ok = bool(up) and bool(down)
    results.append(("最大化/还原 状态双向同步", ok,
                    ("状态一变就广播，页面字形不会过期" + ("（" + note + "）" if note else "")) if ok
                    else ("页面根本没收到点击（按钮被拖动区吃了？）" if not page_up
                          else "点/还原之后都没有广播 —— 查 StateChanged")))
    for l in (up[:1] + down[:1]):
        print("  " + l[:150])

    return report(results)


def report(results):
    print("\n==== 汇总 ====")
    for name, ok, note in results:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}  —— {note}")
    return 0 if all(r[1] for r in results) else 1


def main():
    hwnd = user32.FindWindowW(None, TITLE)
    if not hwnd:
        print(f"✗ 找不到标题为「{TITLE}」的窗口 —— 先把壳起起来")
        return 1
    print(f"✓ 找到窗口 hwnd=0x{hwnd:X}")

    home = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(home))
    zoomed0 = bool(user32.IsZoomed(hwnd))
    if zoomed0:
        print("⚠ 窗口当前是最大化 → 先还原（最大化的几何/点击语义都不一样，测出来会带偏）")
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(1.0)
    try:
        return run(hwnd)
    finally:
        # 探针会把壳临时挪个位置/置顶（为了避开 QQ 那类浮窗），结束必须还原
        user32.SetWindowPos(hwnd, HWND_TOP, home.left, home.top,
                            home.right - home.left, home.bottom - home.top, SWP_NOACTIVATE)
        drop_window(hwnd)
        if zoomed0:
            user32.ShowWindow(hwnd, SW_MAXIMIZE)
        print(f"\n（已把壳放回原位 ({home.left},{home.top})"
              f"{'，并恢复最大化' if zoomed0 else ''} 并取消置顶）")


if __name__ == "__main__":
    sys.exit(main())
