# Changelog

## 0.2.1 (2026-12-12)

项目更名为 **ADOFAI Diffusion**，并补上关窗流程的两处修复。

### 变更：项目更名

- 可执行文件与程序集：`AdofaiDiffusion.exe` / `AdofaiDiffusion.dll`。
- 命名空间统一为 `AdofaiDiffusion.*`；工程目录 `app-cs/src/AdofaiDiffusion.App/`。
- 环境变量 `ADOFAI_DIFFUSION_ROOT` 取代旧名，C# 壳与 Python 侧一致。
- 文档、工具脚本、启动批处理与界面文案同步更新，仓库内不再保留旧名。

### 修复：关窗收尾

- 退出时一并终止 sidecar（Python 进程树）。此前只释放网关，Python 会带着监听端口
  独自存活下去，退出后在任务管理器里仍能看到一个不知来源的 python。
- `Sidecar.Stop()` 不再等待启动期的长锁。`Start()` 是整段持锁的（含最长 180s 的
  就绪等待），关窗时若去等这把锁，窗口点不掉、表现成假死。
- 窗口开始关闭后不再向已释放的 WebView2 投消息，避免退出瞬间刷出一串
  `disposed` 提示，把真正有用的日志尾巴冲掉。

## 0.2.0 (2026-11-27)

第二次公开源码快照。相对 0.1.0，主要补上了**音频 → MIDI 转谱**整条链路，以及
推理引擎的 ONNX 化与 CUDA 双栈适配。

### 新增：音频 → MIDI 转谱（MuScriptor）

- `audio-sep/mus_ort_cli.py`：转谱入口。ONNX 推理，**不需要 torch**。
- `audio-sep/mus_onnx/`：MuScriptor 的 ONNX 版模型代码（mel / tokenizer / transcribe / midi）。
- `audio-sep/tools/export_muscriptor_onnx.py`、`pack_muscriptor_onnx.py`：权重导出与打包工具。
- 界面第 2 步「歌曲转谱」可用；转谱结果可直接喂给谱面生成。

### 新增：`AdofaiOrt` —— torch-free 的 C# ONNX 推理引擎

- `app-cs/src/AdofaiOrt/`：独立可执行推理引擎，由 Python 侧
  `audio-sep/ort_cli_shim.py` 调用；便携包因此不必带 onnxruntime。
- `app-cs/src/BsrInference/`：BS-Roformer 分离、OnsetNet 采点、MuScriptor 转谱三个会话的统一封装。
- CUDA 双栈：`cuda13`（RTX 20 系及以上）与 `cuda118`（10 系 / 老驱动）按**显卡实际算力**
  自动选装，避免老卡装上新栈就崩。
- 显存判据用**实时空闲显存**而非总量；不够时自动回落处理器并给出提示，不会白跑一遍。
- 转谱的 KV cache 常驻显存（IoBinding 双缓冲），medium 模型每步 384.7ms → 30~35ms，
  端到端 46s → 8s，**输出 token 与 MIDI 逐位相同**。
- `cuda118` 栈（ORT 1.16）在转谱上无收益，按栈禁用；`large` 模型永远走处理器。

### 改进

- **sidecar 启动排障**：stdout/stderr 落 `output/logs/`；端口被别的程序占用时
  （现实案例：输入法）自动让路，不再要求用户关程序。
- **日志**：每次推理一个独立日志，抬头带 GPU / 驱动 / 显存 / 算力 / 已装栈 / 内存。
- **SetSpeed 三档**（默认 / 更少 / 禁用），第三档为真·全谱单档。
- **自动 offset** 统一口径：取首个 onset（`onsets[0].t_ms`），旧公式偏差约 697ms 已修。
- **音频读取容错**：`librosa` 读不了的坏文件降级为分块读取，停最后好块后补静音。
- **训练运行时按需下载**：主包不带 torch，需要训练时再下（CPU 154MB / GPU 2518MB）。

### 新增：开发探针与工具脚本（一并开源）

- `tools/dl_models.py` + `下载模型.bat`：模型 / ORT 运行时下载器（显式 UA，绕开 LFS CDN 403；
  支持 `--runtime --arch cuda13|cuda118` 与 `--check` 体检）。
- `启动.bat`：包根启动器（找 exe，自动区分自包含版 / 开发版）。
- `gui/tools/`（80+ 个）、`app-cs/tools/`（22 个）、`audio-sep/probes/`（6 个）：
  CDP 截图、像素测量、几何校验、图标生成、权重结构探测等验收脚本。
- `tools/unasar.js`、`tools/_asar_scan.js`：asar 解包与扫描。
- 所有探针里的本机绝对路径已换成 `<REPO>` / `<PKG>` / `<SDK>` 等占位符，
  关键脚本优先读 `ADOFAI_DIFFUSION_ROOT` / `ADOFAI_PKG_ROOT` / `DOTNET_ROOT`。

### 本次快照不含

- 结构吸附（把生成走线吸附成直线 / 正方形）仍在实验，默认关闭且参数未定，**未进入本快照**。

## 0.1.0 (2026-10-05)

- 首次公开源码快照。
- 工程结构：`gui/`（Web 前端 + Python 后端）、`app-cs/`（C# / .NET 10 + WPF + WebView2 桌面壳）、
  `audio-sep/`（Python 音频分离 / 推理源码）、`chartgen/`（联合开发的修改版 fork，MIT）。
- 路径定位：`app-cs` 工程根不再写死盘符，改走 exe 同级 / 环境变量 / 向上回溯。
- 许可：顶层 Apache-2.0；`chartgen/` 保留其 MIT `LICENSE` 并随附 `NOTICE` 归属声明。
- 外部资产（权重 / ffmpeg / Python 运行时 / 语料）按 `EXTERNAL_ASSETS.md` 排除，不进仓库。
