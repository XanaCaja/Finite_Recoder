"""Fixed-size waveform history and stable time slices for the plot windows."""

from weakref import WeakValueDictionary

import numpy as np


WAVE_CAPACITY = 200000


def slice_frozen_history(data, low, high):
    times = data[:, 0]
    if high < times[0] or low > times[-1]:
        return None
    start = max(0, times.searchsorted(low, side='left') - 1)
    stop = min(len(times), times.searchsorted(high, side='right') + 1)
    return data[start:stop]


class WaveBuffer:
    """Store monotonic timestamps. All writes and window reads run on the GUI thread."""

    def __init__(self, channels, capacity=WAVE_CAPACITY):
        self.columns = channels + 1
        self.capacity = capacity
        self._data = None
        self._size = 0
        self._written = 0
        self._slices = WeakValueDictionary()

    def __len__(self):
        return self._size

    @property
    def latest(self):
        return self._data[(self._written - 1) % self.capacity] if self._size else None

    def clear(self):
        self._size = 0
        self._slices.clear()

    def append(self, timestamp, values, *, max_gap=None, interrupted=False):
        previous = self.latest
        if previous is not None:
            last = previous[0]
            if interrupted or (max_gap is not None and timestamp - last > max_gap):
                self._append((last + timestamp) / 2, np.nan)
        self._append(timestamp, values)

    def _append(self, timestamp, values):
        if self._data is None:
            # A contiguous time column allows binary searches without copying the history.
            self._data = np.empty((self.capacity, self.columns), dtype=np.float64, order='F')
        index = self._written % self.capacity
        self._data[index, 0] = timestamp
        self._data[index, 1:] = values
        self._written += 1
        self._size = min(self._size + 1, self.capacity)

    def window(self, low, high):
        if not self._size:
            return None
        oldest = (self._written - self._size) % self.capacity
        if high < self._data[oldest, 0] or low > self.latest[0]:
            return None
        first = min(self._size, self.capacity - oldest)
        times = self._data[:, 0]
        segments = (times[oldest:oldest + first], times[:self._size - first])
        # Include the points on either side so lines meet the view edges correctly.
        start = max(0, self._search(segments, low, 'left') - 1)
        stop = min(self._size, self._search(segments, high, 'right') + 1)
        return self._copy(start, stop)

    @staticmethod
    def _search(segments, value, side):
        first, wrapped = segments
        index = first.searchsorted(value, side=side)
        return index + wrapped.searchsorted(value, side=side) if index == len(first) else index

    def freeze(self):
        return self._copy(0, self._size) if self._size else None

    def _copy(self, start, stop):
        first_sample = self._written - self._size + start
        key = (first_sample, first_sample + stop - start)
        cached = self._slices.get(key)
        if cached is not None:
            return cached
        data = np.empty((stop - start, self.columns), dtype=np.float64, order='F')
        index = first_sample % self.capacity
        first = min(len(data), self.capacity - index)
        data[:first] = self._data[index:index + first]
        data[first:] = self._data[:len(data) - first]
        data.flags.writeable = False
        self._slices[key] = data
        return data
