"""The local ASR channel must retain single-owner behavior across an upgrade."""
import os
import threading
import unittest
from unittest.mock import patch
import uuid

import pywintypes
import win32api
import win32security as security
import ipc


class PipeStartup(unittest.TestCase):
    def test_wait_for_first_instance_without_weakening_identity(self):
        token = security.OpenProcessToken(win32api.GetCurrentProcess(), 8)
        try:
            sid = security.ConvertSidToStringSid(
                security.GetTokenInformation(token,security.TokenUser)[0])
        finally:
            token.Close()
        with patch.object(ipc, "PIPE", r"\\.\pipe\TingYu-unittest-" + uuid.uuid4().hex + "-"):
            first = ipc.create_pipe("status",sid)
            try:
                with self.assertRaises(pywintypes.error):
                    ipc.bind("status",sid,timeout=0)
                release = threading.Timer(.12,first.Close)
                release.start()
                try:
                    following = ipc.bind("status",sid,timeout=2.)
                    try:
                        with self.assertRaises(pywintypes.error):
                            ipc.create_pipe("status",sid)
                        self.assertEqual(ipc.wp.GetNamedPipeServerProcessId(following),os.getpid())
                    finally:
                        following.Close()
                finally:
                    release.join()
            finally:
                if int(first):
                    first.Close()

    def test_unrelated_configuration_failure_is_reported_immediately(self):
        invalid = pywintypes.error(87,"CreateNamedPipe","Invalid parameter")
        with patch.object(ipc,"create_pipe",side_effect=invalid) as create:
            with self.assertRaises(pywintypes.error) as failure:
                ipc.bind("test","test")
            self.assertEqual(failure.exception.winerror,87)
            create.assert_called_once()


if __name__=="__main__":
    unittest.main()
