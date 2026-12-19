"""Serialized DL350 monitoring and configuration; no device I/O on GUI thread."""
import hashlib
import math
from pathlib import Path
import queue
import re
import tempfile
import time
from PySide6.QtCore import QLockFile, QThread, Signal
from dl350 import InstrumentError, Recorder, discover_usb, seconds_value
from channel_config import configure_channel, read_channel

TRACES = tuple(f'{c},{s}' for c in range(1, 5) for s in (1, 2))
SCOPE_TIME_PRESETS = {f'HOUR{hours}': hours * 3600 for hours in (1, 2, 3, 4, 5, 6, 8, 10, 12)}
SCOPE_TIME_PRESETS.update({f'DAY{days}': days * 86400 for days in range(1, 6)})


def channel_name(trace):
    return 'CH' + trace.replace(',', '_')


def scope_time_seconds(response):
    preset = SCOPE_TIME_PRESETS.get(response.upper())
    return preset if preset is not None else seconds_value(response)


def usb_session_lock(address):
    key = hashlib.sha256(address.strip().upper().encode('utf-8')).hexdigest()
    lock = QLockFile(str(Path(tempfile.gettempdir()) / f'dl350-monitor-{key}.lock'))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        if lock.error() == QLockFile.LockError.LockFailedError:
            raise RuntimeError('另一新版上位机已占用此 USB 地址，请先在该窗口断开仪器')
        raise RuntimeError(f'无法建立 USB 会话锁：{lock.error().name}')
    return lock


def parse_monitor(response):
    text = response.strip().strip('"').strip()
    if text.upper() in ('OFF', 'NAN', 'OVER', 'ERROR'):
        return math.nan
    if not re.fullmatch(r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?', text):
        raise ValueError(f'无法解析 MONITOR 数值：{response!r}')
    number = float(text)
    return number if math.isfinite(number) and abs(number) < 1e30 else math.nan


class UsbScan(QThread):
    found = Signal(list)
    failed = Signal(str)

    def run(self):
        try:
            self.found.emit(discover_usb())
        except Exception as error:
            self.failed.emit(str(error))


class Worker(QThread):
    message = Signal(str)
    sample = Signal(float, object)
    settings = Signal(object)
    connected = Signal(bool)
    sampling = Signal(object)
    operation_finished = Signal(str, str)
    monitor_state = Signal(bool)
    monitor_channels_changed = Signal(object)

    def __init__(self, address):
        super().__init__()
        self.address = address
        self.commands = queue.Queue()
        self.interval = 0.5
        self.monitoring = False
        self.monitor_traces = frozenset(TRACES)
        self.previous_verbose = None

    def submit(self, action, data=None):
        self.commands.put((action, data))

    def read_settings(self, recorder):
        condition = int(recorder.query_checked(':STATUS:CONDITION?'))
        mode = recorder.query_checked(':ACQUIRE:SMODE?')
        channels = {}
        for trace in TRACES:
            try:
                channels[trace] = read_channel(recorder, trace)
            except InstrumentError as error:
                self.message.emit(f'{channel_name(trace)} 回读失败：{error}')
        return {'identity': recorder.identity, 'mode': mode, 'condition': condition, 'channels': channels}

    def read_sampling(self, recorder):
        mode = recorder.query_checked(':ACQUIRE:SMODE?').upper()
        if mode in ('REC', 'RECORDER'):
            interval = seconds_value(recorder.query_checked(':ACQUIRE:RECORDER:SINTERVAL?'))
            days, hours, minutes, seconds = map(int, recorder.query_checked(':ACQUIRE:RECORDER:TIME?').split(','))
            return {'mode': 'RECORDER', 'rate': 1 / interval, 'duration': days * 86400 + hours * 3600 + minutes * 60 + seconds}
        if mode in ('SCOP', 'SCOPE'):
            return self.read_scope_sampling(recorder)
        raise ValueError(f'无法识别仪器模式 {mode!r}')

    def read_scope_sampling(self, recorder):
        rate = float(recorder.query_checked(':TIMEBASE:SRATE?'))
        tdiv = scope_time_seconds(recorder.query_checked(':TIMEBASE:TDIV?'))
        record_length = int(float(recorder.query_checked(':ACQUIRE:RLENGTH?')))
        return {'mode': 'SCOPE', 'rate': rate, 'tdiv': tdiv, 'record_length': record_length}

    def configure_scope_sampling(self, recorder, rate, tdiv):
        recorder.require_idle()
        preset = next((name for name, seconds in SCOPE_TIME_PRESETS.items() if seconds == tdiv), None)
        try:
            recorder.write(f':TIMEBASE:TDIV {preset or format(tdiv, ".12g")}')
            recorder.write(f':TIMEBASE:SRATE {rate:.12g}')
        except InstrumentError:
            try:
                self.sampling.emit(self.read_scope_sampling(recorder))
            except InstrumentError as read_error:
                self.message.emit(f'读取未完成的示波器设置失败：{read_error}')
            raise
        actual = self.read_scope_sampling(recorder)
        self.sampling.emit(actual)
        if not math.isclose(actual['rate'], rate, rel_tol=1e-6) or not math.isclose(actual['tdiv'], tdiv, rel_tol=1e-6):
            raise ValueError(f'采样率和时基组合回读不一致，仪器采用 {actual["rate"]:g} S/s、{actual["tdiv"]:g} s/div')

    def set_monitoring(self, recorder, enabled):
        if enabled and not self.monitoring:
            if self.previous_verbose is None:
                self.previous_verbose = recorder.query_checked(':MONITOR:VERBOSE?')
            recorder.write(':MONITOR:VERBOSE OFF')
            self.monitoring = True
        elif not enabled:
            self.monitoring = False
            if self.previous_verbose is not None:
                recorder.write(f':MONITOR:VERBOSE {self.previous_verbose}')
                self.previous_verbose = None

    def execute(self, recorder, action, data):
        if action == 'monitor':
            self.set_monitoring(recorder, data)
            self.monitor_state.emit(self.monitoring)
        elif action == 'interval':
            self.interval = data
        elif action == 'monitor_channels':
            self.monitor_traces = frozenset(data)
            self.monitor_channels_changed.emit(self.monitor_traces)
            return
        elif action == 'refresh':
            self.settings.emit(self.read_settings(recorder))
        elif action == 'sampling_read':
            self.settings.emit(self.read_settings(recorder))
            self.sampling.emit(self.read_sampling(recorder))
        elif action == 'mode':
            recorder.require_idle()
            recorder.write(f':ACQUIRE:SMODE {data}')
            actual = recorder.query(':ACQUIRE:SMODE?').upper()
            if not data.startswith(actual) and not actual.startswith(data):
                raise RuntimeError(f'模式回读不一致：{actual}')
            self.settings.emit(self.read_settings(recorder))
        elif action == 'channel':
            trace, settings = data
            recorder.require_idle()
            recorder.write(f':WAVEFORM:TRACE {trace}')
            if recorder.query(':WAVEFORM:MODULE?').upper() != 'M720254':
                raise ValueError('仅支持已核对的720254模块，未修改通道')
            configure_channel(recorder, trace, settings)
            self.settings.emit(self.read_settings(recorder))
        elif action == 'start':
            recorder.start()
            self.settings.emit(self.read_settings(recorder))
        elif action == 'stop':
            recorder.stop()
            self.settings.emit(self.read_settings(recorder))
        elif action == 'acquire':
            mode, rate, duration, tdiv = data
            actual = recorder.query(':ACQUIRE:SMODE?').upper()
            if not mode.startswith(actual) and not actual.startswith(mode):
                raise ValueError('请先切换仪器模式并等待回读')
            if mode == 'RECORDER':
                recorder.configure_recorder(rate, duration)
            else:
                self.configure_scope_sampling(recorder, rate, tdiv)
        self.message.emit(f'{action} 完成')

    def read_monitor(self, recorder):
        values = [math.nan] * len(TRACES)
        for index, trace in enumerate(TRACES):
            if trace not in self.monitor_traces:
                continue
            channel, subchannel = trace.split(',')
            command = f':MONITOR:ASEND:CHANNEL{channel}:SCHANNEL{subchannel}?'
            try:
                values[index] = parse_monitor(recorder.query(command))
            except ValueError as error:
                raise ValueError(f'{command}：{error}') from error
        return values

    def run(self):
        recorder = None
        lock = None
        session_usable = True
        try:
            lock = usb_session_lock(self.address)
            recorder = Recorder(self.address)
            for _ in range(16):
                error = recorder.read_error()
                if error is None:
                    break
                self.message.emit(f'连接时读取到仪器已记录的错误：{error}')
            else:
                raise InstrumentError('仪器仍有待处理的错误，请检查仪器状态后重新连接')
            self.settings.emit(self.read_settings(recorder))
            self.connected.emit(True)
            deadline = time.monotonic()
            last_poll = None
            while not self.isInterruptionRequested():
                timeout = 0.03
                if self.monitoring and self.monitor_traces:
                    timeout = min(timeout, max(0, deadline - time.monotonic()))
                try:
                    action, data = self.commands.get(timeout=timeout)
                except queue.Empty:
                    action = None
                if action:
                    was_polling = self.monitoring and bool(self.monitor_traces)
                    try:
                        self.execute(recorder, action, data)
                    except Exception as error:
                        self.operation_finished.emit(action, str(error))
                        self.message.emit(f'操作失败（可能部分生效）：{error}')
                        if isinstance(error, (TimeoutError, OSError)) or error.__class__.__name__ == 'VisaIOError':
                            raise
                    else:
                        self.operation_finished.emit(action, '')
                        if not was_polling and self.monitoring and self.monitor_traces:
                            deadline = time.monotonic()
                        elif action == 'interval' and last_poll is not None:
                            deadline = last_poll + self.interval
                if self.monitoring and self.monitor_traces and time.monotonic() >= deadline:
                    last_poll = time.monotonic()
                    values = self.read_monitor(recorder)
                    self.sample.emit(time.monotonic(), values)
                    deadline = last_poll + self.interval
        except Exception as error:
            session_usable = not isinstance(error, (OSError, TimeoutError))
            self.message.emit(f'通信停止：{error}')
        finally:
            if recorder:
                try:
                    if session_usable:
                        self.set_monitoring(recorder, False)
                    elif self.previous_verbose is not None:
                        self.message.emit('USB 会话已失效，MONITOR 应答格式未恢复')
                except Exception as error:
                    self.message.emit(f'恢复MONITOR格式失败：{error}')
                try:
                    recorder.close()
                except Exception as error:
                    self.message.emit(f'关闭USB通信失败：{error}')
            if lock is not None:
                lock.unlock()
            self.connected.emit(False)
