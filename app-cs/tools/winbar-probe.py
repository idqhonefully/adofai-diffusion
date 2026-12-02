# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
"""winbar-probe.py —— 标题栏（顶部状态栏）该有的三种 Windows 行为，一个一个真鼠标验。

验什么：
    ① **单击标题栏空白处不该移动窗口**。这是最容易被忽略但用户一眼就能看出来的毛病：
       只想点一下让窗口获得焦点，结果窗口自己跳走了。宿主在标题栏按下时会走系统的
       移动循环（ReleaseCapture + WM_NCLBUTTONDOWN(HTCAPTION)），这条路要是处理得不
       收敛，单击就会变成"瞬移"。
    ② **按住标题栏拖动，窗口要跟着走**。这是标题栏的本职。
    ③ **双击标题栏 = 最大化/还原**（Win11 上系统自己接管，不用我们实现）。

为什么要单独一个探针：这三条都**必须动真鼠标**。用 CDP 或 JS 派发的事件进不了
系统的非客户区循环，"看起来动了"和"窗口真的动了"是两回事。

用法：<REPO>/python313/python.exe app-cs/tools/winbar-probe.py
前置：壳开着即可（不需要调试口）。
"""
import ctypes
import ctypes.wintypes as wt
import sys
import time

user32 = ctypes.windll.user32
try:
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))     # PER_MONITOR_AWARE_V2
except Exception:
    user32.SetProcessDPIAware()

user32.FindWindowW.restype = ctypes.c_void_p
user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.RECT)]
user32.ClientToScreen.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.POINT)]
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
user32.IsZoomed.argtypes = [ctypes.c_void_p]
user32.IsZoomed.restype = ctypes.c_int
user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
user32.WindowFromPoint.restype = ctypes.c_void_p
user32.WindowFromPoint.argtypes = [wt.POINT]
user32.GetAncestor.restype = ctypes.c_void_p
user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
# 下面这几个是验"系统菜单真的弹了"要用的。
# 🔴 一个都不能漏声明：x64 下没声明原型的函数，返回值会被当成 32 位 int ——
#    句柄一截断就变成"永远查不到菜单"，看着像功能坏了（本工具第一版栽过）。
user32.GetForegroundWindow.restype = ctypes.c_void_p
user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
user32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.DWORD)]
user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
user32.IsWindowVisible.restype = ctypes.c_bool
user32.mouse_event.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_void_p]
user32.keybd_event.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_uint, ctypes.c_void_p]

MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
SWP_NOSIZE, SWP_NOZORDER, SWP_NOACTIVATE = 0x0001, 0x0004, 0x0010
SW_RESTORE, SW_MAXIMIZE = 9, 3
TITLE = "ADOFAI Studio"
# 标题栏上取两个点：左侧贴近 logo 那块、以及靠右的空白处（都避开按钮）
BAR_Y_CSS, BAR_XS_CSS = 20.0, (300.0, 900.0)
DPR = 1.5


def rect(h):
    r = wt.RECT()
    user32.GetWindowRect(h, ctypes.byref(r))
    return (r.left, r.top, r.right - r.left, r.bottom - r.top)


def origin(h):
    p = wt.POINT(0, 0)
    user32.ClientToScreen(h, ctypes.byref(p))
    return p.x, p.y


def bar_geom(h):
    """量出「标题栏上该往哪儿点」，返回 (y, 左起 x, 模式)。

    🔴 两种边框模式下标题栏**不在同一个地方**，坐标算法必须分开 —— 拿旧算法去点新边框，
       鼠标会落到客户区里的页面上，测出来是"标题栏拖不动"的**假结论**：
         frameless：标题栏是页面自己画的，在客户区**里面**，客户区原点往下 BAR_Y_CSS。
         native   ：标题栏是**非客户区**，在客户区**上面** —— 要从窗口顶边往下量。
    判据不用问窗口样式位，直接看"客户区原点比窗口顶边低多少"：
    那一段正是标题栏（+ 上边框），有真标题栏就会明显大于 0。
    """
    r = rect(h)
    ox, oy = origin(h)
    nonclient = oy - r[1]
    if nonclient >= 8:
        return r[1] + nonclient // 2, r[0], f"native（非客户区标题栏 {nonclient}px，由 Windows 绘制）"
    return oy + int(BAR_Y_CSS * DPR), r[0], "frameless（标题栏在客户区内，页面自绘）"


def fg_win():
    h = user32.GetForegroundWindow()
    t = ctypes.create_unicode_buffer(128)
    user32.GetWindowTextW(h, t, 128)
    return h, t.value


def menu_windows(pid):
    """当前屏幕上属于该进程的 #32768 系统菜单弹窗有几个。"""
    PROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    user32.EnumWindows.argtypes = [PROC, ctypes.c_void_p]
    found = []

    def cb(w, _):
        p = wt.DWORD()
        user32.GetWindowThreadProcessId(w, ctypes.byref(p))
        c = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(w, c, 64)
        if p.value == pid and c.value == "#32768" and user32.IsWindowVisible(w):
            found.append(w)
        return True

    user32.EnumWindows(PROC(cb), None)
    return found


def rclick(x, y):
    user32.SetCursorPos(x, y)
    time.sleep(0.3)
    user32.mouse_event(MOUSEEVENTF_RIGHTDOWN, 0, 0, 0, 0)
    time.sleep(0.05)
    user32.mouse_event(MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)
    time.sleep(1.0)


def dismiss_menu():
    """收掉系统菜单：Esc 是它认的取消键。"""
    user32.keybd_event(0x1B, 0, 0, 0)
    time.sleep(0.05)
    user32.keybd_event(0x1B, 0, 2, 0)
    time.sleep(0.6)


def mouse(dn=False, up=False):
    f = (MOUSEEVENTF_LEFTDOWN if dn else 0) | (MOUSEEVENTF_LEFTUP if up else 0)
    user32.mouse_event(f, 0, 0, 0, 0)


def click(x, y, hold=0.06):
    user32.SetCursorPos(x, y)
    time.sleep(0.25)
    mouse(dn=True)
    time.sleep(hold)
    mouse(up=True)
    time.sleep(0.9)


def drag(x, y, dx, dy, steps=10):
    user32.SetCursorPos(x, y)
    time.sleep(0.3)
    mouse(dn=True)
    time.sleep(0.15)
    for i in range(1, steps + 1):
        user32.SetCursorPos(x + dx * i // steps, y + dy * i // steps)
        time.sleep(0.04)
    time.sleep(0.2)
    mouse(up=True)
    time.sleep(1.0)


def dblclick(x, y):
    """真·双击：两下必须落在系统双击时限（默认 500ms）内、且几乎不动。

    🔴 别拿 click() 连调两次 —— 它结尾要 sleep(0.9) 等界面稳定，两下就隔了近 1 秒，
       系统根本不认这是双击，测出来是"双击没反应"的**假结论**（第一版就栽在这）。
    """
    user32.SetCursorPos(x, y)
    time.sleep(0.25)
    for _ in range(2):
        mouse(dn=True)
        time.sleep(0.03)
        mouse(up=True)
        time.sleep(0.05)
    time.sleep(1.3)


def main():
    hwnd = user32.FindWindowW(None, TITLE)
    if not hwnd:
        print(f"✗ 找不到「{TITLE}」窗口 —— 先把壳起起来")
        return 1

    # 🔴 开始前把鼠标按键状态复位。
    #    万一上一轮异常退出时留着"按下没抬"，之后每次 SetCursorPos 都会变成**拖着窗口跑** ——
    #    所有位移读数全废，看起来像"标题栏行为坏了"，其实是探针自己的残留。
    #    本轮真踩：同一份代码连跑两次，一次 6/6 通过，另一次大面积 FAIL、位移是几百像素的乱值。
    for _ in range(3):
        user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        user32.mouse_event(MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)
    time.sleep(0.3)

    home = rect(hwnd)
    zoomed0 = bool(user32.IsZoomed(hwnd))
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.4)
    fg_h, fg_t = fg_win()
    print(f"✓ 壳 hwnd=0x{hwnd:X} 原位={home}{'（最大化中）' if zoomed0 else ''}")
    print(f"  当前前台 = 「{fg_t}」{'' if fg_h == hwnd else '  ⚠ 不是壳 —— 点击的第一下会先被"激活"吃掉'}")
    if zoomed0:
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(1.0)
    # 放到屏幕中间一点，拖动/单击的空间才够
    user32.SetWindowPos(hwnd, None, 300, 200, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
    time.sleep(0.8)

    ox, oy = origin(hwnd)
    results = []

    try:
        # ---------------- ① 单击标题栏不该移动窗口 ----------------
        print("\n==== ① 单击标题栏空白处：窗口不该动 ====")
        bar_y, bar_x, mode = bar_geom(hwnd)
        print(f"  标题栏位置 = {mode} → 该在屏幕 y={bar_y} 那一行上点")
        for cx in BAR_XS_CSS:
            x, y = int(bar_x + cx * DPR), bar_y
            under = user32.GetAncestor(user32.WindowFromPoint(wt.POINT(x, y)), 2)
            before = rect(hwnd)
            click(x, y)
            after = rect(hwnd)
            moved = (after[0] - before[0], after[1] - before[1])
            ok = moved == (0, 0) and under == hwnd
            print(f"  点 (左起 {cx:.0f}px → 屏幕 {x},{y}) "
                  f"{'✓底下是壳' if under == hwnd else '✗底下不是壳'}"
                  f" | 位移 {moved} → {'✓ 没动' if moved == (0, 0) else '✗ 动了'}")
            results.append((f"单击标题栏({cx:.0f}px处)不移动窗口", ok, f"位移 {moved}"))
            ox, oy = origin(hwnd)      # 万一动了，后面的点跟着重算

        # ---------------- ② 拖标题栏窗口要跟着走 ----------------
        print("\n==== ② 按住标题栏拖 60×40 像素：窗口该跟着走 ====")
        bar_y, bar_x, _ = bar_geom(hwnd)
        x, y = int(bar_x + 500 * DPR), bar_y
        before = rect(hwnd)
        drag(x, y, int(60 * DPR), int(40 * DPR))
        after = rect(hwnd)
        moved = (after[0] - before[0], after[1] - before[1])
        ok = abs(moved[0] - int(60 * DPR)) <= 12 and abs(moved[1] - int(40 * DPR)) <= 12
        print(f"  期望位移 ≈ {int(60 * DPR)},{int(40 * DPR)} | 实测 {moved} → "
              f"{'✓ 跟着走了' if ok else '✗ 没跟上（拖动这条路断了）'}")
        results.append(("拖标题栏窗口跟着走", ok, f"位移 {moved}"))

        # ---------------- ③ 双击标题栏 = 最大化/还原 ----------------
        print("\n==== ③ 双击标题栏：最大化，再双击还原 ====")
        bar_y, bar_x, _ = bar_geom(hwnd)
        x, y = int(bar_x + 500 * DPR), bar_y
        dblclick(x, y)
        z1 = bool(user32.IsZoomed(hwnd))
        print(f"  双击之后 = {'最大化 ✓' if z1 else '还是普通窗口 ✗'}")
        bar_y, bar_x, _ = bar_geom(hwnd)          # 最大化后标题栏位置会变，重新量
        x, y = int(bar_x + 500 * DPR), bar_y
        dblclick(x, y)
        z2 = bool(user32.IsZoomed(hwnd))
        print(f"  再双击之后 = {'还是最大化 ✗' if z2 else '已还原 ✓'}")
        ok = z1 and not z2
        results.append(("双击标题栏最大化/还原", ok, f"第一下={z1} 第二下={z2}"))

        # ---------------- ④ 右键标题栏 = 系统原生菜单 ----------------
        print("\n==== ④ 右键标题栏：该弹出系统那一份菜单 ====")
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        bar_y, bar_x, _ = bar_geom(hwnd)
        x, y = int(bar_x + 500 * DPR), bar_y
        before = len(menu_windows(pid.value))
        rclick(x, y)
        after = menu_windows(pid.value)
        fg_h, fg_t = fg_win()
        ok = len(after) > before
        print(f"  右键前菜单窗={before} 右键后={len(after)}"
              f" | 当前前台=「{fg_t}」")
        print(f"  → {'✓ 屏幕上真的出现了系统菜单窗 #32768' if ok else '✗ 没弹出来'}")
        results.append(("右键标题栏弹系统菜单", ok, f"#32768 {before}→{len(after)}"))
        if after:
            dismiss_menu()
            left = len(menu_windows(pid.value))
            print(f"  Esc 之后菜单窗={left} → {'✓ 收得掉' if left == 0 else '⚠ 还挂着（模态会卡住宿主）'}")
            results.append(("系统菜单能收掉", left == 0, f"剩 {left} 个"))

    finally:
        user32.SetWindowPos(hwnd, None, home[0], home[1], home[2], home[3], SWP_NOZORDER | SWP_NOACTIVATE)
        if zoomed0:
            user32.ShowWindow(hwnd, SW_MAXIMIZE)
        print(f"\n（已把壳放回原位 {home[0]},{home[1]}"
              f"{'，并恢复最大化' if zoomed0 else ''}）")

    print("\n==== 汇总 ====")
    bad = 0
    for name, ok, note in results:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}  —— {note}")
        bad += 0 if ok else 1
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
