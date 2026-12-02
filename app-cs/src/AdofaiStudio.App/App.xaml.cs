// ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
using System.Reflection;
using System.Threading;
using System.Windows;
using System.Windows.Threading;

namespace AdofaiStudio;

public partial class App : Application
{
    private const string MutexName = @"Local\AdofaiStudio.SingleInstance";

    private Mutex? _instance;

    protected override void OnStartup(StartupEventArgs e)
    {
        // 单实例：对应 Electron 的 requestSingleInstanceLock()。
        // 已有实例时不弹第二个窗口，直接退出（避免两个壳同时抢 8766 端口）。
        // ⚠ 2026-10-30：`ADOFAI_SHELL_MULTI=1` 时跳过这把锁 —— **只给开发自检用**
        //   （要在一个实例正开着的情况下，用另一棵工程树 + 另一套端口起一个验证实例，
        //   否则任何真机验证都只能请主人先关窗）。分发包里没人设这个变量，行为不变。
        if (Environment.GetEnvironmentVariable("ADOFAI_SHELL_MULTI") == "1")
        {
            Log.Write("ADOFAI_SHELL_MULTI=1：跳过单实例锁（开发自检）");
        }
        else
        {
            _instance = new Mutex(initiallyOwned: true, MutexName, out var isFirst);
            if (!isFirst)
            {
                Log.Write("检测到已有实例在运行，本次启动退出（单实例锁）");
                Shutdown(0);
                return;
            }
        }

        // 错误直显 —— 宁可弹框也不许静默闪退。
        DispatcherUnhandledException += OnDispatcherUnhandled;
        AppDomain.CurrentDomain.UnhandledException += (_, args) =>
            Log.Write("【严重】未捕获异常: " + args.ExceptionObject);
        TaskScheduler.UnobservedTaskException += (_, args) =>
        {
            Log.Write("【后台】未观察异常: " + args.Exception);
            args.SetObserved();
        };

        var ver = Assembly.GetExecutingAssembly().GetName().Version?.ToString() ?? "?";
        Log.Write("============ 启动 ADOFAI Studio (C# 壳) v" + ver + " ============");
        Log.Write("日志文件: " + Log.File);

        base.OnStartup(e);
    }

    private void OnDispatcherUnhandled(object? sender, DispatcherUnhandledExceptionEventArgs e)
    {
        Log.Write("【UI 异常】" + e.Exception);
        MessageBox.Show(
            "界面线程出了个错，已经记进日志了：\n\n" + e.Exception.Message +
            "\n\n日志：" + Log.File,
            "ADOFAI Studio", MessageBoxButton.OK, MessageBoxImage.Error);
        e.Handled = true; // 不闪退
    }

    protected override void OnExit(ExitEventArgs e)
    {
        Log.Write("============ 退出 ============");
        try
        {
            _instance?.ReleaseMutex();
            _instance?.Dispose();
        }
        catch
        {
            // 忽略：进程都要走了
        }
        base.OnExit(e);
    }
}
