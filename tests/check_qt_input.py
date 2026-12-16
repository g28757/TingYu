"""Verify native UI Automation against real Qt fields on a private test desktop."""
import ctypes as ct
import os
from pathlib import Path
import sys
import time
import traceback
from unittest.mock import patch

from check_reader import ROOT, build_reader, on_private_desktop


def exercise(exe):
    os.environ["QT_QPA_PLATFORM"]="windows"
    from PySide6.QtWidgets import QApplication, QWidget, QLineEdit, QTextEdit, QPlainTextEdit, QVBoxLayout
    import desktop as d
    from live_input import Delivery

    qt=QApplication([])
    window=QWidget()
    layout=QVBoxLayout(window)
    line=QLineEdit()
    multi=QPlainTextEdit()
    rich=QTextEdit()
    secret=QLineEdit()
    secret.setEchoMode(QLineEdit.Password)
    locked=QLineEdit()
    locked.setReadOnly(True)
    for widget in (line,multi,rich,secret,locked):
        layout.addWidget(widget)
    window.show()
    window.activateWindow()
    hwnd=int(window.winId())
    tid,pid=d._identity(hwnd)
    fallback=[]
    delivery=Delivery(qt,lambda _:True,lambda *_:None,lambda *v:fallback.append(v),writer=Path(exe))
    target=None

    def wait(check,timeout=7):
        until=time.monotonic()+timeout
        while True:
            qt.processEvents()
            if check():
                return
            if time.monotonic()>until:
                raise TimeoutError((delivery.stopped,fallback))
            time.sleep(.004)

    def bind(number,field):
        nonlocal target
        field.setFocus()
        wait(lambda:field.hasFocus())
        info=d._GuiInfo(size=ct.sizeof(d._GuiInfo))
        assert d._gui_info(tid,ct.byref(info)) and info.focus
        thread,child=d._identity(info.focus)
        target=d.Target(hwnd,pid,info.focus,tid,child,thread)
        delivery.bind(number,target,True,True)
        wait(lambda:number in delivery.stopped or delivery.active[number][0].mode)

    with patch.object(d,"focus_target",side_effect=lambda:target):
        try:
            for number,field in enumerate([line,multi,rich],1):
                bind(number,field)
                assert number in delivery.active, (type(field).__name__,delivery.stopped)
                channel=delivery.active[number][0]
                print(type(field).__name__,channel.mode,flush=True)
                read=field.text if field is line else field.toPlainText
                for text in ("新建代吗","新建代码","新建代码 API"):
                    delivery.preview(number,text)
                    wait(lambda:channel.closed or channel.sent==text)
                    assert not channel.closed and read()==text, (read(),delivery.stopped)
                delivery.finish(number,"新建代码 API。")
                wait(lambda:channel.closed)
                assert not fallback and read()=="新建代码 API。", (read(),fallback)
            for number,field in enumerate([secret,locked],4):
                bind(number,field)
                assert number in delivery.stopped
                delivery.finish(number,"保留")
                assert not field.text() and fallback[-1][0]==number
            print("Qt drafts, corrections, final and protected inputs verified.",flush=True)
        finally:
            delivery.shutdown()
            window.close()
            qt.processEvents()


if __name__=="__main__":
    if "--fixture" not in sys.argv:
        exe=ROOT/"work"/"TestInput.exe" if "--reuse" in sys.argv else build_reader(test=True,writer=True)
        on_private_desktop(Path(__file__).resolve(),[str(exe)])
    else:
        with open(sys.argv[2],"w",encoding="utf8") as log:
            sys.stdout=sys.stderr=log
            try:
                exercise(sys.argv[3])
            except Exception:
                traceback.print_exc()
                sys.exit(1)
