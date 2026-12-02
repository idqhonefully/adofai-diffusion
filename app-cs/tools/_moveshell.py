# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把壳窗口挪进屏幕可见区并改尺寸（真机留证专用）。

为什么需要它：`shellshot.py --mode screen` 是从屏幕 DC 拷贝窗口矩形，**要求整个
窗口都在屏幕内**。壳自己开出来的窗口是按"宿主 minWidth(1100 CSS)×1.5 = 1650 物理"
往上给的，实测开成 2340×1410 且左上角在 (110,59) ⇒ 底边 1469 已经掉到 1440 的屏幕外，
于是抓回来的"左下角"根本不是窗口的角 —— DWM 圆角也就永远看不到。

用法：
  python _moveshell.py                      # 默认挪到 (100,80) 1700×1040
  python _moveshell.py --x 80 --y 60 --w 1720 --h 1000
  python _moveshell.py --title "ADOFAI Studio"
  python _moveshell.py --restore            # 只报当前位置，不动
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import time


def find(title: str) -> int:
    u = ctypes.windll.user32
    hwnd = u.FindWindowW(None, title)
    if not hwnd:
        # 标题可能带后缀（"xxx — ADOFAI Studio"）⇒ 遍历一次找包含关系
        found = []
        CB = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

        def cb(h, _l):
            n = ctypes.create_unicode_buffer(512)
            u.GetWindowTextW(h, n, 512)
            if title in n.value and u.IsWindowVisible(h):
                found.append((h, n.value))
            return True
        u.EnumWindows(CB(cb), 0)
        if not found:
            raise SystemExit("没找到标题含 %r 的可见窗口" % title)
        hwnd = found[0][0]
    return hwnd


def rect(hwnd: int):
    r = wt.RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r))
    return (r.left, r.top, r.right - r.left, r.bottom - r.top)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", default="ADOFAI Studio")
    ap.add_argument("--x", type=int, default=100)
    ap.add_argument("--y", type=int, default=80)
    ap.add_argument("--w", type=int, default=1700)
    ap.add_argument("--h", type=int, default=1040)
    ap.add_argument("--restore", action="store_true")
    a = ap.parse_args()

    u = ctypes.windll.user32
    hwnd = find(a.title)
    x, y, w, h = rect(hwnd)
    print("h 0x%X  当前 rect=(%d,%d) %dx%d" % (hwnd, x, y, w, h))

    # 屏幕尺寸（物理）—— 用来兜底"别又挪出屏幕"
    sw = u.GetSystemMetrics(0)
    sh = u.GetSystemMetrics(1)
    print("屏幕 %dx%d" % (sw, sh))

    if a.restore:
        return

    nw, nh = min(a.w, sw - a.x - 8), min(a.h, sh - a.y - 48)
    if not u.MoveWindow(hwnd, a.x, a.y, nw, nh, True):
        raise SystemExit("MoveWindow 失败")
    time.sleep(0.4)
    u.SetForegroundWindow(hwnd)
    time.sleep(0.8)
    x, y, w, h = rect(hwnd)
    print("→ 新 rect=(%d,%d) %dx%d   下边=%d 右边=%d（屏幕 %dx%d）"
          % (x, y, w, h, y + h, x + w, sw, sh))
    print("OK")


if __name__ == "__main__":
    main()
