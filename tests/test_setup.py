"""Network-free tests for the exact worker bundled into the Windows installer."""
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from tempfile import TemporaryDirectory
import hashlib
import io
import zipfile

from installer import payload


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Reply(io.BytesIO):
    def __init__(self, data, start=0, end=None, downgrade=False, invalid=False):
        end = end if end is not None else len(data)
        super().__init__(data[start:end])
        self.status = 206
        self.headers = {'Content-Range': f'bytes {start}-{end-1}/{len(data)}'}
        if invalid:
            self.headers.clear()
        self.downgrade = downgrade

    def geturl(self):
        return 'http://example.invalid' if self.downgrade else 'https://example.invalid'


class TestSetup(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)/'安装测试'
        self.folder.mkdir()
        self.out = self.folder/'model.onnx'
        self.data = b'abcdefgABCDEFG987'
        self.info = dict(source='hf', path='demo/model.onnx', size=len(self.data), sha256=sha(self.data),
                         blocks=[sha(self.data[n:n+7]) for n in range(0,len(self.data),7)])
        self.fetch = payload.Fetcher(len(self.data), self.folder/'cancel')
        self.enterContext(patch.object(payload, 'BLOCK', 7))
        self.enterContext(patch.object(payload, 'emit'))
        self.enterContext(patch.object(payload.time, 'sleep'))
        self.calls = []
        self.network = self.enterContext(patch.object(payload,'urlopen',side_effect=self.reply))

    def reply(self, request, timeout):
        self.calls.append(request.full_url)
        value = request.get_header('Range')
        if not value:
            return Reply(self.data)
        start, end = value[6:].split('-')
        return Reply(self.data,int(start),int(end)+1)

    def test_correct_block_not_repeated_and_corrupt_block_repaired(self):
        partial = self.out.with_name('model.onnx.part')
        partial.write_bytes(b'abcdefgBROKEN!987')
        self.fetch.fetch(self.out,self.info,True)
        self.assertEqual(self.out.read_bytes(),self.data)
        self.assertFalse(partial.exists())
        self.assertEqual(self.network.call_count,1)
        self.assertEqual(self.network.call_args.args[0].get_header('Range'),'bytes=7-13')
        self.assertEqual(self.fetch.done,len(self.data))

    def test_full_resumption_and_large_file_hash(self):
        self.out.with_name('model.onnx.part').write_bytes(self.data)
        self.fetch.fetch(self.out,self.info,True)
        self.network.assert_not_called()
        self.assertEqual(payload.digest(self.out),sha(self.data))
        self.assertEqual(self.fetch.done,len(self.data))

    def test_verified_cache_is_offline(self):
        self.out.write_bytes(self.data)
        self.fetch.fetch(self.out,self.info,True)
        self.network.assert_not_called()

    def test_move_only_after_complete_validation(self):
        self.out.write_bytes(b'previous')
        self.info['sha256'] = '0'*64
        with self.assertRaises(ValueError):
            self.fetch.fetch(self.out,self.info,True)
        self.assertEqual(self.out.read_bytes(),b'previous')

    def test_reject_bad_response_and_try_other_source(self):
        replies = [Reply(self.data,downgrade=True), Reply(b'X'+self.data[1:]), Reply(self.data)]
        self.network.side_effect = replies
        self.fetch.fetch(self.out,self.info)
        self.assertEqual(self.out.read_bytes(),self.data)
        self.assertEqual(self.fetch.done,len(self.data))
        self.assertIn('hf-mirror.com',self.network.call_args_list[0].args[0].full_url)
        self.assertIn('huggingface.co',self.network.call_args_list[1].args[0].full_url)

    def test_range_start_must_match(self):
        self.network.side_effect=lambda *a,**kw: Reply(self.data, invalid=True)
        with self.assertRaises(OSError):
            self.fetch.fetch(self.out,self.info,True)
        self.assertFalse(self.out.exists())

    def test_abort_does_not_erase_existing_progress(self):
        partial = self.out.with_name('model.onnx.part')
        partial.write_bytes(self.data[:7])
        self.fetch.stop_file.touch()
        with self.assertRaises(payload.Cancelled):
            self.fetch.fetch(self.out,self.info,True)
        self.network.assert_not_called()
        self.assertEqual(partial.read_bytes(),self.data[:7])

    def test_origin_preference(self):
        self.fetch.first = 'origin'
        self.fetch.fetch(self.out,self.info)
        self.assertIn('huggingface.co',self.calls[0])

    def test_timeout_continues_from_exact_offset_on_alternate_host(self):
        self.network.side_effect = [Reply(self.data[:6]), Reply(self.data,6)]
        self.fetch.fetch(self.out,self.info)
        retry = self.network.call_args_list[1].args[0]
        self.assertEqual(retry.get_header('Range'), 'bytes=6-16')
        self.assertIn('huggingface.co', retry.full_url)
        self.assertEqual(self.out.read_bytes(), self.data)
        self.assertEqual(self.fetch.done, len(self.data))

    def test_reject_archive_traversal(self):
        for name in ('/bad.exe', '../exit', 'a/../b', r'..\exit', 'C:bad', r'\\share\test', 'a:b'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                payload.safe(self.folder,name)
        self.assertEqual(payload.safe(self.folder,'valid/file.txt'),self.folder/'valid/file.txt')

    def test_refuse_modified_wheel_before_unpacking(self):
        wheel = self.folder/'mock.whl'
        with zipfile.ZipFile(wheel,'w') as z:
            z.writestr('foo.py',b'data')
        bad = dict(file=wheel.name,sha256='0'*64,size=wheel.stat().st_size)
        with self.assertRaises(ValueError):
            payload.wheel_tree([bad],self.folder,self.folder/'runtime',self.folder/'tools')
        self.assertFalse((self.folder/'runtime').exists())

    def test_pins_are_unique_and_only_wheels(self):
        base=Path(__file__).resolve().parents[1]/'installer'
        wheels=payload.wheel_info(base)
        self.assertEqual(len({item['file'] for item in wheels}),len(wheels))
        for row in wheels:
            self.assertRegex(row['path'],r'^[a-f0-9]{2}/[a-f0-9]{2}/[a-f0-9]+/[^/]+\.whl$')
            self.assertEqual(row['path'].split('/')[-1],row['file'])
            self.assertRegex(row['sha256'],r'^[0-9a-f]{64}$')
