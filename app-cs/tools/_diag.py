# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
"""诊断：壳进程还活着，但网关端口没监听 —— 到底卡在哪一步？

看三件事：
  1. 进程存活时长 + 线程数 + 内存（判断是卡死还是刚起来）
  2. 它的顶层窗口（标题/类名/可见/是否最小化/rect）
  3. WebView2 子进程有没有起来（msedgewebview2.exe，父进程 = 壳）
"""
import ctypes
import ctypes.wintypes as wt
import subprocess
import sys
import time

u = ctypes.windll.user32
k = ctypes.windll.kernel32

u.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))

u.FindWindowW.restype = ctypes.c_void_p
u.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
u.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p),
                          ctypes.c_void_p]
u.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.DWORD)]
u.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
u.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
u.IsWindowVisible.argtypes = [ctypes.c_void_p]
u.IsWindowVisible.restype = ctypes.c_bool
u.IsIconic.argtypes = [ctypes.c_void_p]
u.IsIconic.restype = ctypes.c_bool
u.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.RECT)]
u.GetForegroundWindow.restype = ctypes.c_void_p

out = subprocess.run(["tasklist", "-FI", "IMAGENAME eq AdofaiStudio.exe", "/FO", "CSV", "/NH"],
                     capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
print("=== AdofaiStudio.exe 进程 ===")
print(out.strip() or "（没有）")

pids = []
for line in out.strip().splitlines():
    parts = [p.strip('"') for p in line.split('","')]
    if len(parts) >= 2 and parts[1].isdigit():
        pids.append(int(parts[1]))

wv = subprocess.run(["tasklist", "-FI", "IMAGENAME eq msedgewebview2.exe", "/FO", "CSV", "/NH"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
print("\n=== msedgewebview2.exe ===")
print(f"共 {len([l for l in wv.strip().splitlines() if l.strip()])} 个")

for pid in pids:
    print(f"\n=== PID {pid} 的顶层窗口 ===")
    found = []

    def cb(h, _):
        p = wt.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value != pid:
            return True
        t = ctypes.create_unicode_buffer(256)
        u.GetWindowTextW(h, t, 256)
        c = ctypes.create_unicode_buffer(128)
        u.GetClassNameW(h, c, 128)
        r = wt.RECT()
        u.GetWindowRect(h, ctypes.byref(r))
        found.append((h, c.value, t.value, bool(u.IsWindowVisible(h)), bool(u.IsIconic(h)),
                      (r.left, r.top, r.right - r.left, r.bottom - r.top)))
        return True

    u.EnumWindows(u.EnumWindows.argtypes[0](cb), None)
    if not found:
        print("  （一个都没有 —— 进程活着但没有窗口，等于卡在启动里）")
    for h, cls, title, vis, icon, r in found:
        print(f"  hwnd=0x{h:X} 类={cls!r} 标题={title!r} 可见={vis} 最小化={icon} rect={r}")

fg = u.GetForegroundWindow()
fgt = ctypes.create_unicode_buffer(256)
u.GetWindowTextW(fg, fgt, 256)
print(f"\n前台窗口 = {fgt.value!r}")
