// ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
using System.Diagnostics;
using Microsoft.ML.OnnxRuntime;
using Microsoft.ML.OnnxRuntime.Tensors;

namespace AdofaiStudio.BsrInference;

/// <summary>
/// MuScriptor 转谱 ONNX 推理会话（C# 版，替代 Python mus_env 的 onnxruntime）。
///
/// 模型三件套（models/muscriptor/&lt;size&gt;/muscriptor_&lt;size&gt;_*.onnx，均为 IR=8）：
///   conditioner  IN  mel_power [1,T,512] f32, inst_idx [1] i64, ds_idx [1] i64
///                OUT mel_proj [1,T,dim], inst_emb [1,1,dim], ds_emb [1,1,dim]
///   prefill      IN  tokens [1,S] i64, cond [1,503,dim] f32, cache [2,L,1,2600,H,Dh] f32
///                OUT logits [1,S,card], cache_out [同 cache]
///   decode       IN  token [1,1] i64, cache [2,L,1,2600,H,Dh] f32, pos [1] i64
///                OUT logits [1,1,card], cache_out [同 cache]
///
/// 🔴 KV cache 极大（small=447MB / medium=511MB / large=1.53GB），**绝不跨进程传递**：
///    本类在进程内持有 cache 并把整块 chunk 的自回归循环跑完，Python 侧只收 token 序列。
///    这等价于 Python _generate_chunk 的语义（含 prompt/prelude-forcing 回放与 argmax 停止）。
///
/// 🔴 通道顺序严格对齐 muscriptor：consolidated cond 拼接序 = [mel_proj, ds_emb, inst_emb]，
///    由 Python 侧（build_conditions）负责拼好再喂进来——本类只做纯推理，不重排。
///
/// 🔴 2026-11-27 CUDA 新路径（显存常驻 cache，IOBinding 双缓冲）：
///    旧 CUDA 路径把 cache 放在主机内存，每步 decode 都要
///      H2D 一份 cache + D2H 一份 cache（medium 各 487MB）
///    ⇒ 2026-10-20 实测「10 秒音频 2m39s 未完成」，而同一段 CPU 只要 30s，于是转谱一直被
///      迫走处理器。现在用 OrtIoBinding 把 cache 输入/输出都绑到显存里的两块常驻 buffer
///      （A/B 双缓冲，每步交换指针），只在 prefill 前把「全零 cache」传一次上卡、
///      每步只回读 logits（1395 个 float）。任何一步抛异常都会**自动退回主机路径**，
///      不会让整条转谱失败。
/// </summary>
public sealed class MuscriptorSession : IDisposable
{
    private InferenceSession _cond = null!;
    private InferenceSession _pre = null!;
    private InferenceSession _dec = null!;
    private readonly string _modelDir;
    private long[] _cacheShape = Array.Empty<long>();
    private int[] _cacheDims = Array.Empty<int>();
    private int _cacheLen;
    private long _cacheBytes;
    /// <summary>主机侧 cache：CPU 路径的工作区，或 CUDA 路径下 prefill 用的「全零输入」。</summary>
    private float[]? _cacheBuf;
    private int _melBins;
    private int _dim;
    private int _condLen;
    private int _card;
    private readonly string _size;
    /// <summary>建 session 时是否真的上了 CUDA（可能比入参降级）。</summary>
    private bool _sessCuda;

    // ---- 显存常驻 cache（仅 CUDA 且 IOBinding 就绪时启用）----
    private readonly RunOptions _runOpts = new();
    private OrtAllocator? _devAlloc;
    private OrtMemoryAllocation? _devA;
    private OrtMemoryAllocation? _devB;
    private OrtIoBinding? _preBind;
    private OrtIoBinding? _decBind;
    private OrtValue? _zeroCache;          // prefill 的 cache 输入（主机全零，每次 chunk 只上传一次）
    private bool _devCache;
    /// <summary>READY 行里回显的模式，便于远端凭日志判定走的是哪条路。</summary>
    public string DevCacheNote { get; private set; } = "devcache=off";

    public MuscriptorSession(string modelDir, string size, bool useCuda = false)
    {
        _size = size;
        _modelDir = modelDir;

        // 🔴 关键纪律：**绝不允许「CUDA 建 session + cache 留在主机」**这种组合存在。
        //    那是 2026-10-20 实测「10 秒音频 2m39s」的病根（每步 H2D+D2H 各一整块 cache），
        //    比纯 CPU（384ms/步）还慢好几倍。所以显存 cache 但凡没就绪，就整段退回 CPU。
        bool wantCuda = useCuda;
        if (wantCuda)
        {
            try
            {
                BuildSessions(modelDir, size, cuda: true);
            }
            catch (Exception e)
            {
                Diag($"CUDA 会话建不起来，整体回 CPU：{e.GetType().Name}: {e.Message}");
                DevCacheNote = $"cuda->CPU({e.GetType().Name})";
                DisposeSessions();
                wantCuda = false;
            }
        }
        if (!wantCuda) BuildSessions(modelDir, size, cuda: false);

        // ⚠️ cache 形状/长度必须在 session 建好之后才能读到，显存 buffer 也才能按真实长度分配。
        ReadMeta();

        if (wantCuda && !TrySetupDevCache())
        {
            // 显存 buffer / IoBinding 没备好 ⇒ 整组重建为 CPU，绝不走「CUDA+主机 cache」
            DevCacheNote = "cuda->CPU(devcache)";
            DisposeSessions();
            BuildSessions(modelDir, size, cuda: false);
            ReadMeta();
        }
    }

    /// <summary>从会话元数据读形状（重建会话后需重读，值应完全一致）。</summary>
    private void ReadMeta()
    {
        var shape = _pre.InputMetadata["cache"].Dimensions.Select(x => (long)x).ToArray();
        if (shape.Any(x => x <= 0))
            throw new InvalidOperationException(
                $"cache 输入含动态维 [{string.Join(",", shape)}]，无法预分配 buffer");
        _cacheShape = shape;
        _cacheDims = shape.Select(x => (int)x).ToArray();
        _cacheLen = _cacheDims.Aggregate(1, (a, b) => checked(a * b));
        _cacheBytes = (long)_cacheLen * sizeof(float);

        _melBins = _cond.InputMetadata["mel_power"].Dimensions[^1];
        _condLen = _pre.InputMetadata["cond"].Dimensions[1];
        _dim = _pre.InputMetadata["cond"].Dimensions[2];
        _card = _dec.OutputMetadata["logits"].Dimensions[^1];
    }

    /// <summary>建三个会话（可重复调用：先试 CUDA，失败再整组重建为 CPU）。</summary>
    private void BuildSessions(string modelDir, string size, bool cuda)
    {
        var so = new SessionOptions();
        so.GraphOptimizationLevel = GraphOptimizationLevel.ORT_ENABLE_ALL;
        so.ExecutionMode = ExecutionMode.ORT_SEQUENTIAL;
        so.LogSeverityLevel = OrtLoggingLevel.ORT_LOGGING_LEVEL_ERROR;
        if (cuda)
        {
            // 🔴 与 OnsetNet/BSR 的 7000MiB 硬封不同：转谱要额外圈两块 cache（medium 各 487MB），
            //    7000MiB 在 8GB 卡上超过实际空闲（约 6.2GB）⇒ arena 会挤压到共享内存里狂抖，
            //    实测光是建三个 session 就要 400~600s。这里改为「按需扩展、要多少给多少」。
            var cudaOpts = new OrtCUDAProviderOptions();
            var copts = new Dictionary<string, string>
            {
                ["device_id"] = "0",
                ["arena_extend_strategy"] = "kSameAsRequested",
#if !ORT_CUDA_NO_TF32_KEY
                // 关掉 TF32：开了会把 float32 矩阵乘降成 19 位尾数，输出与 CPU 不再逐位相同。
                // 但 ORT 1.16.3（cuda118 档）不认识这个键 ⇒ 传了直接建会话失败，故按档去掉。
                ["use_tf32"] = "0",
#endif
            };
            cudaOpts.UpdateOptions(copts);
            so.AppendExecutionProvider_CUDA(cudaOpts);
        }

        string P(string k) => Path.Combine(modelDir, $"muscriptor_{size}_{k}.onnx");
        var sw = Stopwatch.StartNew();
        try
        {
            _cond = new InferenceSession(P("conditioner"), so);
            long tCond = sw.ElapsedMilliseconds;
            _pre = new InferenceSession(P("prefill"), so);
            long tPre = sw.ElapsedMilliseconds - tCond;
            _dec = new InferenceSession(P("decode"), so);
            long tDec = sw.ElapsedMilliseconds - tCond - tPre;
            Diag($"session 构建({(cuda ? "CUDA" : "CPU")}): conditioner={tCond}ms prefill={tPre}ms decode={tDec}ms");
            _sessCuda = cuda;
        }
        finally
        {
            so.Dispose();
        }
    }

    private void DisposeSessions()
    {
        try { _dec?.Dispose(); } catch { /* 忽略 */ }
        try { _pre?.Dispose(); } catch { /* 忽略 */ }
        try { _cond?.Dispose(); } catch { /* 忽略 */ }
        _dec = _pre = _cond = null!;
    }

    private static void Diag(string s)
    {
        var on = Environment.GetEnvironmentVariable("ADOFAI_MUS_DIAG");
        if (on == "1" || on == "true") Console.Error.WriteLine("[mus] " + s);
    }

    /// <summary>
    /// 准备显存常驻 cache：两块设备 buffer（A/B 双缓冲）+ 两个 session 的 IoBinding
    /// + prefill 用的主机全零 cache。返回 false = 这条快路没就绪（调用方必须整段回 CPU）。
    /// </summary>
    private bool TrySetupDevCache()
    {
        var sw = Stopwatch.StartNew();
        try
        {
            var mem = new OrtMemoryInfo("Cuda", OrtAllocatorType.ArenaAllocator, 0, OrtMemType.Default);
            _devAlloc = new OrtAllocator(_dec, mem);
            _devA = _devAlloc.Allocate((uint)_cacheBytes);
            _devB = _devAlloc.Allocate((uint)_cacheBytes);
            long tAlloc = sw.ElapsedMilliseconds;

            _preBind = _pre.CreateIoBinding();
            _decBind = _dec.CreateIoBinding();

            // prefill 的初始 cache 必须是全零（与 Python `cache = np.zeros(...)` 一致）。
            // 这块主机数组在整个会话里**只读不写**：CUDA 路径下 cache 的演进全在显存里。
            _cacheBuf = new float[_cacheLen];
            _zeroCache = OrtValue.CreateTensorValueFromMemory(_cacheBuf, _cacheShape);

            _devCache = true;
            DevCacheNote = $"devcache=on(cacheMB={_cacheBytes / 1048576.0:F0}x2,alloc={tAlloc}ms)";
            Diag($"显存常驻 cache 就绪: 2x{_cacheBytes / 1048576.0:F1}MB, alloc={tAlloc}ms, "
                 + $"total={sw.ElapsedMilliseconds}ms");
            return true;
        }
        catch (Exception e)
        {
            DevCacheNote = $"devcache=off({e.GetType().Name})";
            Diag($"显存常驻 cache 失败: {e.GetType().Name}: {e.Message}");
            FreeDevCache();
            return false;
        }
    }

    private void FreeDevCache()
    {
        _devCache = false;
        try { _zeroCache?.Dispose(); } catch { /* 忽略 */ }
        _zeroCache = null;
        try { _preBind?.Dispose(); } catch { /* 忽略 */ }
        _preBind = null;
        try { _decBind?.Dispose(); } catch { /* 忽略 */ }
        _decBind = null;
        try { _devA?.Dispose(); } catch { /* 忽略 */ }
        _devA = null;
        try { _devB?.Dispose(); } catch { /* 忽略 */ }
        _devB = null;
        try { _devAlloc?.Dispose(); } catch { /* 忽略 */ }
        _devAlloc = null;
    }

    public string Describe()
    {
        string ep = _sessCuda ? (_devCache ? "CUDA" : "CUDA") : "CPU";
        string note = (_sessCuda || DevCacheNote.Contains("->CPU")) ? DevCacheNote : "";
        return $"size={_size} card={_card} condLen={_condLen} dim={_dim} melBins={_melBins} "
             + $"cache=[{string.Join(",", _cacheShape)}] cacheMB={_cacheLen * 4.0 / 1048576.0:F1} "
             + $"ep={ep} {note}".TrimEnd();
    }

    /// <summary>conditioner 前向：mel [T,512] 扁平 → proj [1,T,dim] 扁平 + 两个 emb。</summary>
    public float[] RunConditioner(float[] melFlat, int t, int instIdx, int dsIdx,
                                  out float[] instEmb, out float[] dsEmb)
    {
        if (melFlat.Length != t * _melBins)
            throw new ArgumentException($"mel 长度 {melFlat.Length} != T*melBins {t * _melBins}");

        using var res = _cond.Run(new[]
        {
            NamedOnnxValue.CreateFromTensor("mel_power",
                new DenseTensor<float>(melFlat, new[] { 1, t, _melBins })),
            NamedOnnxValue.CreateFromTensor("inst_idx",
                new DenseTensor<long>(new long[] { instIdx }, new[] { 1 })),
            NamedOnnxValue.CreateFromTensor("ds_idx",
                new DenseTensor<long>(new long[] { dsIdx }, new[] { 1 })),
        });
        instEmb = res[1].AsTensor<float>().ToArray();
        dsEmb = res[2].AsTensor<float>().ToArray();
        return res[0].AsTensor<float>().ToArray();
    }

    /// <summary>
    /// 单 chunk 自回归生成，语义逐行对齐 Python _generate_chunk：
    ///   seq = [startToken] + prompt → prefill → 每步 argmax → eos 停 → decode(token, cache, pos)
    /// 返回 prompt + 新生成（不含起始 token），因为调用方要把 prompt 也回放给 tracker。
    /// </summary>
    /// <param name="cond">[1,condLen,dim] 扁平，由 Python 侧拼好</param>
    /// <param name="prompt">prelude forcing 的 prompt token（首 chunk 为空）</param>
    /// <param name="startToken">序列起始 token（Python 的 card：small 1393 / medium,large 1395）</param>
    /// <param name="eosId">tokenizer 的 eos</param>
    /// <param name="maxNew">最多生成多少个 token（Python: MAX_GEN_LEN - len(seq) + 1）</param>
    public List<int> Generate(float[] cond, int[] prompt, int startToken, int eosId, int maxNew)
    {
        if (cond.Length != _condLen * _dim)
            throw new ArgumentException($"cond 长度 {cond.Length} != condLen*dim {_condLen * _dim}");

        if (_devCache)
        {
            try
            {
                return GenerateDev(cond, prompt, startToken, eosId, maxNew);
            }
            catch (Exception e)
            {
                // 显存路径用到一半炸了：**不许退回「CUDA + 主机 cache」**（那是更慢的组合），
                // 直接把三个会话整组重建为 CPU，再按主机路径跑完这个 chunk。
                Console.Error.WriteLine(
                    $"[mus] 显存 cache 路径失败，整组重建为 CPU 会话后继续：{e.GetType().Name}: "
                    + e.Message.Replace('\n', ' ').Replace('\r', ' '));
                FreeDevCache();
                DisposeSessions();
                BuildSessions(_modelDir, _size, cuda: false);
                DevCacheNote = "cuda->CPU(runtime)";
            }
        }
        return GenerateHost(cond, prompt, startToken, eosId, maxNew);
    }

    /// <summary>CPU / 回退路径：cache 在主机内存，每步整块进出（慢但稳）。</summary>
    private List<int> GenerateHost(float[] cond, int[] prompt, int startToken, int eosId, int maxNew)
    {
        var outTokens = new List<int>(prompt.Length + 64);
        outTokens.AddRange(prompt);

        int seqLen = 1 + prompt.Length;
        var seq = new long[seqLen];
        seq[0] = startToken;
        for (int i = 0; i < prompt.Length; i++) seq[i + 1] = prompt[i];

        // 每个 chunk 的 cache 都是全新零值（与 Python `cache = np.zeros(...)` 一致）。
        // 🔴 复用常驻 buffer + Array.Clear，绝不每步 new（213MiB/次的分配会把 GC 压垮：
        //    实测 ToArray 版本 40s 音频要 2m32s，基线 Python 只要 113s）。
        _cacheBuf ??= new float[_cacheLen];
        var cacheBuf = _cacheBuf;
        Array.Clear(cacheBuf);
        var cacheTensor = new DenseTensor<float>(cacheBuf, _cacheDims);

        float[] lastLogits;
        using (var r = _pre.Run(new[]
        {
            NamedOnnxValue.CreateFromTensor("tokens",
                new DenseTensor<long>(seq, new[] { 1, seqLen })),
            NamedOnnxValue.CreateFromTensor("cond",
                new DenseTensor<float>(cond, new[] { 1, _condLen, _dim })),
            NamedOnnxValue.CreateFromTensor("cache", cacheTensor),
        }))
        {
            lastLogits = TakeLastRow(r[0].AsTensor<float>());
            CopyInto(r[1].AsTensor<float>(), cacheBuf);
        }

        int pos = _condLen + seqLen;
        for (int step = 0; step < maxNew; step++)
        {
            int nxt = ArgMax(lastLogits);
            if (nxt == eosId) break;
            outTokens.Add(nxt);

            using var r = _dec.Run(DecodeInputs(nxt, cacheBuf, pos));
            lastLogits = TakeLastRow(r[0].AsTensor<float>());
            CopyInto(r[1].AsTensor<float>(), cacheBuf);
            pos++;
        }
        return outTokens;
    }

    /// <summary>
    /// CUDA 快路径：cache 输入/输出都绑到显存里的 A/B 两块常驻 buffer，每步只交换指针。
    /// 每步跨总线的只有 token[1] + pos[1]（上）与 logits[card]（下）。
    /// </summary>
    private List<int> GenerateDev(float[] cond, int[] prompt, int startToken, int eosId, int maxNew)
    {
        var outTokens = new List<int>(prompt.Length + 64);
        outTokens.AddRange(prompt);

        int seqLen = 1 + prompt.Length;
        var seq = new long[seqLen];
        seq[0] = startToken;
        for (int i = 0; i < prompt.Length; i++) seq[i + 1] = prompt[i];

        long[] seqShape = { 1L, seqLen };
        long[] condShape = { 1L, _condLen, _dim };
        long[] logitsPreShape = { 1L, seqLen, _card };
        long[] logitsDecShape = { 1L, 1L, _card };
        long[] tokShape = { 1L, 1L };
        long[] posShape = { 1L };

        var preLogits = new float[seqLen * _card];
        var decLogits = new float[_card];
        var tokBuf = new long[1];
        var posBuf = new long[1];

        float[] lastLogits;

        // ---- prefill：输入 cache = 主机全零；输出 cache_out 落到 nxt；logits 回主机 ----
        using (var tokVal = OrtValue.CreateTensorValueFromMemory(seq, seqShape))
        using (var condVal = OrtValue.CreateTensorValueFromMemory(cond, condShape))
        using (var preLogitsVal = OrtValue.CreateTensorValueFromMemory(preLogits, logitsPreShape))
        {
            var cur = _devA!;
            var nxt = _devB!;
            _preBind!.ClearBoundInputs();
            _preBind.ClearBoundOutputs();
            _preBind.BindInput("tokens", tokVal);
            _preBind.BindInput("cond", condVal);
            _preBind.BindInput("cache", _zeroCache!);
            _preBind.BindOutput("cache_out", TensorElementType.Float, _cacheShape, nxt);
            _preBind.BindOutput("logits", preLogitsVal);
            _preBind.SynchronizeBoundInputs();
            _pre.RunWithBinding(_runOpts, _preBind);
            _preBind.SynchronizeBoundOutputs();
            lastLogits = LastRowOf(preLogits, seqLen);

            // cache_out 已写进 nxt ⇒ 下一步的输入就是它
            (cur, nxt) = (nxt, cur);
            int pos = _condLen + seqLen;

            for (int step = 0; step < maxNew; step++)
            {
                int token = ArgMax(lastLogits);
                if (token == eosId) break;
                outTokens.Add(token);

                tokBuf[0] = token;
                posBuf[0] = pos;
                using var tokStep = OrtValue.CreateTensorValueFromMemory(tokBuf, tokShape);
                using var posStep = OrtValue.CreateTensorValueFromMemory(posBuf, posShape);
                using var logitsStep = OrtValue.CreateTensorValueFromMemory(decLogits, logitsDecShape);

                _decBind!.ClearBoundInputs();
                _decBind.ClearBoundOutputs();
                _decBind.BindInput("token", tokStep);
                _decBind.BindInput("cache", TensorElementType.Float, _cacheShape, cur);
                _decBind.BindInput("pos", posStep);
                _decBind.BindOutput("cache_out", TensorElementType.Float, _cacheShape, nxt);
                _decBind.BindOutput("logits", logitsStep);
                _decBind.SynchronizeBoundInputs();
                _dec.RunWithBinding(_runOpts, _decBind);
                _decBind.SynchronizeBoundOutputs();

                lastLogits = LastRowOf(decLogits, 1);
                (cur, nxt) = (nxt, cur);
                pos++;
            }
        }
        return outTokens;
    }

    /// <summary>把 ORT 输出张量拷进常驻 buffer（DenseTensor 零分配；非 Dense 才回退 ToArray）。</summary>
    private static void CopyInto(Tensor<float> src, float[] dst)
    {
        if (src is DenseTensor<float> dense)
        {
            var s = dense.Buffer.Span;
            if (s.Length != dst.Length)
                throw new InvalidOperationException(
                    $"cache 输出长度 {s.Length} != 预分配 {dst.Length}（模型与 size 不匹配）");
            s.CopyTo(dst.AsSpan());
            return;
        }
        var arr = src.ToArray();
        if (arr.Length != dst.Length)
            throw new InvalidOperationException(
                $"cache 输出长度 {arr.Length} != 预分配 {dst.Length}（模型与 size 不匹配）");
        Array.Copy(arr, dst, dst.Length);
    }

    private NamedOnnxValue[] DecodeInputs(int token, float[] cache, int pos) => new[]
    {
        NamedOnnxValue.CreateFromTensor("token",
            new DenseTensor<long>(new long[] { token }, new[] { 1, 1 })),
        NamedOnnxValue.CreateFromTensor("cache",
            new DenseTensor<float>(cache, _cacheDims)),
        NamedOnnxValue.CreateFromTensor("pos",
            new DenseTensor<long>(new long[] { pos }, new[] { 1 })),
    };

    /// <summary>取 [1,S,card] 的最后一个时间步 → [card]。</summary>
    private float[] TakeLastRow(Tensor<float> t)
    {
        int s = t.Dimensions[^2];
        var row = new float[_card];
        for (int k = 0; k < _card; k++) row[k] = t[0, s - 1, k];
        return row;
    }

    /// <summary>从主机扁平 buffer 取 [1,S,card] 的最后一行 → [card]。</summary>
    private float[] LastRowOf(float[] flat, int s)
    {
        var row = new float[_card];
        Array.Copy(flat, (long)(s - 1) * _card, row, 0, _card);
        return row;
    }

    /// <summary>
    /// 🔴 与 Python transcribe.py 的 `logits_last[1393:] = -np.inf` 同一口径，必须写明：
    ///    small 的 logits 就是 1393 维（切片为空，纯 no-op）；
    ///    medium/large 是 1395 维 —— 这一刀**真的屏蔽掉最后 2 个 token**。
    ///    漏掉它会让 medium/large 偶发吐出 1393/1394 号 token，与 Python 输出分岔。
    /// </summary>
    private const int VocabClamp = 1393;

    /// <summary>与 numpy argmax 一致：返回首个最大值索引（严格 &gt; 而非 &gt;=），仅在 [0,VocabClamp) 内取。</summary>
    private int ArgMax(float[] a)
    {
        int limit = Math.Min(VocabClamp, a.Length);
        int best = 0;
        float bv = a[0];
        for (int i = 1; i < limit; i++)
            if (a[i] > bv) { bv = a[i]; best = i; }
        return best;
    }

    public void Dispose()
    {
        FreeDevCache();
        _runOpts.Dispose();
        _dec.Dispose();
        _pre.Dispose();
        _cond.Dispose();
    }
}
