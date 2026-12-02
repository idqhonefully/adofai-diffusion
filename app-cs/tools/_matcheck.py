# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
# -*- coding: utf-8 -*-
"""材质是否真的看得见 —— 用真实屏幕像素判定，不靠 hr 返回值。

原理：DWM 材质（亚克力/云母）是把**窗口后面的桌面**模糊后透出来。
      所以同一块内容区像素，在窗口位于桌面不同位置时颜色必然不同。
      把窗口挪个位置，抓同一相对点的像素：
        颜色跟着变 → 材质透出来了（生效）
        颜色一模一样 → 窗口是不透明实底，材质被盖住（没生效）

🔴 为什么不能只看 ApplyMaterial 的 hr：DwmSetWindowAttribute 返回 0 只说明
   "系统接受了这个属性"，不代表它可见。窗口客户区一刷不透明色就把它盖死了，
   而返回值依旧漂亮地是 0x00000000 —— 上一轮就差点被这个骗过去。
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

HWND_TOPMOST = ctypes.c_void_p(-1)
SWP_NOSIZE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x0001, 0x0010, 0x0040

SRCCOPY = 0x00CC0020
TITLE = "ADOFAI Studio"


def grab_region(x, y, w, h):
    """从**屏幕**抓一块像素（含 DWM 合成结果），返回 [[(b,g,r)...]] 矩阵。"""
    sdc = u.GetDC(None)
    mdc = g.CreateCompatibleDC(sdc)
    bmp = g.CreateCompatibleBitmap(sdc, w, h)
    old = g.SelectObject(mdc, bmp)
    g.BitBlt(mdc, 0, 0, w, h, sdc, x, y, SRCCOPY)
    rows = []
    for j in range(h):
        row = []
        for i in range(w):
            c = g.GetPixel(mdc, i, j)
            row.append(((c >> 16) & 0xFF, (c >> 8) & 0xFF, c & 0xFF))
        rows.append(row)
    g.SelectObject(mdc, old)
    g.DeleteObject(bmp)
    g.DeleteDC(mdc)
    u.ReleaseDC(None, sdc)
    return rows


def avg(rows):
    n = sum(len(r) for r in rows) or 1
    b = sum(p[0] for r in rows for p in r) / n
    gg = sum(p[1] for r in rows for p in r) / n
    rr = sum(p[2] for r in rows for p in r) / n
    return (round(rr), round(gg), round(b))


def main():
    hwnd = u.FindWindowW(None, TITLE)
    if not hwnd:
        print(f"✗ 找不到「{TITLE}」")
        return 1
    u.GetWindowThreadProcessId = u.GetWindowThreadProcessId  # noqa
    home = wt.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(home))
    w, h = home.right - home.left, home.bottom - home.top
    print(f"✓ 壳 hwnd=0x{hwnd:X} 原位=({home.left},{home.top}) {w}×{h}")

    zoomed = bool(u.IsZoomed(hwnd))
    if zoomed:
        u.ShowWindow(hwnd, 9)      # SW_RESTORE —— 最大化时挪不动
        time.sleep(1.0)

    # 采样点：左下角一块**没有卡片**的空白（页面底），和最左侧一条（侧边栏下方）
    cl = wt.RECT()
    u.GetClientRect(hwnd, ctypes.byref(cl))
    cw, ch = cl.right - cl.left, cl.bottom - cl.top
    sx, sy = 260, ch - 90          # 客户区坐标：底部空白处

    spots = {}
    spots["原位"] = (home.left + sx, home.top + sy)

    try:
        u.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                       SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW)
        time.sleep(0.6)
        a = grab_region(*spots["原位"], 24, 24)
        print(f"  原位({spots['原位'][0]},{spots['原位'][1]}) 采样 24×24 均色 = {avg(a)}")

        # 挪到桌面另一处：横向偏 400、纵向偏 260，同一相对点
        nx, ny = max(0, home.left - 500), max(0, home.top - 320)
        u.SetWindowPos(hwnd, HWND_TOPMOST, nx, ny, 0, 0,
                       SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW)
        time.sleep(0.9)
        pt = wt.POINT(sx, sy)
        u.ClientToScreen(hwnd, ctypes.byref(pt))
        b = grab_region(pt.x, pt.y, 24, 24)
        print(f"  挪后({pt.x},{pt.y}) 采样 24×24 均色 = {avg(b)}")

        d = sum(abs(x - y) for x, y in zip(avg(a), avg(b)))
        print()
        print(f"  两侧均色差 = {d}（各通道绝对值之和）")
        if d >= 6:
            print("  → ✓ 颜色**跟着桌面位置变了** ⇒ 材质真的透出来了（生效）")
        else:
            print("  → ✗ 颜色**一动不动** ⇒ 窗口是不透明实底，材质被盖住了（没生效）")
        print(f"  自检：若两侧都是纯 (14,17,22) 附近的死色，说明底下是 SolidColorBrush 那一层")
    finally:
        u.SetWindowPos(hwnd, ctypes.c_void_p(-2), home.left, home.top, 0, 0,
                       SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW)
        if zoomed:
            u.ShowWindow(hwnd, 3)
        print(f"\n（已把壳放回原位 {home.left},{home.top}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
