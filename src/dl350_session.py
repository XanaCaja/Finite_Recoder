"""Own the DL350 VISA worker and expose its state to the control and monitoring views."""

from PySide6 import QtCore

from monitor import TRACES, UsbScan, Worker


class Dl350Session(QtCore.QObject):
    message = QtCore.Signal(str)
    state_changed = QtCore.Signal(str)
    addresses_found = QtCore.Signal(list)
    connected = QtCore.Signal(bool)
    source_changed = QtCore.Signal()
    settings = QtCore.Signal(object)
    sampling = QtCore.Signal(object)
    operation_finished = QtCore.Signal(str, str)
    monitor_changed = QtCore.Signal(str)
    monitor_channels_changed = QtCore.Signal(object)
    sample = QtCore.Signal(float, object)

    def __init__(self, period, traces, parent=None):
        super().__init__(parent)
        self.worker = None
        self.usb_scan = None
        self.current = None
        self.ready = False
        self.state = '未连接'
        self.period = period
        self.traces = traces
        self.monitor_requested = False
        self.monitor_state = '未监测'
        self.last_address = None

    def set_state(self, text):
        self.state = text
        self.state_changed.emit(text)

    def set_monitor_state(self, text):
        self.monitor_state = text
        self.monitor_changed.emit(text)

    def scan(self):
        if self.worker is not None or self.usb_scan is not None:
            return
        self.usb_scan = UsbScan(self)
        self.usb_scan.found.connect(self.scan_found)
        self.usb_scan.failed.connect(self.scan_failed)
        self.usb_scan.finished.connect(self.scan_finished)
        self.set_state('正在查找 USB 设备…')
        self.usb_scan.start()

    def scan_found(self, addresses):
        self.addresses_found.emit(addresses)
        self.set_state(f'找到 {len(addresses)} 个 USB 地址' if addresses else '未找到 USB 设备')

    def scan_failed(self, error):
        self.set_state('USB 查找失败')
        self.message.emit(f'USB 查找失败：{error}')

    def scan_finished(self):
        self.usb_scan.deleteLater()
        self.usb_scan = None
        self.state_changed.emit(self.state)

    def connect_device(self, address):
        if self.worker is not None or self.usb_scan is not None:
            return
        if not address.startswith('USB'):
            self.set_state('请先查找设备或输入 USB VISA 地址')
            return
        self.worker = Worker(address)
        self.worker.message.connect(self.message)
        self.worker.settings.connect(self.readback)
        self.worker.sample.connect(self.receive_sample)
        self.worker.connected.connect(self.update_connection)
        self.worker.sampling.connect(self.sampling)
        self.worker.operation_finished.connect(self.operation_done)
        self.worker.monitor_state.connect(self.monitor_applied)
        self.worker.monitor_channels_changed.connect(self.monitor_channels_changed)
        self.worker.finished.connect(self.worker_finished)
        self.worker.interval = self.period
        self.worker.monitor_traces = frozenset(self.traces)
        self.set_state('正在连接并读取仪器状态…')
        self.worker.start()

    def readback(self, settings):
        if self.worker.isInterruptionRequested():
            return
        self.current = settings
        self.settings.emit(settings)
        self.message.emit(f'DL350 已读取 {len(settings["channels"])} / {len(TRACES)} 路通道参数')

    def update_connection(self, connected):
        if connected and self.worker.isInterruptionRequested():
            return
        if connected:
            if self.last_address != self.worker.address:
                self.last_address = self.worker.address
                self.source_changed.emit()
            self.ready = True
            self.set_state('已连接')
        else:
            self.ready = False
            self.current = None
            self.monitor_requested = False
            self.set_monitor_state('未监测')
            self.set_state('已断开')
        self.connected.emit(connected)

    def worker_finished(self):
        self.worker.deleteLater()
        self.worker = None
        self.state_changed.emit(self.state)

    def disconnect_device(self):
        if self.worker is None or self.worker.isInterruptionRequested():
            return
        self.worker.requestInterruption()
        self.ready = False
        self.monitor_requested = False
        self.set_state('正在断开…')
        self.set_monitor_state('未监测')

    def send(self, action, data=None, quiet=False):
        if self.ready:
            self.worker.submit(action, data)
            return True
        if not quiet:
            self.message.emit('请先连接 DL350')
        return False

    def configure_monitor(self, period, traces):
        if self.worker is not None and not self.worker.isInterruptionRequested():
            if self.period != period:
                self.worker.submit('interval', period)
            if self.traces != traces:
                self.worker.submit('monitor_channels', traces)
        self.period = period
        self.traces = traces

    def request_monitor(self, enabled):
        if self.monitor_requested != enabled and self.send('monitor', enabled, quiet=True):
            self.monitor_requested = enabled
            self.set_monitor_state('正在启动轮询…' if enabled else '未监测')

    def monitor_applied(self, enabled):
        if enabled == self.monitor_requested:
            self.set_monitor_state('轮询中' if enabled else '未监测')

    def operation_done(self, action, error):
        if action == 'monitor' and error:
            if self.monitor_state == '正在启动轮询…':
                self.monitor_requested = False
                self.set_monitor_state('轮询启动失败')
        self.operation_finished.emit(action, error)

    def receive_sample(self, timestamp, values):
        if self.ready and self.monitor_requested:
            self.sample.emit(timestamp, values)
