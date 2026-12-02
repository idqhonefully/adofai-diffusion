# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
"""临时诊断 v3：壳的所有窗口（含弹出菜单）+ UI 线程是否还活着。"""
import ctypes
import ctypes.wintypes as wt

u = ctypes.windll.user32
k = ctypes.windll.kernel32
PROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
u.EnumWindows.argtypes = [PROC, ctypes.c_void_p]
u.EnumWindows.restype = ctypes.c_bool
u.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
u.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
u.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.DWORD)]
u.IsWindowVisible.argtypes = [ctypes.c_void_p]
u.IsWindowVisible.restype = ctypes.c_bool
u.GetParent.argtypes = [ctypes.c_void_p]
u.GetParent.restype = ctypes.c_void_p
u.GetWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
u.GetWindow.restype = ctypes.c_void_p
u.GetForegroundWindow.restype = ctypes.c_void_p
u.IsWindowEnabled.argtypes = [ctypes.c_void_p]
u.IsWindowEnabled.restype = ctypes.c_bool

hwnd = u.FindWindowW(None, "ADOFAI Studio")
print("壳 hwnd = %s" % (hex(hwnd) if hwnd else None))
pid = wt.DWORD()
u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
print("pid = %d | 前台 = %s" % (pid.value, hex(u.GetForegroundWindow() or 0)))

rows = []


def cb(h, lparam):
    p = wt.DWORD()
    u.GetWindowThreadProcessId(h, ctypes.byref(p))
    if p.value == pid.value:
        t = ctypes.create_unicode_buffer(256)
        u.GetWindowTextW(h, t, 256)
        c = ctypes.create_unicode_buffer(128)
        u.GetClassNameW(h, c, 128)
        rows.append((h, c.value, t.value, bool(u.IsWindowVisible(h)),
                     u.GetParent(h), u.GetWindow(h, 4), bool(u.IsWindowEnabled(h))))
    return True


u.EnumWindows(PROC(cb), None)
for h, cls, title, vis, par, own, en in rows:
    print("hwnd=%s vis=%s enabled=%s owner=%s class=%r title=%r"
          % (hex(h), vis, en, hex(own) if own else None, cls, title))

# UI 线程还活着吗（超时 3s 不回就是被模态循环顶住了）
SMTO_ABORTIFHUNG = 0x0002
res = ctypes.c_ulong(0)
r = u.SendMessageTimeoutW(hwnd, 0x0000, 0, 0, SMTO_ABORTIFHUNG, 3000, ctypes.byref(res))
print("SendMessageTimeout(WM_NULL) 返回 =", r, "→", "活着" if r else "被顶住了")
