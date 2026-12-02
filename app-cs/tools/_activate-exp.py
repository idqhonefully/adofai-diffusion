# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
"""实验：哪种"把窗口弄到前台"的手法在当前环境下真的有效。"""
import ctypes
import ctypes.wintypes as wt
import time

u = ctypes.windll.user32
k = ctypes.windll.kernel32
u.FindWindowW.restype = ctypes.c_void_p
u.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
u.GetForegroundWindow.restype = ctypes.c_void_p
u.SetForegroundWindow.argtypes = [ctypes.c_void_p]
u.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
u.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
k.GetCurrentThreadId.restype = wt.DWORD
u.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                           ctypes.c_int, ctypes.c_int, ctypes.c_uint]
u.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
u.BringWindowToTop.argtypes = [ctypes.c_void_p]
u.SwitchToThisWindow.argtypes = [ctypes.c_void_p, wt.BOOL]
u.IsIconic.argtypes = [ctypes.c_void_p]
u.GetAsyncKeyState.argtypes = [ctypes.c_int]

HWND_TOP, HWND_TOPMOST, HWND_NOTOPMOST = 0, -1, -2
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
SW_SHOW, SW_RESTORE = 5, 9
VK_MENU = 0x12

h = u.FindWindowW(None, "ADOFAI Studio")
print("壳 =", hex(h))


def fg():
    return u.GetForegroundWindow()


def show():
    f = fg()
    return f"0x{f:X}" + ("  ← 就是壳 ✓" if f == h else "（不是壳）")


def alt_tap():
    u.keybd_event(VK_MENU, 0, 0, 0)
    time.sleep(0.02)
    u.keybd_event(VK_MENU, 0, 2, 0)
    time.sleep(0.05)


tests = []


def t1():
    u.SetForegroundWindow(h)


def t2():
    alt_tap(); u.SetForegroundWindow(h)


def t3():
    f = fg()
    tid = u.GetWindowThreadProcessId(f, None) if f else 0
    me = k.GetCurrentThreadId()
    if tid and tid != me:
        u.AttachThreadInput(me, tid, True)
        u.SetForegroundWindow(h)
        time.sleep(0.15)
        u.AttachThreadInput(me, tid, False)
    else:
        u.SetForegroundWindow(h)


def t4():
    u.SwitchToThisWindow(h, True)


def t5():
    u.SetWindowPos(h, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
    u.SetForegroundWindow(h)
    u.SetWindowPos(h, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)


def t6():
    u.ShowWindow(h, SW_RESTORE)
    u.BringWindowToTop(h)
    u.SetForegroundWindow(h)


def t7():
    alt_tap(); u.SwitchToThisWindow(h, True)


for name, fn in [("① SetForegroundWindow", t1), ("② Alt 敲一下 + SetForegroundWindow", t2),
                 ("③ AttachThreadInput + SetForegroundWindow", t3),
                 ("④ SwitchToThisWindow(h, True)", t4),
                 ("⑤ TOPMOST→SetForeground→NOTOPMOST", t5),
                 ("⑥ ShowWindow(RESTORE)+BringWindowToTop+SetFg", t6),
                 ("⑦ Alt 敲一下 + SwitchToThisWindow", t7)]:
    print(f"\n{name}\n  之前 {show()}")
    fn()
    time.sleep(0.6)
    print(f"  之后 {show()}")
