"""Windows automatic service. Runs as LOCAL SERVICE in noninteractive Session 0."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import logging
from logging.handlers import RotatingFileHandler
import os
import threading
import servicemanager
import win32event
import win32service
import win32serviceutil
import ipc
from engine import Engine


def run(sid, state, stop):
    state.mkdir(exist_ok=True, parents=True)
    logging.basicConfig(
        handlers=[RotatingFileHandler(state/'engine.log', maxBytes=400000, backupCount=1, encoding='utf-8')],
        level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    logging.info('Started (PID %s).', os.getpid())
    engine = Engine(state/'cache')
    # Bind on the service thread so a startup failure carries the Win32 error.
    pipes = {}
    try:
        for name in ('status', 'preview', 'final'):
            pipes[name] = ipc.bind(name, sid)
    except Exception:
        logging.exception('Cannot bind local pipe %s', name)
        for handle in pipes.values():
            handle.Close()
        raise
    for name, pipe in pipes.items():
        threading.Thread(target=ipc.serve, args=(name, pipe, engine.process),
                         name='pipe-' + name, daemon=True).start()
    def load():
        try:
            engine.load()
        except Exception:
            logging.exception('Model loading error')
            engine.ready = True
    init = threading.Thread(target=load, daemon=True)
    init.start()
    win32event.WaitForSingleObject(stop, win32event.INFINITE)
    logging.info('Stopped.')


class Service(win32serviceutil.ServiceFramework):
    _svc_name_ = ipc.SERVICE
    _svc_display_name_ = '听屿 · 本地语音识别'
    def __init__(self, args):
        super().__init__(args)
        self.stop = win32event.CreateEvent(None, True, False, None)

    def SvcStop(self):
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        win32event.SetEvent(self.stop)

    def SvcShutdown(self):
        self.SvcStop()

    def SvcDoRun(self):
        os.chdir(ROOT)
        sid = (ROOT/'owner.sid').read_text(encoding='ascii').strip()
        run(sid, ROOT/'state', self.stop)


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--test':
        run(sys.argv[2], ROOT/'work'/'test-service', win32event.CreateEvent(None, True, False, None))
    else:
        servicemanager.Initialize()
        servicemanager.PrepareToHostSingle(Service)
        servicemanager.StartServiceCtrlDispatcher()
