"""Persistent settings for the four waveform layouts."""

import json
import math
import re
from dataclasses import asdict, dataclass
from PySide6.QtCore import QSettings
from alicat import FLOW_NAMES

MAX_ROWS = 4
MAX_COLUMNS = 2
MAX_WINDOWS = 4
CELL_COUNT = MAX_ROWS * MAX_COLUMNS
DEFAULT_WIDTH = 1300
DEFAULT_HEIGHT = 850


@dataclass(frozen=True)
class WaveLayout:
    rows: int = MAX_ROWS
    columns: int = MAX_COLUMNS
    channels: tuple[int | str, ...] = tuple(range(1, CELL_COUNT + 1))
    seconds: float = 60.0
    width: int = DEFAULT_WIDTH
    height: int = DEFAULT_HEIGHT
    maximized: bool = False

    @property
    def cells(self):
        return tuple(row * MAX_COLUMNS + column for row in range(self.rows) for column in range(self.columns))


class WaveLayouts:
    def __init__(self, path):
        self.settings = QSettings(str(path), QSettings.Format.IniFormat)

    def contains(self, number):
        return self.settings.contains(f'window/{number}')

    def load(self, number):
        try:
            raw = json.loads(self.settings.value(f'window/{number}', '{}', type=str))
            rows, columns, channels, seconds = (raw[key] for key in ('rows', 'columns', 'channels', 'seconds'))
            if (type(rows) is int and 1 <= rows <= MAX_ROWS and type(columns) is int and 1 <= columns <= MAX_COLUMNS
                    and type(seconds) in (int, float) and 0 < seconds < math.inf and isinstance(channels, list)
                    and len(channels) == CELL_COUNT
                    and all(self.valid_channel(channel) for channel in channels)):
                width = self.dimension(raw.get('width'), DEFAULT_WIDTH)
                height = self.dimension(raw.get('height'), DEFAULT_HEIGHT)
                return WaveLayout(rows, columns, tuple(channels), seconds, width, height, raw.get('maximized') is True)
        except (ValueError, TypeError, KeyError):
            pass
        return WaveLayout()

    @staticmethod
    def valid_channel(channel):
        if type(channel) is int:
            return 0 <= channel <= CELL_COUNT + len(FLOW_NAMES)
        return isinstance(channel, str) and re.fullmatch(r'[0-9a-f]{32}:(voltage|current)', channel) is not None

    @staticmethod
    def dimension(value, default):
        return value if type(value) is int and 0 < value <= 16777215 else default

    def save(self, number, layout):
        self.settings.setValue(f'window/{number}', json.dumps(asdict(layout)))
        self.settings.sync()
        return self.settings.status() == QSettings.Status.NoError
