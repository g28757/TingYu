"""Read only our synthetic Win32 controls, on a separate noninteractive test desktop."""
from pathlib import Path
import sys, subprocess, time, base64, os, uuid, traceback
import win32service as ws
import win32con
import win32process
import win32event
import win32api

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from build_reader import WPF, build as build_reader

def on_private_desktop(script, extra=()):
    name = "TingYuFixture_" + uuid.uuid4().hex
    desk = ws.CreateDesktop(name, 0, win32con.GENERIC_ALL, None)
    log = ROOT / 'work' / (name + '.txt')
    try:
        info = win32process.STARTUPINFO()
        info.lpDesktop = name
        cmd = subprocess.list2cmdline([sys.executable, '-X', 'utf8', str(script), '--fixture', str(log), *extra])
        proc, thread, _, _ = win32process.CreateProcess(sys.executable, cmd, None, None, False,
                                      subprocess.CREATE_NO_WINDOW, None, str(ROOT), info)
        if win32event.WaitForSingleObject(proc, 65000) != 0:
            win32process.TerminateProcess(proc, 1)
            raise TimeoutError
        if log.exists():
            print(log.read_text(encoding='utf8'))
        assert win32process.GetExitCodeProcess(proc) == 0
    finally:
        desk.CloseDesktop()


def encoded(value):
    return base64.b64encode(value.encode()).decode("ascii")


def build():
    target = ROOT / 'work' / 'RangeFixture.exe'
    subprocess.run([str(WPF.parent / 'csc.exe'), '/nologo', '/target:winexe', '/platform:x64',
                   '/out:' + str(target), '/r:System.Windows.Forms.dll', '/r:System.Drawing.dll',
                   str(ROOT / "tests" / "RangeFixture.cs")], check=True)
    return target


class Editor:
    def __init__(self, kind):
        self.proc = subprocess.Popen([str(ROOT / "work" / "RangeFixture.exe"), kind],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding='ascii',
                             creationflags=subprocess.CREATE_NO_WINDOW)

    def cmd(self, command):
        self.proc.stdin.write(command + '\n')
        self.proc.stdin.flush()
        row = self.proc.stdout.readline().strip().split()
        assert row and (command == "NEXT" or row[-1] == "True"), row
        return " ".join(row[:3])

    def edit(self, start, n, selected):
        self.cmd(f"SELECT {start} {n}")
        return self.cmd("ADD " + encoded(selected))

    def close(self):
        self.proc.communicate("QUIT\n", timeout=3)


def exercise(kind, reader):
    editor = Editor(kind)
    worker = subprocess.Popen([reader], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True, encoding="ascii", creationflags=subprocess.CREATE_NO_WINDOW)
    def command(line):
        worker.stdin.write(line + "\n")
        worker.stdin.flush()
        output = []
        while True:
            msg = worker.stdout.readline().strip()
            assert msg, worker.poll()
            if msg == "OK":
                break
            output.append(msg)
        print(kind, line.split(" ")[0], output, flush=True)
        return output
    try:
        before, sent, after = "前面的文字", "请打开听雨输入法。", "这部分不能学习"
        if kind == "edit":
            before, after = "", ""
        editor.cmd("FOCUS")
        if before:
            editor.edit(0, 0, before + after)
        target = editor.edit(len(before), 0, sent)
        time.sleep(.1)
        start = command("BEGIN 1 " + target + " " + encoded(sent) + " " + str(int(not before)))
        if kind == "password":
            assert start == ["END 1"], start
            return
        assert start == ["READY 1"], start
        editor.edit(len(before) + 4, 1, "屿")
        time.sleep(.1)
        response = command("POLL")
        assert response == ["EDIT 1 4 4 " + encoded("屿")], response
        editor.cmd('NEXT')
        assert command("POLL") == ["END 1"]
    finally:
        editor.close()
        worker.communicate("EXIT\n", timeout=2)


def run():
    if '--fixture' not in sys.argv:
        build()
        on_private_desktop(Path(__file__).resolve(), [str(build_reader(test=True))])
        return
    with open(sys.argv[2], 'w', encoding='utf-8') as output:
        sys.stdout = sys.stderr = output
        failed = False
        for kind in ("edit", "rich", "password"):
            try:
                exercise(kind, sys.argv[3] if len(sys.argv) > 3 else str(ROOT / 'work' / 'TingYuRange.exe'))
            except Exception:
                traceback.print_exc()
                failed = True
        output.flush()
        if failed:
            sys.exit(1)


if __name__ == '__main__':
    run()
