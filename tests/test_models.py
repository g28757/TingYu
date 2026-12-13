"""Exercise the dispatch and fallback without loading any model weights."""
import tempfile
from threading import Event
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

import numpy as np
from engine import Engine, packet
from fusion import combine


class TestSelection(TestCase):
    def setUp(self):
        self.engine = Engine(Path(tempfile.gettempdir()))
        self.addCleanup(self.engine.cpu_worker.shutdown)
        self.engine.preview = SimpleNamespace(device='NPU', transcribe=Mock(return_value='预览'))
        self.engine.final = SimpleNamespace(device='GPU', transcribe=Mock(return_value='原模型'))
        self.engine.fire = SimpleNamespace(device='CPU', transcribe=Mock(return_value='新模型'))
        self.engine.ready = True
        self.audio = np.full(32000, .2, dtype='f')

    def test_original_wire_format_and_user_prompt(self):
        self.assertEqual(packet(self.audio)[:2], b'\x00\x00')
        data = packet(self.audio, '听屿 OpenVINO')
        self.assertEqual(self.engine.process('final',data)['source'],'qwen')
        self.assertEqual(self.engine.final.transcribe.call_args.args[1], '听屿 OpenVINO')
        self.engine.fire.transcribe.assert_not_called()

    def test_preview_is_unchanged(self):
        self.assertEqual(self.engine.process('preview',packet(self.audio))['source'],'sense')
        self.engine.final.transcribe.assert_not_called()
        self.engine.fire.transcribe.assert_not_called()
        self.assertIsNone(self.engine._recovery)

    @patch('engine.time.sleep')
    @patch('benchmark.sample')
    @patch('sense.Preview')
    def test_preview_recovers_without_blocking_cpu_or_final(self, build, sample, sleep):
        warming, release = Event(), Event()

        def warm(_audio):
            warming.set()
            release.wait(3)
            return '校准'

        data = packet(self.audio)
        self.engine.preview.transcribe.side_effect = RuntimeError()
        cpu = SimpleNamespace(device='CPU', transcribe=Mock(return_value='备用'))
        npu = SimpleNamespace(device='NPU', transcribe=Mock(side_effect=warm))
        build.side_effect = [cpu, npu]
        try:
            self.assertEqual(self.engine.process('preview', data)['text'], '备用')
            self.assertTrue(warming.wait(2))
            self.assertEqual(self.engine.status()['preview'], 'CPU')
            self.assertEqual(self.engine.process('preview', data)['text'], '备用')
            self.assertEqual(self.engine.process('final', data)['source'], 'qwen')
            self.assertFalse(release.is_set())
        finally:
            release.set()
            self.engine._recovery.join(3)
        self.assertIs(self.engine.preview, npu)
        self.assertEqual(build.call_count, 2)
        sample.assert_called_once_with('zh')
        npu.transcribe.assert_called_once_with(sample.return_value)
        sleep.assert_called_once_with(10)

    @patch('engine.time.sleep')
    @patch('benchmark.sample')
    @patch('sense.Preview')
    def test_bad_calibration_stays_on_cpu_and_stops_retrying(self, build, sample, sleep):
        self.engine.preview.transcribe.side_effect = RuntimeError('private audio')
        cpu = SimpleNamespace(device='CPU', transcribe=Mock(return_value='备用'))
        empty = SimpleNamespace(device='NPU', transcribe=Mock(return_value='  '))
        build.side_effect = [cpu, RuntimeError('private text'), empty, empty]
        with self.assertLogs(level='WARNING') as logs:
            self.engine.process('preview', packet(self.audio))
            worker = self.engine._recovery
            worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertEqual(self.engine.process('preview', packet(self.audio))['text'], '备用')
        self.assertIs(self.engine._recovery, worker)
        self.assertIs(self.engine.preview, cpu)
        self.assertEqual(sleep.call_args_list, [call(10), call(30), call(120)])
        self.assertEqual(build.call_count, 4)
        self.assertNotIn('private', ''.join(logs.output))

    def test_parallel_recognition(self):
        self.engine.fire.transcribe.return_value = '这是新模型'
        self.engine.final.transcribe.return_value = '这是原模型。'
        data = packet(self.audio,'词典',model='dual')
        self.assertEqual(self.engine.status()['models'],['dual','qwen'])
        self.assertEqual(self.engine.process('final',data),dict(text='这是新模型。',source='dual'))
        self.assertEqual(self.engine.final.transcribe.call_args.args[1], '词典')
        self.assertIs(self.engine.final.transcribe.call_args.args[0],self.engine.fire.transcribe.call_args.args[0])

    def test_fusion(self):
        self.assertEqual(combine('THE TEST', 'The test.'), 'The test.')
        self.assertEqual(combine('今天用 AI学习', '今天用哎呀学习。'), '今天用 AI 学习。')
        self.assertEqual(combine('会在十点开会', '会在 10:00 开会。'), '会在 10:00 开会。')
        self.assertEqual(combine('打开听雨程序','打开听屿程序。','阿尔法、听屿'), '打开听屿程序。')
        self.assertEqual(combine('打开文件夹','目录丢失。'), '目录丢失。')
        self.assertEqual(combine('补全 PYTHON 代码','补全 Python 代码。'), '补全 Python 代码。')

    def test_fallback(self):
        data = packet(self.audio,'词典', model='dual')
        self.engine.fire.transcribe.side_effect = RuntimeError()
        self.assertEqual(self.engine.process('final',data)['source'],'qwen')
        self.assertEqual(self.engine.final.transcribe.call_args.args[1],'词典')
        self.engine.fire.transcribe.side_effect = None
        self.engine.final.transcribe.return_value = ''
        self.assertEqual(self.engine.process('final',data)['source'],'fire')
        self.engine.final.transcribe.return_value = '定稿'
        self.engine.fire = None
        self.assertNotIn('dual',self.engine.status()['models'])
        self.assertEqual(self.engine.process('final',data)['source'],'qwen')

    def test_reject_unknown_request(self):
        with self.assertRaises(ValueError):
            self.engine.process('final', b'\x00\xf0'+packet(self.audio)[2:])
