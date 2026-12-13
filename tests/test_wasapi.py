"""Exercise the native packet pump with in-process buffers, no endpoint access."""
import threading
from contextlib import nullcontext
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import numpy as np
import wasapi
from endpoints import Inputs


class NativePackets(unittest.TestCase):
    def pump(self, packets, *, cancel_at_release=False, cancel_after_packet=False, stall=False, stamps=None):
        cancel = threading.Event()
        received, released = [], []
        current = None
        src = iter(packets)
        dev = SimpleNamespace(overflowed=False)
        def next_packet(reader, ptr, count, flags, pos, clock):
            nonlocal current
            value = next(src,None)
            if value is None:
                if not stall:
                    cancel.set()
                return 0x08890001
            current, count._obj.value, flags._obj.value = value[:3]
            if len(value)>3:
                clock._obj.value = value[3]
            ptr._obj.value = current.ctypes.data if current is not None else None
            return 0
        def release(reader, size):
            if current is not None:
                current[:] = 0
            # The native COM call consumes UINT32 by value, never by reference.
            released.append(size.value)
            if cancel_at_release:
                cancel.set()
            return 0
        def accept(x):
            received.append(x)
            if stamps is not None:
                stamps.append(dev.packet_time)
            if cancel_after_packet:
                cancel.set()
        with patch.object(wasapi.ep, "_method",
                          side_effect=lambda obj,index,*args:{3:next_packet,4:release}[index]), \
             patch.object(wasapi, "_kernel", SimpleNamespace(WaitForSingleObject=lambda *_:258)):
            wasapi._pump(dev,None,None,accept,cancel.is_set)
        return received,released,dev.overflowed

    def test_first_and_partial_packets_survive_release_and_silent_regions(self):
        expected = np.linspace(-.8,.8,811,dtype="f")
        original = expected.copy()
        received,released,overflowed = self.pump([(original[:800],800,1),
                                                   (None,160,2),(original[800:],11,0)])
        self.assertEqual([len(x) for x in received],[320,320,160,160,11])
        self.assertEqual(released,[800,160,11])
        self.assertFalse(overflowed)
        self.assertFalse(original.any())
        np.testing.assert_array_equal(np.concatenate(received),np.r_[expected[:800],np.zeros(160),expected[800:]])

    def test_overflow_after_initial_packet_is_reported(self):
        got,_,flag=self.pump([(None,160,2),(None,160,3)])
        self.assertTrue(flag)
        self.assertEqual(len(got),2)

    def test_times_follow_the_first_sample_of_each_slice(self):
        stamps = []
        self.pump([(None, 800, 2, 1_000_000), (None, 160, 6, 5_000_000), (None, 20, 2)], stamps=stamps)
        self.assertEqual(stamps, [1_000_000, 1_200_000, 1_400_000, None, None])

    def test_cancelled_packet_is_released_and_never_delivered(self):
        received,released,_=self.pump([(None,160,2)],cancel_at_release=True)
        self.assertFalse(received)
        self.assertEqual(released,[160])
        received,released,_=self.pump([(None,800,2)],cancel_after_packet=True)
        self.assertEqual([len(x) for x in received],[320])
        self.assertEqual(released,[800])

    def test_invalid_pointer_size_and_empty_timeout(self):
        for items in ([(None,160,0)],[(None,32001,2)],[]):
            with self.assertRaises(OSError):
                self.pump(items,stall=True)


class OpenPolicy(unittest.TestCase):
    def setUp(self):
        self.owner = SimpleNamespace()
        self.inputs = Inputs({"bt": "DJI", "internal": "Array", "usb": "USB"}, "bt",
                             ("internal",), frozenset({"bt"}))
        self.stop = threading.Event()

    def attempt(self, key, run):
        native = SimpleNamespace(CreateEventW=lambda *_: 22, CloseHandle=lambda *_: None)
        with patch.object(wasapi, "_endpoint", return_value=nullcontext((object(), key))), \
                patch.object(wasapi, "_kernel", native), patch.object(wasapi, "_run", run):
            wasapi.capture(self.owner, key, self.inputs, self.fail, self.stop.is_set)

    def test_unsupported_speech_category_gets_one_shared_retry(self):
        for key, expected in (("bt", [14, 0]), ("internal", [13, 0]), ("usb", [0])):
            calls = []
            def run(device, owner, event, category, deliver, cancelled):
                calls.append(category)
                if category:
                    raise OSError("Unsupported property")
            self.attempt(key, run)
            self.assertEqual(calls, expected)

    def test_no_retry_on_release_or_after_stream_started(self):
        calls = []
        def run(device, owner, event, category, deliver, cancelled):
            calls.append(category)
            if len(calls) == 1:
                self.stop.set()
            else:
                owner.stream_started = True
            raise OSError("device unavailable")
        self.attempt("bt", run)
        self.stop.clear()
        with self.assertRaises(OSError):
            self.attempt("bt", run)
        self.assertEqual(calls, [14, 14])


if __name__=="__main__":
    unittest.main()
