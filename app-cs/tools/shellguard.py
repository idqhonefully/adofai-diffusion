# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
#!/usr/bin/env python3
"""shellguard.py —— publish 前的守卫：谁在跑壳？现在能不能 publish？该收哪些测试实例？

为什么需要它（这坑踩过两次）：主人的壳跑的就是 publish 那两份文件
（`out/Release/.../publish/AdofaiStudio.dll|.exe`），**壳开着的时候 publish 会在拷贝阶段
失败**（MSB3026），还可能留下半新半旧的混合产物 —— 那比"没 publish"更糟，因为
启动器会照常启动它、而里面是两份不同版本的东西。

🔴 **只认带调试口的实例**：我起的测试实例一律带 `ADOFAI_SHELL_CDP`（默认 9222）监听，
主人自己双击起来的**永远没有**。所以"某 PID 自己监听着 CDP 端口"就是**我起的**的可靠指纹
—— 比"启动时间新不新"靠谱（主人也可能刚开 5 分钟）。

🔴 **但调试口的 owner 不是 AdofaiStudio 自己，而是它的 WebView2 子进程**
（`msedgewebview2.exe`）—— 于是第一版"`pid in cdp_pids`"永远不成立，
`--kill-mine` 会宣布"没有我起的实例"、什么都不干（我自己的测试壳就这么漏在了外面，
还顺带把 publish 锁住了）。所以这里**按父子关系判**：CDP 端口 owner 是某个
AdofaiStudio 的**后代** ⇒ 那个壳就是我起的。父表取不到时退回旧的直接匹配（宁可少杀，不可错杀）。

用法：
  # 看一眼：谁在跑、占着哪份产物、现在能不能 publish
  python app-cs/tools/shellguard.py --check

  # 收掉我自己的测试实例（**只杀带 CDP 口的**，主人的壳安全）
  python app-cs/tools/shellguard.py --kill-mine

  # 换调试口（配合 ADOFAI_SHELL_CDP=别的端口起壳时）
  python app-cs/tools/shellguard.py --check --cdp 9333
"""
import argparse
import ctypes
import ctypes.wintypes as w
import datetime
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
APPCS = os.path.dirname(HERE)
# 🔴 ARTIFACTS 里写的是**仓库根**起算的相对路径（带 `app-cs/` 前缀），所以必须拼到 ROOT 上。
#    第一版拼到了 APPCS 上 ⇒ `app-cs/app-cs/out/...` ⇒ 三份产物全部报"不存在" ⇒
#    工具会宣布"✅ 可以 publish"（而 DLL 其实正被壳锁着）。**守卫工具误报绿灯比没有工具更危险**，
#    所以下面还加了"一份都没找到就报警"的自检。
ROOT = os.path.dirname(APPCS)
ARTIFACTS = [
    ("publish/AdofaiStudio.dll", "app-cs/out/Release/net10.0-windows/win-x64/publish/AdofaiStudio.dll"),
    ("publish/AdofaiStudio.exe", "app-cs/out/Release/net10.0-windows/win-x64/publish/AdofaiStudio.exe"),
    ("Debug/AdofaiStudio.dll", "app-cs/out/Debug/net10.0-windows/AdofaiStudio.dll"),
]

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_TERMINATE = 0x0001


class FILETIME(ctypes.Structure):
    _fields_ = [("lo", w.DWORD), ("hi", w.DWORD)]


def shell_pids():
    """当前在跑的 AdofaiStudio.exe 的 PID 列表（Windows 没有 pgrep，走 tasklist）。"""
    try:
        # 🔴 不能写 text=True —— 中文 Windows 的 tasklist/netstat 走的是 OEM 码页（GBK 936），
        #    按 utf-8 解会直接 UnicodeDecodeError（本工具第一版就死在这，崩在 threading 里、
        #    报错还指向 subprocess 内部，看着完全不像编码问题）。
        #    这里只解析 ASCII 记号（进程名 / 端口 / PID），所以 errors="replace" 足够：
        #    中文提示语变替换符无所谓，ASCII 一个不丢。
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq AdofaiStudio.exe", "/FO", "CSV", "/NH"],
            capture_output=True, encoding="utf-8", errors="replace", timeout=15,
        ).stdout
    except Exception:
        return []
    pids = []
    for line in out.splitlines():
        parts = [x.strip('"') for x in line.split('","')]
        if len(parts) > 1 and parts[0] == "AdofaiStudio.exe":
            try:
                pids.append(int(parts[1]))
            except ValueError:
                pass
    return pids


def start_time(pid):
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return None
    try:
        ct, et, kt, ut = FILETIME(), FILETIME(), FILETIME(), FILETIME()
        if not k32.GetProcessTimes(h, ctypes.byref(ct), ctypes.byref(et),
                                  ctypes.byref(kt), ctypes.byref(ut)):
            return None
        v = (ct.hi << 32) | ct.lo
        return datetime.datetime(1601, 1, 1) + datetime.timedelta(microseconds=v // 10)
    finally:
        k32.CloseHandle(h)


def parent_map():
    """pid -> ppid。取不到就返回空 dict（调用方退回旧逻辑）。

    🔴 **别用 `wmic`**：它在本机（Win11 25H2）**已被微软移除**，`wmic: command not found`
       ⇒ 这里永远返回空 dict ⇒ `mine_shells` 退回旧判据 ⇒ 认不出带调试口的测试壳，
       报成"大概率是主人自己开的"（实测踩到：`--kill-mine` 干站着不动，我还以为收干净了）。
    ⚠ 也别用 `subprocess(text=True)`：中文 Windows 的 OEM 码页会让它先崩在解码上。
    ✅ 用 Win32 `CreateToolhelp32Snapshot` —— 零外部命令、不受组件弃用影响。
    """
    TH32CS_SNAPPROCESS = 0x00000002
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class PROCESSENTRY32W(ctypes.Structure):
        # 别名 `w` = `ctypes.wintypes`（文件顶部 `import ctypes.wintypes as w`），
        # 与本文件 FILETIME 那处保持同一写法。
        _fields_ = [
            ("dwSize", w.DWORD), ("cntUsage", w.DWORD),
            ("th32ProcessID", w.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", w.DWORD), ("cntThreads", w.DWORD),
            ("th32ParentProcessID", w.DWORD),
            ("pcPriClassBase", ctypes.c_long), ("dwFlags", w.DWORD),
            ("szExeFile", w.WCHAR * 260),
        ]

    # 🔴 HANDLE 是 64 位，而 ctypes 默认把返回值当 c_int（32 位）—— 不声明 restype 会被截断，
    #   截断后句柄仍可能"看着非空"、于是静默拿到空表（比直接崩更难查）。声明清楚。
    k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    k32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    k32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]

    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:
        return {}
    m = {}
    try:
        e = PROCESSENTRY32W()
        e.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            m[int(e.th32ProcessID)] = int(e.th32ParentProcessID)
            ok = k32.Process32NextW(snap, ctypes.byref(e))
    except Exception:
        return m
    finally:
        k32.CloseHandle(snap)
    return m


def descendants(pid, pmap):
    """某个 PID 的全部后代（含多层：壳 -> WebView2 主子进程 -> 渲染进程…）。"""
    kids = {}
    for c, p in pmap.items():
        kids.setdefault(p, []).append(c)
    seen, stack = set(), [pid]
    while stack:
        cur = stack.pop()
        for c in kids.get(cur, []):
            if c not in seen:
                seen.add(c)
                stack.append(c)
    return seen


def listening_pids(port):
    """哪些 PID 自己监听着这个端口（= 带调试口的壳的 WebView2 子进程）。"""
    try:
        # 同上：`text=True` 会在中文 Windows 上先崩在解码，`out` 变 None（本工具第一版就这么死的）。
        out = subprocess.run(["netstat", "-ano"], capture_output=True,
                             encoding="utf-8", errors="replace", timeout=20).stdout
    except Exception:
        return set()
    found = set()
    for line in out.splitlines():
        f = line.split()
        if len(f) >= 5 and f[0].upper().startswith("TCP") and f[3] == "LISTENING":
            local = f[1]
            if local.endswith(":" + str(port)):
                try:
                    found.add(int(f[4]))
                except ValueError:
                    pass
    return found


def mine_shells(pids, cdp_pids, pmap):
    """哪些**壳** PID 是我起的（= 它自己 / 它的后代正监听着调试口）。

    🔴 为什么不能直接判 `pid in cdp_pids`：监听 9222 的**不是** `AdofaiStudio.exe`，
       而是它的 WebView2 子进程 `msedgewebview2.exe`（实测 owner PID 就是它）。
       于是第一版守卫把**我自己带调试口起的测试壳**判成"主人的"，`--kill-mine` 干站着不动 ——
       **守卫漏报比不报更危险**：我会以为收干净了，接着去 publish，撞上文件锁。
       正确口径：`owner ∈ {壳自己} ∪ 壳的所有后代`（壳 -> WebView2 主子进程 -> 渲染进程…多层）。
    """
    if not pids:
        return set()
    if not pmap:
        return {p for p in pids if p in cdp_pids}      # 取不到父子关系时退回旧逻辑
    out = set()
    for p in pids:
        if p in cdp_pids or (cdp_pids & descendants(p, pmap)):
            out.add(p)
    return out


def locked(path):
    """独占打不开 = 被进程占着（这里只想知道"能不能覆盖写"）。"""
    if not os.path.exists(path):
        return "不存在"
    try:
        f = open(path, "r+b")
        f.close()
        return "可写"
    except Exception as e:
        return "被占用(%s)" % type(e).__name__


def kill(pid):
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    h = k32.OpenProcess(PROCESS_TERMINATE, False, pid)
    if not h:
        return "打不开(权限?)"
    try:
        ok = k32.TerminateProcess(h, 0)
        return "已结束" if ok else "失败 err=%d" % ctypes.get_last_error()
    finally:
        k32.CloseHandle(h)


def main():
    ap = argparse.ArgumentParser(description="publish 前的壳实例守卫")
    ap.add_argument("--check", action="store_true", help="只报告（默认动作）")
    ap.add_argument("--kill-mine", action="store_true", help="收掉带调试口的测试实例")
    ap.add_argument("--cdp", type=int, default=9222, help="调试口端口（默认 9222 = ADOFAI_SHELL_CDP）")
    a = ap.parse_args()

    pids = shell_pids()
    cdp_pids = listening_pids(a.cdp)
    pmap = parent_map()
    mine_set = mine_shells(pids, cdp_pids, pmap)
    now = datetime.datetime.now()

    print("现在:", now.strftime("%Y-%m-%d %H:%M:%S"))
    if not pids:
        print("壳实例: 无")
    for pid in pids:
        st = start_time(pid)
        mine = pid in mine_set
        print("壳实例: PID %-6d 启动 %s  %s" % (
            pid,
            st.strftime("%H:%M:%S") if st else "?",
            "【带调试口 %d ⇒ 是我起的测试实例】" % a.cdp if mine else "【没有调试口 ⇒ 大概率是主人自己开的】",
        ))

    print("\n产物占用:")
    pub_locked = False
    missing = 0
    for label, rel in ARTIFACTS:
        p = os.path.join(ROOT, rel)
        s = locked(p)
        if s == "不存在":
            missing += 1
        if "被占用" in s and "publish" in label:
            pub_locked = True
        print("  %-26s %s" % (label, s))
    # 🔴 自检：一份产物都找不到 ⇒ 八成是路径写歪了，绝不能说"可以 publish"。
    #    （第一版就拼错成 app-cs/app-cs/... ⇒ 报"不存在" ⇒ 误报绿灯。）
    if missing == len(ARTIFACTS):
        print("\n⇒ 🔴 三份产物一份都没找到 ⇒ **路径算错了**，本工具的判断不可信。")
        print("   先修 ARTIFACTS / ROOT，别拿这个绿灯去 publish。")
        return 2

    if a.kill_mine:
        mine = sorted(mine_set)
        if not mine:
            print("\n收实例: 没有我起的（带调试口的）实例，什么都不动。")
        for pid in mine:
            print("\n收实例: PID %d -> %s" % (pid, kill(pid)))
        import time
        time.sleep(1.5)
        pub_locked = False
        for label, rel in ARTIFACTS:
            if "publish" in label and "被占用" in locked(os.path.join(ROOT, rel)):
                pub_locked = True

    print()
    if pub_locked:
        print("⇒ 🔴 现在**不能** publish：publish 产物被占着。")
        print("   主人关壳后重跑本脚本确认；别硬 publish（会 MSB3026，可能留半新半旧的产物）。")
        return 1
    print("⇒ ✅ 现在可以 publish（publish 产物没被占用）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
