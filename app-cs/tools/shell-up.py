# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
"""把 C# 壳拉起来并**保持存活**，等网关与 sidecar 都就绪后返回。

和 run-probe.py 的区别：这个探针**不收尸**，因为接力棒要交给 node 探针
（uicheck.js / importprobe.js），它们要对着 C# 壳自己供出来的 8766 跑回归。
收尸由调用方最后手动做（taskkill /IM AdofaiStudio.exe）。

用法：python shell-up.py [最长等待秒数]
"""
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

EXE = r"<REPO>\app-cs\out\Debug\net10.0-windows\AdofaiStudio.exe"
LOG = r"<REPO>\app-cs\logs\app.log"

WAIT = int(sys.argv[1]) if len(sys.argv) > 1 else 90


def http_ok(url, timeout=2):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status, r.read(400)
    except urllib.error.HTTPError as e:
        return e.code, b""
    except Exception as e:
        return None, str(e).encode()


def main():
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "w", encoding="utf-8"):
        pass

    # 先清场：8766 上若有上次残留的本程序，Shell 自己会处理；这里只报告
    for port in (8765, 8766):
        r = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True)
        for line in r.stdout.decode("gbk", errors="replace").splitlines():
            if ":%d " % port in line and "LISTENING" in line:
                print("⚠ 端口 %d 已被占用: %s" % (port, line.strip()))

    env = os.environ.copy()
    # DOTNET_ROOT 若已在环境里会随 copy 带过去；没设就不动，让 dotnet 按 PATH 自己找
    print("启动:", EXE)
    p = subprocess.Popen([EXE], cwd=os.path.dirname(EXE), env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print("pid=%d（不收尸，留给后续探针用）" % p.pid)

    gw_ok = side_ok = False
    deadline = time.time() + WAIT
    while time.time() < deadline:
        if not gw_ok:
            code, body = http_ok("http://127.0.0.1:8766/index.html")
            if code == 200 and b"<html" in body.lower()[:200]:
                gw_ok = True
                print("✓ 网关 8766 已供出导入页（%d 字节起头）" % len(body))
        if not side_ok:
            code, body = http_ok("http://127.0.0.1:8765/api/health")
            if code == 200 and b'"ok"' in body:
                side_ok = True
                print("✓ sidecar 8765 健康:", body.decode("utf-8", "replace")[:120])
        if gw_ok and side_ok:
            break
        if p.poll() is not None:
            print("✗ 壳已退出 code=%s" % p.returncode)
            break
        time.sleep(1)

    print("-" * 64)
    print("网关:", "✓" if gw_ok else "✗", "| sidecar:", "✓" if side_ok else "✗")
    print("-" * 64)
    try:
        with open(LOG, encoding="utf-8", errors="replace") as f:
            lines = [ln for ln in f.read().splitlines() if ln.strip()]
        print("\n".join(lines[-45:]))
    except FileNotFoundError:
        print("(无日志)")
    print("-" * 64)
    return 0 if (gw_ok and side_ok) else 1


if __name__ == "__main__":
    sys.exit(main())
