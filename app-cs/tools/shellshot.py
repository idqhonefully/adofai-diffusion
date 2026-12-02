# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""抓壳窗口的**真实画面**（含非客户区 —— 标题栏、系统按钮都在里面）。

为什么需要它：这个沙箱里跑得起来进程、测得了探针，但**看不见画面**。
   以前验外观只能靠推理（"按代码应该是……"），改了 XAML 的边框/标题栏样式，
   美不美、有没有多出一条、按钮有没有重叠，全靠猜。这个工具把画面变成文件，
   于是外观也能像探针一样被**核对**。

两种抓法，实测选能用的那种：
  ① PrintWindow(hwnd, hdc, PW_RENDERFULLCONTENT=2) —— 让窗口自己重画一遍。
     WPF + DWM 材质窗口常常返回**全黑**（DWM 合成的内容不在这条路径上）。
  ② BitBlt 从屏幕 DC 拷窗口矩形 —— 所见即所得，但要求窗口在前台、不被遮。
默认先试 ①，结果全黑就自动退到 ②，并把用了哪种写进输出（结论要可追溯）。

用法：
  python shellshot.py                      # 抓默认窗口 → out/shot/shell-<时间>.png
  python shellshot.py -o xx.png            # 指定输出
  python shellshot.py --title "..."        # 指定窗口标题
  python shellshot.py --mode screen        # 强制走屏幕拷贝
  python shellshot.py --crop-top 120       # 只留顶部 120 物理像素（看标题栏细节）
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# 文件名带连字符，import 语句写不了 ⇒ 按路径加载（复用它那份零依赖 PNG 编码器，
# 不再手写一遍 zlib/CRC —— 两份实现迟早会漂移）。
import importlib.util as _ilu

_spec = _ilu.spec_from_file_location(
    "_iconpng", os.path.join(os.path.dirname(os.path.abspath(__file__)), "make-icon.py"))
_icon = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(_icon)
png_encode = _icon.png_encode

u = ctypes.windll.user32
g = ctypes.windll.gdi32

# ---- 每个用到的手柄都要声明类型：x64 下不声明会被截成 32 位，拿到的 HDC/位图句柄是假的 ----
u.FindWindowW.restype = ctypes.c_void_p
u.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
u.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.RECT)]
u.IsWindowVisible.argtypes = [ctypes.c_void_p]
u.GetWindowDC.restype = ctypes.c_void_p
u.GetWindowDC.argtypes = [ctypes.c_void_p]
u.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
u.PrintWindow.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
u.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
u.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
u.GetDC.restype = ctypes.c_void_p
u.GetDC.argtypes = [ctypes.c_void_p]
u.ReleaseDC.restype = ctypes.c_int
u.SetForegroundWindow.argtypes = [ctypes.c_void_p]
u.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.DWORD)]
u.IsIconic.argtypes = [ctypes.c_void_p]
u.IsIconic.restype = ctypes.c_bool
u.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
SW_RESTORE = 9

g.CreateCompatibleDC.restype = ctypes.c_void_p
g.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
g.CreateCompatibleBitmap.restype = ctypes.c_void_p
g.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
g.SelectObject.restype = ctypes.c_void_p
g.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
g.BitBlt.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                     ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
g.DeleteObject.argtypes = [ctypes.c_void_p]
g.DeleteDC.argtypes = [ctypes.c_void_p]

# 跨进程改窗口的 DWM 属性。用来做"材质档位到底有没有参与成像"的 A/B 实验：
# 同一个窗口、同一个位置，只换 backdrop 再抓一次屏 —— 两次像素一致就说明
# 材质被窗口自身的不透明层盖住了（设了等于没设）。
_dwm = ctypes.windll.dwmapi
_dwm.DwmSetWindowAttribute.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                       ctypes.POINTER(ctypes.c_int), ctypes.c_int]
DWMWA_SYSTEMBACKDROP_TYPE = 38
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_CAPTION_COLOR = 35           # COLORREF（0x00BBGGRR），COLOR_DEFAULT = 0xFFFFFFFF
COLOR_DEFAULT = 0xFFFFFFFF


def dwm_set(hwnd: int, attr: int, val: int) -> int:
    v = ctypes.c_int(val)
    return _dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), 4)


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


# 放在结构体之后：参数里要引到 BITMAPINFO，先声明会拿不到名字
g.GetDIBits.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint,
                        ctypes.c_void_p, ctypes.POINTER(BITMAPINFO), ctypes.c_uint]
g.GetDIBits.restype = ctypes.c_int


def find_window(title: str) -> int:
    """按标题找**主窗口**。

    🔴 不能只 FindWindow 拿第一个：同一个进程里还有别的同名顶层窗口
       （实测撞到一个 237×39、坐标 -32000,-32000 的隐藏辅助窗 —— 那玩意儿显然不是主窗口，
       按它去抓只能抓到一片黑）。所以枚举全部同名窗口，挑**面积最大**的那个。
    """
    PROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    u.EnumWindows.argtypes = [PROC, ctypes.c_void_p]
    hits: list[tuple[int, int, int]] = []
    buf = ctypes.create_unicode_buffer(512)

    def cb(h, _):
        u.GetWindowTextW(h, buf, 512)
        if buf.value == title:
            r = wt.RECT()
            u.GetWindowRect(h, ctypes.byref(r))
            hits.append((h, r.right - r.left, r.bottom - r.top))
        return True

    u.EnumWindows(PROC(cb), None)
    if not hits:
        print(f"✗ 找不到标题为「{title}」的窗口 —— 先把壳起起来")
        sys.exit(1)
    hits.sort(key=lambda x: x[1] * x[2], reverse=True)
    for h, w, hh in hits:
        if len(hits) > 1:
            print(f"  （同名窗口 0x{h:X} {w}×{hh}{'  ← 选它' if h == hits[0][0] else ''}）")
    return hits[0][0]


def grab(hwnd: int, x: int, y: int, w: int, h: int, src_from_screen: bool) -> bytes:
    """抓一块 BGRA 像素。src_from_screen=True 从屏幕 DC 拷（所见即所得）。"""
    src = u.GetDC(None) if src_from_screen else u.GetWindowDC(hwnd)
    if not src:
        raise RuntimeError("拿不到 DC")
    mem = g.CreateCompatibleDC(src)
    bmp = g.CreateCompatibleBitmap(src, w, h)
    old = g.SelectObject(mem, bmp)
    try:
        SRCCOPY = 0x00CC0020
        if src_from_screen:
            g.BitBlt(mem, 0, 0, w, h, src, x, y, SRCCOPY)
        else:
            # PW_RENDERFULLCONTENT(2)：让 DWM 合成的内容也画进来，否则 WebView2 常是空白
            if not u.PrintWindow(hwnd, mem, 2):
                g.BitBlt(mem, 0, 0, w, h, src, x, y, SRCCOPY)
        bi = BITMAPINFO()
        bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.bmiHeader.biWidth = w
        bi.bmiHeader.biHeight = -h            # 负高度 = 自上而下，省一次翻转
        bi.bmiHeader.biPlanes = 1
        bi.bmiHeader.biBitCount = 32
        bi.bmiHeader.biCompression = 0        # BI_RGB
        buf = ctypes.create_string_buffer(w * h * 4)
        got = g.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bi), 0)
        if not got:
            raise RuntimeError("GetDIBits 失败")
        return buf.raw
    finally:
        g.SelectObject(mem, old)
        g.DeleteObject(bmp)
        g.DeleteDC(mem)
        u.ReleaseDC(None if src_from_screen else hwnd, src)


def looks_blank(bgra: bytes) -> bool:
    """粗略判黑：抽样看绝大部分像素是不是全黑/全透明。"""
    n = len(bgra) // 4
    step = max(1, n // 4000)
    dark = tot = 0
    for i in range(0, n, step):
        b, gg, r, a = bgra[i * 4:i * 4 + 4]
        tot += 1
        if r < 8 and gg < 8 and b < 8:
            dark += 1
    return tot and dark / tot > 0.97


def save_png(path: str, w: int, h: int, bgra: bytes, alpha_to_black: bool = True) -> None:
    rgb = bytearray(w * h * 3)
    for i in range(w * h):
        b, gg, r, a = bgra[i * 4:i * 4 + 4]
        if alpha_to_black and a == 0:
            r = gg = b = 0
        rgb[i * 3] = r
        rgb[i * 3 + 1] = gg
        rgb[i * 3 + 2] = b
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    data = png_encode(w, h, 3, rgb)
    with open(path, "wb") as f:
        f.write(data)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", default="ADOFAI Studio")
    ap.add_argument("-o", "--out", default="")
    ap.add_argument("--mode", choices=["auto", "window", "screen"], default="auto")
    ap.add_argument("--crop-top", type=int, default=0, help="只保留顶部 N 物理像素")
    ap.add_argument("--crop", default="", metavar="X,Y,W,H",
                    help="裁一块（物理像素，原点=窗口左上角）。看某处细节用，比对着整窗缩略图猜靠谱")
    ap.add_argument("--avg", default="", metavar="X,Y,W,H",
                    help="打印这一块的均色(RGB)。做 A/B 对比用 —— 肉眼分辨不出的色差它能给数")
    ap.add_argument("--setbackdrop", type=int, default=None, metavar="N",
                    help="抓图前从外部把窗口材质改成 N（1=无 2=云母 3=亚克力），"
                         "用来验证材质档位有没有可见效果；抓完不改回，自己记住原值")
    ap.add_argument("--setdark", type=int, default=None, metavar="0|1",
                    help="抓图前从外部改深色模式位（验证标题栏是否受它控制）")
    ap.add_argument("--setcaption", default=None, metavar="default|#RRGGBB",
                    help="抓图前从外部改**标题栏配色**(DWM 35 号属性)，做 A/B 用："
                         "壳自己把实色档的标题栏设成客户区底色了，这里传 default 就退回"
                         "系统默认色 —— 两次像素一比，'修复前长什么样'就是实测而非推断")
    args = ap.parse_args()

    u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))   # 不 DPI 感知 = 坐标全错（探针踩过）

    hwnd = find_window(args.title)

    # 最小化的窗口 rect 是 -32000,-32000 + 一个假尺寸 —— 直接抓只能抓到垃圾。
    # 先还原（用完不还原回最小化：主人自己再按一下就好，替他改状态反而更烦）。
    if u.IsIconic(hwnd):
        print("  窗口当前是最小化（rect 在 -32000）→ 先还原再抓")
        u.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.9)

    r = wt.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(r))
    w, h = r.right - r.left, r.bottom - r.top
    t = ctypes.create_unicode_buffer(128)
    u.GetWindowTextW(hwnd, t, 128)
    print(f"✓ 窗口 0x{hwnd:X} 「{t.value}」 rect={r.left},{r.top} {w}×{h} 可见={bool(u.IsWindowVisible(hwnd))}")

    if args.setbackdrop is not None:
        hr = dwm_set(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, args.setbackdrop)
        print(f"  外部改材质 backdrop={args.setbackdrop} hr=0x{hr:08X}")
        time.sleep(1.2)
    if args.setdark is not None:
        hr = dwm_set(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, args.setdark)
        print(f"  外部改深色模式位={args.setdark} hr=0x{hr:08X}")
        time.sleep(1.2)
    if args.setcaption is not None:
        v = args.setcaption.strip()
        if v.lower() in ("default", "-1"):
            ref = COLOR_DEFAULT
        else:
            hx = v.lstrip("#")
            if len(hx) != 6:
                print("✗ --setcaption 应为 default 或 #RRGGBB")
                return 2
            r, g, b = (int(hx[i:i + 2], 16) for i in (0, 2, 4))
            ref = r | (g << 8) | (b << 16)        # COLORREF 是 0x00BBGGRR
        hr = dwm_set(hwnd, DWMWA_CAPTION_COLOR, ctypes.c_int(ref).value)
        print(f"  外部改标题栏配色={v} (ref=0x{ref:08X}) hr=0x{hr:08X}")
        time.sleep(1.2)

    mode = args.mode
    if mode in ("auto", "window"):
        bgra = grab(hwnd, 0, 0, w, h, src_from_screen=False)
        if looks_blank(bgra):
            print("  PrintWindow 抓出来是全黑（DWM 合成窗口的常态）→ 退到屏幕拷贝")
            mode = "screen"
        else:
            print("  PrintWindow 有效（含非客户区，标题栏在框内）")
    if mode == "screen":
        u.SetForegroundWindow(hwnd)
        time.sleep(0.6)
        bgra = grab(hwnd, r.left, r.top, w, h, src_from_screen=True)
        print("  用屏幕拷贝（要求窗口在前台且不被遮挡）")

    if args.avg:
        try:
            ax, ay, aw, ah = (int(v) for v in args.avg.split(","))
        except Exception:
            print("✗ --avg 格式应为 X,Y,W,H")
            return 2
        px = []
        for y in range(max(0, ay), min(ay + ah, h)):
            base = y * w * 4
            for x in range(max(0, ax), min(ax + aw, w)):
                o = base + x * 4
                px.append(bgra[o:o + 3])
        n = len(px) or 1
        bb = round(sum(p[0] for p in px) / n)
        gg = round(sum(p[1] for p in px) / n)
        rr = round(sum(p[2] for p in px) / n)
        print(f"  均色(RGB) @ {ax},{ay} {aw}×{ah} = ({rr},{gg},{bb})")

    if args.crop_top:
        ch = min(args.crop_top, h)
        rows = []
        for y in range(ch):
            rows.append(bgra[y * w * 4:(y + 1) * w * 4])
        bgra, h = b"".join(rows), ch

    if args.crop:
        try:
            cx, cy, cw, ch2 = (int(v) for v in args.crop.split(","))
        except Exception:
            print("✗ --crop 格式应为 X,Y,W,H")
            return 2
        cx, cy = max(0, cx), max(0, cy)
        cw, ch2 = min(cw, w - cx), min(ch2, h - cy)
        rows = [bgra[((cy + y) * w + cx) * 4:((cy + y) * w + cx + cw) * 4] for y in range(ch2)]
        bgra, w, h = b"".join(rows), cw, ch2
        print(f"  已裁 {cx},{cy} {cw}×{ch2}")

    out = args.out or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "out", "shot", f"shell-{time.strftime('%H%M%S')}.png")
    save_png(out, w, h, bgra)
    print(f"✓ 已保存 {out}  ({w}×{h})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
