// ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
using System; using System.Reflection; using System.Linq;
class P {
    static void Main() {
        // 检查 CPU 包托管程序集是否含 OrtCUDAProviderOptions
        var cpuManaged = @"D:\dotnet\.nuget-packages\microsoft.ml.onnxruntime\1.30.0\lib\netstandard2.1\Microsoft.ML.OnnxRuntime.dll";
        if (!System.IO.File.Exists(cpuManaged)) {
            // 试其他子目录
            foreach (var d in System.IO.Directory.GetDirectories(@"D:\dotnet\.nuget-packages\microsoft.ml.onnxruntime\1.30.0\lib"))
                foreach (var f in System.IO.Directory.GetFiles(d,"Microsoft.ML.OnnxRuntime.dll"))
                    cpuManaged=f;
        }
        Console.WriteLine("CPU 托管:", cpuManaged);
        var asm = Assembly.LoadFrom(cpuManaged);
        var t = asm.GetType("Microsoft.ML.OnnxRuntime.OrtCUDAProviderOptions");
        Console.WriteLine("含 OrtCUDAProviderOptions ?", t!=null);
        // 该类型的 Append 方法
        if (t!=null)
            foreach (var m in typeof(Microsoft.ML.OnnxRuntime.SessionOptions).GetMethods().Where(m=>m.Name.Contains("CUDA")))
                Console.WriteLine("  SessionOptions."+m.Name);
    }
}
