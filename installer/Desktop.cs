using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32;

namespace TingYuSetup {
    internal static class Desktop {
        const string Uninstall = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\TingYu";
        internal static readonly string Cache = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "TingYuSetup", Machine.Version);
        internal static string Log { get { return Path.Combine(Path.GetDirectoryName(Cache), "setup.log"); } }
        internal static string Exe { get { return Path.Combine(Machine.Root, @"runtime\pythonw.exe"); } }
        internal static string Arguments { get { return "-I -B " + Machine.Quote(Path.Combine(Machine.Root, "app.py")); } }

        static void Shortcut(Environment.SpecialFolder folder, string suffix, bool tray, bool create) {
            string file = Path.Combine(Environment.GetFolderPath(folder), "听屿" + suffix + ".lnk");
            if (!create && !File.Exists(file)) return;
            var t = Type.GetTypeFromProgID("WScript.Shell", true);
            dynamic shell = Activator.CreateInstance(t);
            dynamic link = shell.CreateShortcut(file);
            try {
                if (File.Exists(file) && !String.Equals((string)link.TargetPath, Exe, StringComparison.OrdinalIgnoreCase))
                    return; // Leave unrelated shortcuts with the same label alone.
                if (!create) { File.Delete(file); return; }
                link.TargetPath = Exe;
                link.Arguments = Arguments + (tray ? " --tray" : "");
                link.IconLocation = Path.Combine(Machine.Root, "tingyu.ico") + ",0";
                link.Description = "听屿 · 本地语音输入";
                link.WorkingDirectory = Machine.Root;
                link.Save();
            } finally {
                Marshal.FinalReleaseComObject(link);
                Marshal.FinalReleaseComObject(shell);
            }
        }

        internal static void Register(bool remove, bool desktop) {
            if (!remove) {
                using (var key = Registry.CurrentUser.CreateSubKey(Uninstall)) {
                    key.SetValue("DisplayName", "听屿 TingYu");
                    key.SetValue("DisplayVersion", Machine.Version);
                    key.SetValue("Publisher", "g28757");
                    key.SetValue("DisplayIcon", Path.Combine(Machine.Root, "tingyu.ico"));
                    key.SetValue("InstallLocation", Machine.Root);
                    key.SetValue("URLInfoAbout", "https://github.com/g28757/TingYu");
                    key.SetValue("UninstallString", Machine.Quote(Path.Combine(Machine.Root, "TingYuSetup.exe")) + " --uninstall");
                    key.SetValue("EstimatedSize", 5412400, RegistryValueKind.DWord);
                    key.SetValue("NoModify", 1, RegistryValueKind.DWord);
                    key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
                }
            } else Registry.CurrentUser.DeleteSubKey(Uninstall, false);
            Shortcut(Environment.SpecialFolder.Programs, "", false, !remove);
            Shortcut(Environment.SpecialFolder.Startup, " - UI", true, !remove);
            Shortcut(Environment.SpecialFolder.DesktopDirectory, "", false, !remove && desktop);
        }

        internal static void Launch() {
            Process.Start(new ProcessStartInfo(Exe, Arguments) {
                UseShellExecute = false, WorkingDirectory = Machine.Root, CreateNoWindow = true
            });
        }

        internal static void Space(string folder, string program) {
            string a = Path.GetPathRoot(folder), b = Path.GetPathRoot(program);
            long used = 0;
            string existing = Path.Combine(folder, "stage", "models");
            if (Directory.Exists(existing)) {
                var options = new System.Collections.Generic.Stack<string>();
                options.Push(existing);
                while (options.Count > 0) {
                    string path = options.Pop();
                    Machine.CheckLink(path);
                    foreach (string f in Directory.EnumerateFiles(path)) used += new FileInfo(f).Length;
                    foreach (string sub in Directory.EnumerateDirectories(path)) options.Push(sub);
                }
            }
            long temp = 7500000000L - Math.Min(used, 4800000000L), installed = 6500000000L;
            if (String.Equals(a,b,StringComparison.OrdinalIgnoreCase)) { temp += installed; installed = 0; }
            if (new DriveInfo(a).AvailableFreeSpace < temp || new DriveInfo(b).AvailableFreeSpace < installed)
                throw new IOException("磁盘可用空间不足。首次安装请预留 14 GB，完成后会清理下载缓存。");
        }

        internal static void BeginCache(string folder) {
            string stamp = Path.Combine(folder, "cache.id");
            string abort = Path.Combine(folder, "cancel");
            Directory.CreateDirectory(folder);
            Machine.CheckLink(folder);
            if (!File.Exists(stamp)) {
                if (Directory.GetFileSystemEntries(folder).Length > 0)
                    throw new IOException("安装缓存文件夹中存在其他文件，请检查后重试。");
                File.WriteAllText(stamp, Machine.Version, Encoding.ASCII);
            }
            if (File.ReadAllText(stamp) != Machine.Version) throw new IOException("安装缓存版本不匹配。");
            File.Delete(abort);
        }

        internal static void Acquire(string folder, bool official, Action<string> progress) {
            string abort = Path.Combine(folder, "cancel");
            if (File.Exists(abort)) throw new OperationCanceledException();
            string temp = Path.Combine(folder, "session-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(temp);
            try {
                using (var zip = new ZipArchive(Machine.Resource("bundle"), ZipArchiveMode.Read)) {
                    foreach (var entry in zip.Entries) {
                        string path = Machine.Below(temp, entry.FullName);
                        Directory.CreateDirectory(Path.GetDirectoryName(path));
                        entry.ExtractToFile(path);
                    }
                }
                string python = Path.Combine(temp, @"boot\python.exe");
                string err = null;
                bool done = false;
                var psi = new ProcessStartInfo(python, "-I -B -X utf8 " + Machine.Quote(Path.Combine(temp, "payload.py"))
                    + " " + Machine.Quote(folder) + (official ? " origin" : " auto")) {
                    UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = temp,
                    RedirectStandardOutput = true, RedirectStandardError = true,
                    StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8
                };
                using (var p = new Process { StartInfo = psi }) {
                    p.OutputDataReceived += delegate(object s, DataReceivedEventArgs e) {
                        if (String.IsNullOrEmpty(e.Data)) return;
                        if (e.Data.StartsWith("ERROR\t")) err = e.Data.Substring(6);
                        else if (e.Data == "READY") done = true;
                        else if (progress != null) progress(e.Data);
                    };
                    p.Start();
                    p.BeginOutputReadLine();
                    var diagnostics = p.StandardError.ReadToEnd();
                    p.WaitForExit();
                    if (p.ExitCode == 2 || File.Exists(abort)) throw new OperationCanceledException();
                    if (p.ExitCode != 0 || !done) {
                        File.WriteAllText(Path.Combine(Path.GetDirectoryName(folder), "setup.log"), diagnostics, Encoding.UTF8);
                        throw new IOException(err ?? "下载或运行库检测失败。请检查网络和可用空间。");
                    }
                }
            } finally {
                try { Machine.CleanTree(temp); } catch (IOException) { }
            }
        }

        internal static void ClearCache() {
            string marker = Path.Combine(Cache, "cache.id");
            if (!File.Exists(marker) || File.ReadAllText(marker) != Machine.Version) return;
            Machine.CheckLink(Cache);
            foreach (string known in new [] { "stage", "tools", "wheels" })
                Machine.CleanTree(Path.Combine(Cache, known));
            File.Delete(Path.Combine(Cache, "cancel"));
            File.Delete(marker);
            if (Directory.GetFileSystemEntries(Cache).Length == 0) Directory.Delete(Cache, false);
        }

        internal static void Elevate(bool remove) {
            string args = remove ? "--remove " + Machine.Sid :
                "--apply " + Machine.Sid + " " + Machine.Quote(Path.Combine(Cache,"stage"));
            var psi = new ProcessStartInfo(Machine.Current, args) {
                WorkingDirectory = Environment.SystemDirectory, Verb = "runas", UseShellExecute = true
            };
            try {
                using (var elevated = Process.Start(psi)) {
                    elevated.WaitForExit();
                    if (elevated.ExitCode != 0) throw new IOException("Windows 未能完成操作，请检查上一步的提示。");
                }
            } catch (Win32Exception e) {
                if (e.NativeErrorCode == 1223) throw new OperationCanceledException();
                throw;
            }
        }
    }
}
