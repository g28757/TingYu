"""Small, non-executable protocol for local PCM. No TCP socket, no pickle."""
from __future__ import annotations

import json
import struct
import time

import pywintypes
import win32file as wf
import win32pipe as wp
import win32security as ws
import win32service as scm

SERVICE = 'TingYuASR'
PIPE = r'\\.\pipe\TingYu-ASR-v1-'
LIMIT = 16_000 * 24 * 2 + 2048


def service_pid():
    try:
        manager = scm.OpenSCManager(None, None, scm.SC_MANAGER_CONNECT)
        service = scm.OpenService(manager, SERVICE, scm.SERVICE_QUERY_STATUS)
        return scm.QueryServiceStatusEx(service)['ProcessId']
    except pywintypes.error:
        return 0


def create_pipe(name, sid):
    sa = pywintypes.SECURITY_ATTRIBUTES()
    # Local Service, SYSTEM and the selected account. Never accept network requests.
    descriptor = f'D:P(A;;GA;;;LS)(A;;GA;;;SY)(A;;GRGW;;;{sid})'
    sa.SECURITY_DESCRIPTOR = ws.ConvertStringSecurityDescriptorToSecurityDescriptor(descriptor, 1)
    mode = wp.PIPE_TYPE_BYTE | wp.PIPE_READMODE_BYTE | wp.PIPE_WAIT | wp.PIPE_REJECT_REMOTE_CLIENTS
    return wp.CreateNamedPipe(PIPE + name, wp.PIPE_ACCESS_DUPLEX | wp.FILE_FLAG_FIRST_PIPE_INSTANCE,
                              mode, 1, 65536, LIMIT+4, 500, sa)


def receive(handle, limit, timeout):
    end = time.monotonic() + timeout

    def read(count):
        result = bytearray()
        while len(result) < count:
            available = wp.PeekNamedPipe(handle, 0)[1]
            if available:
                result.extend(wf.ReadFile(handle, min(available, count - len(result)))[1])
            elif time.monotonic() > end:
                raise TimeoutError('识别服务超时')
            else:
                time.sleep(0.006)
        return bytes(result)
    size, = struct.unpack('<I', read(4))
    if size > limit:
        raise ValueError('数据过长')
    return read(size)


def send(handle, data):
    wf.WriteFile(handle, struct.pack('<I', len(data)) + data)


def bind(name, sid, timeout=6.0):
    # The last client may still hold its handle while SCM restarts the server.
    # Keep FILE_FLAG_FIRST_PIPE_INSTANCE and the original ACL on every attempt.
    end = time.monotonic() + timeout
    while True:
        try:
            return create_pipe(name, sid)
        except pywintypes.error as e:
            if e.winerror not in (5, 231) or time.monotonic() >= end:
                raise
            time.sleep(0.08)


def serve(name, pipe, process):
    while True:
        try:
            try:
                wp.ConnectNamedPipe(pipe, None)
            except pywintypes.error as e:
                if e.winerror != 535:  # already connected
                    raise
            data = receive(pipe, LIMIT, 4)
            try:
                reply = process(name, data)
            except Exception as e:
                reply = {'error': '本地识别失败，请重试', 'type': type(e).__name__}
            send(pipe, json.dumps(reply, ensure_ascii=False).encode())
            wf.FlushFileBuffers(pipe)
        except (pywintypes.error, TimeoutError, ValueError):
            pass
        finally:
            try:
                wp.DisconnectNamedPipe(pipe)
            except pywintypes.error:
                pass
            data = reply = None


def request(name, data=b'', pid=None):
    if len(data) > LIMIT:
        raise ValueError('单段音频超长')
    expected = pid or service_pid()
    if not expected:
        raise RuntimeError('听屿服务尚未启动')
    address = PIPE + name
    wp.WaitNamedPipe(address, 1500)
    # SECURITY_SQOS_PRESENT | SECURITY_ANONYMOUS
    handle = wf.CreateFile(address, 0xC0000000, 0, None, 3, 0x100000, None)
    try:
        if wp.GetNamedPipeServerProcessId(handle) != expected:
            raise PermissionError('服务身份不匹配')
        send(handle, data)
        resp = json.loads(receive(handle, 64000, 8 if name == 'preview' else 75))
    finally:
        handle.Close()
    if 'error' in resp:
        raise RuntimeError(resp['error'])
    return resp
