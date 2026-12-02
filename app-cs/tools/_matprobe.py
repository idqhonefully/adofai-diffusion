# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
# -*- coding: utf-8 -*-
"""材质档位对界面到底有没有可见影响 —— 跨进程改窗口属性 + 屏幕像素对账。

为什么这么测：壳自己的 ApplyMaterial 返回 hr=0，只证明"系统接受了"，
不证明"看得见"。这里从外部把同一窗口的 backdrop 在 亚克力/无 之间来回切，
在**同一位置**抓两次真实屏幕像素：
  两次不同 → 材质真的参与成像
  两次一致 → 材质被窗口自身的不透明层盖住 = 设了等于没设

不改任何用户设置，跑完还原成亚克力。
"""
import ctypes
import ctypes.wintypes as wt
import sys
import time

u = ctypes.windll.user32
g = ctypes.windll.gdi32

u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
u.FindWindowW.restype = ctypes.c_void_p
u.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
u.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.RECT)]
u.GetClientRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.RECT)]
u.ClientToScreen.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.POINT)]
u.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
                           ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
u.GetDC.restype = ctypes.c_void_p
u.GetDC.argtypes = [ctypes.c_void_p]
u.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
# 🔴 这两个不声明原型就会得到 32 位截断的句柄，比较恒为 False ——
#   表现出来是"这个点不是壳"，把一个正常窗口判成被别人盖住。
u.WindowFromPoint.restype = ctypes.c_void_p
u.WindowFromPoint.argtypes = [wt.POINT]
u.GetAncestor.restype = ctypes.c_void_p
u.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
u.IsWindowVisible.argtypes = [ctypes.c_void_p]
u.IsIconic.restype = ctypes.c_bool
u.IsIconic.argtypes = [ctypes.c_void_p]
u.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
u.GetForegroundWindow.restype = ctypes.c_void_p
g.CreateCompatibleDC.restype = ctypes.c_void_p
g.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
g.CreateCompatibleBitmap.restype = ctypes.c_void_p
g.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
g.SelectObject.restype = ctypes.c_void_p
g.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
g.BitBlt.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                     ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
g.GetPixel.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
g.GetPixel.restype = wt.DWORD
g.DeleteObject.argtypes = [ctypes.c_void_p]
g.DeleteDC.argtypes = [ctypes.c_void_p]

dwm = ctypes.windll.dwmapi
dwm.DwmSetWindowAttribute.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                      ctypes.POINTER(ctypes.c_int), ctypes.c_int]

HWND_TOPMOST = ctypes.c_void_p(-1)
HWND_NOTOPMOST = ctypes.c_void_p(-2)
SWP_NOSIZE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x0001, 0x0010, 0x0040
SRCCOPY = 0x00CC0020
DWMWA_SYSTEMBACKDROP_TYPE = 38
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
TITLE = "ADOFAI Studio"


def set_attr(hwnd, attr, val):
    v = ctypes.c_int(val)
    return dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), 4)


def grab(x, y, w, h):
    sdc = u.GetDC(None)
    mdc = g.CreateCompatibleDC(sdc)
    bmp = g.CreateCompatibleBitmap(sdc, w, h)
    old = g.SelectObject(mdc, bmp)
    g.BitBlt(mdc, 0, 0, w, h, sdc, x, y, SRCCOPY)
    px = []
    for j in range(h):
        for i in range(w):
            c = g.GetPixel(mdc, i, j)
            px.append((c & 0xFF, (c >> 8) & 0xFF, (c >> 16) & 0xFF))   # BGR
    g.SelectObject(mdc, old)
    g.DeleteObject(bmp)
    g.DeleteDC(mdc)
    u.ReleaseDC(None, sdc)
    n = len(px)
    return tuple(round(sum(p[k] for p in px) / n) for k in range(3))


def diff(a, b):
    return sum(abs(x - y) for x, y in zip(a, b))


def main():
    hwnd = u.FindWindowW(None, TITLE)
    if not hwnd:
        print(f"✗ 找不到「{TITLE}」")
        return 1
    home = wt.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(home))
    cl = wt.RECT()
    u.GetClientRect(hwnd, ctypes.byref(cl))
    cw, ch = cl.right - cl.left, cl.bottom - cl.top
    print(f"✓ 壳 hwnd=0x{hwnd:X} 位置=({home.left},{home.top}) 客户区={cw}×{ch}")
    print(f"  可见={bool(u.IsWindowVisible(hwnd))} 最小化={bool(u.IsIconic(hwnd))} 最大化={bool(u.IsZoomed(hwnd))}")
    org = wt.POINT(0, 0)
    u.ClientToScreen(hwnd, ctypes.byref(org))
    probe = wt.POINT(org.x + 250, org.y + ch - 80)
    under = u.GetAncestor(u.WindowFromPoint(probe), 2)
    print(f"  客户区原点={org.x},{org.y} | 试探点 {probe.x},{probe.y} 顶层=0x{under or 0:X}"
          f" → {'✓ 是壳' if under == hwnd else '✗ 被别的窗口盖着'}")

    # 采样点：客户区底部空白（页面底），以及卡片区外的左栏底
    samples = {
        "底部空白": (250, ch - 80),
        "左栏下方": (80, ch - 200),
    }

    zoomed = bool(u.IsZoomed(hwnd))
    try:
        if zoomed:
            u.ShowWindow(hwnd, 9)
            time.sleep(0.8)
        u.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                       SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW)
        time.sleep(0.8)

        # 🔴 硬门禁：置顶之后再来一次。抓屏读的是**屏幕上看到的像素**，
        #    只要有一点被别的窗口压着，读到就是那个窗口 —— 会得到"各档完全一致"
        #    这种看着特别像结论的假数据。宁可拒绝给结论。
        under = u.GetAncestor(u.WindowFromPoint(probe), 2)
        if under != hwnd:
            print(f"  ✗ 置顶后该点顶层=0x{under or 0:X}，不是壳 —— 窗口被压着，读数不可信，先测不了")
            return 2
        print("  ✓ 置顶后试探点确实属于壳，继续")

        results = {}
        for name, (lx, ly) in samples.items():
            pt = wt.POINT(lx, ly)
            u.ClientToScreen(hwnd, ctypes.byref(pt))

            set_attr(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, 3)      # 亚克力
            time.sleep(0.8)
            a = grab(pt.x, pt.y, 20, 20)

            set_attr(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, 1)      # 无材质
            time.sleep(0.8)
            b = grab(pt.x, pt.y, 20, 20)

            set_attr(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, 2)      # 云母
            time.sleep(0.8)
            c = grab(pt.x, pt.y, 20, 20)

            set_attr(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, 3)      # 还原亚克力
            results[name] = (a, b, c)
            print(f"\n  【{name}】屏幕点 {pt.x},{pt.y}")
            print(f"    亚克力 = {a}")
            print(f"    无材质 = {b}   ← 与亚克力差 {diff(a, b)}")
            print(f"    云母   = {c}   ← 与亚克力差 {diff(a, c)}")

        worst = max(max(diff(a, b), diff(a, c)) for a, b, c in results.values())
        print()
        if worst >= 4:
            print(f"  → ✓ 材质档位**真的参与成像**（最大色差 {worst}）")
        else:
            print(f"  → ✗ 材质档位对屏幕像素**毫无影响**（最大色差 {worst}）")
            print("     结论：窗口自身有一层不透明底把 DWM 材质盖住了 —— ")
            print("     ApplyMaterial 返回 hr=0 是\"系统收下了\"，不是\"看得见\"。")

        # 顺带验证深色模式那一位（标题栏跟随主题的那条通路）
        set_attr(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, 0)
        time.sleep(0.8)
        light = grab(home.left + cw // 2, home.top + 12, 60, 12)
        set_attr(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, 1)
        time.sleep(0.8)
        dark = grab(home.left + cw // 2, home.top + 12, 60, 12)
        print(f"\n  【标题栏】强制浅色 = {light} | 强制深色 = {dark} → 色差 {diff(light, dark)}")
        print("    " + ("✓ 标题栏确实受这一位控制（原生标题栏在走系统主题）"
                       if diff(light, dark) >= 8 else
                       "✗ 标题栏不受这一位控制"))
    finally:
        set_attr(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, 3)
        set_attr(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, 1)
        u.SetWindowPos(hwnd, HWND_NOTOPMOST, home.left, home.top, 0, 0,
                       SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW)
        if zoomed:
            u.ShowWindow(hwnd, 3)
        print(f"\n（已还原：亚克力 + 深色标题栏 + 原位 {home.left},{home.top}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
