using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Principal;
using System.ServiceProcess;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using Microsoft.Win32;

namespace TingYuSetup {
    // The elevated process never imports or runs anything from the download cache.
    // It copies only files whose names AND digests were compiled into this executable.
    internal static class Machine {
        internal const string Service = "TingYuASR";
        internal const string Version = "1.0.0";
        internal const string Marker = "tingyu-install.id";
        internal static readonly string Root = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "TingYu");
        internal static string Current { get { return Assembly.GetExecutingAssembly().Location; } }
        internal static string Sid { get { return WindowsIdentity.GetCurrent().User.Value; } }
        internal static bool Elevated { get { return new WindowsPrincipal(WindowsIdentity.GetCurrent())
            .IsInRole(WindowsBuiltInRole.Administrator); } }
        internal static string Quote(string value) { return "\"" + value + "\""; }
        internal static Stream Resource(string name) {
            var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream(name);
            if (stream == null) throw new InvalidDataException("缺少安装资源 " + name);
            return stream;
        }

        internal static string Below(string root, string name) {
            string p = Path.GetFullPath(Path.Combine(root, name.Replace('/', '\\')));
            if (Path.IsPathRooted(name) || name.Contains(":") ||
                !p.StartsWith(Path.GetFullPath(root).TrimEnd('\\') + "\\", StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("安装文件路径异常。");
            return p;
        }

        internal static void CheckLink(string path) {
            if ((File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0)
                throw new IOException("请使用本机普通目录，不能通过链接安装。");
        }

        internal static void CopyVerified(string source, string target, Action<int> progress) {
            if (Directory.Exists(target) || File.Exists(target)) throw new IOException("安装暂存目录已存在。");
            Directory.CreateDirectory(target);
            CheckLink(target);
            CheckLink(source);
            byte[] buffer = new byte[1024 * 512];
            int n = 0;
            using (var manifest = new StreamReader(Resource("files"), Encoding.UTF8))
            using (var sha = SHA256.Create()) {
                string row;
                while ((row = manifest.ReadLine()) != null) {
                    string name = row.Substring(66);
                    string from = Below(source, name), to = Below(target, name);
                    for (string item = from; item != null && !item.Equals(source, StringComparison.OrdinalIgnoreCase);
                         item = Path.GetDirectoryName(item)) CheckLink(item);
                    Directory.CreateDirectory(Path.GetDirectoryName(to));
                    using (var input = new FileStream(from, FileMode.Open, FileAccess.Read, FileShare.Read))
                    using (var output = new FileStream(to, FileMode.CreateNew, FileAccess.Write, FileShare.None)) {
                        sha.Initialize();
                        int size;
                        while ((size = input.Read(buffer, 0, buffer.Length)) > 0) {
                            sha.TransformBlock(buffer, 0, size, null, 0);
                            output.Write(buffer, 0, size);
                        }
                        sha.TransformFinalBlock(buffer, 0, 0);
                        string hex = BitConverter.ToString(sha.Hash).Replace("-", "");
                        if (!hex.Equals(row.Substring(0, 64), StringComparison.OrdinalIgnoreCase))
                            throw new InvalidDataException("文件校验失败 " + name);
                    }
                    if (++n % 128 == 0 && progress != null) progress(n);
                }
            }
            if (n < 1 || !File.Exists(Path.Combine(target, "service.py"))) throw new InvalidDataException();
        }

        // Only for a new directory created by this installer, or its private service cache.
        internal static void CleanTree(string folder) {
            if (!Directory.Exists(folder)) return;
            CheckLink(folder);
            foreach (string path in Directory.EnumerateFileSystemEntries(folder)) {
                var attr = File.GetAttributes(path);
                if ((attr & FileAttributes.ReparsePoint) != 0)
                    throw new IOException("目录中出现链接，已停止清理。");
                if ((attr & FileAttributes.Directory) != 0) CleanTree(path);
                else File.Delete(path);
            }
            Directory.Delete(folder, false);
        }

        internal static bool ServiceExists() {
            using (var key = Registry.LocalMachine.OpenSubKey(@"SYSTEM\CurrentControlSet\Services\" + Service))
                return key != null;
        }

        static string Bin {
            get { return Quote(Path.Combine(Root, @"runtime\python.exe")) + " -I -B " +
                         Quote(Path.Combine(Root, "service.py")); }
        }

        internal static void CheckOwner(string sid, bool remove) {
            if (!Regex.IsMatch(sid, @"^S-1-(5-21|12-1)-\d+-\d+-\d+-\d+$")) throw new InvalidDataException("用户标识无效。");
            if (Directory.Exists(Root)) {
                CheckLink(Root);
                string marker = Path.Combine(Root, Marker);
                if (!File.Exists(marker) || File.ReadAllText(marker).Trim() != "TingYu " + Version)
                    throw new InvalidOperationException("已检测到其他版本或源码安装。为保护现有服务，安装器未覆盖该目录。");
                if (File.ReadAllText(Path.Combine(Root, "owner.sid")).Trim() != sid)
                    throw new InvalidOperationException("请切换到原来安装听屿的 Windows 账户。");
            } else if (remove || ServiceExists()) {
                throw new InvalidOperationException("服务或安装目录与此版本不匹配。");
            }
            using (var key = Registry.LocalMachine.OpenSubKey(@"SYSTEM\CurrentControlSet\Services\" + Service)) {
                if (key != null && (!String.Equals((string)key.GetValue("ImagePath"), Bin, StringComparison.OrdinalIgnoreCase)
                    || !String.Equals((string)key.GetValue("ObjectName"), @"NT AUTHORITY\LocalService",
                                  StringComparison.OrdinalIgnoreCase)))
                    throw new InvalidOperationException("服务名称已被其他程序使用。");
            }
        }

        internal static void CheckClient() {
            string path = Path.Combine(Root, @"runtime\pythonw.exe");
            foreach (var item in Process.GetProcessesByName("pythonw")) {
                using (item) {
                    try {
                        if (String.Equals(item.MainModule.FileName, path, StringComparison.OrdinalIgnoreCase))
                            throw new IOException("请先右键单击任务栏托盘中的听屿图标，选择「退出」，然后重试。");
                    } catch (Win32Exception) { }
                      catch (InvalidOperationException) { }
                }
            }
        }

        static void RunSystem(string tool, string args) {
            var info = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, tool), args) {
                UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = Environment.SystemDirectory
            };
            using (var p = Process.Start(info)) {
                if (!p.WaitForExit(60000) || p.ExitCode != 0)
                    throw new InvalidOperationException(tool + " 操作未完成，请检查服务状态。");
            }
        }

        static void Stop() {
            using (var service = new ServiceController(Service)) {
                if (service.Status != ServiceControllerStatus.Stopped) {
                    if (service.Status != ServiceControllerStatus.StopPending) service.Stop();
                    service.WaitForStatus(ServiceControllerStatus.Stopped, TimeSpan.FromSeconds(45));
                }
            }
        }

        static void Start() {
            using (var service = new ServiceController(Service)) {
                service.Start();
                service.WaitForStatus(ServiceControllerStatus.Running, TimeSpan.FromSeconds(45));
            }
        }

        static void Register(bool existing) {
            if (!existing) {
                RunSystem("sc.exe", "create " + Service + " binPath= " + Quote(Bin.Replace("\"", "\\\"")) +
                    " start= auto obj= \"NT AUTHORITY\\LocalService\" DisplayName= \"TingYu - Offline Speech Recognition\"");
            } else {
                RunSystem("sc.exe", "config " + Service + " start= auto");
            }
            RunSystem("sc.exe", "description " + Service + " \"Offline speech recognition. The service does not open the microphone.\"");
            RunSystem("sc.exe", "failure " + Service + " reset= 86400 actions= restart/10000/restart/60000");
            Start();
        }

        static void Apply(string sid, string source) {
            CheckOwner(sid, false);
            CheckClient();
            if (!Regex.IsMatch(source, @"^[A-Za-z]:\\") || !Directory.Exists(source))
                throw new InvalidDataException("安装缓存不可用。");
            string pending = Root + ".setup-" + Guid.NewGuid().ToString("N");
            string old = Root + ".previous-" + Guid.NewGuid().ToString("N");
            bool existing = ServiceExists(), backedUp = false, active = false, stopped = false;
            try {
                CopyVerified(source, pending, null);
                File.Copy(Current, Path.Combine(pending, "TingYuSetup.exe"));
                File.WriteAllText(Path.Combine(pending, Marker), "TingYu " + Version, Encoding.ASCII);
                File.WriteAllText(Path.Combine(pending, "owner.sid"), sid, Encoding.ASCII);
                string state = Path.Combine(pending, "state");
                Directory.CreateDirectory(state);
                RunSystem("icacls.exe", Quote(state) + " /grant \"*S-1-5-19:(OI)(CI)(M)\"");
                CheckOwner(sid, false);
                CheckClient();
                if (existing) { Stop(); stopped = true; }
                if (Directory.Exists(Root)) { Directory.Move(Root, old); backedUp = true; }
                Directory.Move(pending, Root);
                active = true;
                Register(existing);
            } catch {
                if (active) {
                    if (ServiceExists()) {
                        Stop();
                        if (!existing) RunSystem("sc.exe", "delete " + Service);
                    }
                    Directory.Move(Root, pending);
                }
                if (backedUp) Directory.Move(old, Root);
                if (stopped) Start();
                throw;
            } finally {
                try { CleanTree(pending); } catch (IOException) { }
            }
            if (backedUp) {
                try { RemoveFiles(old, false); } catch (IOException) { }
            }
        }

        [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
        static extern bool MoveFileEx(string path, string dest, int flags);

        // Delete only our managed files. Never traverse an unknown user-created directory.
        static void RemoveFiles(string root, bool running) {
            CheckLink(root);
            if (File.ReadAllText(Path.Combine(root, Marker)).Trim() != "TingYu " + Version)
                throw new InvalidDataException("安装标记异常。");
            var directories = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            using (var manifest = new StreamReader(Resource("files"), Encoding.UTF8)) {
                string row;
                while ((row = manifest.ReadLine()) != null) {
                    string name = Below(root, row.Substring(66));
                    string parent = Path.GetDirectoryName(name);
                    while (parent != root && directories.Add(parent)) {
                        if (Directory.Exists(parent)) CheckLink(parent);
                        parent = Path.GetDirectoryName(parent);
                    }
                    if (File.Exists(name)) File.Delete(name);
                }
            }
            var order = new List<string>(directories);
            order.Sort((a,b) => b.Length.CompareTo(a.Length));
            foreach (var path in order)
                if (Directory.Exists(path) && Directory.GetFileSystemEntries(path).Length == 0)
                    Directory.Delete(path, false);
            string state = Path.Combine(root, "state");
            try { CleanTree(state); } catch (IOException) { }
            File.Delete(Path.Combine(root, "owner.sid"));
            File.Delete(Path.Combine(root, Marker));
            string exe = Path.Combine(root, "TingYuSetup.exe");
            if (!running) File.Delete(exe);
            else if (File.Exists(exe)) {
                string retired = root + ".uninstalled-" + Guid.NewGuid().ToString("N") + ".exe";
                File.Move(exe, retired);
                if (!MoveFileEx(retired, null, 4)) throw new Win32Exception(Marshal.GetLastWin32Error());
            }
            if (Directory.GetFileSystemEntries(root).Length == 0) Directory.Delete(root, false);
        }

        internal static void Manage(string[] args) {
            if (!Elevated) throw new UnauthorizedAccessException("需要管理员权限。");
            using (var mutex = new Mutex(false, @"Global\TingYuSetup-Machine-1")) {
                bool owned;
                try { owned = mutex.WaitOne(0); } catch (AbandonedMutexException) { owned = true; }
                if (!owned) throw new InvalidOperationException("另一个安装程序正在运行。");
                try {
                    if (args.Length == 3 && args[0] == "--apply") Apply(args[1], args[2]);
                    else if (args.Length == 2 && args[0] == "--remove") {
                        CheckOwner(args[1], true);
                        CheckClient();
                        if (ServiceExists()) {
                            Stop();
                            RunSystem("sc.exe", "delete " + Service);
                        }
                        RemoveFiles(Root, true);
                    } else throw new ArgumentException();
                } finally { mutex.ReleaseMutex(); }
            }
        }
    }
}
