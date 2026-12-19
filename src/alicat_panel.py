"""Opt-in Alicat settings and acquisition controls for the desktop app."""

import math

from PySide6 import QtCore, QtWidgets as W

import alicat
from alicat import AlicatConfig, AlicatWorker, encode_setpoint
from command_widgets import DeviceCommandPanel, command_label
from numeric_widgets import CompactSpinBox
from serial_widgets import baud_picker, port_picker, refresh_port_picker


class AlicatPanel(W.QWidget):
    sample = QtCore.Signal(float, object)
    message = QtCore.Signal(str)
    source_changed = QtCore.Signal()
    stopped = QtCore.Signal()
    status_changed = QtCore.Signal(str)
    connection_changed = QtCore.Signal(str)
    readback = QtCore.Signal(object)
    command_result = QtCore.Signal(str, bool)
    ports_changed = QtCore.Signal(list)

    def __init__(self, owner, config, enabled):
        super().__init__(owner)
        self.worker = None
        self.active = False
        self.monitor_active = False
        self.has_error = False
        self.available = alicat.Serial is not None
        self.ports_loaded = False
        self.config = config
        self.collect_enabled = enabled

        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.enabled = W.QCheckBox('同时采集流量')
        self.enabled.setChecked(enabled)
        self.enabled.setEnabled(self.available)
        header = W.QHBoxLayout()
        header.setSpacing(4)
        header.addWidget(self.enabled)
        header.addSpacing(6)
        header.addWidget(W.QLabel('ASCII 轮询 · 8N1 · 无流控'))
        refresh = W.QPushButton('刷新串口')
        refresh.setFixedWidth(refresh.fontMetrics().horizontalAdvance(refresh.text()) + 16)
        refresh.setEnabled(self.available)
        refresh.clicked.connect(self.refresh_ports)
        header.addWidget(refresh)
        header.addStretch()
        self.connection_lamp = W.QWidget()
        self.connection_lamp.setFixedSize(10, 10)
        self.connection_status = W.QLabel()
        header.addWidget(self.connection_lamp)
        header.addWidget(self.connection_status)
        self.set_connection_state('idle' if self.available else 'unavailable')
        self.status_text = self.connection_status.text()
        layout.addLayout(header)
        self.form = W.QWidget()
        form_layout = W.QFormLayout(self.form)
        form_layout.setContentsMargins(0, 0, 0, 0)
        form_layout.setHorizontalSpacing(12)
        form_layout.setVerticalSpacing(4)
        form_layout.setFormAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignTop)
        form_layout.setLabelAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter)
        form_layout.setRowWrapPolicy(W.QFormLayout.RowWrapPolicy.DontWrapRows)
        layout.addWidget(self.form)
        self.form.setEnabled(self.available)

        self.port = port_picker(config.port)
        self.unit_id = W.QLineEdit(config.unit_id)
        self.unit_id.setMaxLength(1)
        self.unit_id.setMaximumWidth(48)
        self.baud = baud_picker(config.baud)
        self.baud.setMaximumWidth(105)
        self.frequency = CompactSpinBox()
        self.frequency.setRange(0.1, 100)
        self.frequency.setValue(config.frequency)
        self.frequency.setMaximumWidth(95)
        self.timeout = CompactSpinBox()
        self.timeout.setRange(0.1, 5)
        self.timeout.setValue(config.timeout)
        self.timeout.setMaximumWidth(95)
        self.mass_unit = W.QLineEdit(config.mass_unit)
        self.mass_unit.setMaxLength(24)
        self.mass_unit.setMaximumWidth(115)
        self.mass_unit.setPlaceholderText('如 sccm')
        for label, widget in (('COM 口', self.port), ('设备 ID', self.unit_id), ('波特率', self.baud),
                              ('频率 (Hz)', self.frequency), ('超时 (s)', self.timeout), ('质量流量单位', self.mass_unit)):
            form_layout.addRow(label, widget)
        self.error = W.QLabel()
        self.error.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.error.setWordWrap(True)
        self.error.hide()
        layout.addWidget(self.error)

    def set_connection_state(self, state):
        color, caption = {
            'idle': ('#767d87', 'Alicat 未开始采集'),
            'unavailable': ('#767d87', '未安装 Alicat 串口依赖'),
            'waiting': ('#b66a00', 'Alicat 等待应答'),
            'connected': ('#16803d', 'Alicat 已连接'),
            'paused': ('#767d87', 'Alicat 已暂停'),
            'failed': ('#c62828', 'Alicat 通讯异常'),
        }[state]
        self.connection_state = state
        self.connection_lamp.setStyleSheet(f'background-color: {color}; border-radius: 5px;')
        self.connection_lamp.setAccessibleName(caption)
        self.connection_lamp.setToolTip(caption)
        self.connection_status.setText(caption)
        self.connection_changed.emit(caption)

    def showEvent(self, event):
        super().showEvent(event)
        if self.available and not self.ports_loaded and self.worker is None:
            self.refresh_ports()

    def refresh_ports(self):
        if not self.available:
            return
        try:
            ports = [port.device for port in alicat.comports()]
        except OSError as error:
            self.error.setText(f'枚举串口失败：{error}')
            self.error.show()
            return
        refresh_port_picker(self.port, ports)
        self.ports_loaded = True
        self.error.hide()
        self.ports_changed.emit(ports)

    def draft(self):
        try:
            baud = int(self.baud.currentText().strip())
        except ValueError:
            raise ValueError('Alicat：请填写有效波特率') from None
        return AlicatConfig(port=self.port.currentText().strip().upper(), unit_id=self.unit_id.text().strip().upper(),
                            baud=baud, frequency=self.frequency.value(), timeout=self.timeout.value(),
                            mass_unit=self.mass_unit.text().strip())

    def restore_fields(self):
        config = self.config
        self.port.setEditText(config.port)
        self.unit_id.setText(config.unit_id)
        self.baud.setEditText(str(config.baud))
        self.frequency.setValue(config.frequency)
        self.timeout.setValue(config.timeout)
        self.mass_unit.setText(config.mass_unit)
        self.enabled.setChecked(self.collect_enabled)
        self.error.hide()

    def apply(self, config, enabled):
        old = self.config
        self.config = config
        self.collect_enabled = enabled
        if self.worker is not None and old != config:
            self.active = False
            self.worker.stop()
        if (old.port, old.unit_id, old.mass_unit) != (config.port, config.unit_id, config.mass_unit):
            self.source_changed.emit()
        self.sync_collection()

    def follow_monitor(self, enabled):
        self.monitor_active = enabled
        self.sync_collection()

    def sync_collection(self):
        if not self.monitor_active or not self.collect_enabled:
            if self.worker is not None and self.worker.continuous:
                self.active = False
                self.worker.stop()
            return
        if not self.available or self.worker is not None:
            return
        self.launch(AlicatWorker(self.config))

    def launch(self, worker):
        self.active = worker.continuous
        self.has_error = False
        self.form.setEnabled(False)
        self.worker = worker
        self.worker.sample.connect(self.receive)
        self.worker.readback.connect(self.receive_readback)
        self.worker.failed.connect(self.report_error)
        self.worker.command_result.connect(self.command_result)
        self.worker.response_received.connect(self.mark_connected)
        self.worker.finished.connect(self.finished)
        self.set_connection_state('waiting')
        self.set_status(f'Alicat 等待 {self.config.port} 应答 · {self.config.frequency:g} Hz')
        self.worker.start()

    def mark_connected(self):
        if self.worker is not None and not self.worker.stopping.is_set():
            self.set_connection_state('connected')

    def submit_setpoint(self, value):
        if not self.available:
            raise ValueError('缺少 pySerial 串口依赖')
        self.config.validate()
        if self.config.mass_unit.casefold() != 'sccm':
            raise ValueError('请确认仪表质量流量单位为 sccm，并在监测设置中应用该单位')
        if self.worker is None:
            worker = AlicatWorker(self.config, continuous=False)
            worker.submit_setpoint(value)
            self.launch(worker)
        else:
            if not self.worker.continuous:
                raise ValueError('上一条命令尚未完成，请稍后下发')
            self.worker.submit_setpoint(value)

    def shutdown(self):
        self.monitor_active = False
        if self.worker is not None:
            self.active = False
            self.worker.stop()
        return self.worker is not None

    def receive(self, timestamp, reading):
        if not self.active:
            return
        self.sample.emit(timestamp, reading)
        volume = self.format_reading(reading.volume, '')
        mass = self.format_reading(reading.mass, self.config.mass_unit)
        flags = f' · {", ".join(reading.status)}' if reading.status else ''
        self.set_status(f'体积 {volume}   质量 {mass}{flags}')

    def receive_readback(self, reading):
        if self.worker is not None and self.worker.config == self.config and not self.worker.stopping.is_set():
            self.readback.emit(reading)

    def set_status(self, text):
        self.status_text = text
        self.status_changed.emit(text)

    @staticmethod
    def format_reading(value, unit):
        return (f'{value:.6g} {unit}'.rstrip()) if math.isfinite(value) else '无效'

    def report_error(self, error):
        self.has_error = True
        self.set_connection_state('failed')
        self.set_status(f'Alicat 采集失败 · {error}')
        self.message.emit(self.status_text)

    def finished(self):
        self.active = False
        self.worker.deleteLater()
        self.worker = None
        self.form.setEnabled(self.available)
        if not self.has_error:
            self.set_connection_state('paused')
            self.set_status('Alicat 已暂停')
        self.stopped.emit()
        if not self.has_error:
            self.sync_collection()


class AlicatCommands(W.QDialog):
    def __init__(self, owner, panel):
        super().__init__(owner)
        self.setWindowTitle('流量计命令下发')
        self.resize(640, 260)
        self.panel = panel
        self.config = None
        layout = W.QVBoxLayout(self)
        self.device = DeviceCommandPanel('Alicat 流量计', ('实测质量流量', '设备设定值'))
        layout.addWidget(self.device)
        layout.addStretch()
        self.value = CompactSpinBox()
        self.value.setDecimals(6)
        self.value.setRange(0, 0.5)
        self.value.setSingleStep(0.001)
        self.value.setSuffix(' sccm')
        self.value.setMaximumWidth(150)
        self.device.form.addRow('质量流量设定值', self.value)
        self.preview = command_label()
        self.value.valueChanged.connect(self.show_preview)
        self.device.form.addRow(self.preview)
        self.send = W.QPushButton('下发流量设定值')
        self.send.setAutoDefault(False)
        self.send.clicked.connect(self.submit)
        self.device.form.addRow('', self.send)
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.close)
        layout.addWidget(buttons)
        self.device.status.setText(panel.connection_status.text())
        panel.connection_changed.connect(self.device.status.setText)
        panel.readback.connect(self.show_readback)
        panel.command_result.connect(self.show_result)
        self.refresh()
        self.show_preview()

    def refresh(self):
        config = self.panel.config
        if config != self.config:
            self.config = config
            self.device.clear_readings()
            self.device.set_result('')
        self.device.target.setText(f'{config.port or "未设串口"} · ID {config.unit_id} · 量程 0～0.5 sccm')
        self.send.setEnabled(bool(self.panel.available and config.port))

    def show_preview(self):
        code, actual = encode_setpoint(self.value.value())
        shown = f'{actual:f}' if actual else '0'
        self.preview.setText(f'发送值 {shown} sccm（编码 {code}）')

    def submit(self):
        try:
            self.panel.submit_setpoint(self.value.value())
            self.device.set_result('正在下发并核对设备回包…')
        except ValueError as error:
            self.device.set_result(str(error))

    def show_result(self, message, success):
        self.device.set_result(message)

    def show_readback(self, reading):
        unit = self.config.mass_unit
        mass = self.panel.format_reading(reading.mass, unit)
        setpoint = f'{reading.setpoint:f} {unit}'.rstrip() if reading.setpoint is not None else '—'
        self.device.set_readings(mass, setpoint)
