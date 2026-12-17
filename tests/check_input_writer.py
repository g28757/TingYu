"""Exercise cross-process writing only in synthetic editors on a private desktop."""
from contextlib import contextmanager
import base64
from pathlib import Path
import subprocess
import sys
import traceback
from check_reader import Editor, ROOT, build, build_reader, encoded, on_private_desktop


def read(edit):
    edit.proc.stdin.write("READ\n")
    edit.proc.stdin.flush()
    tag,a,b,focus=edit.proc.stdout.readline().rstrip("\r\n").split(" ")
    assert tag=="TEXT"
    return base64.b64decode(a).decode(),base64.b64decode(b).decode(),focus=="True"


@contextmanager
def bound(exe,kind,initial="",position=None,*,generic=False,stamp=0,unfocused=False):
    import desktop as d
    editor=Editor(kind)
    client=subprocess.Popen([exe],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                            text=True,encoding="ascii",creationflags=subprocess.CREATE_NO_WINDOW)
    def command(line):
        client.stdin.write(line+"\n")
        client.stdin.flush()
        result=client.stdout.readline().strip()
        assert result,client.poll()
        return result
    def write(old,new,keep=0):
        n=len(old[keep:].encode("utf-16-le"))//2
        return command(f"WRITE {n} {encoded(old) or '-'} {encoded(new[keep:]) or '-'}")
    try:
        if initial:
            editor.edit(0,0,initial)
        if position is not None:
            editor.cmd(f"SELECT {position} 0")
        target=d.Target(*map(int,editor.cmd("FOCUS").split()))
        tid,_=d._identity(target.window)
        etid,epid=d._identity(target.focus)
        cursor=d.native_cursor(target) if kind!="password" else (0,0,0)
        assert cursor is not None
        if unfocused:
            editor.cmd("NEXT")
        status=command(f"BIND {target.window} {target.pid} {target.focus} {tid} {epid} {etid} "
                       f"{int(not generic)} "+" ".join(map(str,cursor))+f" {stamp}")
        print("bind",kind,"shared" if generic else "direct",status,flush=True)
        yield editor,status,write
    finally:
        if editor.proc.poll() is None:
            editor.close()
        if client.poll() is None:
            client.communicate("EXIT\n",timeout=4)


def exercise(exe):
    for kind in ("edit","rich"):
        with bound(exe,kind,unfocused=True) as (edit,status,_):
            assert status=="STOP FOCUS" and read(edit)==("","",False),status
        with bound(exe,kind) as (edit,status,write):
            edit.cmd("NEXT")
            assert write("","失焦后不能开始写入")=="STOP FOCUS"
            assert read(edit)==("","",False)
        with bound(exe,kind) as (edit,status,write):
            assert status=="READY EDIT"
            assert write("","我在")=="OK"
            assert read(edit)==("我在","",True)
            assert write("我在","我再试一下",1)=="OK"
            assert write("我再试一下","我再试一下 Python 🙂。",5)=="OK"
            edit.cmd("NEXT")
            assert write("我再试一下 Python 🙂。","这次不能改写")=="STOP FOCUS"
            assert read(edit)==("我再试一下 Python 🙂。","",False)
        with bound(exe,kind,"前后",1) as (edit,status,write):
            assert write("","语音")=="OK"
            assert read(edit)==("前语音后","",True)
            assert write("语音","语音输入",2)=="OK"
            edit.cmd("NEXT")
            assert write("语音输入","语音输入。",4)=="STOP FOCUS"
            assert read(edit)==("前语音输入后","",False)
        with bound(exe,kind) as (edit,status,write):
            assert write("","草稿")=="OK"
            edit.edit(0,2,"手改")
            assert write("草稿","定稿")=="STOP CHANGED"
            assert read(edit)==("手改","",True)
        with bound(exe,kind) as (edit,status,write):
            edit.cmd("LOCK")
            assert write("","保护")=="STOP CHANGED"
            assert read(edit)[0]==""
        with bound(exe,kind) as (edit,status,write):
            edit.close()
            assert write("","窗口已关闭")=="STOP CLOSED"
    with bound(exe,"edit") as (edit,status,write):
        assert write("","原来")=="OK"
        edit.cmd("ARM")
        assert write("原来","后来")=="STOP FOCUS"
        assert read(edit)==("原来","",False)
    with bound(exe,"password") as (_,status,_):
        assert status.startswith("STOP ")
    with bound(exe,"rich",generic=True,stamp=1) as (edit,status,_):
        assert status=="STOP FOCUS" and read(edit)[0]==""
    with bound(exe,"rich",generic=True) as (edit,status,write):
        assert status=="READY RANGE"
        assert write("","小于")=="OK"
        assert write("小于","小鱼。",1)=="OK"
        assert read(edit)==("小鱼。","",True)
        edit.cmd("NEXT")
        assert write("小鱼。","小鱼。继续",3)=="STOP FOCUS"
        assert read(edit)==("小鱼。","",False)
    print("Foreground revisions and focus loss before bind, before typing and during selection passed.")


if __name__=="__main__":
    if "--fixture" not in sys.argv:
        build()
        exe=ROOT/"work"/"TestInput.exe" if "--reuse" in sys.argv else build_reader(test=True,writer=True)
        on_private_desktop(Path(__file__).resolve(),[str(exe)])
    else:
        with open(sys.argv[2],"w",encoding="utf-8") as log:
            sys.stdout=sys.stderr=log
            try:
                exercise(sys.argv[3])
            except Exception:
                traceback.print_exc()
                sys.exit(1)
