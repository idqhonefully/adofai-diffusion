# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""_whichbuild.py —— 判断某个 AdofaiStudio.dll 里到底是哪一版的代码。

.NET 的字符串常量以 UTF-16LE 存在程序集里，直接按字节找就行。
比"看文件时间猜"可靠：时间只说明什么时候写的，不说明里面是什么。

⚠ 两个必须知道的事实（都实测过，别再想别的招）：
  ① **别指望在这里 grep 到 .cs 源码**。本工程只有 `<DebugType>embedded</DebugType>`，
     它嵌的是 **PDB（调试信息）**，**不是源码**；要嵌源码得另开 `EmbedAllSources`。
     —— 曾经想用"打开 dll 找整份源码"来证明"发布件 = 工作区源码"，为此写了个脚本，
        后来发现 dll 里确实能看到大段像源码的明文，但那是**注入用的 JS 字符串字面量**
        （里面带 `//` 注释，看着跟 C# 注释一样），而文件首行 `using System.Diagnostics;`
        根本不在里面 ⇒ 那条路不成立，脚本已删。别再试第二次。
  ② 于是判据只能是**标记字符串**。而且要注意：有的需求是"**删掉**某个东西"，
     **删除不会留下正标记**，必须靠**负标记**（"这个串现在不该在了"）来证明。
     所以这里分成 POSITIVE（应当有）和 NEGATIVE（应当没有）两组。

用法：
  python app-cs/tools/_whichbuild.py <dll 路径> ...
  # 🔴 必须指 .dll：发布目录里的 .exe 只有 0.2MB 是 apphost，里面没有 IL，
  #    拿它 grep 会得到"啥都没有"的假结论。
  # 🔴 判断"启动器会跑哪一份"看文件时间（启动 bat 取 Debug 与 publish 里较新的那个），
  #    判断"那一份里是什么代码"看这里。
"""
import sys

# (标记, 说明) —— 应当**存在**于该版本
POSITIVE = [
    ("原生标题栏模式", "原生标题栏轮（自绘栏收掉）"),
    ("已注册原生标题栏注入脚本", "原生标题栏轮（自绘栏收掉）"),
    ("[NATIVE]", "原生标题栏轮：页面注入自检"),
    ("窗口样式 原样", "Windows 融合轮（命中测试/系统菜单/状态广播）"),
    ("已弹出系统原生菜单", "Windows 融合轮"),
    ("app-region", "无边框轮的 app-region 注入"),
    # ★ 第六轮（撤右下角「?」）：原先 hoistAbout 把 #ibAbout 钉到窗口角上，
    #   现在撤了，audit 的措辞改成"已随标题栏收掉" —— 这是该轮唯一能当正标记的串。
    ("已随标题栏收掉", "第六轮：撤掉钉在右下角的「?」"),
    # ★ 第十一轮（深色/浅色 + 实色标题栏同步，2026-09-22，主人截图提的两条）
    ("apply_look(material=", "第十一轮：材质+明暗的**唯一出口**日志（旧版是 apply_material，已合并）"),
    ("已注册随文档注入的主题脚本", "第十一轮：首帧 data-theme 注入（防浅底浅字闪白）"),
    ("setappearance", "第十一轮：页面 → 宿主的明暗消息名"),
    ("#F3F3F3", "第十一轮：浅色档基底色（深色是 #191919，两档串都在才算齐）"),
    ("浅色", "第十一轮：档位标签（前端小胶囊的文案）"),
    # ★ 第十二轮（加「标签页」材质 + 明暗切换挪位置，2026-09-22）
    #   这一轮改的是档位表与前端，能当正标记的只有"新档的名字/标签" ——
    #   上一轮的 DLL 里**没有**这两个串，所以它们足以区分"哪一份是这一轮的"。
    ("tabbed", "第十二轮：新档的**键名**串（老壳 MATERIALS 与页面 data-mat 都用它；一直没改过）"),
    # ★ 第十七~十九轮（分离页折叠 / ProbeJs 同步 / 「实色」→「纯色」改名，2026-09-22）
    #   这两条都是**改了注入 JS 与档位 label**，而它们全都以字符串字面量进 IL，
    #   所以能当正标记。判"发布件里是哪一版"就该看这几条，别看时间戳。
    ("#stemList .stem-group", "第十七轮：分离页改成折叠组（ProbeJs 读数跟着改口径）"),
    ("#matSelect-menu .dd-opt", "第十八轮：材质卡 → 自绘下拉框（ProbeJs 同步）"),
    # ★ 第二十三轮（档位 label 全改英文 + solid 说明改「界面更纯净」，2026-09-22）
    #   主人原话："把这些关键字全换成英语的，要不然太土了"。
    #   ⚠ 这一轮**把上一轮的正标记顶掉了**：`标签页` / `纯色` 这两个中文 label 现在
    #     在源码里只剩注释（注释不进 IL）⇒ 它们从 POSITIVE 搬到了 NEGATIVE。
    #     所以判"是不是这一轮及以后"要看下面这五个串；`标签页`/`纯色` 单独看会误判。
    #   四个 label 是 Materials.cs 的字符串字面量；最后一条是 apply_look 里那句
    #   只在出错分支才显示的日志文案 —— 第十九轮改名时**漏过一次**（只剩注释里改干净了），
    #   是负标记把它揪出来的，所以这里显式给它一个正标记，防止再漏。
    ("Acrylic", "第二十三轮：档位 label（Materials.cs 字符串字面量）"),
    ("Mica", "第二十三轮：档位 label"),
    ("Tabbed", "第二十三轮：档位 label"),
    ("Solid", "第二十三轮：档位 label"),
    ("不透明档的标题栏会退回系统默认色", "第二十三轮：apply_look 里那句出错日志文案（原写「纯色档」，改名时漏过一次）"),
    # ★ 生成链路接通轮（2026-09-25，第 14 条 + 接通用）：C# 壳 spawn gui/gen_cli.py
    #   跑整条「音频→分离→转谱→出谱」链路，不再走 NotYetWired 占位。
    #   生成页并新增「基础 BPM」输入框（第 14 条：用户填 BPM 替换模型识别值）。
    ("【生成链路已接通】", "生成链路接通轮：C# 壳已接 gui/gen_cli.py（不再是 NotYetWired 占位）"),
    # ★ 生成编码修正轮（2026-09-25 晚，真机事故：中文变方块 + 跑到一半静默死）：
    #   根因是 Windows 上 Python 的 stdout 被重定向后退回 ANSI 代码页（cp936），
    #   而 C# 按 UTF-8 解码；且 cp936 编不出 `⚠`(U+26A0)，转谱出空轨时那句日志
    #   直接把桥进程打成 UnicodeEncodeError 崩掉。
    #   修法：gen_cli.py 内 _force_utf8() 钉死编码 + 这边 psi 环境变量双保险 +
    #   接住 stderr 落盘（以前没接，所以"为什么死的"查不到）。
    ("【生成编码已钉死】", "编码修正轮：C# 侧强制子进程 UTF-8 + stderr 落盘（中文不再乱码/不再半路崩）"),
    # ★ OSN1 采点方式接通轮（2026-09-25 晚）：生成页新增「采点方式」选择，
    #   可选 MuScriptor（默认，逐轨转谱）或 OSN1（自训练采点模型，torch-free）。
    #   C# 透传 --mode osn1 → gen_cli → backend.generate(mode="osn1") →
    #   to_stemjson_osn1（用 BSR_PY spawn osn1_stemjson.py 出时间戳 JSON）→
    #   共用 load/derive/rebuild 出谱。
    ("【OSN1 已接通】", "OSN1 轮：C# 壳生成页新增 OSN1 采点方式，透传 --mode osn1 给 gen_cli"),
    # ★ 媒体白名单尾斜杠修复轮（2026-09-29）：启动器 TrimEnd 故意保留尾反斜杠，
    #   使 IsInsideProject 里 root + Path.DirectorySeparatorChar 变成双反斜杠、
    #   StartsWith 永远 false ⇒ /media_local 对所有路径一律 403 ⇒ 分离试听点播变灰。
    #   修法：IsInsideProject 对 StudioRoot 先 TrimEnd 再拼。这条启动日志是正标记。
    ("【媒体白名单尾斜杠已修】", "媒体白名单尾斜杠修复：IsInsideProject 现在对 StudioRoot 做 TrimEnd，/media_local 不再误报 403"),
]

# (标记, 说明) —— 应当**不存在**于该版本（负标记，用来证明"删干净了"）
NEGATIVE = [
    # 只有"被撤掉的那份 CSS"会带上 '#' 前缀的这个选择器；
    # audit 里留下的 `getElementById('ibAbout')` 不带 '#'，所以不会误触这条。
    ("#ibAbout", "第六轮之前：把「?」钉在右下角的 CSS（应已撤掉）"),
    # 第十一轮：旧版的材质日志串。新版源码里它只出现在一句注释里（**注释不进 IL**），
    # 所以"新 DLL 里不该有这个串"成立。⚠ 它必须**没有**出现在任何字符串字面量里 ——
    # 改代码时别顺手在日志/JS 注入串里写它，否则这条负标记会误报。
    ("apply_material", "第十一轮之前：材质切换的旧日志串（已并入 apply_look）"),
    # ★ 第十七~十九轮的两条负标记。两串现在**只在注释里**（注释不进 IL）——
    #   ⚠ 改代码时别把 `#matGrid .mcard` 或裸 `实色` 写进任何字符串字面量，
    #     否则这两条会误报（"该没有的串又有了"）。
    ("#matGrid .mcard", "第十八轮之前：ProbeJs 读旧材质卡的旧选择器（已换成 #matSelect-menu .dd-opt）"),
    # ★ 第十九 / 第二十三轮的两条。这两串现在**只在注释里**（注释不进 IL）——
    #   ⚠ 改代码时别把裸 `实色` / `纯色` 写进任何字符串字面量，否则这两条会误报。
    #   第十九轮就是靠 `实色` 这条揪出了 apply_look 里漏改的一句日志（见 POSITIVE 末条）。
    ("实色", "第十九轮之前：最后一档的旧 label"),
    # ★ 第二十三轮新增的四条负标记（档位 label 全改英文）。
    #   判据是"**中文档位名一个都不该在了**" —— 这轮的改动本质是**替换**，
    #   正标记只能证明"新的进来了"，证明不了"旧的走干净了"，两条一起看才算数。
    #   ⚠ 这四串在 .cs 里只剩注释；若哪天有人把它们写进日志/注入 JS 的字面量里，
    #     这四条会立刻亮红 —— 那正是我们要的提醒，别去把它们删掉消音。
    ("标签页", "第二十三轮之前：Tabbed 档的旧中文 label（现为 Tabbed）"),
    ("云母", "第二十三轮之前：Mica 档的旧中文 label（现为 Mica）"),
    ("亚克力", "第二十三轮之前：Acrylic 档的旧中文 label（现为 Acrylic）"),
    ("纯色", "第十九~二十二轮：Solid 档的旧中文 label（现为 Solid）"),
]


def scan(path):
    try:
        raw = open(path, "rb").read()
    except OSError as e:
        print(f"✗ {path}: {e}")
        return
    hit = sorted({lbl for txt, lbl in POSITIVE if raw.find(txt.encode("utf-16-le")) >= 0})
    bad = sorted({lbl for txt, lbl in NEGATIVE if raw.find(txt.encode("utf-16-le")) >= 0})
    print(f"\n{path}")
    print(f"  大小 {len(raw)/1024/1024:.2f} MB")
    print("  应当有：" + ("；".join(hit) if hit else "（都没有 —— 早于这几轮）"))
    print("  不该有：" + ("⚠ " + "；".join(bad) if bad else "干净（负标记全部不在）"))


for p in sys.argv[1:]:
    scan(p)
