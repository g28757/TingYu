"""Local synthetic Chromium text fields, one HWND, on a noninteractive test desktop."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from unittest.mock import patch

from check_reader import ROOT, on_private_desktop, build_reader
import win32gui as gui
import win32process
import win32con


PAGE = """<!DOCTYPE html><html lang="zh-CN"><meta charset="utf-8"><title>Speech fixture</title>
<body><input id="input" aria-label="First">
<textarea id="area" aria-label="Second"></textarea>
<div id="chat" contenteditable="true" role="textbox" aria-label="Message"></div>
<input id="secret" type="password"><input id="locked" readonly>
<input id="left" aria-label="Other"><textarea id="right" aria-label="Next"></textarea>
<div id="box" tabindex="0">Not an editor</div>
<script>
let previous='';
async function run(){
 const e=document.activeElement;
 const state={active:e.id, focus:document.hasFocus(), input:input.value, area:area.value,
              chat:chat.innerText, secret:secret.value.length, locked:locked.value.length,
              left:left.value, right:right.value, box:0};
 try {
   const r=await fetch('/state',{method:'POST',body:JSON.stringify(state)});
   const key=await r.text();
   if(key==='done') return;
   if(key && key!==previous){
      document.getElementById(key).focus(); previous=key;
   }
 } catch {}
 setTimeout(run,30);
}
run();
</script></body></html>""".encode("utf8")


class Page(BaseHTTPRequestHandler):
    def log_message(self,*_):
        pass

    def reply(self,data,kind="text/plain"):
        self.send_response(200)
        self.send_header("Content-Type",kind+"; charset=utf-8")
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply(PAGE if self.path=="/" else b"","text/html")

    def do_POST(self):
        if self.path!="/state" or self.headers.get("Origin")!=self.server.origin:
            self.send_error(403)
            return
        self.server.data=json.loads(self.rfile.read(min(2048,int(self.headers["Content-Length"]))))
        key=self.server.key
        self.reply(key.encode("ascii"))
        if key=="done":
            self.server.finished.set()


def wait(check,step,timeout=5):
    until=time.monotonic()+timeout
    while not check():
        if time.monotonic()>until:
            raise AssertionError(step)
        time.sleep(.01)


@contextmanager
def browser(app,force):
    with ThreadingHTTPServer(("127.0.0.1",0),Page) as server, tempfile.TemporaryDirectory(
            dir=ROOT/"work",ignore_cleanup_errors=True) as folder:
        server.data={}
        server.origin="http://127.0.0.1:"+str(server.server_port)
        server.key="input"
        server.finished=threading.Event()
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        args=[app,"--user-data-dir="+str(folder),"--no-first-run","--no-default-browser-check",
              "--disable-sync","--disable-background-networking","--disable-component-update",
              "--disable-background-timer-throttling","--disable-renderer-backgrounding",
              "--disable-backgrounding-occluded-windows",
              "--disable-extensions","--disable-default-apps","--app="+server.origin+"/"]
        if force:
            args.append("--force-renderer-accessibility")
        proc=subprocess.Popen(args,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                              creationflags=subprocess.CREATE_NO_WINDOW)
        def windows():
            result=[]
            def inspect(hwnd,_):
                if (win32process.GetWindowThreadProcessId(hwnd)[1]==proc.pid
                        and gui.GetClassName(hwnd)=="Chrome_WidgetWin_1" and gui.IsWindowVisible(hwnd)):
                    result.append(hwnd)
            gui.EnumWindows(inspect,None)
            return result
        try:
            wait(lambda:server.data.get("active")=="input" and server.data.get("focus"),"page startup",15)
            hwnd,=windows()
            yield server,hwnd
        finally:
            if proc.poll() is None:
                # Finish polling before closing the local page.
                server.key="done"
                server.finished.wait(1)
                for hwnd in windows():
                    gui.PostMessage(hwnd,win32con.WM_CLOSE,0,0)
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    proc.wait(3)
            server.shutdown()
            thread.join(2)


def exercise(exe,app,force):
    import desktop as d
    import ctypes as ct
    from live_input import delta
    with browser(app,force) as (server,hwnd):
        tid,pid=d._identity(hwnd)
        def focus(key):
            server.key=key
            wait(lambda:server.data.get("active")==key,"focus "+key)
            time.sleep(.09)
            info=d._GuiInfo(size=ct.sizeof(d._GuiInfo))
            assert d._gui_info(tid,ct.byref(info))
            assert info.focus==hwnd, "fixture expected a shared Chromium HWND"
        for key,next_key in (("input","area"),("area","chat"),("chat","input"),
                             ("secret",""),("locked",""),("box","")):
            focus(key)
            p=subprocess.Popen([exe],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                    text=True,encoding="ascii",creationflags=subprocess.CREATE_NO_WINDOW)
            def command(value):
                p.stdin.write(value+"\n")
                p.stdin.flush()
                return p.stdout.readline().strip()
            try:
                start=command(f"BIND {hwnd} {pid} {hwnd} {tid} {pid} {tid} 0 0 0 0 0")
                print(key,start,flush=True)
                if not next_key:
                    assert start.startswith("STOP ") and server.data[key]==0
                    continue
                assert start=="READY RANGE",start
                assert command("CHECK")=="SAME"
                old=""
                for index,candidate in enumerate(("听雨","听屿","听屿支持 Python。")):
                    status=command(delta(old,candidate,True))
                    assert status=="OK",(index,status,server.data)
                    try:
                        wait(lambda:server.data.get(key)==candidate,"editor revision "+key,2)
                    except AssertionError:
                        print("Synthetic field state",index,server.data,flush=True)
                        raise
                    old=candidate
                    time.sleep(.12)
                focus(next_key)
                previous=server.data[next_key]
                status=command(delta(old,old+"误写",True))
                assert status=="STOP FOCUS",status
                time.sleep(.08)
                assert server.data[key]==old and server.data[next_key]==previous
                print("3 updates, final and same-window focus guard verified.",flush=True)
            finally:
                if p.poll() is None:
                    p.communicate("EXIT\n",timeout=3)
        from PySide6.QtCore import QCoreApplication
        from live_input import Delivery
        app=QCoreApplication([])
        target=d.Target(hwnd,pid,hwnd,tid,pid,tid)
        pending=[]
        delivery=Delivery(app,lambda _:True,lambda *_:None,lambda *v:pending.append(v),writer=Path(exe))

        def until(check,why):
            def poll():
                app.processEvents()
                return check()
            wait(poll,why,7)

        def arrived(number,text):
            return number in delivery.active and delivery.active[number][0].sent==text

        with patch.object(d,"focus_target",return_value=target):
            try:
                focus("left")
                delivery.bind(1,target,True,True)
                delivery.preview(1,"第一句")
                until(lambda:arrived(1,"第一句") and server.data["left"]=="第一句","initial field")
                # A second press arrives before any focus poll. Do not join
                # the second hold to the first simply because their HWNDs match.
                focus("right")
                delivery.bind(2,target,True,True)
                delivery.preview(2,"另一个")
                until(lambda:arrived(2,"另一个") and server.data["right"]=="另一个","second field")
                delivery.finish(1,"第一句。")
                assert [(n,s) for n,s,_ in pending]==[(1,"第一句。")],pending
                assert server.data["left"]=="第一句"
                delivery.bind(3,target,True,True)
                delivery.preview(3,"同一个")
                until(lambda:arrived(3,"另一个同一个"),"same editor overlap")
                delivery.finish(2,"另一个。")
                delivery.finish(3,"同一个。")
                until(lambda:not delivery.channels and server.data["right"]=="另一个。同一个。","overlap final")
                assert len(pending)==1 and server.data["left"]=="第一句"
                print("Two fields sharing one HWND, overlap, ordered revisions and manual recovery OK.",flush=True)
                delivery.bind(4,target,True,False)
                until(lambda:4 in delivery.active and delivery.active[4][0].mode,"final-only binding")
                focus("left")
                until(lambda:4 in delivery.stopped,"focus change during recognition")
                focus("right")
                delivery.finish(4,"完整定稿。")
                assert pending[-1][:2]==(4,"完整定稿。") and not delivery.channels
                assert server.data["left"]=="第一句" and server.data["right"]=="另一个。同一个。"
                print("Switching away and back did not resume insertion for the previous press.",flush=True)
            finally:
                delivery.shutdown()
                app.processEvents()


if __name__=="__main__":
    if "--fixture" not in sys.argv:
        program=Path(os.environ["ProgramFiles"])/"Google/Chrome/Application/chrome.exe"
        if "--edge" in sys.argv:
            program=Path(os.environ["ProgramFiles(x86)"])/"Microsoft/Edge/Application/msedge.exe"
        if not program.is_file():
            raise SystemExit("Install the requested browser to run this optional fixture.")
        exe=ROOT/"work"/"TestInput.exe" if "--reuse" in sys.argv else build_reader(test=True,writer=True)
        on_private_desktop(Path(__file__).resolve(),[str(exe),str(program),str(int("--force" in sys.argv))])
    else:
        with open(sys.argv[2],"w",encoding="utf8") as log:
            sys.stdout=sys.stderr=log
            try:
                exercise(sys.argv[3],sys.argv[4],bool(int(sys.argv[5])))
            except Exception:
                traceback.print_exc()
                sys.exit(1)
