using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Security.Principal;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Microsoft.Win32;

[assembly: AssemblyTitle("听屿 TingYu 安装程序")]
[assembly: AssemblyDescription("TingYu Windows x64 Setup")]
[assembly: AssemblyCompany("g28757")]
[assembly: AssemblyProduct("听屿 TingYu")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.0.0")]

namespace TingYuSetup {
    internal sealed class Wizard {
        internal readonly Window View;
        readonly TextBlock heading, section, description, info, badge, notes, footnote;
        readonly Button next, back;
        readonly CheckBox shortcut, origin;
        readonly StackPanel options;
        readonly ProgressBar meter;
        readonly bool remove;
        bool busy, canStop, cancelled, complete, launch;
        long lastBytes;
        readonly Stopwatch elapsed = new Stopwatch();

        T Part<T>(string name) where T:FrameworkElement { return (T)View.FindName(name); }
        internal Wizard(bool uninstall, bool dark) {
            remove = uninstall;
            using (var s = Machine.Resource("window")) View = (Window)XamlReader.Load(s);
            if (dark) {
                string[] keys = {"Page","Ink","Secondary","Card","Border","Accent","OnAccent","Tint","Highlight"};
                string[] colors = {"#1C2028","#F4F7FF","#B9C6D8","#262D38","#414B5C","#83C5FC","#0E2039","#203754","#17414A"};
                for (int i=0; i<keys.Length; ++i)
                    View.Resources[keys[i]] = new SolidColorBrush((Color)ColorConverter.ConvertFromString(colors[i]));
            }
            Part<Grid>("Hero").Background = new LinearGradientBrush(
                ((SolidColorBrush)View.Resources["Tint"]).Color,
                ((SolidColorBrush)View.Resources["Page"]).Color, 35);
            using (var icon = Machine.Resource("icon")) {
                var decoder = BitmapDecoder.Create(icon, BitmapCreateOptions.PreservePixelFormat, BitmapCacheOption.OnLoad);
                BitmapFrame image = decoder.Frames[0];
                foreach (var frame in decoder.Frames) if (frame.PixelWidth > image.PixelWidth) image = frame;
                View.Icon = image;
                Part<Image>("Mark").Source = image;
            }
            var wave = Part<StackPanel>("Wave");
            int[] bars = {7,12,21,11,33,51,27,15,37,65,43,25,14,36,19,12,8};
            for (int i=0; i<bars.Length; ++i) {
                var bar = new Border { Width=4, Height=bars[i], CornerRadius=new CornerRadius(2),
                    Margin=new Thickness(2,0,2,0), VerticalAlignment=VerticalAlignment.Center,
                    Opacity=0.32 + 0.6*Math.Sin(Math.PI*i/(bars.Length-1)) };
                bar.SetResourceReference(Border.BackgroundProperty, "Accent");
                wave.Children.Add(bar);
            }
            heading = Part<TextBlock>("Heading"); section = Part<TextBlock>("Section");
            description = Part<TextBlock>("Description"); info = Part<TextBlock>("Info");
            badge = Part<TextBlock>("Badge"); notes = Part<TextBlock>("Notes"); footnote = Part<TextBlock>("Footnote");
            next = Part<Button>("Next"); back = Part<Button>("Back");
            shortcut = Part<CheckBox>("Shortcut"); origin = Part<CheckBox>("Origin");
            options = Part<StackPanel>("Options"); meter = Part<ProgressBar>("Meter");
            info.Text = Machine.Root;
            badge.Text = "v" + Machine.Version;
            notes.Text = "开机时服务会加载模型。按住 Ctrl + Win 才开启麦克风。\n默认在本机保留最多 10 GB 录音，可在设置里关闭。";
            if (remove) {
                View.Title = "卸载听屿";
                heading.Text = "卸载听屿";
                description.Text = "将移除语音识别服务、应用、模型和快捷方式。请先从系统托盘退出听屿。";
                section.Text = "保留个人数据";
                info.Text = "个人设置、听写记录、录音和声纹会保留在 %LOCALAPPDATA%\\TingYu。";
                notes.Text = "重新安装后，仍可用当前 Windows 账户访问这些数据。";
                options.Visibility = Visibility.Collapsed;
                footnote.Text = "移除服务需要管理员授权";
                next.Content = "确认卸载";
                next.IsDefault = false;
                back.IsDefault = true;
            }
            back.Click += delegate { if (busy) Stop(); else View.Close(); };
            next.Click += async delegate {
                if (busy) return;
                if (complete) {
                    if (launch) {
                        try { Desktop.Launch(); }
                        catch (Exception error) { MessageBox.Show(View, error.Message, "听屿"); return; }
                    }
                    View.Close();
                } else await Run();
            };
            View.Closing += (sender,e) => {
                if (busy) { e.Cancel = true; Stop(); }
            };
        }

        void Stop() {
            if (!canStop || cancelled) return;
            cancelled = true;
            back.IsEnabled = false;
            heading.Text = "正在暂停";
            description.Text = "已下载的分片会保留。等待正在进行的操作结束。";
            try {
                Directory.CreateDirectory(Desktop.Cache);
                File.WriteAllText(Path.Combine(Desktop.Cache,"cancel"), "");
            } catch (IOException) { }
        }

        void Status(string title, string text) {
            heading.Text = title;
            description.Text = text;
            meter.IsIndeterminate = true;
            section.Text = remove ? "移除程序" : "安装进度";
            info.Text = Machine.Root;
            badge.Text = "";
        }

        void Receive(string line) {
            View.Dispatcher.BeginInvoke(new Action(() => {
                if (cancelled || !canStop) return;
                string[] p = line.Split('\t');
                if (p.Length == 3 && p[0] == "STATUS") Status(p[1], p[2]);
                if (p.Length != 4 || p[0] != "PROGRESS") return;
                long done = Int64.Parse(p[1]), total = Int64.Parse(p[2]);
                meter.IsIndeterminate = false;
                meter.Value = 100.0 * done / total;
                heading.Text = "正在准备听屿";
                description.Text = "请保持网络连接。已完成的文件会保留，暂停后可继续安装。";
                section.Text = String.Format("已准备 {0:0.00} / {1:0.00} GB", done/1e9, total/1e9);
                badge.Text = String.Format("{0:0.0}%", meter.Value);
                info.Text = p[3];
                if (elapsed.ElapsedMilliseconds >= 1500) {
                    double mb = Math.Max(0, done-lastBytes) / 1e6 / elapsed.Elapsed.TotalSeconds;
                    footnote.Text = mb > 0.001 ? String.Format("处理速度   {0:0.0} MB/s", mb) : "正在等待网络";
                    lastBytes = done;
                    elapsed.Restart();
                }
            }));
        }

        async Task Run() {
            bool desktop = shortcut.IsChecked == true, official = origin.IsChecked == true;
            busy = true; cancelled = false; canStop = false;
            next.IsEnabled = false; back.IsEnabled = false; options.Visibility = Visibility.Collapsed;
            next.Content = remove ? "正在卸载" : "正在安装";
            meter.Visibility = Visibility.Visible;
            notes.Text = remove ? "保留当前 Windows 账户的个人档案。" :
                "来源为 PyPI 与 Hugging Face。可从清华镜像和 HF Mirror 下载。\n文件写入安装目录前会进行 SHA-256 校验。";
            Status("正在检查系统", "确认安装目录、磁盘空间和已有服务。");
            try {
                Machine.CheckOwner(Machine.Sid, remove);
                Machine.CheckClient();
                if (!remove) {
                    await Task.Run(() => Desktop.Space(Desktop.Cache,Machine.Root));
                    Desktop.BeginCache(Desktop.Cache);
                    back.Content = "暂停";
                    back.IsEnabled = true;
                    canStop = true;
                    footnote.Text = "正在连接下载源";
                    lastBytes = 0; elapsed.Restart();
                    await Task.Run(() => Desktop.Acquire(Desktop.Cache,official,Receive));
                    canStop = false;
                    if (cancelled) throw new OperationCanceledException();
                }
                back.IsEnabled = false;
                footnote.Text = "请等待操作完成";
                if (remove) Status("正在移除听屿", "请在 Windows 提示中授权卸载。");
                else Status("正在安装听屿", "请在 Windows 提示中授权。安装器将校验文件并注册开机服务。");
                if (remove && Machine.Elevated)
                    await Task.Run(() => Machine.Manage(new [] { "--remove", Machine.Sid }));
                else await Task.Run(() => Desktop.Elevate(remove));
                Desktop.Register(remove,desktop);
                Status("正在清理安装文件", "正在释放临时下载占用的空间。");
                string extra = "";
                try { await Task.Run(() => Desktop.ClearCache()); }
                catch (Exception) { extra = "\n剩余缓存位于 %LOCALAPPDATA%\\TingYuSetup。"; }
                complete = true; launch = !remove;
                heading.Text = remove ? "已卸载听屿" : "听屿已安装";
                description.Text = remove ? "个人数据已保留。少量使用中的文件会在重启后移除。" :
                    "首次加载模型可能需要几分钟。在听写台看到引擎就绪后即可使用。";
                section.Text = remove ? "已移除服务和快捷方式" : "第一次听写";
                info.Text = remove ? "%LOCALAPPDATA%\\TingYu" :
                    "在文本框里按住 Ctrl + Win，等绿色声波亮起后说话。松开结束。";
                notes.Text = (remove ? "重新安装后可以继续使用原来的个人档案。" :
                              "安装后的语音识别和个人学习都在本机完成。") + extra;
                footnote.Text = "TingYu   " + Machine.Version;
                next.Content = remove ? "完成" : "打开听屿";
                back.Content = "关闭"; back.Visibility = remove ? Visibility.Collapsed : Visibility.Visible;
                next.IsDefault = true;
            } catch (Exception e) {
                bool pause = e is OperationCanceledException || cancelled;
                heading.Text = pause ? (remove ? "已取消卸载" : "安装已暂停") : (remove ? "卸载未完成" : "安装未完成");
                description.Text = pause ? (remove ? "可重新确认卸载。" : "再次开始安装时，已验证的文件会自动复用。") : e.Message;
                bool conflict = e is InvalidOperationException;
                section.Text = remove || conflict ? "安装目录" : "安装缓存";
                info.Text = remove || conflict ? Machine.Root : Desktop.Cache;
                notes.Text = conflict ? "保留原来的安装和个人数据。请使用原安装方式管理该版本。" :
                    remove ? "请先退出托盘中的听屿。" :
                    "如果网络连接不稳定，可以切换下载源后重试。\n退出安装器也会保留已下载的文件。";
                if (!remove && !conflict) options.Visibility = Visibility.Visible;
                footnote.Text = "听屿   " + Machine.Version;
                next.Content = pause && !remove ? "继续安装" : "重试";
                back.Content = "关闭";
            } finally {
                busy = false; canStop = false;
                back.IsEnabled = true; next.IsEnabled = true;
                meter.Visibility = Visibility.Collapsed; badge.Text = "";
            }
        }
    }

    internal static class Program {
        [STAThread]
        static int Main(string[] args) {
            try {
                Environment.CurrentDirectory = Environment.SystemDirectory;
                if (args.Length > 0 && (args[0] == "--apply" || args[0] == "--remove")) {
                    Machine.Manage(args);
                    return 0;
                }
                if (Environment.OSVersion.Version.Build < 22000)
                    throw new PlatformNotSupportedException("听屿需要 Windows 11 x64 或更高版本。");
                bool remove = args.Length == 1 && args[0] == "--uninstall";
                if (Machine.Elevated && !remove)
                    throw new InvalidOperationException("请使用普通账户双击运行。注册或移除服务时会自动请求管理员授权。");
                using (var guard = new Mutex(false, @"Local\TingYu-Setup-" + Machine.Sid)) {
                    bool owned;
                    try { owned = guard.WaitOne(0); } catch (AbandonedMutexException) { owned = true; }
                    if (!owned) throw new InvalidOperationException("听屿安装程序已经打开。");
                    bool dark = (int)Registry.GetValue(@"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                                                      "AppsUseLightTheme", 1) == 0;
                    var app = new Application();
                    var wizard = new Wizard(remove, dark);
                    int result = app.Run(wizard.View);
                    guard.ReleaseMutex();
                    return result;
                }
            } catch (Exception error) {
                MessageBox.Show(error.Message, "听屿 · TingYu", MessageBoxButton.OK, MessageBoxImage.Warning);
                return 1;
            }
        }
    }
}
