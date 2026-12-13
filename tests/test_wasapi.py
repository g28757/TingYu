"""Exercise the native packet pump with in-process buffers, no endpoint access."""
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import numpy as np
import wasapi


class NativePackets(unittest.TestCase):
    def pump(self, packets, *, cancel_at_release=False, cancel_after_packet=False, stall=False):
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
            current, count._obj.value, flags._obj.value = value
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


if __name__=="__main__":
    unittest.main()
