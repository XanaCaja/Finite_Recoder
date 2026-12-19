"""Stream monitor data to CSV while keeping disk I/O off the GUI thread."""

import csv
import math
import queue
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from PySide6 import QtCore


MAX_PENDING_ROWS = 4096
COMMAND_RESERVE = 16


class MonitorFileWriter(QtCore.QThread):
    opened = QtCore.Signal(object)
    saved = QtCore.Signal(object)
    failed = QtCore.Signal(object, str)

    def __init__(self, channel_names, parent=None):
        super().__init__(parent)
        self.commands = queue.Queue(MAX_PENDING_ROWS + COMMAND_RESERVE)
        self.channel_count = len(channel_names)
        self.header = ('time_utc', 'elapsed_s', 'source', *channel_names, 'alicat_volume', 'alicat_mass',
                       'alicat_volume_unit', 'alicat_mass_unit', 'alicat_status', 'power_id', 'power_name',
                       'power_model', 'power_voltage_v', 'power_current_a')

    def enqueue(self, action, path, payload=None):
        self.commands.put_nowait((action, path, payload))

    def row(self, start, offset, timestamp, source, readings, units, flags, device=()):
        utc = datetime.fromtimestamp(timestamp + offset, timezone.utc).isoformat(timespec='microseconds')
        values = [value if math.isfinite(value) else '' for value in readings]
        head = (utc, f'{timestamp - start:.6f}', source)
        dl350 = tuple(values) if source == 'DL350' else ('',) * self.channel_count
        alicat = (*values, *units, ' '.join(flags)) if source == 'Alicat' else ('',) * 5
        power = (*device, *values) if source == 'Power' else ('',) * 5
        return (*head, *dl350, *alicat, *power)

    def run(self):
        file = None
        path = None
        writer = None
        start = offset = next_flush = 0.0
        while not self.isInterruptionRequested() or not self.commands.empty():
            try:
                action, target, payload = self.commands.get(timeout=0.1)
            except queue.Empty:
                action, target, payload = None, None, None
            try:
                if action == 'open':
                    target.parent.mkdir(parents=True, exist_ok=True)
                    file = target.open('x', encoding='utf-8-sig', newline='')
                    path = target
                    start, offset = payload
                    writer = csv.writer(file)
                    writer.writerow(self.header)
                    file.flush()
                    next_flush = time.monotonic() + 1
                    self.opened.emit(path)
                elif action == 'row' and file is not None and target == path:
                    writer.writerow(self.row(start, offset, *payload))
                elif action == 'close' and file is not None and target == path:
                    file.close()
                    file, path, writer = None, None, None
                    self.saved.emit(target)
                now = time.monotonic()
                if file is not None and now >= next_flush:
                    file.flush()
                    next_flush = now + 1
            except (OSError, csv.Error, UnicodeError) as error:
                self.failed.emit(path or target, str(error))
                if file is not None:
                    try:
                        file.close()
                    except OSError:
                        pass
                file, path, writer = None, None, None

        if file is not None:
            try:
                file.close()
            except OSError as error:
                self.failed.emit(path, str(error))
            else:
                self.saved.emit(path)


class MonitorStorage(QtCore.QObject):
    changed = QtCore.Signal(str)
    message = QtCore.Signal(str)

    def __init__(self, directory, channel_names, parent=None):
        super().__init__(parent)
        self.directory = Path(directory)
        self.writer = MonitorFileWriter(channel_names, self)
        self.writer.opened.connect(self.file_opened)
        self.writer.saved.connect(self.file_saved)
        self.writer.failed.connect(self.file_failed)
        self.monitoring = False
        self.path = None
        self.last_path = None
        self.started = 0.0
        self.has_error = False

    def set_monitoring(self, enabled):
        if enabled == self.monitoring:
            return
        self.monitoring = enabled
        if enabled:
            self.start()
        else:
            self.stop()

    def toggle(self):
        if self.path is not None:
            self.stop()
        elif self.monitoring:
            self.start()

    def start(self):
        self.has_error = False
        if self.writer.commands.qsize() >= MAX_PENDING_ROWS + COMMAND_RESERVE - 1:
            self.file_failed(None, '保存队列仍在处理，请稍后新建文件')
            return
        name = f'monitor_{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:8]}.csv'
        self.path = self.directory / name
        self.last_path = self.path
        self.started = time.monotonic()
        self.writer.enqueue('open', self.path, (self.started, time.time() - self.started))
        if not self.writer.isRunning():
            self.writer.start()
        self.changed.emit(f'正在创建文件 · {name}')

    def stop(self):
        if self.path is None:
            self.changed.emit('监测数据未在保存' if not self.has_error else '保存已中止，请查看日志')
            return
        path = self.path
        self.path = None
        self.writer.enqueue('close', path)
        self.changed.emit(f'已停止接收新记录，正在写完文件 · {path.name}')

    def record(self, timestamp, source, values, units=(), status=(), device=()):
        if self.path is None or timestamp < self.started:
            return
        if self.writer.commands.qsize() >= MAX_PENDING_ROWS:
            self.stop()
            self.file_failed(None, '磁盘写入跟不上，已停止接收新记录，之前入队的数据会继续写完')
            return
        self.writer.enqueue('row', self.path, (timestamp, source, tuple(values), units, status, device))

    def file_opened(self, path):
        self.message.emit(f'监测数据开始保存：{path}')
        if self.path == path:
            self.changed.emit(f'正在保存 · {path.name}')

    def file_saved(self, path):
        self.message.emit(f'监测数据文件已写完：{path}')
        if self.path is None and not self.has_error and path == self.last_path:
            self.changed.emit(f'已保存 · {path.name}')

    def file_failed(self, path, error):
        self.message.emit(f'监测数据保存失败：{error}' + (f' · {path}' if path else ''))
        if path is None or path == self.last_path:
            self.path = None
            self.has_error = True
            self.changed.emit('保存已中止，请查看日志')

    def shutdown(self):
        self.set_monitoring(False)
        if self.writer.isRunning():
            self.writer.requestInterruption()
        return self.writer.isRunning()
