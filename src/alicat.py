"""Alicat ASCII polling and explicit mass-flow setpoint commands."""

import math
import re
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from queue import Empty, Queue
from threading import Event

from PySide6.QtCore import QThread, Signal

try:
    from serial import Serial
    from serial.tools.list_ports import comports
except ImportError:
    Serial = None
    comports = None

FLOW_NAMES = ('Alicat 体积流量', 'Alicat 质量流量')
FULL_SCALE_SCCM = Decimal('0.5')
FULL_SCALE_CODE = 64000


@dataclass(frozen=True)
class AlicatConfig:
    port: str = ''
    unit_id: str = 'A'
    baud: int = 19200
    frequency: float = 2.0
    timeout: float = 1.0
    mass_unit: str = ''

    def request(self):
        if not re.fullmatch(r'[A-Z]', self.unit_id):
            raise ValueError('设备 ID 必须是 A～Z 中的一个字母')
        return self.unit_id.encode('ascii') + b'\r'

    def validate(self, require_port=True):
        self.request()
        if (require_port or self.port) and not re.fullmatch(r'COM[1-9][0-9]*', self.port, flags=re.IGNORECASE):
            raise ValueError('请填写实际连接 Alicat 的 COM 口')
        if not 300 <= self.baud <= 1000000 or not 0.1 <= self.frequency <= 100 or not 0.1 <= self.timeout <= 5:
            raise ValueError('波特率、轮询频率或应答超时超出设置范围')


@dataclass(frozen=True)
class AlicatReading:
    volume: float
    mass: float
    status: tuple[str, ...]
    setpoint: Decimal | None = None


def encode_setpoint(text):
    try:
        value = Decimal(str(text).strip())
    except InvalidOperation:
        raise ValueError('请输入有效的流量设定值') from None
    if not value.is_finite() or not 0 <= value <= FULL_SCALE_SCCM:
        raise ValueError('质量流量设定范围为 0～0.5 sccm')
    code = int((value / FULL_SCALE_SCCM * FULL_SCALE_CODE).to_integral_value(rounding=ROUND_HALF_UP))
    return code, Decimal(code) * FULL_SCALE_SCCM / FULL_SCALE_CODE


def parse_response(frame, unit_id):
    fields = frame.decode('ascii').split()
    if len(fields) < 6 or fields[0].upper() != unit_id:
        raise ValueError(f'设备 ID 或流量回包字段不符：{frame!r}')
    try:
        measurements = tuple(float(field) for field in fields[1:5])
    except ValueError as error:
        raise ValueError(f'流量回包含无效数字：{frame!r}') from error
    if not all(math.isfinite(number) for number in measurements):
        raise ValueError(f'流量回包含非有限值：{frame!r}')
    status = tuple(field for field in fields[5:] if field in ('ADC', 'MOV', 'VOV', 'POV', 'OPL', 'HLD', 'TMF', 'OVR'))
    volume, mass = measurements[2:]
    if 'ADC' in status or 'VOV' in status:
        volume = math.nan
    if 'ADC' in status or 'MOV' in status:
        mass = math.nan
    try:
        setpoint = Decimal(fields[5])
        if not setpoint.is_finite():
            setpoint = None
    except InvalidOperation:
        setpoint = None
    return AlicatReading(volume, mass, status, setpoint)


class AlicatWorker(QThread):
    sample = Signal(float, object)
    readback = Signal(object)
    failed = Signal(str)
    command_result = Signal(str, bool)
    response_received = Signal()

    def __init__(self, config, continuous=True):
        super().__init__()
        self.config = config
        self.continuous = continuous
        self.stopping = Event()
        self.wake = Event()
        self.commands = Queue(maxsize=1)
        self.busy = False
        self.responded = False

    def stop(self):
        self.stopping.set()
        self.wake.set()

    def submit_setpoint(self, text):
        if self.stopping.is_set() or self.busy:
            raise ValueError('上一条命令仍在处理或串口正在关闭')
        code, expected = encode_setpoint(text)
        self.busy = True
        self.commands.put_nowait((code, expected))
        self.wake.set()

    def exchange(self, connection, request):
        if self.stopping.is_set():
            raise InterruptedError('串口正在关闭')
        connection.write(request)
        result = self.read_response(connection, request)
        if not self.responded:
            self.responded = True
            self.response_received.emit()
        self.readback.emit(result)
        return result

    def apply_setpoint(self, connection, request, code, expected):
        current = self.exchange(connection, request)
        if current.setpoint is None:
            self.command_result.emit('当前回包没有设定值字段，请确认连接的是 Alicat 流量控制器。', False)
            return
        result = self.exchange(connection, f'{self.config.unit_id}{code}\r'.encode('ascii'))
        if result.setpoint == expected:
            self.command_result.emit(f'回包确认设定值 {result.setpoint:f} sccm', True)
        elif result.setpoint is None:
            self.command_result.emit('设备回包缺少设定值，结果未确认', False)
        else:
            self.command_result.emit(f'设定值未确认：编码目标 {expected:f} sccm，回包 {result.setpoint:f} sccm', False)

    def read_response(self, connection, request):
        deadline = time.monotonic() + self.config.timeout
        while not self.stopping.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            connection.timeout = remaining
            line = connection.read_until(b'\r', size=512)
            if not line.endswith(b'\r'):
                if len(line) >= 512:
                    raise ValueError('Alicat 回包超过 512 字节或缺少回车')
                break
            if line.strip() and line.strip().upper() != request.strip():
                return parse_response(line, self.config.unit_id)
        raise TimeoutError(f'在 {self.config.timeout:g} s 内未收到 {self.config.unit_id} 的完整回包')

    def run(self):
        try:
            self.config.validate()
            if Serial is None:
                raise RuntimeError('缺少可选的 pyserial 依赖')
            request = self.config.request()
            with Serial(self.config.port, baudrate=self.config.baud, bytesize=8, parity='N', stopbits=1,
                        timeout=self.config.timeout, write_timeout=self.config.timeout,
                        xonxoff=False, rtscts=False, dsrdtr=False) as connection:
                connection.reset_input_buffer()
                period = 1 / self.config.frequency
                next_poll = time.monotonic()
                while not self.stopping.is_set():
                    self.wake.clear()
                    try:
                        command = self.commands.get_nowait()
                    except Empty:
                        command = None
                    if command is not None:
                        self.apply_setpoint(connection, request, *command)
                        self.busy = False
                    if not self.continuous:
                        break
                    now = time.monotonic()
                    if now >= next_poll:
                        result = self.exchange(connection, request)
                        if self.stopping.is_set():
                            break
                        self.sample.emit(time.monotonic(), result)
                        next_poll += period
                        now = time.monotonic()
                        if next_poll < now:
                            next_poll += (int((now - next_poll) / period) + 1) * period
                    self.wake.wait(max(0.0, next_poll - now))
        except Exception as error:
            if self.busy:
                self.command_result.emit(f'下发未确认：{error}', False)
                self.busy = False
            if not self.stopping.is_set():
                self.failed.emit(f'{self.config.port} / ID {self.config.unit_id}：{error}')
        finally:
            if self.busy:
                self.command_result.emit('串口已关闭，待发命令已取消', False)
                self.busy = False
