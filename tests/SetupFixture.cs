// Compile ONLY with Machine.cs and a disposable manifest. No service, registry or UAC calls.
// Local types deliberately shadow the Windows APIs used by the deployment transaction.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.ServiceProcess;
using System.Text;

namespace TingYuSetup {
    static class Environment {
        public enum SpecialFolder { ProgramFiles }
        public static string SystemDirectory { get { return Fixture.Home; } }
        public static string GetFolderPath(SpecialFolder _) { return Path.Combine(Fixture.Home, "Program Files"); }
    }

    sealed class Registry : IDisposable {
        public static Registry LocalMachine = new Registry();
        public Registry OpenSubKey(string name) {
            Fixture.Require(name.EndsWith("\\TingYuASR"), "Unexpected registry key");
            return Fixture.Registered ? this : null;
        }
        public object GetValue(string name) {
            if (name == "ImagePath") return Fixture.Image;
            if (name == "ObjectName") return @"NT AUTHORITY\LocalService";
            throw new InvalidOperationException(name);
        }
        public void Dispose() {}
    }

    sealed class Process : IDisposable {
        public sealed class Module { public string FileName; }
        public Module MainModule = new Module();
        public static Process[] GetProcessesByName(string name) {
            if (Fixture.Client) return new [] { new Process { MainModule = new Module {
                FileName = Path.Combine(Machine.Root, @"runtime\pythonw.exe") } } };
            return new Process[0];
        }
        public static Process Start(ProcessStartInfo args) { Fixture.Command(args); return new Process(); }
        public int ExitCode { get { return 0; } }
        public bool WaitForExit(int ms) { return true; }
        public void Dispose() {}
    }

    sealed class ServiceController : IDisposable {
        public ServiceController(string name) { Fixture.Require(name == "TingYuASR" && Fixture.Registered, "Missing mock service"); }
        public ServiceControllerStatus Status { get { return Fixture.Running ? ServiceControllerStatus.Running : ServiceControllerStatus.Stopped; } }
        public void Stop() { Fixture.Running = false; }
        public void Start() {
            if (Fixture.FailStart) { Fixture.FailStart = false; throw new IOException("Simulated startup failure"); }
            Fixture.Require(File.Exists(Path.Combine(Machine.Root,"service.py")), "Started with missing files");
            Fixture.Running = true;
        }
        public void WaitForStatus(ServiceControllerStatus status, TimeSpan time) { Fixture.Require(Status == status, "Incorrect service state"); }
        public void Dispose() {}
    }

    static class Fixture {
        public static readonly string Home = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
        public static bool Registered, Running, Client, FailStart;
        public static string Image;
        const string Owner = "S-1-5-21-1-2-3-1001";
        const BindingFlags Private = BindingFlags.Static | BindingFlags.NonPublic;
        [DllImport("shell32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
        static extern IntPtr CommandLineToArgvW(string text, out int count);
        [DllImport("kernel32.dll")]
        static extern IntPtr LocalFree(IntPtr block);

        public static void Require(bool condition, string reason) { if (!condition) throw new Exception(reason); }

        public static void Command(ProcessStartInfo args) {
            int count;
            IntPtr array = CommandLineToArgvW("tool " + args.Arguments, out count);
            var fields = new List<string>();
            try {
                for (int i=0;i<count;i++) fields.Add(Marshal.PtrToStringUni(Marshal.ReadIntPtr(array,i*IntPtr.Size)));
            } finally { LocalFree(array); }
            if (Path.GetFileName(args.FileName) == "icacls.exe") {
                Require(fields[1].StartsWith(Machine.Root + ".setup-") && fields[1].EndsWith(@"\state") &&
                        fields[2] == "/grant" && fields[3] == "*S-1-5-19:(OI)(CI)(M)", "Wrong cache permission");
                return;
            }
            Require(Path.GetFileName(args.FileName) == "sc.exe" && fields[2] == Machine.Service, "Unexpected command");
            switch (fields[1]) {
                case "create":
                    Require(!Registered && fields[3] == "binPath=" && fields[5] == "start=" && fields[6] == "auto"
                        && fields[7] == "obj=" && fields[8] == @"NT AUTHORITY\LocalService", "Wrong startup or identity");
                    Image = fields[4];
                    Require(Image == "\"" + Machine.Root + "\\runtime\\python.exe\" -I -B \"" + Machine.Root + "\\service.py\"",
                            "Incorrect sc.exe argument quoting");
                    Registered = true;
                    break;
                case "delete": Registered = false; break;
                case "config": Require(fields[3] == "start=" && fields[4] == "auto", "Wrong service config"); break;
                case "description": case "failure": break;
                default: throw new InvalidOperationException("Unexpected command");
            }
        }

        static void Apply(string sid, bool expectFailure) {
            try {
                typeof(Machine).GetMethod("Apply", Private).Invoke(null, new object[] {sid, Path.Combine(Home, "stage")});
                Require(!expectFailure, "Unsafe install accepted");
            } catch (TargetInvocationException error) {
                if (!expectFailure) throw;
                Console.WriteLine("Expected rejection: " + error.InnerException.GetType().Name);
            }
        }

        static void Main() {
            Require(Home.Contains("setup-fixture-") && File.Exists(Path.Combine(Home, "stage", "service.py")), "Missing test folder");
            Require(Machine.Root == Path.Combine(Home,"Program Files","TingYu"), "Use only sandbox");
            Directory.CreateDirectory(Path.GetDirectoryName(Machine.Root));
            FailStart = true;
            Apply(Owner,true);
            Require(!Registered && !Directory.Exists(Machine.Root), "First-install rollback failed");
            Apply(Owner,false);
            Require(Registered && Running, "Service not started");
            string previous = Path.Combine(Machine.Root,"service.py");
            File.WriteAllText(previous, "original installation");
            Apply("S-1-5-21-1-2-3-1002",true);
            Client = true; Apply(Owner,true); Client = false;
            string originalImage = Image;
            Image = "unrelated"; Apply(Owner,true); Image = originalImage;
            FailStart = true;
            Apply(Owner,true);
            Require(Running && File.ReadAllText(previous) == "original installation", "Existing installation was not restored");
            Apply(Owner,false);
            Require(Running && File.ReadAllText(previous) == "fixture", "Repair failed");
            Require(Directory.GetDirectories(Path.GetDirectoryName(Machine.Root)).Length == 1, "Temporary folders left behind");
            string keep = Path.Combine(Machine.Root,"keep.txt");
            File.WriteAllText(keep, "keep");
            typeof(Machine).GetMethod("RemoveFiles", Private).Invoke(null, new object[] {Machine.Root, false});
            Require(!File.Exists(previous) && File.Exists(keep), "Uninstaller scope violation");
            Console.WriteLine("Service command line, ownership, running-client guard, rollback, repair and removal OK.");
        }
    }
}
