"""No real device, keyboard or user profile. Inject packets at OS capture boundaries."""
from contextlib import ExitStack
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import numpy as np

import desktop
from endpoints import Inputs
from memory import Memory
from stream import Session
from wasapi import TICKS_PER_SAMPLE


BT, ARRAY, USB = ("wasapi:{0.0.1.00000000}.{" + c * 8 + "}" for c in "abc")
NAMES = {BT: "DJI Mic Mini 2 Hands-Free", ARRAY: "Array", USB: "USB"}
DEVICES = Inputs(NAMES, BT, (ARRAY,), frozenset({BT}))


class LeadPolicy(unittest.TestCase):
    def test_default_off_and_persisted_only_with_a_real_boolean(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "profile.bin"
            settings = Memory(path)
            self.assertIs(settings.settings["builtin_lead"], False)
            for flag in (True, "true", 1, None, False):
                settings.update_settings({"builtin_lead": flag})
                self.assertIs(Memory(path).settings["builtin_lead"], flag is True)

    def test_ambiguous_builtin_missing_or_non_bt_never_opens_a_second_input(self):
        self.assertEqual(DEVICES.lead_for(-1), ARRAY)
        self.assertEqual(DEVICES.lead_for(BT), ARRAY)
        for device in (ARRAY, USB, "removed"):
            self.assertIsNone(DEVICES.lead_for(device))
        for snapshot in (Inputs(NAMES, BT), Inputs({BT:"Bluetooth"}, BT, (ARRAY,), frozenset({BT})),
                         Inputs(NAMES, BT, (ARRAY,USB), frozenset({BT})),
                         Inputs(NAMES, BT, (BT,), frozenset({BT})),
                         Inputs(NAMES, USB, (ARRAY,), frozenset({BT}))):
            self.assertIsNone(snapshot.lead_for(-1))

    def test_exact_overlap_spanning_two_packets_is_removed_once(self):
        cut = desktop._MicHandoff()
        x = np.sin(.003*np.arange(960)).astype("f")
        start = 20_000_000
        cut.prefix(x[:320], start)
        cut.prefix(x[320:640], start+320*TICKS_PER_SAMPLE)
        out = [x[:640], cut.primary(x[400:560],start+400*TICKS_PER_SAMPLE),
               cut.primary(x[560:720],start+560*TICKS_PER_SAMPLE),
               cut.primary(x[720:],start+720*TICKS_PER_SAMPLE)]
        merged = np.concatenate(out)
        self.assertEqual(len(merged),len(x))
        np.testing.assert_allclose(merged, x, atol=.02)
        np.testing.assert_array_equal(merged[656:], x[656:])
        self.assertTrue(cut.stopped())

    def test_unknown_discontinuous_and_far_apart_clocks_preserve_audio(self):
        for offset in (None, -8_000_000, 50_000_000):
            cut = desktop._MicHandoff()
            cut.prefix(np.ones(320,"f"), 10_000_000)
            data = np.full(160, -.5, "f")
            out = cut.primary(data, offset and 10_000_000+offset)
            self.assertEqual(len(out),len(data))
            self.assertTrue(np.all(out[16:]==-.5))
            self.assertTrue(np.isfinite(out).all())
            self.assertTrue(np.all(data==-.5))


class TwoDevices(unittest.TestCase):
    def setUp(self):
        self.mic = desktop.Microphone()
        self.mic.inputs = DEVICES
        self.calls, self.errors, self.heard, self.switches = [], [], [], []
        self.first, self.switched, self.failed = [threading.Event() for _ in range(3)]
        self.release, self.emitted, self.array_closed = [threading.Event() for _ in range(3)]
        self.allow_array, self.done = threading.Event(), threading.Event()
        self.allow_array.set()
        self.array_fails = self.main_fails = False
        self.actual = BT
        self.session = Session(None, None, "", None, None, None, self.fail_capture)
        self.session.feed = self.receive
        self.fakes = ExitStack()
        self.addCleanup(self.fakes.close)
        self.fakes.enter_context(patch("wasapi.capture", side_effect=self.capture))
        self.fakes.enter_context(patch("endpoints.scan", return_value=DEVICES))
        self.pa = self.fakes.enter_context(patch.object(self.mic._device, "start"))
        self.addCleanup(self.close)

    def close(self):
        self.mic.shutdown()
        self.done.set()
        self.allow_array.set()
        self.release.set()
        for pool in (self.mic._direct, self.mic._lead, self.mic._io):
            pool.shutdown(wait=True)

    def receive(self, frame):
        self.heard.append((self.mic.using_builtin, frame.copy()))
        self.first.set()

    def fail_capture(self, msg):
        self.errors.append(msg)
        self.failed.set()

    def capture(self, owner, key, known, publish, cancelled, *, on_resolved=None):
        key = self.actual if key == -1 else key
        owner.active_key, owner.active_name = key, known.names[key]
        self.calls.append(key)
        if on_resolved:
            on_resolved(key)
        if key == ARRAY:
            try:
                self.allow_array.wait(3)
                if self.array_fails:
                    raise OSError("Unplugged array")
                owner.packet_time = 1_000_000
                publish(np.full(160,.1,'f'))
                while not cancelled() and not self.done.wait(.002):
                    pass
                publish(np.full(160,.8,'f'))  # Late driver, deliberately wrong.
            finally:
                self.array_closed.set()
        else:
            self.release.wait(3)
            if self.main_fails:
                raise OSError("Unplugged Bluetooth")
            owner.packet_time = 1_100_000
            publish(np.full(160,.2,'f'))
            self.emitted.set()

    def start(self, enable=True):
        def switched():
            self.switches.append(self.mic.using_builtin)
            self.switched.set()
        self.session.open_input(self.mic, -1, switched, builtin_lead=enable)

    def test_ordinary_session_never_requests_array_or_reacts_to_a_name(self):
        self.release.set()
        self.start(False)
        self.assertTrue(self.emitted.wait(2))
        self.assertEqual(self.calls,[BT])
        self.assertFalse(self.mic.using_builtin)

    def test_actual_default_wins_over_stale_cached_bt(self):
        self.actual = USB
        self.release.set()
        self.start()
        self.assertTrue(self.emitted.wait(2))
        self.assertEqual(self.calls,[USB])

    def test_recheck_prevents_stale_or_swapped_array(self):
        with patch("endpoints.scan", return_value=Inputs(NAMES,BT,(USB,),frozenset({BT}))):
            self.start()
            self.mic._lead.submit(lambda:None).result(timeout=1)
            self.release.set()
            self.assertTrue(self.emitted.wait(2))
        self.assertEqual(self.calls,[BT])

    def test_prefix_then_bt_one_switch_no_interleaving(self):
        self.start()
        self.assertTrue(self.first.wait(2))
        self.assertEqual(self.mic.active_key,BT)
        self.assertEqual(self.mic.active_name,NAMES[BT])
        self.assertTrue(self.mic.using_builtin)
        self.release.set()
        self.assertTrue(self.emitted.wait(2) and self.array_closed.wait(2))
        self.assertEqual(self.switches,[False])
        self.assertEqual([lead for lead,_ in self.heard],[True,False])
        self.assertAlmostEqual(float(self.heard[0][1][0]),.1)
        self.assertAlmostEqual(float(self.heard[1][1][-1]),.2)
        self.assertFalse(self.errors)
        self.pa.assert_not_called()

    def test_quick_release_while_bt_starts_keeps_only_the_prefix(self):
        self.start()
        self.assertTrue(self.first.wait(2))
        self.mic.stop()
        self.release.set()
        self.assertTrue(self.emitted.wait(2) and self.array_closed.wait(2))
        self.assertEqual(len(self.heard),1)
        self.assertFalse(self.switches or self.errors or self.mic.using_builtin)
        self.pa.assert_not_called()

    def test_primary_wins_race_and_rejects_late_array(self):
        self.allow_array.clear()
        self.start()
        self.release.set()
        self.assertTrue(self.emitted.wait(2))
        self.allow_array.set()
        self.mic._lead.submit(lambda:None).result(timeout=1)
        self.assertEqual([lead for lead,_ in self.heard],[False])
        self.assertFalse(self.switches or self.errors)

    def test_missing_array_leaves_bt_untouched(self):
        self.array_fails = True
        self.start()
        self.assertTrue(self.array_closed.wait(2))
        self.release.set()
        self.assertTrue(self.emitted.wait(2))
        self.assertEqual([lead for lead,_ in self.heard],[False])
        self.assertFalse(self.errors)
        self.pa.assert_not_called()

    def test_no_silent_route_change_after_partial_audio(self):
        self.main_fails = True
        self.start()
        self.assertTrue(self.first.wait(2))
        self.release.set()
        self.assertTrue(self.failed.wait(2) and self.array_closed.wait(2))
        self.assertEqual(len(self.heard),1)
        self.pa.assert_not_called()

    def test_bounded_prefix_when_bt_never_arrives(self):
        with patch.object(desktop._MicHandoff, "LIMIT", .15):
            self.start()
            self.assertTrue(self.first.wait(2))
            self.assertTrue(self.array_closed.wait(2) and self.failed.wait(2))
            self.release.set()
            self.assertTrue(self.emitted.wait(2))
        self.assertEqual(len(self.heard),1)
        self.assertEqual(len(self.errors),1)
        self.pa.assert_not_called()


if __name__ == "__main__":
    unittest.main()
