# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
# -*- coding: utf-8 -*-
"""appearance-shots.py —— 出**给主人肉眼过目**的留证图（第十二轮外观改动）

为什么单独一个脚本：
  `verify-appearance.py` 证的是"数字对不对"（Δ、计数、日志读数）。但外观这件事，
  数字证得了"边框变深了"，证不了"看着是不是像 Win11"。
  ⇒ 铁律：每轮外观改动都要留图给主人过目。（"设置图标画成豆腐框"就是这么发现的 ——
     当时探针量了 advance 宽度，对 PUA 码点零区分力，报了通过。）

做法：
  1. 起 publish 那份壳（主人双击的那份）→ 点侧栏「设置」
  2. 从 CDP 取各元素的 **CSS 几何**（getBoundingClientRect + devicePixelRatio）
  3. shellshot 抓**整窗原图**（不裁），从它自己的输出里读窗口 rect
  4. 由"侧栏铺满客户区高度 ⇒ 侧栏下缘 = 客户区下缘"这个真实地标反推客户区原点，
     再把 CSS 矩形换算成物理矩形（不靠猜标题栏多高）
  5. 用 pngprobe --crop 离线裁图：深/浅各出「材质区」与「控件区」一对，
     主人可以来回切着对比，比单张更容易发现异常

输出的四张（output/logs/appearance/）：
  shots-mat-dark.png   / shots-mat-light.png   材质四档 + 深浅切换行
  shots-ctl-dark.png   / shots-ctl-light.png   按钮/输入框/卡片（浅色下看不看得见框）

⚠ 会弹一个真窗口在主人桌面上（约 50 秒）。跑完必须关壳并还原 ui-prefs.json。
"""
import hashlib
import json
import os
import re
import subprocess
import time

ROOT = r"<REPO>"
PY = os.path.join(ROOT, "python313", "python.exe")
PUB = os.path.join(ROOT, r"app-cs\out\Release\net10.0-windows\win-x64\publish")
EXE = os.path.join(PUB, "AdofaiStudio.exe")
PREFS = os.path.join(ROOT, "output", "ui-prefs.json")
SHOT = os.path.join(ROOT, "app-cs", "tools", "shellshot.py")
PNGPROBE = os.path.join(ROOT, "gui", "tools", "pngprobe.py")
CDP = os.path.join(ROOT, "app-cs", "tools", "shellcdp.mjs")
OUT = os.path.join(ROOT, "output", "logs", "appearance")
NODE = r"~\.workbuddy\binaries\node\versions\22.22.2-3\node.exe"
TITLE = "ADOFAI Studio"

# `--mode screen` 是从 GetWindowRect 的原点抓的，那个矩形比**可见**窗口边缘往外多
# 约 4 物理像素（DWM 的不可见缩放边）⇒ 客户区原点要再内缩这么多。
EDGE_INSET = 4


def run(*args):
    r = subprocess.run(list(args), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return (r.stdout or "") + (r.stderr or "")


def cdp(js):
    out = run(NODE, CDP, "--eval", js)
    return "\n".join(l for l in out.splitlines() if not l.startswith("# 目标"))


GEO_JS = ("(function(){var d=window.devicePixelRatio;"
          "function r(s){var e=document.querySelector(s);if(!e)return null;"
          "var b=e.getBoundingClientRect();"
          "return [Math.round(b.left),Math.round(b.top),"
          "Math.round(b.width),Math.round(b.height)];}"
          "var pg=document.getElementById('page-settings');"
          "return JSON.stringify({dpr:d,"
          "scrollTop:pg?Math.round(pg.scrollTop):null,"
          "scrollH:pg?Math.round(pg.scrollHeight):null,"
          "sb:r('#sidebar'),grid:r('#matGrid'),appear:r('.appear-row'),"
          "openOut:r('#openOutBtn'),clean:r('#cleanBtn'),"
          "cards:[].slice.call(document.querySelectorAll('#page-settings .card'))"
          ".map(function(c){var b=c.getBoundingClientRect();"
          "return [Math.round(b.left),Math.round(b.top),"
          "Math.round(b.width),Math.round(b.height)];}),"
          "sel:document.querySelectorAll('#page-settings select').length,"
          "inp:document.querySelectorAll('#page-settings input').length,"
          "btn:document.querySelectorAll('#page-settings button.btn').length});})()")


def geo():
    r = cdp(GEO_JS)
    m = re.search(r"\{.*\}", r, re.S)
    if not m:
        print(f"  ⚠ 取几何失败：{r.strip()[:200]}")
        return None
    return json.loads(m.group(0))


def shoot_raw(png):
    txt = run(PY, SHOT, "--title", TITLE, "--mode", "screen", "-o", png)
    m = re.search(r"rect=(\d+),(\d+)\s+(\d+)×(\d+)", txt)
    if not m:
        print("  ⚠ 没读到窗口 rect：")
        print("  " + txt.strip().replace("\n", "\n  "))
        return None
    return tuple(int(g) for g in m.groups())


def cut(raw, out, phys, scale=1):
    x, y, w, h = [int(v) for v in phys]
    run(PY, PNGPROBE, raw, "--crop", f"{x},{y},{w},{h}", "-o", out,
        "--scale", str(scale))
    ok = os.path.exists(out)
    print(f"  {'✓' if ok else '⚠'} {os.path.basename(out):24s} "
          f"@{x},{y} {w}×{h} ×{scale}")
    return out if ok else None


def md5(path):
    return hashlib.md5(open(path, "rb").read()).hexdigest() if path and \
        os.path.exists(path) else ""


# 深浅两档同一块的 md5 ⇒ 收工前必须两两不同，否则说明"有一张是废的"
digs = {}


# ---------- 1. 备份偏好 + 起壳 ----------
os.makedirs(OUT, exist_ok=True)
old = open(PREFS, encoding="utf-8").read() if os.path.exists(PREFS) else None
print(f"偏好原值: {old!r}")
# 🔴 必须**显式写成深色起步**。第一版脚本偷懒直接用了现存偏好，而主人当时留在
#    light ⇒ 第一轮标着「深色」拍的其实是浅色，深浅两张图 md5 完全一样（都是浅色），
#    看着"两张图都在"，实际一张是废的。这种错最阴：图生成了、大小也正常，只是内容是错的。
open(PREFS, "w", encoding="utf-8").write('{"material":"mica","appearance":"dark"}')

env = dict(os.environ)
env.pop("DOTNET_ROOT", None)
env.pop("DOTNET_ROOT_X64", None)
env["ADOFAI_SHELL_CDP"] = "9222"
p = subprocess.Popen([EXE], cwd=PUB, env=env)
print(f"✓ 已起壳 pid={p.pid}")
time.sleep(16)

made = []
try:
    print("\n--- 点侧栏「设置」---")
    print("  " + cdp('document.querySelector(\'.nav[data-page="settings"]\').click();'
                     '"clicked"').strip())
    time.sleep(2.5)

    for theme, tag in (("dark", "深色"), ("light", "浅色")):
        if theme == "light":
            print(f"\n--- 切{tag} ---")
            print("  " + cdp('var b=document.querySelector(\'#appearSeg .dl'
                             '[data-app="light"]\');'
                             'if(b){b.click();"switched"}else{"NO-BTN"}').strip())
            time.sleep(1.6)

        print(f"\n=== {tag} ===")
        # ① 材质区：先回到页顶
        cdp('var pg=document.getElementById("page-settings");'
            'if(pg){pg.scrollTop=0}  "top"')
        time.sleep(1.0)
        g = geo()
        raw = os.path.join(OUT, f"raw-{theme}-top.png")
        wr = shoot_raw(raw)
        if not g or not wr:
            print("  ⚠ 缺几何或窗口 rect，跳过这一档")
            continue
        ww, wh = wr[2], wr[3]
        dpr, sb = g["dpr"], g["sb"]
        # 地标：侧栏铺满客户区高度 ⇒ 下缘 = 客户区下缘（可见底 = 窗口高 − EDGE_INSET）
        ct = (wh - EDGE_INSET) - round(sb[3] * dpr)
        cl = EDGE_INSET
        print(f"  dpr={dpr} 窗口 {ww}×{wh} | 侧栏 CSS 高 {sb[3]}px "
              f"⇒ 客户区原点 ({cl},{ct}) | 页 scrollH={g['scrollH']}")
        print(f"  自检：侧栏右缘 = {cl}+{sb[2]}×{dpr} = {cl + round(sb[2] * dpr)}"
              f" 物理px（应 ≈136，与 verify 的取样点 x=136 对齐）"
              f" | 控件数 select={g['sel']} input={g['inp']} btn={g['btn']}")

        def P(rect, pad_x=40, pad_y=40):
            x, y, w, h = rect
            return (cl + round(x * dpr) - pad_x,
                    max(0, ct + round(y * dpr) - pad_y),
                    round(w * dpr) + 2 * pad_x,
                    round(h * dpr) + 2 * pad_y)

        # 材质区 = 第 1 张卡（含标题「界面材质」）∪ 深浅行
        c0 = g["cards"][0]
        ax, ay, aw, ah = g["appear"]
        bx, by, bw, bh = c0
        x0, x1 = min(bx, ax), max(bx + bw, ax + aw)
        mat = (cl + round(x0 * dpr) - 40,
               max(0, ct + round(by * dpr) - 30),
               round((x1 - x0) * dpr) + 80,
               round((ay + ah - by) * dpr) + 60)
        f = cut(raw, os.path.join(OUT, f"shots-mat-{theme}.png"), mat)
        made.append(f)
        digs.setdefault("材质区", {})[theme] = md5(f)

        # ② 控件区：滚到底（按钮 + 设置卡里的下拉/输入）
        cdp('var pg=document.getElementById("page-settings");'
            'if(pg){pg.scrollTop=pg.scrollHeight}  "bottom"')
        time.sleep(1.2)
        g2 = geo()
        raw2 = os.path.join(OUT, f"raw-{theme}-ctl.png")
        wr2 = shoot_raw(raw2)
        if not g2 or not wr2:
            continue
        # 🔴 getBoundingClientRect 是**视口相对**的：滚到底之后，上面的卡会有负 top，
        #    直接拿来算物理 y 会裁到窗口外（裁出一片空、看着像"UI 没了"）。
        #    先只留视口内的卡，再取其中最靠下的两张。
        vis = [c for c in g2["cards"] if -20 <= c[1] <= 880 and c[3] > 40]
        if len(vis) >= 2:
            # 底部的两张卡（设置卡 + 按钮卡）合成一块
            xs = [c[0] for c in vis[-2:]]
            ys = [c[1] for c in vis[-2:]]
            xe = [c[0] + c[2] for c in vis[-2:]]
            ye = [c[1] + c[3] for c in vis[-2:]]
            ctl = (cl + round(min(xs) * dpr) - 40,
                   max(0, ct + round(min(ys) * dpr) - 30),
                   round((max(xe) - min(xs)) * dpr) + 80,
                   round((max(ye) - min(ys)) * dpr) + 60)
            f = cut(raw2, os.path.join(OUT, f"shots-ctl-{theme}.png"), ctl)
            made.append(f)
            digs.setdefault("控件区", {})[theme] = md5(f)
        else:
            print(f"  ⚠ 视口内只有 {len(vis)} 张卡，跳过控件区")

    print("\n=== 产物 ===")
    for f in made:
        if f:
            print(f"  {f}  ({os.path.getsize(f)} B)")

    # ★★ 自检：深浅两档的同一块必须**不是同一张图**。
    #    没有这道闸，本轮第一版就交了出去 —— 四张 raw 的 md5 全等，
    #    图有、尺寸对、看着正常，内容是错的（拍的全是浅色）。
    print("\n=== 自检：深浅两档的图必须真的不同 ===")
    bad = 0
    for kind, d in digs.items():
        a, b = d.get("dark", ""), d.get("light", "")
        same = bool(a) and a == b
        print(f"  {'✗' if same else '✓'} {kind}：dark={a[:12]} light={b[:12]}"
              f"{'  ← 两张完全一样，说明主题没切/没截到' if same else ''}")
        bad += same
    if bad:
        raise SystemExit("✗ 留证图自检不通过：有 %d 组深浅图完全相同，别拿它去过目" % bad)
    print("  ✓ 深浅各一张，内容确实不同")
finally:
    print("\n=== 收尸 ===")
    try:
        p.kill()
        print(f"✓ 已关壳 pid={p.pid}")
    except Exception as e:
        print(f"⚠ 关壳失败：{e}")
    if old is not None:
        open(PREFS, "w", encoding="utf-8").write(old)
        print(f"✓ 已还原 ui-prefs.json = {old!r}")
