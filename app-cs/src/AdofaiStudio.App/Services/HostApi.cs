// ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace AdofaiStudio.Services;

/// <summary>
/// 宿主侧数据源 —— 对齐老壳 gui_main.py 里的那一批 do_* / send_history 函数。
/// 全部是"读磁盘 + 回消息"，没有副作用（除了 cleanwork / mkexplain）。
/// </summary>
public static class HostApi
{
    // ---------- 候选路径（与老壳常量一字不差）----------

    /// <summary>「关于」页读的 explain.md：只认程序目录（不会被"清理临时文件"波及）。</summary>
    public static string[] ExplainCandidates => new[]
    {
        Path.Combine(Paths.GuiDir, "explain.md"),
        Path.Combine(Paths.GuiDir, "studio", "explain.md"),
        Path.Combine(Paths.GuiDir, "docs", "explain.md"),
    };

    /// <summary>
    /// ⚠ 本项目仓库里**当前不存在**训练代码。这里只做「入口 + 环境体检 + 缺件如实提示」，
    ///   绝不代主人启动训练（铁律）。脚本放进来后本页自动点亮。
    /// </summary>
    public static string[] TrainCandidates => new[]
    {
        Path.Combine(Paths.StudioRoot, "audio-sep", "train_onset.py"),
        Path.Combine(Paths.GuiDir, "studio", "train", "train_onset.py"),
        Path.Combine(Paths.StudioRoot, "train", "train_onset.py"),
    };

    public static string[] TrainDataCandidates => new[]
    {
        Path.Combine(Paths.StudioRoot, "dataset", "melody"),
        Path.Combine(Paths.StudioRoot, "train", "dataset"),
        Path.Combine(Paths.StudioRoot, "audio-sep", "dataset"),
    };

    private static string WorkRoot => Path.Combine(Paths.OutputDir, ".work");

    private static readonly string[] MidiAudioExt = { ".wav", ".mp3", ".flac", ".m4a", ".ogg" };

    // ---------- 通用小工具 ----------

    public static string HumanSize(long n) =>
        n >= 1024 * 1024 ? $"{n / 1024.0 / 1024.0:F1} MB" : $"{n / 1024.0:F1} KB";

    /// <summary>output/.work 下最新一次生成的合成 MIDI（*_stems_combined.mid），无则 null。</summary>
    public static string? LatestCombinedMidi()
    {
        try
        {
            if (!Directory.Exists(WorkRoot)) return null;
            var cands = Directory.GetFiles(WorkRoot, "*_stems_combined.mid", SearchOption.AllDirectories);
            if (cands.Length == 0)
                cands = Directory.GetFiles(WorkRoot, "*.mid", SearchOption.AllDirectories);
            if (cands.Length == 0) return null;
            return cands.OrderByDescending(File.GetLastWriteTimeUtc).First();
        }
        catch (Exception ex)
        {
            Log.Write("LatestCombinedMidi 失败: " + ex.Message);
            return null;
        }
    }

    /// <summary>在工作目录里，按歌曲名匹配最近一次生成的 *stems_combined.mid。</summary>
    public static string? FindSourceMidi(string adofaiPath)
    {
        try
        {
            var name = Path.GetFileNameWithoutExtension(adofaiPath).ToLowerInvariant();
            var all = Directory.GetFiles(WorkRoot, "*.mid", SearchOption.AllDirectories)
                .OrderByDescending(File.GetLastWriteTimeUtc);
            foreach (var m in all)
            {
                var b = Path.GetFileName(m).ToLowerInvariant();
                if (b.Contains(name) || name.Contains(b.Replace("_stems_combined.mid", "")))
                    return m;
            }
        }
        catch (Exception ex)
        {
            Log.Write("FindSourceMidi 失败: " + ex.Message);
        }
        return null;
    }

    // ---------- ① 历史记录（已生成的 .adofai）----------

    public static object History()
    {
        var items = new List<object>();
        try
        {
            foreach (var fp in Directory.GetFiles(Paths.OutputDir, "*.adofai", SearchOption.AllDirectories))
            {
                long sz;
                DateTime mt;
                try { sz = new FileInfo(fp).Length; mt = File.GetLastWriteTimeUtc(fp); }
                catch { continue; }
                items.Add(new
                {
                    name = Path.GetFileName(fp),
                    size = HumanSize(sz),
                    path = fp,
                    source_dir = Path.GetDirectoryName(fp) ?? "",
                    mtime = new DateTimeOffset(mt).ToUnixTimeMilliseconds(),
                    source_midi = FindSourceMidi(fp) ?? "",
                });
            }
            items = items.OrderByDescending(o =>
                (long)o.GetType().GetProperty("mtime")!.GetValue(o)!).ToList();
        }
        catch (Exception ex)
        {
            Log.Write("History 失败: " + ex.Message);
        }
        return new { type = "history", items };
    }

    // ---------- ② 工作台入口的历史 MIDI 列表 ----------

    public static object Midis()
    {
        var items = new List<Dictionary<string, object?>>();
        try
        {
            // 先一次性把 output 下的谱面名收齐，再逐条匹配 —— 别每条 MIDI 都递归扫一遍
            var charts = new List<string>();
            try
            {
                foreach (var x in Directory.GetFiles(Paths.OutputDir, "*.adofai", SearchOption.AllDirectories))
                    charts.Add(Path.GetFileName(x));
            }
            catch { /* 忽略 */ }

            var cands = Directory.Exists(WorkRoot)
                ? Directory.GetFiles(WorkRoot, "*_stems_combined.mid", SearchOption.AllDirectories)
                : Array.Empty<string>();
            if (cands.Length == 0 && Directory.Exists(WorkRoot))
                cands = Directory.GetFiles(WorkRoot, "*.mid", SearchOption.AllDirectories);

            foreach (var fp in cands.Distinct())
            {
                var job = Path.GetDirectoryName(fp) ?? "";
                var song = Path.GetFileName(job);

                // 这一次生成用的整曲：流水线第①步落的 job/input.wav。
                // 🔴 注意**比想的深一层**：MIDI 在 .work/<歌曲>_<时间戳>/，job/ 是它的子目录
                //    ⇒ 真实路径是 <job>/job/input.wav（工作台前端探的就是这层）。
                var audio = "";
                foreach (var c in new[]
                         {
                             Path.Combine(job, "job", "input.wav"),
                             Path.Combine(job, "input.wav"),
                         })
                {
                    if (File.Exists(c)) { audio = c; break; }
                }
                if (audio.Length == 0)
                {
                    foreach (var sub in new[] { Path.Combine(job, "job"), job })
                    {
                        if (!Directory.Exists(sub)) continue;
                        foreach (var ext in MidiAudioExt)
                        {
                            var hit = Directory.GetFiles(sub, "*" + ext);
                            if (hit.Length > 0) { audio = hit[0]; break; }
                        }
                        if (audio.Length > 0) break;
                    }
                }

                long sz = 0; DateTime mt = default;
                try { sz = new FileInfo(fp).Length; mt = File.GetLastWriteTimeUtc(fp); } catch { /* 忽略 */ }

                items.Add(new Dictionary<string, object?>
                {
                    ["name"] = Path.GetFileName(fp),
                    ["song"] = song,
                    ["path"] = fp,
                    ["job"] = job,
                    ["size"] = HumanSize(sz),
                    ["bytes"] = sz,
                    ["mtime"] = mt == default ? 0 : new DateTimeOffset(mt).ToUnixTimeMilliseconds(),
                    ["audio"] = audio,
                    ["has_chart"] = charts.Any(c => c.Contains(song, StringComparison.OrdinalIgnoreCase)),
                });
            }
        }
        catch (Exception ex)
        {
            Log.Write("Midis 失败: " + ex.Message);
        }

        items = items.OrderByDescending(o => (long)o["mtime"]!).ToList();
        return new { type = "midis", items, work_dir = WorkRoot, count = items.Count };
    }

    // ---------- ③ 分轨列表（全部 job，按歌曲折叠）----------
    // 遍历 output/.work 下所有含 stems/*.wav 的目录，每首歌一个折叠项，
    // 由前端 renderStems 渲染（点击歌名展开该曲各音轨）。OSN1 路径不落盘分轨，故不出现。

    public static object Stems()
    {
        var jobs = new List<Dictionary<string, object?>>();
        try
        {
            if (Directory.Exists(WorkRoot))
            {
                foreach (var dir in Directory.GetDirectories(WorkRoot))
                {
                    var stemDir = Path.Combine(dir, "stems");
                    if (!Directory.Exists(stemDir)) continue;
                    var wavs = Directory.GetFiles(stemDir, "*.wav").OrderBy(x => x).ToArray();
                    if (wavs.Length == 0) continue;

                    var items = new List<object>();
                    long latest = 0;
                    foreach (var s in wavs)
                    {
                        var mt = new DateTimeOffset(File.GetLastWriteTimeUtc(s)).ToUnixTimeMilliseconds();
                        if (mt > latest) latest = mt;
                        items.Add(new
                        {
                            name = Path.GetFileName(s),
                            path = s,
                            mtime = mt,
                        });
                    }
                    jobs.Add(new Dictionary<string, object?>
                    {
                        ["job"] = dir,
                        ["song"] = Path.GetFileName(dir),
                        ["items"] = items,
                        ["mtime"] = latest,
                    });
                }
            }
        }
        catch (Exception ex)
        {
            Log.Write("Stems 失败: " + ex.Message);
        }
        // 按最近一次分离的 wav 时间倒序：最近分离的歌排最前
        jobs = jobs.OrderByDescending(j => (long)j["mtime"]!).ToList();
        return new { type = "stems", jobs };
    }

    // ---------- ④ explain.md ----------

    public static object Explain()
    {
        const int maxc = 512 * 1024;
        foreach (var p in ExplainCandidates)
        {
            try
            {
                if (!File.Exists(p)) continue;
                var text = ReadCapped(p, maxc);
                Log.Write($"explain: 读取 {p}（{text.Length} 字节）");
                return new
                {
                    type = "explain",
                    ok = true,
                    path = p,
                    text,
                    size = HumanSize(new FileInfo(p).Length),
                    candidates = ExplainCandidates,
                };
            }
            catch (Exception ex)
            {
                Log.Write($"Explain 读取失败({p}): {ex.Message}");
            }
        }
        Log.Write("explain: 未找到 explain.md");
        return new { type = "explain", ok = false, path = "", candidates = ExplainCandidates };
    }

    private static string ReadCapped(string path, int maxBytes)
    {
        using var fs = File.OpenRead(path);
        var buf = new byte[Math.Min(maxBytes, fs.Length)];
        var got = 0;
        while (got < buf.Length)
        {
            var n = fs.Read(buf, got, buf.Length - got);
            if (n <= 0) break;
            got += n;
        }
        return Encoding.UTF8.GetString(buf, 0, got);
    }

    public const string ExplainTemplate = """
# ADOFAI Studio 说明

在这里写你的说明文档，保存成 **UTF-8** 的 `.md`，回到「关于」页就会自动渲染。

## 这个文件能写什么

- 标题（`#`、`##`、`###`）
- **粗体**、*斜体*、`行内代码`
- 列表、> 引用、``` 代码块 ```
- 表格、链接、图片、分隔线（`---`）

## 生成链路

| 步骤 | 做什么 | 工具 |
|---|---|---|
| ① | 转 WAV（44.1k 立体声） | ffmpeg |
| ② | 分离 6 轨 | BS-RoFormer-SW |
| ③ | 逐轨转谱 | MuScriptor |
| ④ | 合并成单文件多轨 MIDI | 自家脚本 |
| ⑤ | 出谱（.adofai） | Adofai-Chart-Generator算法 |

---

写完直接刷新「关于」页即可，不需要重启。
""";

    public static object MkExplain(bool force)
    {
        var p = ExplainCandidates[0];
        try
        {
            if (File.Exists(p) && !force)
                return new { type = "explain_written", ok = false, path = p, msg = "文件已存在，没有覆盖" };
            Directory.CreateDirectory(Path.GetDirectoryName(p)!);
            File.WriteAllText(p, ExplainTemplate, new UTF8Encoding(false));
            Log.Write("mkexplain: 写入 " + p);
            return new { type = "explain_written", ok = true, path = p };
        }
        catch (Exception ex)
        {
            Log.Write("MkExplain 失败: " + ex.Message);
            return new { type = "explain_written", ok = false, path = p, msg = ex.Message };
        }
    }

    // ---------- ⑤ 训练页环境体检（只体检，绝不启动）----------

    public static object TrainInfo()
    {
        var script = TrainCandidates.FirstOrDefault(File.Exists) ?? "";

        // 数据集在哪、多少首配对、特征缓存在哪 —— 只问训练侧那一份判定
        // （training/dataset_locator.py），壳里不重复写候选路径：否则界面说"找到了"、
        // 训练却报"没数据"。
        var (dataDir, nPairs, nAudio, nCharts, cacheDir, cacheN) = ProbeDataset();

        long cacheBytes = 0;
        try
        {
            if (cacheDir.Length > 0 && Directory.Exists(cacheDir))
                foreach (var f in Directory.EnumerateFiles(cacheDir, "*.npy"))
                    try { cacheBytes += new FileInfo(f).Length; } catch { /* 忽略 */ }
        }
        catch { /* 忽略 */ }

        var warm = Path.Combine(Paths.AudioSepDir, "models", "osn1", "onset_net_bsr.pt");
        // 训练解释器只问 TrainingRunner 一处（mus_env → 包内 runtime 的顺序判定都在那），
        // 免得页面体检和真正启动训练各算各的、出现"说能练却拉不起进程"。
        var trainPy = TrainingRunner.PythonExe;

        var weights = new List<string>();
        foreach (var pat in new[]
                 {
                     (Path.Combine(Paths.StudioRoot, "audio-sep", "models"), "*.pt"),
                     (Path.Combine(Paths.StudioRoot, "models"), "*.pt"),
                     (Path.Combine(Paths.StudioRoot, "audio-sep"), "onset*.pt"),
                 })
        {
            try
            {
                if (!Directory.Exists(pat.Item1)) continue;
                foreach (var w in Directory.GetFiles(pat.Item1, pat.Item2, SearchOption.AllDirectories))
                    if (!weights.Contains(w)) weights.Add(w);
            }
            catch { /* 忽略 */ }
        }

        var gpuOk = false;
        var gpuName = "";
        var gpuVram = "";
        try
        {
            var psi = new ProcessStartInfo("nvidia-smi", "--query-gpu=name,memory.total --format=csv,noheader")
            {
                RedirectStandardOutput = true,
                UseShellExecute = false,
                CreateNoWindow = true,
            };
            using var pr = Process.Start(psi);
            if (pr is not null)
            {
                var outText = pr.StandardOutput.ReadToEnd();
                pr.WaitForExit(6000);
                var line = outText.Trim().Split('\n').FirstOrDefault();
                if (pr.ExitCode == 0 && !string.IsNullOrWhiteSpace(line))
                {
                    var parts = line.Split(',').Select(s => s.Trim()).ToArray();
                    gpuOk = true;
                    gpuName = parts.Length > 0 ? parts[0] : "";
                    gpuVram = parts.Length > 1 ? parts[1] : "";
                }
            }
        }
        catch (Exception ex)
        {
            Log.Write("traininfo: nvidia-smi 查询失败 " + ex.Message);
        }

        var data = new Dictionary<string, object?>
        {
            ["script"] = script,
            ["script_ok"] = script.Length > 0,
            ["script_candidates"] = TrainCandidates,
            ["data_dir"] = dataDir,
            ["pairs"] = nPairs,
            ["audio_count"] = nAudio,
            ["chart_count"] = nCharts,
            ["cache_dir"] = cacheDir,
            ["cache_count"] = cacheN,
            ["cache_gb"] = Math.Round(cacheBytes / 1024.0 / 1024.0 / 1024.0, 1),
            ["warm"] = File.Exists(warm),
            ["warm_path"] = warm,
            ["out"] = Path.Combine(Paths.AudioSepDir, "models", "osn1", "onset_net_bsr.run.pt"),
            ["musenv"] = trainPy,
            ["torch_backend"] = TrainingRunner.Backend,
            ["runtime_source"] = TrainingRunner.RuntimeSource,
            ["weights"] = weights,
            ["gpu"] = new { ok = gpuOk, name = gpuName, vram = gpuVram },
            ["py"] = Paths.PythonExe,
        };
        return new { type = "traininfo", data };
    }

    /// <summary>
    /// 问训练侧「数据集在哪、多少首配对」（`training/dataset_locator.py` 是唯一判据）。
    /// 用训练解释器跑 —— 那个模块刻意不 import torch，冷启动 < 0.5s。
    /// </summary>
    private static (string dir, int pairs, int audio, int charts, string cacheDir, int cacheN) ProbeDataset()
    {
        var py = TrainingRunner.PythonExe;
        var trainingDir = Path.Combine(Paths.AudioSepDir, "training");
        if (!File.Exists(py) || !Directory.Exists(trainingDir)) return ("", 0, 0, 0, "", 0);

        var code = "import sys;sys.path.insert(0, r'" + trainingDir +
                   "');import dataset_locator as d;print(d.resolve());print('%d/%d/%d'%d.count());" +
                   "print(d.resolve_cache());print(d.cache_count())";
        try
        {
            var psi = new ProcessStartInfo(py, "-c \"" + code + "\"")
            {
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                UseShellExecute = false,
                CreateNoWindow = true,
                WorkingDirectory = Paths.AudioSepDir,
                StandardOutputEncoding = Encoding.UTF8,
                StandardErrorEncoding = Encoding.UTF8,
            };
            psi.Environment["PYTHONNOUSERSITE"] = "1";
            psi.Environment["PYTHONUTF8"] = "1";
            using var pr = Process.Start(psi);
            if (pr is null) return ("", 0, 0, 0, "", 0);
            var text = pr.StandardOutput.ReadToEnd();
            pr.WaitForExit(8000);
            var lines = text.Replace("\r", "").Split('\n', StringSplitOptions.RemoveEmptyEntries);
            if (lines.Length < 2) return ("", 0, 0, 0, "", 0);
            var nums = lines[1].Trim().Split('/');
            int Get(int i) => nums.Length > i && int.TryParse(nums[i], out var v) ? v : 0;
            var cacheDir = lines.Length > 2 ? lines[2].Trim() : "";
            var cacheN = lines.Length > 3 && int.TryParse(lines[3].Trim(), out var cn) ? cn : 0;
            return (lines[0].Trim(), Get(0), Get(1), Get(2), cacheDir, cacheN);
        }
        catch (Exception ex)
        {
            Log.Write("traininfo: 数据集判定失败 " + ex.Message);
            return ("", 0, 0, 0, "", 0);
        }
    }

    // ---------- ⑦ 模型仓库清单（ModelScope，钉死 revision）----------

    private static readonly string[] ProbeDirs = new[]
    {
        AppContext.BaseDirectory ?? "",
        Paths.StudioRoot,
        Path.Combine(Paths.StudioRoot, "cuda13"),
        Path.Combine(Paths.StudioRoot, "cuda118"),   // 10 系（CUDA11.8）一键下载后落这里，探测必须能看到
        Path.Combine(Paths.StudioRoot, "app-cs", "out", "Release", "net10.0"),
    };

    private static bool AnyExists(string file, out string foundDir)
    {
        foundDir = "";
        foreach (var d in ProbeDirs)
        {
            if (string.IsNullOrEmpty(d)) continue;
            var full = Path.Combine(d, file);
            if (File.Exists(full)) { foundDir = d; return true; }
        }
        return false;
    }

    // baseDir = 真实运行时权重目录（与 audio-sep/C# 推理代码加载路径一致，见 osn1_pipeline.py / bsr_split_runner.py / gui/backend.py）
    private static readonly (string repo, string name, string desc, string rev, string baseDir, string[] files)[] ModelRepos =
    {
        ("iDQhonefully/adofai-osn1-onset", "OSN1 采点模型",
            "全曲采点 ONNX（人声/钢琴/旋律三轨同源）",
            "e19af0b9934c91cadd61323e3177aa50dbe2fe05",
            "audio-sep/models/osn1",
            new[] { "onset_net.onnx" }),
        ("iDQhonefully/adofai-bsroformer-sw", "BS-Roformer-SW 分离模型",
            "7 路歌声/伴奏分离 ONNX（_split_meta + bsr_g2_s00..s13）",
            "0ec039d9e007cdc5bc8b4aee1ac5ec5b09d4d70e",
            "audio-sep/onnx_poc",
            new[] { "_split_meta_g2.json", "bsr_g2_s00.onnx", "bsr_g2_s01.onnx", "bsr_g2_s02.onnx",
                     "bsr_g2_s03.onnx", "bsr_g2_s04.onnx", "bsr_g2_s05.onnx", "bsr_g2_s06.onnx",
                     "bsr_g2_s07.onnx", "bsr_g2_s08.onnx", "bsr_g2_s09.onnx", "bsr_g2_s10.onnx",
                     "bsr_g2_s11.onnx", "bsr_g2_s12.onnx", "bsr_g2_s13.onnx" }),
        ("iDQhonefully/adofai-muscriptor", "MuScriptor 转谱模型",
            "条件器 + 解码器 ONNX（large/medium/small）",
            "ac21c45b31d563d626a413f6f24e69c7670d48db",
            "audio-sep/models/muscriptor",
            new[] { "small/muscriptor_small_conditioner.onnx", "small/muscriptor_small_prefill.onnx",
                     "small/muscriptor_small_decode.onnx", "small/muscriptor_small.weights.data",
                     "small/melfb.npz",
                     "medium/muscriptor_medium_conditioner.onnx", "medium/muscriptor_medium_prefill.onnx",
                     "medium/muscriptor_medium_decode.onnx", "medium/muscriptor_medium.weights.data",
                     "medium/melfb.npz",
                     "large/muscriptor_large_conditioner.onnx", "large/muscriptor_large_prefill.onnx",
                     "large/muscriptor_large_decode.onnx", "large/muscriptor_large.weights.data",
                     "large/melfb.npz" }),
            };

    public static string ModelInstallDir(string repo)
    {
        foreach (var r in ModelRepos)
            if (r.repo == repo) return Path.Combine(Paths.StudioRoot, r.baseDir);
        return Path.Combine(Paths.StudioRoot, "models", repo[(repo.LastIndexOf('/') + 1)..]);
    }

    public static (string rev, string dir, string[] files)? FindRepo(string repo)
    {
        foreach (var r in ModelRepos)
            if (r.repo == repo) return (r.rev, ModelInstallDir(r.repo), r.files);
        return null;
    }

    // ---------- ⑧ 环境检测（全面体检，只读不写）----------

    private static string RunVersion(string exe, string args)
    {
        try
        {
            var psi = new ProcessStartInfo(exe, args)
            {
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                UseShellExecute = false,
                CreateNoWindow = true,
            };
            using var pr = Process.Start(psi);
            if (pr is null) return "";
            var s = (pr.StandardOutput.ReadToEnd() + pr.StandardError.ReadToEnd()).Trim();
            pr.WaitForExit(8000);
            return s;
        }
        catch (Exception ex)
        {
            Log.Write("env: 版本探测失败(" + exe + "): " + ex.Message);
            return "";
        }
    }

    /// <summary>这台机器该用哪套 CUDA 栈：<c>cuda118</c>（10 系 / 老驱动）或 <c>cuda13</c>。
    ///
    /// 🔴 2026-10-31 群友翻车根因：前端一直在读 <c>d.cuda_arch</c>，但后端从未输出过这个字段，
    /// 于是 `d.cuda_arch || "cuda13"` 恒为 cuda13 ⇒ **所有人（含 GTX 10 系）都被引导下载
    /// CUDA 13 栈**。CUDA 13 已砍掉 Pascal(sm_61)，装上去一进 provider 初始化就
    /// `CUDA failure 801 / GPU=-1`，只能退回 CPU。魔搭上的 cuda118 包一直在，只是没人选它。
    /// 🔴 与 <c>audio-sep/ort_cli_shim.pick_cuda_arch</c> 同一口径，改一处必须改两处。
    /// </summary>
    private static string PickCudaArch(bool gpuOk, string name, string driver)
    {
        if (!gpuOk) return "cuda13";   // 没有 N 卡：给默认档，界面另有「没有检测到 NVIDIA 显卡」提示
        // ① Pascal 代（GTX 10xx / MX / Quadro P / Tesla P / Titan X）：CUDA 13 不支持
        if (Regex.IsMatch((name ?? "").ToUpperInvariant(),
                @"GTX\s*10\d0|GTX\s*10\d{2}|MX\d{3}|QUADRO\s*P\d|TESLA\s*P\d|TITAN\s*X"))
            return "cuda118";
        // ② 驱动主版本 < 580：CUDA 13 要 580.65+；CUDA 11.8 只要 452+
        var m = Regex.Match(driver ?? "", @"^\s*(\d+)");
        if (m.Success && int.TryParse(m.Groups[1].Value, out var maj) && maj < 580) return "cuda118";
        return "cuda13";
    }

    // 分离（bsr-stft）在 CUDA 下的实测峰值增量 3235 MB（RTX 4070 / ORT1.30 / g2 档 14 段 /
    // arena=kSameAsRequested）。🔴 这个数【不随段数变化】：26 段档实测 3040，只少 195MB。
    // 所以能不能用显卡，取决于「跑的时候还剩多少显存」，不是总共有多少 ——
    // 4G 卡（GTX 1050 Ti）空闲时还剩 3.7~3.9G，够用；开了浏览器/视频才不够。
    // 🔴 与 Python `ort_cli_shim.MIN_SEP_FREE_MB` 同口径，改一处必须改两处。
    private const int BsrCudaPeakMb = 3235;
    private const int MinSepFreeMb = 3600;

    private static int VramMb(string vram)
    {
        var m = Regex.Match(vram ?? "", @"(\d+)");
        return m.Success && int.TryParse(m.Groups[1].Value, out var v) ? v : 0;
    }

    /// <summary>空闲显存够不够跑分离。读不到（0）时保守放行 —— 宁可试一次，也不误判能跑的机器。</summary>
    private static bool SepVramOk(int freeMb) => freeMb <= 0 || freeMb >= MinSepFreeMb;

    // 🔴🔴 算力比显存更硬的门槛（2026-11-01 群友 GT 730 实测）：
    //    他装的就是 cuda118 栈，仍然 `CUDNN failure 6: CUDNN_STATUS_ARCH_MISMATCH`。
    //    核对两套包的内核下限：cuda118 = sm_60、cuda13 = sm_70；而 GT 730 只有
    //    sm_21(Fermi) / sm_35(Kepler) —— 两套都够不着 ⇒ 换哪套运行时都没用。
    //    这里用型号表判（与 Python `_OLD_GPU_RE` 同一口径），因为 nvidia-smi 的
    //    compute_cap 字段要 5xx 以上驱动才有，老卡一查整条命令就废 —— 不能塞进同一次调用。
    private static readonly Regex OldGpuRe = new(
        @"GTX\s*(?:4\d{2}|5\d{2}|6\d{2}|7\d{2}|8\d{2}|9\d{2})|GT\s*(?!10)\d{3}|GTS\s*\d{3}" +
        @"|GTX\s*TITAN\b|QUADRO\s*[KM]\d|TESLA\s*[KM]\d",
        RegexOptions.IgnoreCase | RegexOptions.Compiled);

    /// <summary>算力够不够跑显卡分离。型号读不出来时放行（宁可不拦，也不误伤好卡）。</summary>
    private static bool SepCcOk(string name)
        => string.IsNullOrWhiteSpace(name) || !OldGpuRe.IsMatch(name);

    /// <summary>「这张显卡用得上那套运行时、但它没装」的判定结果，供启动时自动补齐。</summary>
    public sealed record StackNeed(bool gpu_ok, string name, string arch, bool cc_ok, bool need);

    /// <summary>
    /// 2026-11-01 群友 GTX 1050 Ti 的处境：他装的是 CUDA 13（旧版程序只有 cuda13 一个默认档），
    /// 而 Pascal(sm_61) 只有 cuda118 那套内有内核 ⇒ 分离被迫降级到 CPU；CPU 分离又要 4.4GB
    /// 内存，机器腾不出来就报「内存不够」。全程没人告诉他「这张卡换个运行时就能用显卡」，
    /// 他只会以为自己的电脑不行。
    /// 这里把「该用的那套没装、另一套已装」判出来，启动时静默补下 —— 不用用户自己找。
    /// </summary>
    public static StackNeed ProbeStackNeed()
    {
        var g = ProbeGpu();
        var other = g.arch == "cuda118" ? "cuda13" : "cuda118";
        var have = File.Exists(Path.Combine(Paths.StudioRoot, g.arch, "AdofaiOrt.exe"));
        var haveOther = File.Exists(Path.Combine(Paths.StudioRoot, other, "AdofaiOrt.exe"));
        // 只在「已经装过另一套」时才自动补：全新用户第一次装运行时仍由用户点按钮，
        // 不能凭空下 900MB（像在偷跑流量）。
        var need = g.ok && g.cc_ok && !have && haveOther;
        return new StackNeed(g.ok, g.name, g.arch, g.cc_ok, need);
    }

    private sealed record GpuProbe(bool ok, string name, string vram, string free, string driver,
                                   string cuda, string arch, bool sep_ok, bool cc_ok);

    private static GpuProbe ProbeGpu()
    {
        try
        {
            var psi = new ProcessStartInfo("nvidia-smi",
                "--query-gpu=name,memory.total,memory.free,driver_version --format=csv,noheader")
            {
                RedirectStandardOutput = true,
                UseShellExecute = false,
                CreateNoWindow = true,
            };
            using var pr = Process.Start(psi);
            if (pr is null) return new GpuProbe(false, "", "", "", "", "", "cuda13", false, true);
            var outText = pr.StandardOutput.ReadToEnd();
            pr.WaitForExit(6000);
            var line = outText.Trim().Split('\n').FirstOrDefault();
            if (pr.ExitCode == 0 && !string.IsNullOrWhiteSpace(line))
            {
                var p = line.Split(',').Select(s => s.Trim()).ToArray();
                var gname = p.Length > 0 ? p[0] : "";
                var gvram = p.Length > 1 ? p[1] : "";
                var gfree = p.Length > 2 ? p[2] : "";
                var gdrv = p.Length > 3 ? p[3] : "";
                return new GpuProbe(true, gname, gvram, gfree, gdrv, "",
                                    PickCudaArch(true, gname, gdrv),
                                    SepVramOk(VramMb(gfree)),
                                    SepCcOk(gname));
            }
        }
        catch (Exception ex) { Log.Write("env: nvidia-smi 失败 " + ex.Message); }
        return new GpuProbe(false, "", "", "", "", "", "cuda13", false, true);
    }

    private static object ProbeCuda(string[] dlls, string label)
    {
        var items = new List<object>();
        var allOk = true;
        foreach (var dll in dlls)
        {
            var ok = AnyExists(dll, out var dir);
            if (!ok) allOk = false;
            items.Add(new { name = dll, ok, dir });
        }
        return new { ok = allOk, label, files = items };
    }

    private static object ProbeOrt()
    {
        var ok = AnyExists("Microsoft.ML.OnnxRuntime.dll", out var dir);
        var ver = "";
        if (ok)
        {
            try { ver = FileVersionInfo.GetVersionInfo(Path.Combine(dir, "Microsoft.ML.OnnxRuntime.dll")).FileVersion ?? ""; }
            catch { /* 忽略 */ }
        }
        var cuda = AnyExists("onnxruntime_providers_cuda.dll", out _);
        return new { ok, version = ver, dir, cuda_provider = cuda };
    }

    private static object ProbeExe(string name, string args, string[] extraDirs)
    {
        string? exe = null;
        foreach (var d in ProbeDirs.Concat(extraDirs))
        {
            if (string.IsNullOrEmpty(d)) continue;
            var full = Path.Combine(d, name);
            if (File.Exists(full)) { exe = full; break; }
        }
        if (exe is null)
        {
            try
            {
                var w = RunVersion("where", name);
                if (!string.IsNullOrWhiteSpace(w)) exe = w.Split('\n').First().Trim();
            }
            catch { /* 忽略 */ }
        }
        if (exe is null || !File.Exists(exe))
            return new { ok = false, path = "", version = "" };
        var v = RunVersion(exe, args);
        return new { ok = true, path = exe, version = v };
    }

    private static object ProbeDisk()
    {
        try
        {
            var root = Path.GetPathRoot(Paths.StudioRoot) ?? "C:\\";
            var di = new DriveInfo(root);
            var free = di.AvailableFreeSpace;
            var total = di.TotalSize;
            return new
            {
                ok = free > 1024L * 1024 * 1024 * 2,
                root,
                free = HumanSize(free),
                total = HumanSize(total),
                free_bytes = free,
                total_bytes = total,
            };
        }
        catch (Exception ex)
        {
            Log.Write("env: 磁盘探测失败 " + ex.Message);
            return new { ok = false, root = "", free = "", total = "", free_bytes = 0L, total_bytes = 0L };
        }
    }

    public static object EnvInfo()
    {
        var models = new List<object>();
        foreach (var r in ModelRepos)
        {
            var dir = ModelInstallDir(r.repo);
            var files = new List<object>();
            var allOk = true;
            foreach (var f in r.files)
            {
                var full = Path.Combine(dir, f);
                var ok = File.Exists(full);
                if (!ok) allOk = false;
                long sz = 0;
                try { sz = new FileInfo(full).Length; } catch { /* 忽略 */ }
                files.Add(new { name = f, ok, size = HumanSize(sz), bytes = sz });
            }
            models.Add(new
            {
                repo = r.repo,
                name = r.name,
                installed = allOk,
                dir,
                files,
            });
        }

        var gpu = ProbeGpu();
        var data = new Dictionary<string, object?>
        {
            ["gpu"] = gpu,
            // 🔴 前端 `d.cuda_arch || "cuda13"` 读的就是这个键；缺失时所有人都会被引导下 CUDA 13。
            ["cuda_arch"] = gpu.arch,
            ["cuda13"] = ProbeCuda(new[] { "cudart64_13.dll", "cublas64_13.dll", "cublasLt64_13.dll", "cudnn64_9.dll", "nvrtc64_130_0.dll" }, "RTX20+ 默认栈（CUDA13/cuDNN9/ORT1.30）"),
            ["cuda118"] = ProbeCuda(new[] { "cudart64_11.dll", "cublas64_11.dll", "cudnn64_8.dll", "nvrtc64_112_0.dll" }, "10 系可选栈（CUDA11.8/cuDNN8/ORT1.20，未打包）"),
            ["onnxruntime"] = ProbeOrt(),
            ["python"] = ProbeExe("python.exe", "--version", new[] { Path.GetDirectoryName(Paths.PythonExe) ?? "" }),
            ["ffmpeg"] = ProbeExe("ffmpeg.exe", "-version", new[] {
                Path.Combine(Paths.StudioRoot, "audio-sep", "ffmpeg"),
                Path.Combine(Paths.StudioRoot, "tools"),
                Path.Combine(Paths.StudioRoot, "ffmpeg") }),
            ["disk"] = ProbeDisk(),
            ["models"] = models,
        };
        return new { type = "envinfo", data };
    }

    public static object ModelList()
    {
        var items = new List<object>();
        foreach (var r in ModelRepos)
        {
            var dir = ModelInstallDir(r.repo);
            var files = new List<object>();
            var allOk = true;
            var missing = new List<string>();
            foreach (var f in r.files)
            {
                var full = Path.Combine(dir, f);
                var ok = File.Exists(full);
                if (!ok) { allOk = false; missing.Add(f); }
                long sz = 0;
                try { sz = new FileInfo(full).Length; } catch { /* 忽略 */ }
                files.Add(new { name = f, ok, size = HumanSize(sz), bytes = sz });
            }
            items.Add(new
            {
                repo = r.repo,
                name = r.name,
                desc = r.desc,
                rev = r.rev,
                dir,
                installed = allOk,
                files,
                files_missing = missing,
            });
        }
        return new { type = "modellist", data = items };
    }

    // ---------- ⑤-b ONNX IR 版本钳制（铁律 O） ----------

    /// <summary>
    /// 把单个 .onnx 的 IR 版本钳到 9。
    /// 为什么需要：cuda118 栈是 ORT 1.16.3，只支持 IR≤9；模型若是 IR10/IR13（新版导出），
    /// 10 系显卡上会直接 `Unsupported model IR version: 13, max supported IR version: 9` 起不来。
    /// IR 号只是图格式声明（protobuf 字段1 varint），改字节零语义、可逆；opset 18/17 老 ORT 全支持。
    /// 幂等：已是 ≤9 或不是 IR 字段头则不动。
    /// </summary>
    public static bool ClampIr(string path)
    {
        try
        {
            using var fs = new FileStream(path, FileMode.Open, FileAccess.ReadWrite, FileShare.Read);
            if (fs.Length < 2) return false;
            var b = new byte[2];
            fs.Read(b, 0, 2);
            if (b[0] != 0x08 || b[1] <= 9) return false;   // 0x08 = protobuf field1(varint) ir_version
            fs.Position = 1;
            fs.WriteByte(0x09);
            Log.Write("IR 钳制：" + Path.GetFileName(path) + " IR" + b[1] + " -> 9");
            return true;
        }
        catch (Exception ex)
        {
            Log.Write("IR 钳制失败 " + path + ": " + ex.Message);
            return false;
        }
    }

    /// <summary>启动时扫一遍本地模型目录，把历史上残留的高 IR 模型修好（群友旧文件不用重下）。</summary>
    public static (int fixedCount, int scanned) IrFixup()
    {
        int fixedCount = 0, scanned = 0;
        foreach (var root in new[]
        {
            Path.Combine(Paths.AudioSepDir, "onnx_poc"),
            Path.Combine(Paths.AudioSepDir, "models"),
        })
        {
            if (!Directory.Exists(root)) continue;
            foreach (var f in Directory.GetFiles(root, "*.onnx", SearchOption.AllDirectories))
            {
                scanned++;
                if (ClampIr(f)) fixedCount++;
            }
        }
        return (fixedCount, scanned);
    }

    // ---------- ⑥ 清理临时文件 ----------

    public static object CleanWork()
    {
        long files = 0, bytes = 0;
        try
        {
            foreach (var d in new[] { WorkRoot, Path.Combine(Paths.OutputDir, ".tmp") })
            {
                if (!Directory.Exists(d)) continue;
                foreach (var f in Directory.EnumerateFiles(d, "*", SearchOption.AllDirectories))
                {
                    try { bytes += new FileInfo(f).Length; files++; } catch { /* 忽略 */ }
                }
                try { Directory.Delete(d, recursive: true); } catch (Exception ex) { Log.Write($"清理 {d} 失败: {ex.Message}"); }
            }
        }
        catch (Exception ex)
        {
            Log.Write("CleanWork 失败: " + ex.Message);
        }
        var text = $"已清理 {files} 个临时文件，释放 " +
                   (bytes >= 1024 * 1024 ? $"{bytes / 1024.0 / 1024.0:F1} MB" : $"{bytes / 1024} KB");
        Log.Write("cleanwork: " + text);
        return new { type = "cleaned", files, bytes, text };
    }
}
