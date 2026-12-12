using System.Diagnostics;
using System.IO;
using System.Net.Http;
using System.Text.Json;

namespace AdofaiDiffusion.Services;

/// <summary>
/// chartgen sidecar 的进程管理 —— 对齐老壳 Python 侧 backend.py 的
/// is_healthy() / _free_port() / start() / stop()。
///
/// Adofai-Chart-Generator引擎是 Python（我们不重写它，按路线 B 当后台黑盒），我们只负责
/// 「起得来、带对的环境变量、别弹黑框、别把临时文件写到 C 盘」。
/// </summary>
public static class Sidecar
{
    private static Process? _proc;
    private static readonly object _sync = new();

    // 🔴 2026-11-26：原来起 sidecar 是不接管道的（stdout/stderr 直接丢），
    //    一旦它起不来（缺依赖 / 端口被占 / 端口被 WinNAT 保留 / 杀软拦 python.exe），
    //    现场一个字节都留不下，界面只剩一句「启动超时」，等于把死因扔进黑洞。
    //    现在：一次启动 = app-cs\logs\sidecar_<时间>_p<pid>.log，抬头写全环境，
    //    失败时把日志尾巴直接拼进错误信息。
    private static StreamWriter? _log;
    private static string _logPath = "";
    private static readonly System.Collections.Generic.Queue<string> _tail = new();

    /// <summary>sidecar 自己的诊断日志（和 app.log 分开放，别混在一起）。</summary>
    public static string LogPath => _logPath;

    /// <summary>
    /// 🔴 2026-10-04 运行时融合：chartgen 不再自带 Python，改用 audio-sep 的那一份
    ///    （chartgen/runtime 已删）。解释器路径统一取 Paths.PythonExe，别在此处另拼。
    /// </summary>
    public static string PythonExe => Paths.PythonExe;

    /// <summary>
    /// 🔴 临时目录一律放 D 盘。Adofai-Chart-Generator预览音频用 tempfile.mkdtemp() 落盘，
    ///    不注入 TMP/TEMP 就会写进 C:\Users\...\Temp —— 违反"绝不写 C 盘"铁律。
    /// </summary>
    public static string TmpDir => Path.Combine(Paths.OutputDir, ".tmp");

    private static readonly HttpClient Http = new() { Timeout = TimeSpan.FromSeconds(3) };

    public static bool IsHealthy()
    {
        try
        {
            using var resp = Http.GetAsync($"http://127.0.0.1:{Paths.SidecarPort}/api/health")
                .GetAwaiter().GetResult();
            if (!resp.IsSuccessStatusCode) return false;
            var txt = resp.Content.ReadAsStringAsync().GetAwaiter().GetResult();
            using var doc = JsonDocument.Parse(txt);
            return doc.RootElement.TryGetProperty("ok", out var ok) && ok.ValueKind == JsonValueKind.True;
        }
        catch
        {
            return false;
        }
    }

    /// <summary>
    /// 等 sidecar 变健康（给页面用）。
    /// 🔴 必需：sidecar 是 Python 冷启动，要 3~5 秒；而页面是"秒开"的，
    ///    它在第 40 毫秒就发 get_schema —— 直接去取会扑空（实测就是
    ///    "由于目标计算机积极拒绝，无法连接 127.0.0.1:8765"）。
    /// </summary>
    public static bool WaitHealthy(int seconds)
    {
        var deadline = DateTime.UtcNow.AddSeconds(seconds);
        while (DateTime.UtcNow < deadline)
        {
            if (IsHealthy()) return true;
            Thread.Sleep(400);
        }
        return IsHealthy();
    }

    /// <summary>
    /// 杀掉占用指定端口的进程（清上次会话残留）。
    /// 老壳注释里的原因：sidecar 是长驻进程，上次会话没干净退出就会一直占着端口，
    /// 而那个老进程是「没带 TMP/TEMP 重定向」起出来的，预览音会写进 C 盘。
    /// </summary>
    public static void FreePort(int port)
    {
        var pid = Gateway.FindListenerPid(port);
        if (pid is null) return;
        Log.Write($"端口 {port} 被 pid={pid}（{Gateway.ProcessNameOf(pid.Value)}）占用，清掉它");
        Gateway.KillPid(pid.Value);
    }

    /// <summary>启动并等就绪。幂等：自己起的且仍健康就直接返回。</summary>
    public static bool Start(int timeoutSeconds = 180)
    {
        lock (_sync)
        {
            // 🔴 端口被别的程序占着（现实案例：百度输入法 baidupinyin.exe 就占 8765）
            //    ⇒ 直接让路换端口：不跟输入法抢，也别要求用户去关输入法。
            //    自家的僵尸进程不在这儿处理，交给下面那段（会清掉重起）。
            ResolvePortConflict();

            if (_proc is null && IsHealthy())
            {
                // 端口被别人占了（上次会话残留）：那种进程没带 TMP 重定向，
                // 必须先清掉再起一个干净的 —— 否则预览音会落进 C 盘。
                Log.Write("检测到非本会话的 sidecar 在跑，清掉后起带 TMP 重定向的干净进程");
                FreePort(Paths.SidecarPort);
                Thread.Sleep(1000);
            }
            if (IsHealthy())
            {
                Log.Write("✓ sidecar 已就绪（复用现有进程）");
                return true;
            }

            if (_proc is not null)
            {
                try { _proc.Kill(); } catch { /* 忽略 */ }
                _proc = null;
            }

            // 🔴 端口上已经有监听者、但健康检查打不通 —— 这是个陷阱：
            //    Windows 的 SO_REUSEADDR 允许"抢绑"同一端口，新起的引擎能绑成功，
            //    可那个僵死的老进程照样抢走着进来的连接 ⇒ /api/health 永远打不通，
            //    现场就是白等满超时（2026-11-26 群友截图正是这个观感）。
            //    先给三次机会（机器忙时偶尔慢半拍），再分辨是谁：自家的清掉、别人的说清。
            var holder = Gateway.FindListenerPid(Paths.SidecarPort);
            if (holder is not null)
            {
                var alive = false;
                for (var i = 0; i < 3 && !alive; i++)
                {
                    Thread.Sleep(1000);
                    alive = IsHealthy();
                }
                if (alive)
                {
                    Log.Write("✓ sidecar 已就绪（刚才只是慢半拍）");
                    return true;
                }
                holder = Gateway.FindListenerPid(Paths.SidecarPort);
                if (holder is not null)
                {
                    var nm = Gateway.ProcessNameOf(holder.Value);
                    var mine = nm.StartsWith("python", StringComparison.OrdinalIgnoreCase)
                               || nm.StartsWith("AdofaiDiffusion", StringComparison.OrdinalIgnoreCase);
                    if (mine)
                    {
                        Log.Write($"端口 {Paths.SidecarPort} 上是僵死的 {nm}(pid={holder})，清掉后重起");
                        Gateway.KillPid(holder.Value);
                        Thread.Sleep(1000);
                    }
                    else
                    {
                        // 极端情况（上面 ResolvePortConflict 之后又被抢）：还是让路，别逼用户去关别人的程序
                        var np = Paths.PickAlternativePort(Paths.SidecarPort + 1);
                        Log.Write($"端口 {Paths.SidecarPort} 被别的程序占着（{nm} pid={holder}）—— 自动改用到 {np}");
                        Paths.SetSidecarPort(np);
                    }
                }
            }

            if (!File.Exists(PythonExe))
                throw new FileNotFoundException("找不到 Python 运行时（audio-sep/runtime）: " + PythonExe);

            Directory.CreateDirectory(TmpDir);
            OpenLog();

            var psi = new ProcessStartInfo(PythonExe)
            {
                WorkingDirectory = Paths.ChartgenDir,
                UseShellExecute = false,
                CreateNoWindow = true,                             // 别弹控制台黑框
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                StandardOutputEncoding = new System.Text.UTF8Encoding(false),
                StandardErrorEncoding = new System.Text.UTF8Encoding(false),
            };
            psi.ArgumentList.Add("-m");
            psi.ArgumentList.Add("sidecar.server");
            psi.ArgumentList.Add("--port");
            psi.ArgumentList.Add(Paths.SidecarPort.ToString());
            // ★ --root 显式给出仓库根（core/ patterns/ samples/ 都在这）——
            //   Adofai-Chart-Generator主进程也是这么起的，只靠 cwd 推断在某些启动方式下会踩空。
            psi.ArgumentList.Add("--root");
            psi.ArgumentList.Add(Paths.ChartgenDir);

            var env = psi.Environment;
            env["PYTHONPATH"] = Paths.ChartgenDir + Path.PathSeparator + (env.TryGetValue("PYTHONPATH", out var old) ? old : "");
            env["TMP"] = TmpDir;
            env["TEMP"] = TmpDir;
            env["TMPDIR"] = TmpDir;
            // 🔴 输出钉 UTF-8：中文 Windows 上被重定向的 stdout 会退回 cp936，
            //    引擎打印一个 cp936 编不出的字符（✓ / ⚠）就当场 UnicodeEncodeError 自杀。
            env["PYTHONUTF8"] = "1";
            env["PYTHONIOENCODING"] = "utf-8";

            WriteBanner(psi, env);

            _proc = Process.Start(psi);
            WriteLog($"[主程序] 已拉起 pid={_proc?.Id}");
            Log.Write($"sidecar 已拉起 pid={_proc?.Id}（TMP={TmpDir}，日志 {_logPath}）");
            HookOutput(_proc!);

            var started = DateTime.UtcNow;
            var deadline = started.AddSeconds(timeoutSeconds);
            while (DateTime.UtcNow < deadline)
            {
                if (IsHealthy())
                {
                    WriteLog($"[主程序] {DateTime.Now:HH:mm:ss} 就绪，用时 {(DateTime.UtcNow - started).TotalSeconds:F1}s");
                    Log.Write("✓ sidecar 就绪");
                    return true;
                }
                if (_proc is { HasExited: true })
                {
                    var rc = "?";
                    try { rc = _proc.ExitCode.ToString(); } catch { /* 忽略 */ }
                    WriteLog($"[主程序] 进程已退出 rc={rc}");
                    var tail = TailText();
                    CloseLog();
                    throw new InvalidOperationException(
                        $"sidecar 刚启动就退出（exit={rc}）"
                        + (tail.Length > 0 ? "：" + tail : "，且没有任何输出")
                        + $" ｜ 完整日志：{_logPath}");
                }
                Thread.Sleep(500);
            }
            WriteLog($"[主程序] 超时 {timeoutSeconds}s（存活={_proc is { HasExited: false }}）");
            var tailText = TailText();
            CloseLog();
            throw new TimeoutException(
                $"sidecar 启动超时（{timeoutSeconds}s 内未就绪）"
                + (tailText.Length > 0 ? "：" + tailText : "，且没有任何输出")
                + $" ｜ 完整日志：{_logPath}");
        }
    }

    /// <summary>端口被「别人的程序」占着 ⇒ 自动改用一个可用端口。
    /// 自家（python / 本程序）的占用不在这里处理 —— 那是残留僵尸，下面会清掉重起。</summary>
    private static void ResolvePortConflict()
    {
        var holder = Gateway.FindListenerPid(Paths.SidecarPort);
        if (holder is null) return;
        var nm = Gateway.ProcessNameOf(holder.Value);
        if (nm.StartsWith("python", StringComparison.OrdinalIgnoreCase)
            || nm.StartsWith("AdofaiDiffusion", StringComparison.OrdinalIgnoreCase))
            return;
        var np = Paths.PickAlternativePort(Paths.SidecarPort + 1);
        Log.Write($"端口 {Paths.SidecarPort} 被别的程序占着（{nm} pid={holder}）—— 自动改用到 {np}");
        Paths.SetSidecarPort(np);
    }

    /// <summary>把子进程的 stdout/stderr 收进日志文件，并留最后几行当"死因"。</summary>
    private static void HookOutput(Process p)
    {
        p.OutputDataReceived += (_, e) => WriteLog(e.Data);
        p.ErrorDataReceived += (_, e) => WriteLog(e.Data);
        try
        {
            p.BeginOutputReadLine();
            p.BeginErrorReadLine();
        }
        catch { /* 进程已经退了就收不到，不影响报错 */ }
    }

    private static void OpenLog()
    {
        try
        {
            Directory.CreateDirectory(Log.Dir);
            _logPath = Path.Combine(Log.Dir, $"sidecar_{DateTime.Now:yyyyMMdd_HHmmss}.log");
            _log = new StreamWriter(
                new FileStream(_logPath, FileMode.Create, FileAccess.Write, FileShare.ReadWrite),
                new System.Text.UTF8Encoding(false)) { AutoFlush = true };
        }
        catch { _log = null; }
    }

    /// <summary>抬头：下次只看这十行就知道是哪套解释器、哪个端口、谁占着。</summary>
    private static void WriteBanner(ProcessStartInfo psi, IDictionary<string, string?> env)
    {
        long pySize = -1;
        try { pySize = new FileInfo(PythonExe).Length; } catch { /* 忽略 */ }
        var listeners = Paths.SidecarPort.ToString();
        WriteLog("=== ADOFAI Diffusion · 谱面引擎(sidecar) 启动 ===");
        WriteLog($"time    : {DateTime.Now:yyyy-MM-dd HH:mm:ss}");
        WriteLog($"engine  : {PythonExe} | {pySize} B");
        WriteLog($"chartgen: {Paths.ChartgenDir}");
        WriteLog($"port    : {listeners}");
        WriteLog($"tmp     : {TmpDir}");
        WriteLog($"cwd     : {psi.WorkingDirectory}");
        WriteLog("argv    : " + string.Join(" ", psi.ArgumentList));
        WriteLog("PYTHONPATH: " + (env.TryGetValue("PYTHONPATH", out var pp) ? pp : ""));
        WriteLog("--- 以下为引擎自身 stdout/stderr ---");
    }

    private static void WriteLog(string? line)
    {
        if (string.IsNullOrEmpty(line)) return;
        // ANSI 色码一律剥掉（引擎偶尔会带）
        var clean = System.Text.RegularExpressions.Regex.Replace(line, "\x1b\\[[0-9;]*m", "");
        lock (_tail)
        {
            _tail.Enqueue(clean);
            while (_tail.Count > 20) _tail.Dequeue();
        }
        try { _log?.WriteLine(clean); } catch { /* 忽略 */ }
    }

    private static string TailText()
    {
        lock (_tail)
        {
            var txt = string.Join(" ｜ ", _tail);
            return txt.Length > 1200 ? txt[^1200..] : txt;
        }
    }

    private static void CloseLog()
    {
        try { _log?.Flush(); _log?.Dispose(); } catch { /* 忽略 */ }
        _log = null;
    }

    /// <summary>后台起（不阻塞 UI 线程）；失败只记日志，不弹窗。</summary>
    public static void StartInBackground()
    {
        var t = new Thread(() =>
        {
            try { Start(); }
            catch (Exception ex) { Log.Write("【sidecar 启动失败】" + ex.Message); }
        })
        { IsBackground = true, Name = "sidecar-start" };
        t.Start();
    }

    public static void Stop()
    {
        // 🔴 这里**故意不取 _sync**：Start() 是整段持锁的（含最长 180s 的就绪等待循环），
        //    而 Stop() 是在窗口 Closed 里由 UI 线程调的 —— 一旦去等锁，关窗口就变成假死：
        //    窗口点不掉、看起来像卡死，实际是在等一个 3 分钟的循环。
        //    所以只取出引用就动手；Start() 那侧下一次轮询会看到 HasExited 自行退出并记日志。
        var p = _proc;
        if (p is null) return;
        _proc = null;
        // 整个进程树：sidecar 在推理/分离时会再拉起 AdofaiOrt.exe 之类的子进程，
        // 只杀父进程的话它们会变成孤儿继续占显存（本机实测过，别退回去）。
        try { p.Kill(entireProcessTree: true); } catch { /* 已经退了就算了 */ }
        CloseLog();
        Log.Write("sidecar 已停止");
    }
}
