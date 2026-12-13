"""Busy ASR service handling, no hardware or user profile."""
import unittest
from unittest.mock import patch

import pywintypes
from app import Backend


def error(code, name):
    return pywintypes.error(code, name, "fixture")


class BusyPipe(unittest.TestCase):
    def test_wait_for_preceding_decode_without_resending(self):
        backend = Backend(lambda *_:None)
        with patch("ipc.request", side_effect=[error(121,"WaitNamedPipe"), error(231,"CreateFile"),
                                               {"text":"到了"}]) as request:
            self.assertEqual(backend.process("final",b"test"), {"text":"到了"})
            self.assertEqual(request.call_count,3)

    def test_bounded_even_when_busy(self):
        backend = Backend(lambda *_:None)
        with patch("ipc.request", side_effect=error(121,"WaitNamedPipe")) as request:
            with self.assertRaises(pywintypes.error):
                backend.process("final",b"test")
            self.assertEqual(request.call_count,5)

    def test_never_retry_inflight_or_preview_or_shutdown(self):
        for op, kind, code, closed in (("WriteFile","final",121,False),("ReadFile","final",231,False),
                                       ("WaitNamedPipe","preview",121,False),("WaitNamedPipe","final",2,False),
                                       ("WaitNamedPipe","final",121,True)):
            backend = Backend(lambda *_:None)
            if closed:
                backend.closed.set()
            with patch("ipc.request", side_effect=error(code,op)) as request:
                with self.assertRaises(pywintypes.error):
                    backend.process(kind,b"test")
                self.assertEqual(request.call_count,1)
