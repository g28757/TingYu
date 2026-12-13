"""Offscreen hot-plug and real Windows routing tests. Never opens an audio stream."""
from contextlib import ExitStack
import ctypes as ct
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import Mock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication, QSystemTrayIcon
import sounddevice as sd
import app
import desktop
import endpoints
from endpoints import Inputs

BASE = "wasapi:built-in"
USB = "wasapi:usb"
BT = "wasapi:bluetooth"


def main():
    qt = QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    errors, notices, results = [], [], []
    main_thread = threading.get_ident()
    local = Inputs({BASE: "内置麦克风"}, BASE)
    both = Inputs({BASE: "内置麦克风", USB: "外接麦克风"}, USB)
    extra = Inputs({**both.names, BT: "蓝牙耳机"}, BASE)
    state = [local]
    block = threading.Event()
    pause = threading.Event()
    scan_threads = []

    def scan():
        scan_threads.append(threading.get_ident())
        if pause.is_set():
            block.wait(4)
        if state[0] is None:
            raise OSError("simulated Windows audio service restart")
        return state[0]

    def until(condition, reason, seconds=3):
        end = time.monotonic() + seconds
        while True:
            qt.processEvents()
            if errors:
                raise errors[0]
            if condition():
                break
            if time.monotonic() > end:
                raise AssertionError((reason, len(results), notices))
            time.sleep(.004)

    with tempfile.TemporaryDirectory() as folder, ExitStack() as mocks:
        mocks.enter_context(patch.object(sys, "excepthook", lambda _, exc, tb: errors.append(exc)))
        mocks.enter_context(patch.object(app, "DATA", Path(folder)))
        mocks.enter_context(patch.object(QSystemTrayIcon, "show", lambda *_: None))
        mocks.enter_context(patch.multiple(desktop, _register=lambda *_: True, _unregister=lambda *_: True,
                            _key_state=lambda _: 0, _send=lambda *_: 0, focus_target=lambda: None))
        capture = mocks.enter_context(patch.object(sd, "InputStream"))
        # A system metadata check must never activate a physical WASAPI client.
        # Simulate an unavailable direct path and inspect the mocked fallback.
        direct = mocks.enter_context(patch.object(desktop.wasapi,"capture",
                                                  side_effect=OSError("simulated fallback")))
        if "--system" in sys.argv:
            assert Path(endpoints.__file__).resolve().parent == ROOT
            mic = desktop.Microphone()
            snapshot = endpoints.scan()
            try:
                mapping = mic.prepare(snapshot)
                assert set(mapping.values()) == set(snapshot.names)
                assert not capture.called
                for key in list(snapshot.names) + ([-1] if snapshot.default else []):
                    errs = []
                    mic.start(key, lambda _: None, errs.append)
                    until(lambda:mic.active_key is not None or errs, "activate simulated endpoint")
                    assert not errs, errs
                    index = capture.call_args.kwargs["device"]
                    assert mic.active_key == mapping[index] == (snapshot.default if key == -1 else key)
                    assert direct.call_args.args[1] == key
                    print("Matched physical metadata to simulated stream", index, "default" if key == -1 else "pinned")
                    mic.stop()
                # A final serialized operation also waits for all mock stream closures.
                assert mic.prepare(snapshot) == mapping
                print("Real Windows inputs tested:", len(snapshot.names))
            finally:
                mic.shutdown()
            capture.reset_mock()
            direct.reset_mock()

        mocks.enter_context(patch.object(endpoints, "scan", scan))
        w = app.ui.Window()
        w.show()
        w.tray.hide()
        mocks.enter_context(patch.object(w, "notify", lambda msg: notices.append(msg)))
        c = app.Controller(w)
        c.watch.stop()
        c.memory.update_settings({"device": 11})
        w.set_settings(c.memory.settings)
        prepare = mocks.enter_context(patch.object(c.mic, "prepare", return_value={11: BASE}))
        watcher = c.input_watcher
        watcher.updated.connect(lambda s: results.append((s, threading.get_ident())))

        def wait_snapshot(value, reason, timeout=3):
            until(lambda: c.inputs == value and not watcher.busy, reason, timeout)

        try:
            watcher.start()
            wait_snapshot(local, "initial device discovery")
            assert c.memory.settings["device"] == BASE == w.devices.currentData()
            assert app.Memory(c.memory.path).settings["device"] == BASE
            print("Migrated numeric preference to a persistent endpoint ID.")
            # A physical change while the window is hidden, with duplicate WM_DEVICECHANGE.
            w.hide()
            message = desktop.wt.MSG()
            message.message = 0x0219
            state[0] = both
            prior = len(results)
            for _ in range(8):
                assert watcher.events.nativeEventFilter(b"windows_generic_MSG", ct.addressof(message)) is False
            wait_snapshot(both, "WM_DEVICECHANGE while in tray", 1.5)
            assert len(results) == prior + 1
            assert w.devices.count() == 3 and w.devices.currentData() == BASE
            assert "外接麦克风" in w.devices.itemText(0)
            print("Coalesced 8 device-change events while hidden. Previous selection retained.")
            w.show()
            w._go(3)
            wait_snapshot(both, "opening settings")
            w.devices.showPopup()
            wait_snapshot(both, "opening microphone list")
            popup = w.devices.view()
            old_height = popup.window().height()
            assert popup.isVisible()
            state[0] = extra
            wait_snapshot(extra, "poll without Windows notification")
            assert popup.isVisible() and w.devices.count() == 4 and w.devices.findData(BT) > 0
            assert popup.window().height() > old_height
            assert w.devices.currentData() == BASE
            w.devices.hidePopup()
            print("List refreshed and resized while open; silent Bluetooth/default change detected.")

            # Choose a device, remove it, then reconnect after a transitory discovery failure.
            w.devices.activated.emit(w.devices.findData(USB))
            assert c.memory.settings["device"] == USB == w.devices.currentData()
            state[0] = None
            w.refresh_devices.click()
            until(lambda: results[-1][0] is None, "failed read")
            assert w.devices.currentData() == USB and w.devices.count() == 4
            state[0] = local
            w.refresh_devices.click()
            wait_snapshot(local, "unplug pinned device")
            assert w.devices.currentData() == -1 and "重连" in w.device_hint.text()
            assert w.settings["device"] == c.memory.settings["device"] == USB
            state[0] = Inputs({}, None)
            w.refresh_devices.click()
            wait_snapshot(state[0], "no devices")
            assert w.devices.count() == 1 and "未检测" in w.devices.currentText()
            state[0] = both
            w.devices.showPopup()
            wait_snapshot(both, "open after reconnect")
            w.devices.hidePopup()
            assert w.devices.currentData() == USB
            assert app.Memory(c.memory.path).settings["device"] == USB
            print("Transient errors, no microphone, reconnect and encrypted preference OK.")
            # Explicitly choosing the default clears the old pin, even while absent.
            state[0] = local
            w.refresh_devices.click()
            wait_snapshot(local, "unplug again")
            w.devices.activated.emit(0)
            state[0] = both
            w.refresh_devices.click()
            wait_snapshot(both, "choose system default")
            assert w.devices.currentData() == c.memory.settings["device"] == -1
            w.set_capture_state(False, 1)
            assert w.devices.isEnabled()
            w.set_capture_state(True, 1)
            assert not w.devices.isEnabled()
            w.set_capture_state(False, 0)

            # Neither dictation nor dialect practice can be rerouted midstream.
            watcher.poll.stop()
            c.mic.active_key = BASE
            count = prepare.call_count
            c.session = object()
            with patch.object(c, "audio_failed") as failed:
                c.set_devices(extra)
                c.set_devices(Inputs({USB: "USB"}, USB))
                assert c.mic.inputs.default == USB and c.mic.active_key == BASE
                c.set_devices(extra)
                assert c.mic.inputs == extra
                failed.assert_not_called()
                c.set_devices(Inputs({USB: "USB"}, USB))
                c.set_devices(Inputs({USB: "USB"}, USB))
                failed.assert_called_once()
            c.session = None
            c.practice.serial += 1
            c.practice.source = "button"
            with patch.object(c.practice, "error") as failure:
                c.set_devices(extra)
                c.set_devices(Inputs({}, None))
                failure.assert_not_called()
                c.set_devices(Inputs({}, None))
                failure.assert_called_once()
            c.practice.source = None
            c.mic.active_key = None
            assert prepare.call_count == count
            print("No audio reset during live capture; confirmed disconnect handled for both modes.")

            pause.set()
            before = len(scan_threads)
            watcher.request()
            until(lambda: len(scan_threads) > before, "waiting for background scan")
            for _ in range(50):
                watcher.request()
            assert watcher.busy and len(scan_threads) == before+1
            block.set()
            wait_snapshot(both, "coalesced refresh")
            assert len(scan_threads) == before+2
            assert all(i != main_thread for i in scan_threads)
            assert all(i == main_thread for _, i in results)
            block.clear()
            before = len(results)
            watcher.request()
            watcher.close()
            block.set()
            assert QThreadPool.globalInstance().waitForDone(3000)
            qt.processEvents()
            assert len(results) == before and not watcher.poll.isActive() and not watcher.debounce.isActive()
            capture.assert_not_called()
            direct.assert_not_called()
            assert not errors, errors
            print("Single-flight reads, GUI-only updates, clean shutdown; no microphone opened.")
        finally:
            block.set()
            c.session = c.practice.source = None
            c.shutdown()
            w.hide()
            qt.processEvents()


if __name__ == "__main__":
    main()
