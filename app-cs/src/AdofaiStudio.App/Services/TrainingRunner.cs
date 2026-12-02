// ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;

namespace AdofaiStudio.Services;

/// <summary>
/// 采点模型（OSN1）训练进程管理 —— 界面「训练」页点「开始训练」时由这里拉起。
///
/// 铁律：**只有用户亲手点按钮才会启动**。本类不做任何自动拉起（构造/加载时不动进程），
///   壳只提供"开关"，不替主人决定何时开训。
///
/// 解释器：<c>audio-sep/mus_env/Scripts/python.exe</c>（完整包自带）；
///   精简包没有 mus_env，用户到「训练运行时」补充包（魔搭下载的 CPU/显卡版）装进
///   <c>runtime/python.exe</c> 也能训 —— 装的是哪一版由探测 torch 的编译 CUDA 版本判定，
///   别按"包内 runtime ⇒ 一定是 CPU 版"拍脑袋（显卡补充包装进去会显示成 CPU 版，误导人）。
///
/// 进度来源：训练脚本往 stdout 打的固定格式行（这是它唯一的对外契约）：
///   <c>  [epoch 003/060] batch 12/1386 loss=0.3421</c>
///   <c>[epoch 003/060] loss=0.3388  lr=9.80e-04  已用 12.4min</c>
///   <c>[done] 训练完成 | best_loss=... </c> / <c>[err] ...</c>
/// 解析成结构化消息投给页面；原始行也一起带上（日志面板直接显示）。
/// </summary>
public static class TrainingRunner
{
    /// <summary>由 MainWindow 注入：内部已做 UI 线程编组（PostToWeb 会 Dispatcher.Invoke）。</summary>
    public static Action<object>? Post;

    private static readonly object Gate = new();
    private static Process? _proc;
    private static readonly List<string> Tail = new(400);
    private static readonly Stopwatch Clock = new();
    private static long _lastPostMs;

    // idle | preparing | running | done | stopped | error
    private static string _state = "idle";
    private static int _epoch;
    private static int _epochs;
    private static int _batch;
    private static int _batches;
    private static double _loss;
    private static double _avg;
    private static double _lr;
    private static string _note = "";
    private static string _outPath = "";
    // finetune（默认，在主人现有模型上继续练）| scratch（从零训练）
    private static string _mode = "finetune";

    private static readonly Regex ReBatch = new(
        @"^\s*\[epoch\s+(\d+)/(\d+)\]\s+batch\s+(\d+)/(\d+)\s+loss=([-+0-9.eE]+)\s*$",
        RegexOptions.Compiled);

    private static readonly Regex ReEpoch = new(
        @"^\[epoch\s+(\d+)/(\d+)\]\s+loss=([-+0-9.eE]+)\s+lr=([-+0-9.eE]+)\s+已用\s+([0-9.]+)min",
        RegexOptions.Compiled);

    public static bool IsRunning
    {
        get { lock (Gate) return _state is "preparing" or "running"; }
    }

    private static bool? _runtimeTorch;
    /// <summary>包内 runtime 装的 torch 是不是带 CUDA 的版本（编译期 CUDA 版本非空）。
    /// 注意：这跟「这台机器现在有没有可用显卡」是两件事 —— 核显模式下照样是显卡版包。</summary>
    private static bool? _runtimeCudaBuild;

    /// <summary>
    /// 训练用的解释器，**按顺序**取第一个真能用的：
    /// ① <c>mus_env</c>（随完整包带，GPU 版 torch，练得最快）；
    /// ② 包内 <c>runtime</c> —— 只有当它真能 import torch 时才认：用户装了
    ///    「训练运行时」补充包（魔搭上下载的 CPU/GPU 版）之后就是这种情况。
    /// 都没有就回空串，调用方给用户明确提示，不要瞎猜路径。
    /// </summary>
    public static string PythonExe
    {
        get
        {
            var mus = Path.Combine(Paths.AudioSepDir, "mus_env", "Scripts", "python.exe");
            if (File.Exists(mus)) return mus;

            var rt = Path.Combine(Paths.AudioSepDir, "runtime", "python.exe");
            return File.Exists(rt) && RuntimeHasTorch ? rt : "";
        }
    }

    /// <summary>
    /// 包内 runtime 到底能不能 import torch。**真跑一次**再下结论 ——
    /// 光看目录里有没有 torch 文件夹会骗人（半截安装、版本对不上都长得一样）。
    /// 结果缓存在进程里：torch 首次 import 要几秒，不能每次开页面都量一次。
    /// </summary>
    public static bool RuntimeHasTorch
    {
        get
        {
            if (_runtimeTorch is bool known) return known;
            var value = ProbeRuntimeTorch();
            _runtimeTorch = value;
            return value;
        }
    }

    private static bool ProbeRuntimeTorch()
    {
        var rt = Path.Combine(Paths.AudioSepDir, "runtime", "python.exe");
        _runtimeCudaBuild = false;
        if (!File.Exists(rt)) return false;
        try
        {
            // 顺带问一句「这份 torch 编译时带 CUDA 吗」：界面要据此说清是显卡版还是 CPU 版。
            // 只问编译期版本，不探 torch.cuda.is_available() —— 后者在核显模式下是 false，
            // 会把显卡版包误报成 CPU 版。
            var psi = new ProcessStartInfo(rt, "-c \"import torch;print(torch.__version__, torch.version.cuda or 'none')\"")
            {
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                UseShellExecute = false,
                CreateNoWindow = true,
                StandardOutputEncoding = Encoding.UTF8,
                StandardErrorEncoding = Encoding.UTF8,
            };
            psi.Environment["PYTHONNOUSERSITE"] = "1";     // 别去借用户级 site-packages
            using var pr = Process.Start(psi);
            if (pr is null) return false;
            var text = pr.StandardOutput.ReadToEnd().Trim();
            pr.WaitForExit(60000);
            if (pr.ExitCode == 0 && text.Length > 0)
            {
                var parts = text.Split(' ', StringSplitOptions.RemoveEmptyEntries);
                var ver = parts.Length > 0 ? parts[0] : text;
                var cuda = parts.Length > 1 ? parts[1] : "none";
                _runtimeCudaBuild = cuda.Length > 0 && !cuda.Equals("none", StringComparison.OrdinalIgnoreCase);
                Log.Write($"训练运行时：包内 runtime 可用 torch {ver}（{(_runtimeCudaBuild == true ? "显卡加速版 cu" + cuda : "CPU 版")}）");
                return true;
            }
            Log.Write("训练运行时：包内 runtime 没有可用的 torch，exit=" + pr.ExitCode);
            return false;
        }
        catch (Exception ex)
        {
            Log.Write("训练运行时探测失败：" + ex.Message);
            return false;
        }
    }

    /// <summary>包内 runtime 这份 torch 是不是显卡加速版（只代表包的类型，不代表本机有卡）。</summary>
    public static bool RuntimeIsCudaBuild
    {
        get
        {
            if (_runtimeTorch is null) _ = RuntimeHasTorch;   // 顺带触发一次探测
            return _runtimeCudaBuild is true;
        }
    }


    /// <summary>训练会走哪种算力：<c>gpu</c>（mus_env 或显卡版补充包）/ <c>cpu</c>（CPU 版补充包）/ 空串（没有）。</summary>
    public static string Backend
    {
        get
        {
            var mus = Path.Combine(Paths.AudioSepDir, "mus_env", "Scripts", "python.exe");
            if (File.Exists(mus)) return "gpu";
            if (PythonExe.Length == 0) return "";
            // 包内 runtime 装了显卡版补充包 ⇒ 同样是 gpu（别一律按 CPU 版报，会误导人）
            return RuntimeIsCudaBuild ? "gpu" : "cpu";
        }
    }

    /// <summary>训练运行时来自哪里：<c>mus_env</c>（完整包自带）/ <c>extra</c>（用户装的补充包）/ 空串。</summary>
    public static string RuntimeSource
    {
        get
        {
            if (File.Exists(Path.Combine(Paths.AudioSepDir, "mus_env", "Scripts", "python.exe"))) return "mus_env";
            return PythonExe.Length > 0 ? "extra" : "";
        }
    }

    public static string TrainScript => Path.Combine(Paths.AudioSepDir, "train_onset.py");

    /// <summary>本轮训练产物。**不是**正式权重 —— 正式权重是下次训练的起点，
    /// 一次试跑就把它冲掉会把起点降级，所以两者刻意分开。</summary>
    public static string OutWeights => Path.Combine(Paths.AudioSepDir, "models", "osn1", "onset_net_bsr.run.pt");

    /// <summary>主人的正式模型：微调的起点，也是一直在用的那份。只读，不写。</summary>
    public static string CanonWeights => Path.Combine(Paths.AudioSepDir, "models", "osn1", "onset_net_bsr.pt");

    public static object Status()
    {
        lock (Gate) return Snapshot("train_progress");
    }

    private static object Snapshot(string type)
    {
        return new
        {
            type,
            state = _state,
            running = _state is "preparing" or "running",
            epoch = _epoch,
            epochs = _epochs,
            batch = _batch,
            batches = _batches,
            loss = _loss,
            avg = _avg,
            lr = _lr,
            elapsed_min = Clock.IsRunning ? Clock.Elapsed.TotalMinutes : 0.0,
            note = _note,
            out_path = _outPath,
            mode = _mode,
            tail = Tail.Count > 120 ? Tail.GetRange(Tail.Count - 120, 120) : new List<string>(Tail),
        };
    }

    private static void Emit(string type, bool force = false)
    {
        long ms = Clock.IsRunning ? Clock.ElapsedMilliseconds : 0;
        if (!force && ms - Interlocked.Read(ref _lastPostMs) < 350) return;
        Interlocked.Exchange(ref _lastPostMs, ms);
        object payload;
        lock (Gate) payload = Snapshot(type);
        try { Post?.Invoke(payload); } catch { /* 页面还没起来：忽略，下次还有机会 */ }
    }

    private static void AddTail(string line)
    {
        lock (Gate)
        {
            Tail.Add(line);
            if (Tail.Count > 400) Tail.RemoveRange(0, Tail.Count - 400);
        }
    }

    /// <summary>开始训练。return 的消息直接回给页面（success/失败原因）。</summary>
    /// <param name="mode">finetune=在主人现有模型上继续练（默认）；scratch=从零训练</param>
    /// <param name="promote">练完是否转正替换正式权重。默认 false —— 正式权重一个字节都不动</param>
    public static object Start(int epochs, int batch, int limit, string? mode = null, bool promote = false)
    {
        mode = mode == "scratch" ? "scratch" : "finetune";

        lock (Gate)
        {
            if (_state is "preparing" or "running")
                return new { type = "train_started", ok = false, msg = "已经在训练了" };
        }

        if (!File.Exists(TrainScript))
            return new { type = "train_started", ok = false, msg = "训练脚本不在：" + TrainScript };

        // 微调却没有起点权重：直接拦下并说清楚。绝不放行成"偷偷重训"。
        if (mode == "finetune" && !File.Exists(CanonWeights))
            return new { type = "train_started", ok = false,
                msg = "找不到你的模型（models/osn1/onset_net_bsr.pt），没法在它上面做模型微调。"
                    + "要么把这份权重放回去，要么在「训练方式」里选「模型重训」。" };

        var py = PythonExe;
        if (py.Length == 0)
            return new { type = "train_started", ok = false,
                msg = "这台机器还不能训练：缺少训练运行时（PyTorch）。"
                    + "在「训练」页点「去下载」，把训练运行时解压到本程序目录即可。" };

        epochs = epochs is < 1 or > 500 ? 60 : epochs;
        batch = batch is < 1 or > 64 ? 8 : batch;
        limit = limit < 0 ? 0 : limit;

        lock (Gate)
        {
            Tail.Clear();
            _state = "preparing";
            _epoch = 0; _epochs = epochs; _batch = 0; _batches = 0;
            _loss = 0; _avg = 0; _lr = 0;
            _mode = mode;
            _note = mode == "scratch" ? "正在准备数据（模型重训）…" : "正在准备数据（模型微调）…";
            _outPath = OutWeights;
        }
        Clock.Restart();
        Emit("train_progress", force: true);

        var args = new StringBuilder();
        args.Append("-u \"").Append(TrainScript).Append('"');
        args.Append(" --mode ").Append(mode);
        args.Append(" --epochs ").Append(epochs);
        args.Append(" --batch ").Append(batch);
        if (limit > 0) args.Append(" --limit ").Append(limit);
        if (promote) args.Append(" --promote");

        var psi = new ProcessStartInfo(py, args.ToString())
        {
            WorkingDirectory = Paths.AudioSepDir,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8,
        };
        psi.Environment["PYTHONUNBUFFERED"] = "1";
        psi.Environment["PYTHONUTF8"] = "1";
        psi.Environment["PYTHONIOENCODING"] = "utf-8";
        // 🔴 铁律：不许偷偷吃 C 盘用户级 site-packages（会把别人的包带进链路）
        psi.Environment["PYTHONNOUSERSITE"] = "1";

        Process proc;
        try
        {
            proc = Process.Start(psi)!;
        }
        catch (Exception ex)
        {
            lock (Gate) { _state = "error"; _note = "启动失败：" + ex.Message; }
            Log.Write("训练启动失败: " + ex.Message);
            Emit("train_progress", force: true);
            return new { type = "train_started", ok = false, msg = "启动失败：" + ex.Message };
        }

        lock (Gate) _proc = proc;
        Log.Write($"训练启动 pid={proc.Id} mode={mode} epochs={epochs} batch={batch} limit={limit} promote={promote}");

        proc.OutputDataReceived += (_, e) => { if (e.Data != null) OnLine(e.Data, false); };
        proc.ErrorDataReceived += (_, e) => { if (e.Data != null) OnLine(e.Data, true); };
        proc.EnableRaisingEvents = true;
        proc.BeginOutputReadLine();
        proc.BeginErrorReadLine();
        proc.Exited += (_, _) => OnExited(proc);

        return new
        {
            type = "train_started",
            ok = true,
            mode,
            promote,
            epochs,
            batch,
            limit,
            out_path = OutWeights,
            msg = (mode == "scratch" ? "已开始模型重训（从零）" : "已开始模型微调（在你的模型上继续）")
                + $"：{epochs} 轮 × 每批 {batch}"
                + (limit > 0 ? $"，先试跑 {limit} 首" : "")
                + (promote ? "（练完会替换正式权重）" : "（不替换你的模型）"),
        };
    }

    public static object Stop()
    {
        Process? p;
        lock (Gate)
        {
            p = _proc;
            if (p == null || _state is not ("preparing" or "running"))
                return new { type = "train_done", ok = true, state = _state, msg = "当前没有在训练" };
            _state = "stopped";
            _note = "已手动停止（这一轮之后的进度没有保存）";
        }
        try
        {
            if (!p.HasExited) p.Kill(entireProcessTree: true);
        }
        catch (Exception ex)
        {
            Log.Write("训练停止失败: " + ex.Message);
        }
        Clock.Stop();
        Log.Write("训练已手动停止");
        Emit("train_progress", force: true);
        return new { type = "train_done", ok = true, state = "stopped", msg = "已停止训练" };
    }

    private static void OnLine(string raw, bool isErr)
    {
        var line = raw.TrimEnd();
        AddTail(line);

        var m = ReBatch.Match(line);
        if (m.Success)
        {
            lock (Gate)
            {
                _state = "running";
                _epoch = int.Parse(m.Groups[1].Value);
                _epochs = int.Parse(m.Groups[2].Value);
                _batch = int.Parse(m.Groups[3].Value);
                _batches = int.Parse(m.Groups[4].Value);
                _loss = double.Parse(m.Groups[5].Value, System.Globalization.CultureInfo.InvariantCulture);
                _note = $"第 {_epoch}/{_epochs} 轮 · 批 {_batch}/{_batches}";
            }
            Emit("train_progress");
            return;
        }

        m = ReEpoch.Match(line);
        if (m.Success)
        {
            lock (Gate)
            {
                _state = "running";
                _epoch = int.Parse(m.Groups[1].Value);
                _epochs = int.Parse(m.Groups[2].Value);
                _avg = double.Parse(m.Groups[3].Value, System.Globalization.CultureInfo.InvariantCulture);
                _lr = double.Parse(m.Groups[4].Value, System.Globalization.CultureInfo.InvariantCulture);
                _note = $"第 {_epoch}/{_epochs} 轮完成 · 平均 loss {_avg:F4}";
            }
            Emit("train_progress", force: true);
            return;
        }

        if (line.Contains("[done]"))
        {
            lock (Gate)
            {
                _state = "done";
                _note = "训练完成";
            }
            Emit("train_progress", force: true);
            return;
        }

        if (line.StartsWith("[err]"))
        {
            lock (Gate)
            {
                _state = "error";
                _note = line;
            }
            Emit("train_progress", force: true);
            return;
        }

        if (line.StartsWith("[data]") || line.StartsWith("[model]") || line.StartsWith("[pairs] 配对"))
        {
            lock (Gate)
            {
                if (_state == "preparing") _note = line.Trim();
            }
            Emit("train_progress");
            return;
        }

        if (isErr && line.Length > 0)
        {
            // stderr：真正跑起来之后的报错才值得弹给用户，准备阶段的告警只进日志
            lock (Gate) { if (_state == "preparing") _note = line.Trim(); }
            Emit("train_progress");
        }
    }

    private static void OnExited(Process proc)
    {
        Clock.Stop();
        int code;
        try { code = proc.ExitCode; } catch { code = -1; }

        string state, note;
        lock (Gate)
        {
            state = _state;
            note = _note;
            _proc = null;
            if (state is "preparing" or "running")
            {
                state = code == 0 ? "done" : "error";
                _state = state;
                _note = code == 0
                    ? "进程已退出（没有打出完成标记，请翻日志）"
                    : "训练异常退出（退出码 " + code + "），日志最后几行见下";
                note = _note;
            }
        }
        Log.Write($"训练进程退出 code={code} state={state} note={note}");
        Emit("train_progress", force: true);
        var done = Snapshot("train_done");
        try { Post?.Invoke(done); } catch { /* 关壳时忽略 */ }
    }
}
