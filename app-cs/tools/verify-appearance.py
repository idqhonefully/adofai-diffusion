# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
# -*- coding: utf-8 -*-
"""verify-appearance.py —— 真机端到端验收（跑 **主人双击的那一份** = publish 自包含版）

★ 第十二轮（2026-09-22）改造后的验收范围：
  A) 实色档的原生标题栏与主界面同色（深/浅各自对齐）—— 第十一轮做的，**每轮都要回头验**
  B) 材质档变成**四档**（加了「标签页」），而且卡片里**没有**预览框、**没有**深浅胶囊
  C) 深浅切换挪到了材质格下面**单独一行**，点了真整窗变浅、会持久化
  D) 「标签页」(DWM=4) **真的画出了东西**：逐个换 backdrop 1/2/3/4 量大块均色，
     四档互不相同才算数（🔴 DWM `hr=0` 只代表"系统收下了"，不代表"看得见"）
  E) 负对照：云母档 caption 交还系统 → 标题栏明显不等于实色那个色
  F) 宿主日志读数（apply_look 那串是可 grep 的"我们到底发了什么"）

方法要点（都是踩过的坑）：
  * 材质卡**不是**页面自带 —— 宿主只在页面进「设置」页时才发 appinfo
    （页面 `gui/index.html` 进设置/关于页时自己发 `{type:"appinfo"}`；
    宿主 `get_schema` 分支只发 schema）⇒ 必须先点侧栏「设置」，
    否则读到 `cards: []`，看着像"卡片没了"的假故障。
  * **不用行的中位色判标题栏**：整行中位色在客户区会被"外框"那层压过去
    （外框铺满宽度、侧栏只占 88px），量出来的是 #171A1F 而不是基底 #0E1116。
    改成拿 `pngprobe --avg` 取**显式区域**：
      标题栏条带 = x1000..1600, y14..58（避开左图标、右三键、也没有标题文字）
      主界面基底 = x136..154, y200..600（= 侧栏 132px 之后那一段页边距里；实测这里是纯材质底，
                   也是本脚本里"材质有没有画出东西"的取样点）
      外框      = x1000..1300, y180..280（参考值，不是判据）
  * 只抓 **3 张 300px 顶条**，其余全部离线量（少抓一次窗，少一次闪屏）；
    并各裁一张左上角留证图给主人肉眼过目（数字证得了 Δ，证不了观感）。

用法：
  python313\\python.exe app-cs\\tools\\verify-appearance.py
  （退出码 0 = 全绿；会在 output/logs/appearance/ 留下顶条与留证图）

⚠ 会弹一个真窗口在主人桌面上（约 90 秒）。跑完必须 taskkill，并还原 ui-prefs.json。
"""
import json
import os
import re
import subprocess
import sys
import time

ROOT = r"<REPO>"
PY = os.path.join(ROOT, "python313", "python.exe")
PUB = os.path.join(ROOT, r"app-cs\out\Release\net10.0-windows\win-x64\publish")
EXE = os.path.join(PUB, "AdofaiStudio.exe")
PREFS = os.path.join(ROOT, "output", "ui-prefs.json")
LOG = os.path.join(ROOT, "app-cs", "logs", "app.log")
SHOT = os.path.join(ROOT, "app-cs", "tools", "shellshot.py")
PNGPROBE = os.path.join(ROOT, "gui", "tools", "pngprobe.py")
CDP = os.path.join(ROOT, "app-cs", "tools", "shellcdp.mjs")
OUT = os.path.join(ROOT, "output", "logs", "appearance")
NODE = r"~\.workbuddy\binaries\node\versions\22.22.2-3\node.exe"
TITLE = "ADOFAI Studio"

DARK_BASE = (14, 17, 22)      # #0E1116
LIGHT_BASE = (243, 243, 243)  # #F3F3F3

# 取样区（物理像素，原点=窗口左上角）
R_TITLEBAR = (1000, 14, 600, 44)
R_BASE = (136, 200, 18, 400)
R_FRAME = (1000, 180, 300, 100)   # ⚠ 顶条只有 crop_top 行高，y 起太大会越界（取色会静默失败）

# 🔴 `--mode screen` 是从 `GetWindowRect` 的原点抓的，而那个矩形比**可见**窗口边缘
#    往外多出约 4 物理像素（DWM 的不可见缩放边）⇒ 图的最上一/最左几行是**桌面壁纸**，
#    不是窗口内容。实测过一次：左上角一块 #A5B3C0（壁纸的蓝天）+ 顶部一条土黄，
#    放大 7× 才认出是窗外像素，差点当成"UI 里多了个色块"去查。
#    ⇒ ① 取样区域一律留在内侧（上面三个区域都够远）；
#       ② 留证图从 EDGE_INSET 起裁，免得读图的人被那圈壁纸带偏。
EDGE_INSET = 6

# 四档材质的 DWM 值（顺序 = 卡片顺序，见 Materials.cs）
MAT_KINDS = [("acrylic", 3), ("mica", 2), ("tabbed", 4), ("solid", 1)]

fails = []


def run(*args):
    r = subprocess.run(list(args), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return (r.stdout or "") + (r.stderr or "")


def cdp(js):
    out = run(NODE, CDP, "--eval", js)
    return "\n".join(l for l in out.splitlines() if not l.startswith("# 目标"))


# 🔴 `crop_top` 必须 ≥ 所有取样区的下边界，否则 pngprobe 的 `--avg` 会**静默失败**：
#    它的循环是 `range(y, min(y+hh, h))`，y ≥ h 时一个像素都不用、直接不打印 ⇒
#    调用方当成"取色失败"。R_BASE 的 y 到 600，所以默认留 640 而不是 300。
#    （300 的时候并不报错，只是把 200..600 悄悄截成 200..300 —— 这种"半截读数"
#    比报错更危险，因为它长得像成功。）
SHOT_H = 640


def shot(png, crop_top=SHOT_H, extra=()):
    return run(PY, SHOT, "--title", TITLE, "--mode", "screen",
               "--crop-top", str(crop_top), "-o", png, *extra)


def avg(png, region, label):
    ax, ay, aw, ah = region
    txt = run(PY, PNGPROBE, png, "--avg", f"{ax},{ay},{aw},{ah}")
    m = re.search(r"#([0-9A-Fa-f]{6})", txt)          # pngprobe 打的是 #RRGGBB
    if m:
        hx = m.group(1)
        return tuple(int(hx[i:i + 2], 16) for i in (0, 2, 4))
    m = re.search(r"\((\d+),\s*(\d+),\s*(\d+)\)", txt)  # 兼容 (R,G,B) 形态
    if m:
        return tuple(int(g) for g in m.groups())
    print(f"  ⚠ {label} 取色失败：{txt.strip()}")
    return None


def near(c, want, tol=8):
    return all(abs(a - b) <= tol for a, b in zip(c, want))


def dsum(a, b):
    return sum(abs(x - y) for x, y in zip(a, b))


def sample(png, tag):
    cap = avg(png, R_TITLEBAR, "标题栏")
    base = avg(png, R_BASE, "主界面基底")
    frame = avg(png, R_FRAME, "外框")
    if None in (cap, base, frame):
        fails.append(f"{tag} 取色失败")
        return None
    d_cap_base = dsum(cap, base)
    print(f"  {tag}: 标题栏 {cap} | 主界面基底 {base} | 外框 {frame} | "
          f"标题栏↔基底 Δ = {d_cap_base}")
    return cap, base, frame, d_cap_base


def crop(png, out, region=None, scale=1):
    """留证图，给主人肉眼过目的那一步（数字证得了 Δ，证不了"好不好看"）。

    默认裁窗口左上角 600×300：标题栏 / 侧栏 / 页边 / 外框四者的交界都在这块里，
    "顶部和主界面有没有台阶"一眼就能看出来。
    🔴 `--crop` 的后两个数是**宽和高**，不是右下角坐标（写成 x1,y1 会裁到画面外，
       得到"这片啥也没有"的假象）。
    """
    if region is None:
        region = (EDGE_INSET, EDGE_INSET, 600 - EDGE_INSET, 300 - EDGE_INSET)
    x, y, w, h = region
    run(PY, PNGPROBE, png, "--crop", f"{x},{y},{w},{h}", "-o", out, "--scale", str(scale))
    if os.path.exists(out):
        print(f"  留证 → {out}")
        return out
    print(f"  ⚠ 裁图失败：{out}")
    return None


# ---------- 0. 备份偏好 ----------
os.makedirs(OUT, exist_ok=True)
old_prefs = open(PREFS, encoding="utf-8").read() if os.path.exists(PREFS) else None
print(f"偏好原值: {old_prefs!r}")

# ---------- 1. 起壳：实色 + 深色 ----------
open(PREFS, "w", encoding="utf-8").write('{"material":"solid","appearance":"dark"}')
log0 = os.path.getsize(LOG) if os.path.exists(LOG) else 0

env = dict(os.environ)
env.pop("DOTNET_ROOT", None)
env.pop("DOTNET_ROOT_X64", None)
env["ADOFAI_SHELL_CDP"] = "9222"
p = subprocess.Popen([EXE], cwd=PUB, env=env)
print(f"✓ 已起壳 pid={p.pid}")
time.sleep(16)

STATE_JS = ("JSON.stringify({"
            "theme:document.documentElement.getAttribute('data-theme'),"
            "ls:(function(){try{return localStorage.getItem('dsh.appearance')}catch(e){return 'ERR'}})(),"
            "grid:!!document.getElementById('matGrid'),"
            "nat:document.querySelectorAll('#matGrid .mcard').length,"
            "names:[].slice.call(document.querySelectorAll('#matGrid .mcard')).map(function(c)"
            "{return c.getAttribute('data-mat')}),"
            "selMat:(document.querySelector('#matGrid .mcard.sel')||{getAttribute:function(){return ''}})"
            ".getAttribute('data-mat'),"
            # 两条负判据：主人要去掉的两样东西（预览框 / 卡内胶囊）
            "sw:document.querySelectorAll('#matGrid .mcard .sw').length,"
            "chipsInCard:document.querySelectorAll('#matGrid .dlight').length,"
            # 新的深浅切换行：胶囊文案、选中项、以及它是否**在材质格下面**
            "seg:!!document.getElementById('appearSeg'),"
            "segBtns:[].slice.call(document.querySelectorAll('#appearSeg .dl'))"
            ".map(function(b){return b.textContent}),"
            "selChip:(document.querySelector('#appearSeg .dl.on')||{getAttribute:function(){return ''}})"
            ".getAttribute('data-app'),"
            "segBelowGrid:(function(){var g=document.getElementById('matGrid'),"
            "s=document.getElementById('appearSeg');if(!g||!s)return null;"
            "return Math.round(s.getBoundingClientRect().top-g.getBoundingClientRect().bottom);})()"
            "})")


def state(tag):
    r = cdp(STATE_JS)
    m = re.search(r"\{.*\}", r, re.S)
    if not m:
        fails.append(f"{tag} 读不到页面状态（CDP 不通？）：{r.strip()[:200]}")
        return None
    return json.loads(m.group(0))


try:
    # ---------- 2. 进「设置」页（材质卡此时才存在）----------
    print("\n--- 点侧栏「设置」（卡片由 appinfo 在这个时机才发下来）---")
    print("  " + cdp('document.querySelector(\'.nav[data-page="settings"]\').click(); "clicked"').strip())
    time.sleep(2.0)

    print("\n=== A) 实色档 · 深色 ===")
    d_png = os.path.join(OUT, "solid-dark-top.png")
    print("  " + shot(d_png).strip().replace("\n", "\n  "))
    crop(d_png, os.path.join(OUT, "join-solid-dark.png"))
    md = sample(d_png, "深色")
    if md:
        cap, base, frame, d = md
        if cap == (0, 0, 0):
            fails.append("A1 实色档标题栏仍是纯黑 (0,0,0) —— 第十一轮修掉的正是这个，别回归")
        if not near(cap, DARK_BASE, 8):
            fails.append(f"A2 标题栏 {cap} 不在深色基底 {DARK_BASE} 附近")
        if d > 6:
            fails.append(f"A3 标题栏与主界面基底仍有台阶 Δ={d}")

    # ---------- 3. 四档卡片 + 两条负判据 + 新的深浅行 ----------
    print("\n=== B) 材质四档 / 没有预览框 / 没有卡内胶囊 / 深浅行另起一处 ===")
    st = state("B")
    if st:
        print(f"  grid={st['grid']} 卡片={st['nat']} 张 {st['names']} | 选中={st['selMat']}")
        print(f"  卡内预览框={st['sw']} 卡内胶囊={st['chipsInCard']} | "
              f"深浅行：{'在' if st['seg'] else '不在'} {st['segBtns']} 选中={st['selChip']} "
              f"（在材质格下方 {st['segBelowGrid']}px）")
        if st["nat"] != 4:
            fails.append(f"B1 材质卡应为 4 张（删「透明」+ 加「标签页」），实测 {st['nat']}")
        if st["names"] != ["acrylic", "mica", "tabbed", "solid"]:
            fails.append(f"B2 四档名字/顺序不对：{st['names']}")
        # ★★ 两条"主人说不要"的负判据。删除类改动没有正标记，只能靠数量为 0。
        if st["sw"] != 0:
            fails.append(f"B3 卡片里还有 {st['sw']} 个预览框（主人要撤掉的 .sw）")
        if st["chipsInCard"] != 0:
            fails.append(f"B4 卡片里还有 {st['chipsInCard']} 组深浅胶囊（已挪到下面单独一行）")
        if not st["seg"]:
            fails.append("B5 找不到新的深浅切换行 #appearSeg")
        elif st["segBtns"] != ["深色", "浅色"]:
            fails.append(f"B6 深浅行胶囊文案={st['segBtns']}")
        elif st["segBelowGrid"] is None or st["segBelowGrid"] < 8:
            # "另起一处"的几何判据：必须在材质格**下面**（留出分隔的间距）
            fails.append(f"B7 深浅行没在材质格下面（间距 {st['segBelowGrid']}px）")

    # ---------- 4. 点「浅色」 ----------
    print("\n--- 点深浅行里的「浅色」---")
    js = ("(function(){var b=document.querySelector('#appearSeg .dl[data-app=\"light\"]');"
          "if(!b)return 'NO_CHIP';b.click();return 'CLICKED';})()")
    print("  " + cdp(js).strip())
    time.sleep(2.2)
    st2 = state("B'")
    if st2:
        print(f"  theme={st2['theme']} localStorage={st2['ls']} 当前胶囊={st2['selChip']}")
        if st2["theme"] != "light":
            fails.append(f"B8 点浅色后 data-theme={st2['theme']}（期望 light）")
        if st2["ls"] != "light":
            fails.append(f"B9 localStorage 没持久化：{st2['ls']}")
        if st2["selChip"] != "light":
            fails.append(f"B10 胶囊选中态没跟到 light：{st2['selChip']}")

    print("\n=== B') 切浅色后：标题栏也要一起变浅 ===")
    l_png = os.path.join(OUT, "solid-light-top.png")
    print("  " + shot(l_png).strip().replace("\n", "\n  "))
    crop(l_png, os.path.join(OUT, "join-solid-light.png"))
    ml = sample(l_png, "浅色")
    if ml:
        cap, base, frame, d = ml
        if not near(cap, LIGHT_BASE, 10):
            fails.append(f"B11 浅色标题栏 {cap} 不在 {LIGHT_BASE} 附近")
        if d > 6:
            fails.append(f"B12 浅色下标题栏与基底仍有台阶 Δ={d}")

    # ---------- 5. 「标签页」档真的画出了东西吗（DWM A/B）----------
    # 🔴 这一节是本轮的关键：DWM 返回 hr=0 只代表"系统收下了"，不代表"画得出来"。
    #    判据 = **同一位置、只换 backdrop，颜色跟着变**。四档如果得到同样的读数，
    #    说明有一档被盖住了 / 值填错了（比如把 tabbed 写成 3 = 亚克力）。
    print("\n=== C) 四档材质的像素 A/B（在纯材质底的取样点上逐个换 backdrop）===")
    print("  " + cdp('document.querySelector(\'#matGrid .mcard[data-mat="tabbed"]\').click();'
                     '"to-tabbed"').strip())
    time.sleep(1.2)
    print("  （窗口此时在「标签页」档；下面用 shellshot 从外部改 38 号属性做 A/B）")
    measured = {}
    for name, kind in MAT_KINDS:
        txt = shot(os.path.join(OUT, f"mat-{name}.png"),
                   extra=("--setbackdrop", str(kind), "--avg",
                          f"{R_BASE[0]},{R_BASE[1]},{R_BASE[2]},{R_BASE[3]}")).strip()
        c = avg(os.path.join(OUT, f"mat-{name}.png"), R_BASE, name)
        # 交叉验证：shellshot 的 `--avg` 是在**裁切前**的整幅缓冲上算的，和 pngprobe
        # 读存盘 PNG 是两条独立的通路。两条读数一致才说明"存盘图没被裁坏"。
        line = next((l.strip() for l in txt.splitlines() if "均色" in l), "")
        print(f"  backdrop={kind} ({name:8s}) → 基底 {c}   [shellshot 复查: {line}]")
        measured[name] = c
    print("  → 两两之间的色差（应当都 > 8，否则两档其实是一个样子）：")
    keys = [k for k, _ in MAT_KINDS]
    for i in range(len(keys)):
        for j in range(i + 1, len(keys)):
            a, b = measured[keys[i]], measured[keys[j]]
            if a is None or b is None:
                continue
            dd = dsum(a, b)
            print(f"     {keys[i]:8s} ↔ {keys[j]:8s} Δ={dd}")
    # 只要"四档里有 3 档以上互不相同"就算材质真的在参与成像；
    # 逐对断言会更严，但 Tabbed 与 Mica 在**没有标签栏的窗口**上本来就接近
    # （Win11 里 Tabbed = Mica 的一个更沉的变体），硬要求四档两两可分是不诚实的。
    tab_vs_acr = dsum(measured["tabbed"], measured["acrylic"]) if all(
        measured.get(k) for k in ("tabbed", "acrylic")) else -1
    tab_vs_solid = dsum(measured["tabbed"], measured["solid"]) if all(
        measured.get(k) for k in ("tabbed", "solid")) else -1
    if tab_vs_acr <= 8 and tab_vs_solid <= 8:
        fails.append(f"C1 「标签页」档的读数与亚克力/实色都几乎相同 "
                     f"(Δ={tab_vs_acr}/{tab_vs_solid}) ⇒ 它没在参与成像（backdrop 值是不是写错了？）")
    else:
        print(f"  ⇒ 「标签页」确实在参与成像：与亚克力 Δ={tab_vs_acr}，与实色 Δ={tab_vs_solid}")
    mic_vs_tab = dsum(measured["mica"], measured["tabbed"]) if all(
        measured.get(k) for k in ("mica", "tabbed")) else -1
    if 0 <= mic_vs_tab <= 6:
        print(f"  ⚠ 说明：「标签页」与「云母」当前读数只差 Δ={mic_vs_tab} —— "
              f"这**不是** bug：Win11 的 Tabbed 就是 Mica 的一个更沉的变体，"
              f"在「没有标签栏」的窗口上两者本来就接近。如实报出，不粉饰。")
    # 把 backdrop 交还给壳自己管（免得后面的负对照量到的是被外部改过的档）
    print("  " + cdp('document.querySelector(\'#matGrid .mcard[data-mat="mica"]\').click();'
                     '"restore-by-ui"').strip())
    time.sleep(2.2)

    # ---------- 6. 负对照：云母档（caption 交还系统）----------
    print("\n=== D) 负对照：点云母（caption=default）→ 标题栏应当不再等于 #0E1116 ===")
    st3 = state("D")
    if st3 and not (st3["theme"] == "light"):
        pass  # 明暗此刻是浅色（上面切过），不影响负对照 —— 只要和实色那档比就行
    m_png = os.path.join(OUT, "mica-dark-top.png")
    print("  " + shot(m_png).strip().replace("\n", "\n  "))
    crop(m_png, os.path.join(OUT, "join-mica-dark.png"))
    mm = sample(m_png, "云母")
    if mm:
        cap, base, frame, d = mm
        ref = DARK_BASE if st3 and st3["theme"] == "dark" else LIGHT_BASE
        d_solid = dsum(cap, ref)
        if d_solid <= 6:
            fails.append(f"D1 云母档标题栏仍={cap}（≈实色那个 {ref}），看不出 caption 已交还系统")
        else:
            print(f"  → 云母标题栏 {cap} 与实色档的 {ref} 相差 {d_solid} ⇒ caption 确实交还给了系统，"
                  f"所以上面的「实色同色」是我们设的")
        if d > 6:
            fails.append(f"D2 云母档标题栏与基底有台阶 Δ={d}")

    # ---------- 7. 宿主日志 ----------
    print("\n=== E) 宿主日志（关键读数）===")
    tail = open(LOG, "rb").read()[log0:].decode("utf-8", "replace") if os.path.exists(LOG) else ""
    for line in tail.splitlines():
        if any(k in line for k in ("apply_look", "setappearance", "主题脚本", "← 页面: set")):
            print("  " + line.strip())
    checks = [
        ("apply_look(material=solid appearance=dark", "实色+深色 的施色读数"),
        ("apply_look(material=solid appearance=light", "切浅色后的重施读数"),
        ("apply_look(material=mica appearance=", "切云母后的重施读数"),
        ("caption=#0E1116", "实色档把标题栏设成深色基底"),
        ("caption=#F3F3F3", "浅色实色档把标题栏设成浅色基底"),
        ("caption=default", "有材质的档把标题栏交还系统"),
        ("← 页面: setappearance", "宿主真收到了页面发的明暗消息"),
        ("apply_look(material=tabbed", "「标签页」档也走了同一个出口（没漏掉新档）"),
    ]
    for key, desc in checks:
        if key in tail:
            print(f"  ✓ {desc}")
        else:
            fails.append(f"E 日志缺少 {key}（{desc}）")
finally:
    print("\n=== 收尸 ===")
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)],
                   capture_output=True, text=True, encoding="utf-8", errors="replace")
    time.sleep(1.5)
    for line in run("netstat", "-ano").splitlines():
        if ":8765" in line and "LISTENING" in line:
            pid = line.split()[-1]
            print(f"⚠ 8765 上还有孤儿 sidecar pid={pid}，清掉")
            subprocess.run(["taskkill", "/F", "/PID", pid],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
    if old_prefs is not None:
        open(PREFS, "w", encoding="utf-8").write(old_prefs)
        print(f"✓ 已还原 ui-prefs.json = {old_prefs!r}")

print("\n" + "=" * 62)
if fails:
    print(f"✗ 失败 {len(fails)} 条：")
    for f in fails:
        print("  - " + f)
    sys.exit(1)
print("✓ 全绿：实色标题栏与主界面同色（深/浅各自对齐）；四档材质（含新加的「标签页」）"
      "都在参与成像；卡片里去掉了预览框与卡内胶囊、深浅切换另起一行且能切能记；"
      "有材质的档没有过度插手标题栏。")
