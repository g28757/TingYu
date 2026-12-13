"""Exercise the tray and single-instance activation on an isolated Windows desktop."""
from pathlib import Path
import contextlib
import subprocess
import sys
import tempfile
import traceback
import uuid

ROOT = Path(__file__).resolve().parents[1]


def verify(code, output, first):
    import ctypes as ct
    import hashlib
    sys.path.insert(0, str(code))
    import app
    import ui
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QSystemTrayIcon
    from PySide6.QtNetwork import QLocalSocket
    visible = ct.windll.user32.IsWindowVisible
    visible.argtypes = (ct.c_void_p,)
    show = ct.windll.user32.ShowWindow
    show.argtypes = ct.c_void_p, ct.c_int
    failures = []
    log = []

    def test(c):
        window = c.window
        def check(tag, window=window):
            QApplication.processEvents()
            hwnd = int(window.winId())
            real = bool(visible(hwnd))
            log.append(f"{tag} native={real} Qt={window.isVisible()} minimized={window.isMinimized()}")
            if not real or not window.isVisible() or window.isMinimized():
                failures.append(tag)
        def shortcut():
            peer = QLocalSocket()
            endpoint = 'TingYuUI-' + hashlib.sha256(str(app.DATA).encode()).hexdigest()[:16]
            peer.connectToServer(endpoint)
            assert peer.waitForConnected(700), peer.errorString()
            peer.disconnectFromServer()
            for _ in range(15):
                QApplication.processEvents()
                if window.isVisible():
                    break
            check("desktop shortcut activation")
        def reading(open_it, tag):
            entered = []
            def inspect():
                dialog = QApplication.activeModalWidget()
                try:
                    assert dialog is not None and dialog is c.practice.dialog
                    check(tag, dialog)
                    assert dialog.hold.isEnabled() and not c.practice.session and not c.jobs
                    assert dialog.current.word == "Python" and not dialog.save.isEnabled()
                    assert dialog.prompt.isVisible() and dialog.prompt.height() > 60
                    assert dialog.frameGeometry().height() <= dialog.screen().availableGeometry().height()
                    dialog.tabs["check"].click()
                    check(tag+" comparison mode", dialog)
                    assert not dialog.save.isVisible() and dialog.after.isVisible()
                    entered.append(True)
                except BaseException:
                    failures.append(traceback.format_exc())
                finally:
                    if dialog:
                        dialog.reject()
            QTimer.singleShot(90,inspect)
            open_it()
            assert entered and not c.practice.dialog and not c.practice.session
        def invoke():
            try:
                tray = QSystemTrayIcon.ActivationReason
                assert not window.isVisible()
                log.append(f"First window via {first}")
                if first == "shortcut":
                    shortcut()
                    window.hide()
                elif first == "reading":
                    reading(window.tray_reading.trigger, "practice from hidden tray")
                    check("main after tray practice")
                    window.hide()
                elif first == "panel":
                    window.island.present(True, 0, "", False)
                    check("first floating indicator", window.island)
                    assert not window.isVisible()
                    window.island.hide()
                window.tray.activated.emit(tray.DoubleClick)
                check("tray double click")
                reading(window.reading_button.click, "practice on homepage")
                window.tray_recordings.trigger()
                check("tray recording review", c.recordings.dialog)
                c.recordings.dialog.reject()
                QApplication.processEvents()
                assert not c.recordings.dialog and not c.session
                window.recordings_button.click()
                check("recording review on homepage", c.recordings.dialog)
                c.recordings.dialog.reject()
                QApplication.processEvents()
                assert not c.recordings.dialog
                window.hide()
                window.tray.activated.emit(tray.Trigger)
                check("tray click")
                window.showMinimized()
                QApplication.processEvents()
                window.tray.activated.emit(tray.DoubleClick)
                check("minimized tray")
                window.move(-12000, -12000)
                window.reveal()
                check("screen recovery")
                if not any(s.availableGeometry().intersects(window.frameGeometry()) for s in QApplication.screens()):
                    failures.append("window remains off-screen")
                # Simulate a native SW_HIDE when Qt still considers the widget visible.
                show(int(window.winId()), 0)
                window.reveal()
                check("native hidden")
                window.hide()
                shortcut()
                window.hide()
                window.island.present(True, 0, "")
                check("floating indicator", window.island)
                window.island.hide()
            except BaseException:
                failures.append(traceback.format_exc())
            finally:
                QApplication.quit()
        QTimer.singleShot(20, invoke)

    with tempfile.TemporaryDirectory() as base:
        app.DATA = Path(base)
        sys.argv = [str(code / "app.py"), "--tray"]
        app.Controller.launch = test
        app.desktop.Microphone.start = lambda *_: failures.append("Unexpected request for audio")
        app.desktop.Hotkey.register = lambda *_:None
        app.desktop.focus_target = lambda:None
        # These signals use the real Qt actions, without an Explorer icon.
        QSystemTrayIcon.show = lambda *_:None
        try:
            rc = app.main()
        finally:
            app.logging.shutdown()
    print("\n".join(log), file=output)
    if failures or rc:
        raise AssertionError((failures, rc))


def launch(code, first):
    import win32service
    import win32con
    import win32event
    import win32process
    name = "TingYuDisplay_" + uuid.uuid4().hex
    desk = win32service.CreateDesktop(name, 0, win32con.GENERIC_ALL, None)
    try:
        info = win32process.STARTUPINFO()
        info.lpDesktop = name
        info.dwFlags = win32con.STARTF_USESHOWWINDOW
        info.wShowWindow = win32con.SW_HIDE
        target = code / "runtime" / "pythonw.exe"
        python = str(target if target.exists() else Path(sys.executable).with_name("pythonw.exe"))
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "display.log"
            args = [python, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()), "--fixture",
                    str(code), str(log), first]
            proc, thread, _, _ = win32process.CreateProcess(python, subprocess.list2cmdline(args),
                None, None, False, subprocess.CREATE_NO_WINDOW, None, str(code), info)
            if win32event.WaitForSingleObject(proc, 40000):
                win32process.TerminateProcess(proc, 1)
                raise TimeoutError("Isolated display test")
            if log.exists():
                print(log.read_text(encoding="utf8"), flush=True)
            return win32process.GetExitCodeProcess(proc)
    finally:
        desk.CloseDesktop()


if __name__ == "__main__":
    if len(sys.argv)>1 and sys.argv[1] == "--fixture":
        with open(sys.argv[3], "w", encoding="utf8") as out:
            with contextlib.redirect_stderr(out):
                try:
                    verify(Path(sys.argv[2]), out, sys.argv[4])
                except BaseException:
                    traceback.print_exc(file=out)
                    sys.exit(1)
    else:
        root = Path(sys.argv[1]).resolve() if len(sys.argv)>1 else ROOT
        for first in ("tray","shortcut","panel","reading"):
            rc = launch(root, first)
            if rc:
                raise SystemExit(rc)
