import unittest

import numpy as np

from wave_buffer import WaveBuffer, slice_frozen_history


class WaveBufferTests(unittest.TestCase):
    def test_wrapped_history_returns_ordered_points_with_edges(self):
        buffer = WaveBuffer(1, capacity=5)
        for sample in range(8):
            buffer.append(sample, (sample * 2,))

        self.assertIsNone(buffer.window(0, 2))
        self.assertIsNone(buffer.window(8, 9))
        data = buffer.window(4.2, 5.1)
        np.testing.assert_equal(data, [[4, 8], [5, 10], [6, 12]])
        self.assertIs(data, buffer.window(4.2, 5.1))
        buffer.append(8, (16,))
        self.assertIs(data, buffer.window(4.2, 5.1))

    def test_freeze_keeps_gaps_and_prevents_live_overwrites(self):
        buffer = WaveBuffer(1, capacity=3)
        buffer.append(1, (2,))
        buffer.append(4, (8,), max_gap=1)
        frozen = buffer.freeze()
        np.testing.assert_equal(frozen, [[1, 2], [2.5, np.nan], [4, 8]])
        for sample in range(5, 8):
            buffer.append(sample, (sample * 2,))
        self.assertIsNone(buffer.window(1, 4))
        np.testing.assert_equal(slice_frozen_history(frozen, 1, 2), [[1, 2], [2.5, np.nan]])
        self.assertFalse(frozen.flags.writeable)
        buffer.clear()
        self.assertIsNone(buffer.freeze())
        buffer.append(0, (12,))
        np.testing.assert_equal(buffer.window(0, 0), [[0, 12]])
