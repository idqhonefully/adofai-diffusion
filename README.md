# ADOFAI Diffusion

把 **歌曲音频（ogg/mp3）** 变成 **A Dance of Fire and Ice（冰与火之舞）** 的可游玩谱面
（`.adofai`），并能**立刻在浏览器里看见、听见采音对不对**。

- 桌面壳：**C# / .NET 10 + WPF + WebView2**，承载前端并拉起 Python 管线；
- 前端 / 工作台：**Web**（HTML + JS），负责导入、试听、预览、编辑；
- 音频管线：**Python** —— 音源分离（BS-Roformer）→ onset 检测（ONNX）→ 谱面生成；
- 转谱：**音频 → MIDI**（MuScriptor，ONNX 推理，不需要 torch），转出的 MIDI 可直接喂给谱面生成；
- 推理引擎：**`AdofaiOrt`**（C# 独立进程，torch-free），Python 侧经 stdout 协议调用；
- `chartgen/`：**联合开发的 fork**（LINIX099/adofai-chart-generator，MIT），提供 sidecar 与核心算法。

**版本** 见 `VERSION` · `CHANGELOG.md`。
许可 **Apache-2.0**（`LICENSE` / `NOTICE` / `THIRD-PARTY.md`）。

> **仓库里只有源码 / 文档 / 测试。** 模型权重、ffmpeg、Python 运行时、打包产物、语料
> 一律排除，逐项说明在 **`EXTERNAL_ASSETS.md`**。
> 最新免配懒人包前往Q群获取 **`1027673321`**。
* * *

## 一、工程结构

```
gui/                   Web 前端 + Python 后端
  index.html           工作台入口（Web）
  backend.py           Python 后端（桥接 C# 壳与 Python 管线）
  gen_cli.py           生成 CLI 入口
  workbench/           预览 / 编辑前端（vendor/adofai-player.js 为第三方播放器）
  studio-skin/         皮肤（C# 不 serve，仅供对照）
  tools/               探针 / 验收 / 头像生成脚本
app-cs/                C# / .NET 桌面壳（WPF + WebView2）
  src/AdofaiDiffusion.App/       壳本体（含 Paths.cs 工程根定位、Services/ 桥接与 sidecar 管理）
  src/AdofaiOrt/              推理引擎（独立 exe，torch-free 的 ONNX Runtime 宿主）
  src/BsrInference/           分离 / 采点 / 转谱三个会话封装（含显存常驻 cache）
  Directory.Build.props / nuget.config / 启动-C#壳.bat   构建配置
audio-sep/             Python 音频分离 / 推理源码
  *.py                 管线主体（osn1_pipeline / ort_cli_shim / mus_ort_cli / bsr_sep_cli …）
  training/            采点模型训练（数据定位 / 数据集 / 时序 / 谱面表示）
  tools/               权重导出与恢复工具
  mus_onnx/            MuScriptor 的 ONNX 版模型代码（mel / tokenizer / transcribe）
chartgen/              联合开发的 fork（LINIX099/adofai-chart-generator，MIT）
  LICENSE / THIRD-PARTY.md / VERSION   其自身许可与说明（保留）
```

**不入库的东西**逐项在 `EXTERNAL_ASSETS.md`：模型权重 / ffmpeg / Python 运行时 /
打包产物 / 语料 / 输出。仓库里**没有密钥**。

### 代码里出现的占位符

源码不写死任何本机路径。探针 / 工具脚本里用这些占位符，跑之前按自己的目录改，
或者改用环境变量：

| 占位符 | 含义 | 对应环境变量 |
| --- | --- | --- |
| `<REPO>` | 本仓库根目录 | `ADOFAI_DIFFUSION_ROOT` |
| `<PKG>` | 便携包（分发包）根目录 | `ADOFAI_PKG_ROOT` |
| `<DESKTOP>` | 桌面目录 | — |
| `<TMP>` | 任意临时 / 工作目录 | — |
| `<DATA>` | 权重 / 数据目录 | — |
| `<SDK>` | .NET SDK 目录 | `DOTNET_ROOT` |

`tools/`、`gui/tools/`、`app-cs/tools/`、`audio-sep/probes/` 下是开发期的探针与验收脚本
（CDP 截图、像素测量、几何校验、权重结构探测）。**它们不是运行必需**，但一并开源，
方便对照「某个结论是怎么验出来的」。

* * *

## 二、快速开始（开发者）

### 2.1 前端（Web 工作台）

```
cd gui
python backend.py            # 起本地 HTTP（端口见实现；默认 8766）
# 浏览器打开 http://127.0.0.1:8766/index.html
```

### 2.2 C# 桌面壳 

```
cd app-cs
dotnet publish src/AdofaiDiffusion.App -c Release \
    --self-contained true -p:PublishSingleFile=true
# 产物为单文件 exe，放到包含 gui/ + audio-sep/ + chartgen/ 的目录即可运行
```

工程根定位（`app-cs/src/.../Paths.cs`）优先级：
**exe 同级目录** → 环境变量 `ADOFAI_DIFFUSION_ROOT` → 向上回溯 dev 树；
不再写死任何固定盘符路径。

## 三、许可

本程序采用 **Apache License 2.0**（`LICENSE` 全文，`NOTICE` 归属声明）。

- 可以自由使用、修改、再分发（含商用），并且**带专利授权**；
- 分发时请保留 `LICENSE` / `NOTICE` / `THIRD-PARTY.md` / `chartgen/LICENSE`；
- 改过的文件请注明「已修改」（Apache-2.0 §4(b)）。

随包第三方组件**不是** Apache-2.0，各有各的许可（.NET / WebView2 · ONNX Runtime ·
ffmpeg · numpy / scipy / librosa · Demucs / BS-Roformer · adofai-player.js），
全文与索引见 `THIRD-PARTY.md` 与 `chartgen/THIRD-PARTY.md`。

本程序**不包含** ADOFAI 游戏本体、也不分发其美术资源与音频；它只生成 `.adofai`
（纯文本 JSON），由用户在自己的游戏里打开。本项目与 7th Beat Games **无隶属关系**；
「A Dance of Fire and Ice」是其商标。
