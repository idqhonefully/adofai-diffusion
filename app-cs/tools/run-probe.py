# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
"""起 C# 壳 → 等几秒 → 读日志 → 收尸。

沙箱里没有桌面会话，起不了真窗口，所以这个探针只回答一个问题：
**进程能不能活过初始化，日志说了什么**。真实视觉必须主人双击看。

用法：
  python run-probe.py [等待秒数] [--exe | --publish | --selftest]

  （默认）     用 Debug 的 dll + 便携 dotnet 起（改完代码最快的一轮）
  --exe        用 Debug 的 apphost exe 起
  --publish    ★ 起**主人双击的那一份**：自包含 publish exe，**不设 DOTNET_ROOT**。
                 收尾验收一律用这个 —— 只有它才代表主人真会跑的东西。
                 （设了 DOTNET_ROOT 反而会掩盖"自包含没打全"的问题。）
  --selftest   额外带上 ADOFAI_SHELL_SELFTEST=1：壳自己把侧边栏点一遍，把每页
                 真实读数写进日志（等价于主人手动点一遍）。⚠ 会弹一个窗口，
                 并且**不会自己退出**，靠本脚本最后收尸。
"""
import os
import subprocess
import sys
import time

HOST = os.environ.get("DOTNET_HOST", "dotnet")
_ROOT = os.environ.get("ADOFAI_STUDIO_ROOT", r"<REPO>")
DEBUG_DIR = os.path.join(_ROOT, "app-cs", "out", "Debug", "net10.0-windows")
PUBLISH_EXE = os.path.join(_ROOT, "app-cs", "out", "Release", "net10.0-windows",
                           "win-x64", "publish", "AdofaiStudio.exe")
DLL = os.path.join(DEBUG_DIR, "AdofaiStudio.dll")
EXE = os.path.join(DEBUG_DIR, "AdofaiStudio.exe")
LOG = os.path.join(_ROOT, "app-cs", "logs", "app.log")

USE_PUBLISH = "--publish" in sys.argv
USE_EXE = "--exe" in sys.argv or USE_PUBLISH
SELFTEST = "--selftest" in sys.argv
GREP = ""
if "--grep" in sys.argv:
    GREP = sys.argv[sys.argv.index("--grep") + 1]
nums = [a for a in sys.argv[1:] if a.isdigit()]
WAIT = int(nums[0]) if nums else 10


def tail(text, keep=60):
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return "\n".join(lines[-keep:]) if lines else "(空)"


def main():
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "w", encoding="utf-8"):
        pass  # 清空，确保读到的都是这一轮的

    env = os.environ.copy()
    if USE_PUBLISH:
        # 🔴 自包含发布件**不能**设 DOTNET_ROOT —— 设了就变成"借系统运行时跑"，
        #    万一发布时漏了运行时文件，这样测也测不出来（上一轮的坑）。
        env.pop("DOTNET_ROOT", None)
        env.pop("DOTNET_ROOT_X64", None)
        cmd, cwd = [PUBLISH_EXE], os.path.dirname(PUBLISH_EXE)
    else:
        env["DOTNET_ROOT"] = r"<SDK>\sdk10"
        cmd = [EXE] if USE_EXE else [HOST, DLL]
        cwd = os.path.dirname(EXE)
    env["DOTNET_CLI_TELEMETRY_OPTOUT"] = "1"
    if SELFTEST:
        env["ADOFAI_SHELL_SELFTEST"] = "1"

    print("启动:", " ".join(cmd), ("[自走验收]" if SELFTEST else ""))
    p = subprocess.Popen(cmd, cwd=cwd, env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    print("pid=%d，等 %d 秒…" % (p.pid, WAIT))
    time.sleep(WAIT)

    alive = p.poll() is None
    print("进程状态:", "仍在运行 ✓" if alive else "已退出 code=%s" % p.returncode)

    print("-" * 64)
    try:
        with open(LOG, encoding="utf-8", errors="replace") as f:
            text = f.read()
        if GREP:
            # 只看关心的行：日志里"反代失败 /api/events"之类的噪声会把有用信息挤掉
            keep = [ln for ln in text.splitlines() if GREP in ln]
            print("\n".join(keep) if keep else "(没有含 %r 的行)" % GREP)
        else:
            print(tail(text))
    except FileNotFoundError:
        print("(没有日志文件 —— 连 OnStartup 都没走到，说明 host 就没起来)")
    print("-" * 64)

    if alive:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)],
                       capture_output=True)
        print("已收尸（含进程树）")


if __name__ == "__main__":
    main()
