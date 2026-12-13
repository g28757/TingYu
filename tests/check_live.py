"""Full desktop test, using packaged speech samples and a stub microphone and destination.
Pass a PID for a separate test server. Without arguments it checks the installed service.
"""
from pathlib import Path
import os
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ['QT_QPA_PLATFORM']='offscreen'
import numpy as np
import app, benchmark, ipc
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication


def main():
    if len(sys.argv) > 1:
        pid = int(sys.argv[1])
        ipc.service_pid = lambda:pid
    status = ipc.request('status')
    print("server",status)
    with tempfile.TemporaryDirectory() as root:
        app.DATA = Path(root)
        qapp = QApplication([])
        qapp.setQuitOnLastWindowClosed(False)
        w = app.ui.Window()
        w.tray.hide()
        # Keep the real global shortcut available to the running desktop client.
        with patch.object(app.desktop, '_register', return_value=True):
            c = app.Controller(w)
        c.watch.stop()
        keys = set()
        app.desktop._key_state = lambda vk: 0x8000 if vk in keys else 0
        app.desktop._send = lambda n,*_:n
        app.desktop._unregister = lambda *_: True
        events = []
        actions = []
        sources = []
        decode = c.backend.process
        def process(kind, data):
            result = decode(kind, data)
            if kind == 'final':
                sources.append(result['source'])
            return result
        c.backend.process = process
        sample = np.r_[np.zeros(3200,'f'),benchmark.sample('zh'),np.zeros(13600,'f'),
                        benchmark.sample('en'),np.zeros(4800,'f')]
        app.desktop.focus_target = lambda:42
        app.desktop.insert_text = lambda target,text,**kw: events.append((target,text))
        c.mic.start = lambda d,cb,err: actions.append('start')
        c.mic.stop = lambda: actions.append('stop') if actions and actions[-1]=='start' else None
        c.changed.connect(lambda text: print("draft",text[:60],flush=True))
        c.remember("早上", "上午")
        c.launch()
        timer = QTimer()
        state = {'offset':0, 'pressed':False, 'released':False}

        def tick():
            if not c.ready:
                return
            if not c.session:
                if state['released'] and not c.jobs:
                    qapp.quit()
                    return
                if not state['pressed']:
                    print('client ready',w.engine.text(),flush=True)
                    if 'dual' in status.get('models',[]):
                        assert w.models.currentData() == c.selected_model() == 'dual'
                        for mode in ['qwen','dual']:
                            w.models.activated.emit(w.models.findData(mode))
                            assert c.selected_model() == app.Memory(c.memory.path).settings['model'] == mode
                            assert ('FireRedASR2' in w.engine.text()) == (mode=='dual')
                    keys.update((0x11, 0x5b))
                    c.hotkey._press()
                    state['pressed'] = True
                return
            if not state['released']:
                idx = state['offset']
                if idx >= len(sample):
                    keys.clear()
                    state['released'] = True
                else:
                    c.hotkey._press()  # Repeated keydowns must not toggle the session.
                    c.session.feed(sample[idx:idx+3200])
                    state['offset'] += 3200

        timer.timeout.connect(tick)
        timer.start(90)
        QTimer.singleShot(45000, qapp.quit)
        qapp.exec()
        print('typed',events,'sources',sources)
        if 'dual' in status.get('models',[]):
            assert sources and set(sources) == {'dual'}
        assert state['released'] and actions == ['start','stop'] and len(events)==2
        assert all(t==42 for t,_ in events) and '上午' in events[0][1] and 'gold' in events[1][1]
        assert c.memory.history == [''.join(text for _,text in events)]
        assert app.Memory(c.memory.path).rules['早上']=='上午'
        print("success",flush=True)


if __name__=='__main__':
    main()
