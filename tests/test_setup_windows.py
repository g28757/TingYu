"""Exercise Machine.cs against an in-process mock of the service manager and registry."""
from pathlib import Path
import hashlib
import os
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == 'nt', 'Windows .NET Framework test')
class WindowsSetup(unittest.TestCase):
    def test_service_transaction(self):
        net = Path(os.environ['WINDIR'])/'Microsoft.NET'/'Framework64'/'v4.0.30319'
        (ROOT/'work').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='setup-fixture-安装 ',dir=ROOT/'work') as tmp:
            base = Path(tmp)
            stage = base/'stage'
            stage.mkdir()
            data = b'fixture'
            (stage/'service.py').write_bytes(data)
            manifest = base/'checksums'
            manifest.write_text(hashlib.sha256(data).hexdigest()+'  service.py\n',encoding='ascii')
            exe = base/'TestDeployment.exe'
            args = [str(net/'csc.exe'),'/nologo','/platform:x64','/codepage:65001','/utf8output',
                    '/out:'+str(exe), '/reference:'+str(net/'System.ServiceProcess.dll'),
                    '/resource:'+str(manifest)+',files',
                    str(ROOT/'installer'/'Machine.cs'),str(ROOT/'tests'/'SetupFixture.cs')]
            for command in (args, [str(exe)]):
                p = subprocess.run(command, cwd=base, timeout=45, capture_output=True,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
                self.assertEqual(p.returncode,0,(p.stdout+p.stderr).decode('utf-8','replace'))
            self.assertIn(b'rollback, repair and removal OK.',p.stdout)
