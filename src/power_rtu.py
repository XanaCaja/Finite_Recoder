"""HSPY serial monitoring and verified voltage/current writes."""

import re
import struct
import time
from contextlib import closing
from dataclasses import dataclass
from queue import Empty, Full, Queue
from threading import Event

from PySide6 import QtCore

import alicat
from power_models import MODELS


@dataclass(frozen=True)
class PowerProfile:
    uid: str
    name: str
    model: str = ''
    port: str = ''
    baud: int = 9600
    address: int = 0
    base: int = 0
    interval: float = 1.0
    enabled: bool = False

    def validate(self, require_connection=True):
        if not re.fullmatch(r'[0-9a-f]{32}', self.uid) or not self.name:
            raise ValueError('缺少电源编号或名称')
        if not 300 <= self.baud <= 1000000 or self.base not in (0, 0x1000) or not 0.2 <= self.interval <= 60:
            raise ValueError('波特率、地址段或采集周期无效')
        if self.model and self.model not in MODELS:
            raise ValueError('电源型号未受支持')
        if self.port and not re.fullmatch(r'COM[1-9][0-9]*', self.port):
            raise ValueError('请填写实际 COM 口')
        if type(self.address) is not int or not 0 <= self.address <= 255:
            raise ValueError('通讯地址应在 0～255 之间')
        if require_connection and (not self.port or not self.model):
            raise ValueError('请选择电源型号和实际 COM 口。')


def crc16(data):
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def packet(address, function, register, value):
    payload = struct.pack('>BBHH', address, function, register, value)
    return payload + struct.pack('<H', crc16(payload))


class PowerLink:
    def __init__(self, port, profile, stopping):
        self.port = port
        self.profile = profile
        self.stopping = stopping

    def exchange(self, function, offset, value):
        profile = self.profile
        self.port.reset_input_buffer()
        if self.stopping.wait(max(0.006, 42 / profile.baud)):
            raise InterruptedError()
        request = packet(profile.address, function, profile.base + offset, value)
        if self.port.write(request) != len(request):
            raise OSError('请求未完整发送')
        response = bytearray()
        expected = 3
        deadline = time.monotonic() + max(0.8, (len(request) + (2 * value + 5 if function == 3 else 8)) * 12 / profile.baud + 0.3)
        while len(response) < expected:
            if self.stopping.is_set():
                raise InterruptedError()
            if time.monotonic() >= deadline:
                raise TimeoutError('等待电源应答超时')
            response.extend(self.port.read(expected - len(response)))
            if len(response) >= 3:
                expected = 5 if response[1] & 0x80 else (8 if function == 6 else response[2] + 5)
                if not 5 <= expected <= 255:
                    raise ValueError('电源回包长度无效')
        if crc16(response[:-2]) != int.from_bytes(response[-2:], 'little') or response[0] != profile.address:
            raise ValueError('电源回包 CRC 或设备地址不匹配')
        if response[1] == (function | 0x80):
            raise ValueError(f'电源返回异常码 0x{response[2]:02X}')
        if response[1] != function:
            raise ValueError('电源回包功能码不匹配')
        if function == 6:
            if response != request:
                raise ValueError('电源写入回显与发送值不符')
            return None
        if response[2] != 2 * value or len(response) != 2 * value + 5:
            raise ValueError('电源回包数据长度不匹配')
        return struct.unpack(f'>{value}H', response[3:-2])

    def readings(self):
        return self.exchange(3, 0, 4)

    def set_value(self, key, value):
        offset = {'voltage': 0, 'current': 1}[key]
        self.exchange(6, offset, value)
        if self.exchange(3, offset, 1)[0] != value:
            raise ValueError('写入后的电源设定值与目标不一致')


class PowerWorker(QtCore.QThread):
    reading = QtCore.Signal(str, float, object)
    status = QtCore.Signal(str, str)
    result = QtCore.Signal(str, str, bool)

    def __init__(self, profile, continuous, parent=None):
        super().__init__(parent)
        self.profile = profile
        self.continuous = continuous
        self.stopping = Event()
        self.wake = Event()
        self.commands = Queue(maxsize=1)
        self.busy = False

    def submit(self, key, text):
        if key not in ('voltage', 'current') or self.stopping.is_set() or self.busy:
            raise ValueError('上一条电源命令仍在处理或串口正在关闭')
        quantity = getattr(MODELS[self.profile.model], key)
        value = quantity.encode(text)
        self.busy = True
        try:
            self.commands.put_nowait((key, value, quantity.format(value)))
        except Full:
            self.busy = False
            raise ValueError('上一条电源命令仍在处理') from None
        self.wake.set()

    def stop(self):
        self.stopping.set()
        self.wake.set()

    def run(self):
        profile = self.profile
        uid = profile.uid
        try:
            profile.validate()
            if alicat.Serial is None:
                raise OSError('缺少 pySerial 串口依赖')
            self.status.emit(uid, f'连接 {profile.port}')
            with closing(alicat.Serial(port=None, baudrate=profile.baud, bytesize=8, parity='N', stopbits=1,
                                       timeout=0.06, write_timeout=0.5)) as port:
                port.port = profile.port
                port.dtr = False
                port.rts = False
                if not port.is_open:
                    port.open()
                link = PowerLink(port, profile, self.stopping)
                failures = 0
                while not self.stopping.is_set():
                    self.wake.clear()
                    try:
                        command = self.commands.get_nowait()
                    except Empty:
                        command = None
                    confirmed = False
                    if command is not None:
                        key, value, formatted = command
                        try:
                            link.readings()
                            link.set_value(key, value)
                        except (OSError, ValueError) as error:
                            self.result.emit(uid, f'下发未确认：{error}', False)
                        else:
                            confirmed = True
                            self.result.emit(uid, f'电源回读已确认：{formatted}', True)
                        finally:
                            self.busy = False
                    if not self.continuous and not confirmed:
                        break
                    try:
                        readings = link.readings()
                        self.reading.emit(uid, time.monotonic(), readings)
                        self.status.emit(uid, '采集中' if self.continuous else '下发后回读完成')
                        failures = 0
                    except InterruptedError:
                        raise
                    except (OSError, ValueError) as error:
                        if not self.continuous:
                            self.status.emit(uid, f'下发后读取实时值失败：{error}')
                            break
                        failures += 1
                        self.status.emit(uid, f'读取失败 {failures}/3：{error}')
                        if failures == 3:
                            break
                    if not self.continuous:
                        break
                    self.wake.wait(profile.interval)
        except InterruptedError:
            if self.busy:
                self.result.emit(uid, '命令已中止，电源设定值未确认', False)
                self.busy = False
        except (OSError, ValueError) as error:
            self.status.emit(uid, f'串口未就绪：{error}')
            if self.busy:
                self.result.emit(uid, f'命令未完成：{error}', False)
                self.busy = False
        finally:
            if self.continuous and self.stopping.is_set():
                self.status.emit(uid, '采集已停止')
            if self.busy:
                self.result.emit(uid, '命令未发送，串口已关闭', False)
                self.busy = False


class PowerManager(QtCore.QObject):
    changed = QtCore.Signal()
    sample = QtCore.Signal(str, float, float, float)
    readback = QtCore.Signal(str, object)
    status = QtCore.Signal(str, str)
    result = QtCore.Signal(str, str, bool)
    idle = QtCore.Signal()

    def __init__(self, profiles=(), parent=None):
        super().__init__(parent)
        self.profiles = {profile.uid: profile for profile in profiles}
        self.workers = {}
        self.monitoring = False

    def apply(self, profiles):
        profiles = {profile.uid: profile for profile in profiles}
        changed = set(self.profiles) | set(profiles)
        changed = [uid for uid in changed if self.profiles.get(uid) != profiles.get(uid)]
        order_changed = tuple(self.profiles) != tuple(profiles)
        self.profiles = profiles
        for uid in changed:
            self.sync(uid)
        if changed or order_changed:
            self.changed.emit()

    def follow_monitor(self, enabled):
        if enabled == self.monitoring:
            return
        self.monitoring = enabled
        for uid in tuple(self.profiles):
            self.sync(uid)

    def sync(self, uid):
        profile = self.profiles.get(uid)
        worker = self.workers.get(uid)
        wanted = self.monitoring and profile is not None and profile.enabled
        if worker is not None:
            if profile != worker.profile or (worker.continuous and not wanted):
                worker.stop()
        elif wanted and alicat.Serial is not None:
            self.launch(PowerWorker(profile, True, self))

    def launch(self, worker):
        self.workers[worker.profile.uid] = worker
        worker.reading.connect(self.receive)
        worker.status.connect(self.status)
        worker.result.connect(self.result)
        worker.finished.connect(self.finished)
        worker.start()

    def submit(self, uid, key, value):
        profile = self.profiles[uid]
        profile.validate()
        if alicat.Serial is None:
            raise ValueError('缺少 pySerial 串口依赖')
        worker = self.workers.get(uid)
        if worker is not None:
            if worker.profile != profile:
                raise ValueError('串口正在切换，请稍后下发')
            if not worker.continuous:
                raise ValueError('上一条命令尚未完成，请稍后下发')
            worker.submit(key, value)
        else:
            worker = PowerWorker(profile, False, self)
            worker.submit(key, value)
            self.launch(worker)

    def receive(self, uid, timestamp, reading):
        worker = self.sender()
        profile = self.profiles.get(uid)
        if profile is None or profile != worker.profile or worker.stopping.is_set():
            return
        model = MODELS[profile.model]
        voltage = float(reading[2] * model.voltage.step)
        current = float(reading[3] * model.current.step) / (1000 if model.current.unit == 'mA' else 1)
        if worker.continuous:
            self.sample.emit(uid, timestamp, voltage, current)
        self.readback.emit(uid, reading)

    def finished(self):
        worker = self.sender()
        uid = worker.profile.uid
        self.workers.pop(uid, None)
        worker.deleteLater()
        if worker.stopping.is_set() or not worker.continuous:
            self.sync(uid)
        if not self.workers:
            self.idle.emit()

    def shutdown(self):
        self.monitoring = False
        for worker in self.workers.values():
            worker.stop()
        return bool(self.workers)
