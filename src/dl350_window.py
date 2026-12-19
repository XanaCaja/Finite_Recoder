"""USB connection and acquisition controls for the DL350."""

import math

from PySide6 import QtCore, QtWidgets as W

from channel_config import BANDWIDTHS, HALF_RANGES
from monitor import TRACES, SCOPE_TIME_PRESETS, channel_name
from numeric_widgets import spin


PROBE_CHOICES = (1, 2, 5, 10, 20, 50, 100)
SCOPE_RATES = (1000000, 500000, 200000, 100000, 50000, 20000, 10000, 5000, 2000, 1000, 500, 200, 100, 50, 20, 10)
SHORT_DIVISIONS = (1, 2, 5, 10, 20, 50, 100, 200, 500)
SECOND_DIVISIONS = (1, 2, 3, 4, 5, 6, 10, 20, 30)
MINUTE_DIVISIONS = (1, 2, 3, 4, 5, 6, 10, 12, 30)


def sample_rate_label(rate):
    if rate >= 1000000:
        return f'{rate / 1000000:g} MS/s'
    if rate >= 1000:
        return f'{rate / 1000:g} kS/s'
    return f'{rate:g} S/s'


def preset_index(combo, value):
    return next((index for index in range(combo.count()) if math.isclose(combo.itemData(index), value, rel_tol=1e-6)), -1)


class ChannelEditor(W.QWidget):
    changed = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        row = W.QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.probe, self.ranges, self.bandwidth = (W.QComboBox() for _ in range(3))
        for label, widget in (('探头倍率', self.probe), ('对称量程 ±V', self.ranges), ('带宽 Hz', self.bandwidth)):
            row.addWidget(W.QLabel(label))
            row.addWidget(widget, 1)
            widget.currentIndexChanged.connect(self.changed)
        for value in PROBE_CHOICES:
            self.probe.addItem(str(value), value)
        for value in BANDWIDTHS:
            self.bandwidth.addItem(str(value), value)
        self.probe.currentIndexChanged.connect(self.update_ranges)

    def update_ranges(self):
        self.ranges.clear()
        probe = self.probe.currentData()
        if probe is not None:
            for value in HALF_RANGES:
                half_range = value * probe
                self.ranges.addItem(f'{half_range:.12g}', half_range)
            self.ranges.setCurrentIndex(-1)

    def load(self, current):
        def text(value):
            try:
                return f'{float(value):.12g}'
            except (ValueError, TypeError):
                return value or ''

        self.probe.setCurrentIndex(self.probe.findText(text(current.get('probe'))))
        self.update_ranges()
        try:
            half_range = float(current['vdiv']) * 5
        except (KeyError, ValueError):
            half_range = None
        self.ranges.setCurrentIndex(self.ranges.findText(text(half_range)))
        self.bandwidth.setCurrentIndex(self.bandwidth.findText(text(current.get('bwid', '').upper())))

    def settings(self):
        return {'probe': self.probe.currentData(), 'half_range': self.ranges.currentData(), 'bandwidth': self.bandwidth.currentData()}

    def is_complete(self):
        return all(value is not None for value in self.settings().values())


class SamplingDialog(W.QDialog):
    def __init__(self, device, parent=None):
        super().__init__(parent)
        self.device = device
        self.mode = 'RECORDER'
        self.pending = None
        self.has_sampling = False
        self.setWindowTitle('DL350 设备控制')
        self.resize(760, 690)
        layout = W.QVBoxLayout(self)
        connection = W.QGroupBox('通讯 · USB VISA')
        connection_layout = W.QVBoxLayout(connection)
        usb = W.QHBoxLayout()
        self.address = W.QComboBox()
        self.address.setEditable(True)
        self.address.setAccessibleName('USB VISA 地址')
        self.address.lineEdit().setPlaceholderText('查找 USB 或输入 VISA 地址')
        usb.addWidget(self.address, 1)
        self.scan_button = W.QPushButton('查找 USB')
        self.connect_button = W.QPushButton('连接')
        self.disconnect_button = W.QPushButton('断开')
        for button in (self.scan_button, self.connect_button, self.disconnect_button):
            usb.addWidget(button)
        connection_layout.addLayout(usb)
        self.connection = W.QLabel(device.state)
        self.connection.setWordWrap(True)
        self.connection.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        connection_layout.addWidget(self.connection)
        layout.addWidget(connection)

        controls = W.QGroupBox('仪器模式与采集')
        control_row = W.QHBoxLayout(controls)
        self.mode_picker = W.QComboBox()
        self.mode_picker.addItem('录波模式', 'RECORDER')
        self.mode_picker.addItem('示波器模式', 'SCOPE')
        self.mode_picker.setAccessibleName('仪器模式')
        control_row.addWidget(self.mode_picker)
        self.switch_mode = W.QPushButton('切换模式')
        self.start = W.QPushButton('启动仪器采集')
        self.stop = W.QPushButton('停止仪器采集')
        for button in (self.switch_mode, self.start, self.stop):
            control_row.addWidget(button)
        control_row.addStretch()
        layout.addWidget(controls)

        sampling = W.QGroupBox()
        layout.addWidget(sampling)
        self.sampling_group = sampling
        self.form = W.QFormLayout(sampling)
        self.rate = spin(5, 100000000, 2000, 6)
        self.duration = spin(10, 1728000, 10, 0)
        self.scope_rate = W.QComboBox()
        self.scope_rate.setPlaceholderText('请选择采样率')
        for rate in SCOPE_RATES:
            self.scope_rate.addItem(sample_rate_label(rate), rate)
        self.tdiv = W.QComboBox()
        self.tdiv.setPlaceholderText('请选择时基')
        for unit, scale, divisions in (('µs', 1e-6, SHORT_DIVISIONS), ('ms', 1e-3, SHORT_DIVISIONS),
                                       ('s', 1, SECOND_DIVISIONS), ('min', 60, MINUTE_DIVISIONS)):
            for division in divisions:
                self.tdiv.addItem(f'{division} {unit}/div', division * scale)
                if unit == 'µs' and division < 10:
                    self.tdiv.setItemData(self.tdiv.count() - 1, '仪器仅支持最高 1 MS/s 时，手册所列最短为 10 µs/div。',
                                          QtCore.Qt.ItemDataRole.ToolTipRole)
        for name, seconds in SCOPE_TIME_PRESETS.items():
            if name.startswith('HOUR'):
                self.tdiv.addItem(f'{seconds // 3600} h/div', seconds)
        self.form.addRow('仪器采样率 (S/s)', self.rate)
        self.form.addRow('仪器采样率', self.scope_rate)
        self.form.addRow('录波总时长 (s)', self.duration)
        self.form.addRow('时基 T/div', self.tdiv)
        self.scope_readback = W.QLabel('等待回读采样率、时基和记录长度。')
        self.scope_readback.setWordWrap(True)
        self.form.addRow(self.scope_readback)
        self.memory_note = W.QLabel('下发录波设置会使用内存记录并关闭 SD 自动记录。')
        self.form.addRow(self.memory_note)

        channels = W.QGroupBox('仪器通道设置')
        layout.addWidget(channels, 1)
        channel_layout = W.QVBoxLayout(channels)
        self.table = W.QTableWidget(len(TRACES), 5)
        self.table.setHorizontalHeaderLabels(['通道', '仪器标签', '探头倍率', '对称量程 ±V', '带宽 Hz'])
        self.table.setEditTriggers(W.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(W.QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(W.QHeaderView.ResizeMode.Stretch)
        channel_layout.addWidget(self.table)
        editor_row = W.QHBoxLayout()
        channel_layout.addLayout(editor_row)
        self.channel_editor = ChannelEditor()
        editor_row.addWidget(self.channel_editor, 1)
        self.edit = W.QPushButton('下发所选通道')
        self.edit.clicked.connect(self.apply_channel)
        editor_row.addWidget(self.edit)
        channel_layout.addWidget(W.QLabel('通道下发采用 DC 耦合、关闭线性缩放，并开启仪器端显示。'))

        self.status = W.QLabel('连接仪器后可读取和下发设置。')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.StandardButton.Close)
        self.refresh = buttons.addButton('刷新仪器设置', W.QDialogButtonBox.ButtonRole.ActionRole)
        self.apply = buttons.addButton('下发采样参数', W.QDialogButtonBox.ButtonRole.ApplyRole)
        self.refresh.clicked.connect(self.request_read)
        self.apply.clicked.connect(self.apply_sampling)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.table.itemSelectionChanged.connect(self.select_channel)
        self.channel_editor.changed.connect(self.update_buttons)
        self.scope_rate.currentIndexChanged.connect(self.update_buttons)
        self.tdiv.currentIndexChanged.connect(self.update_buttons)
        self.scan_button.clicked.connect(device.scan)
        self.connect_button.clicked.connect(lambda: device.connect_device(self.address.currentText().strip()))
        self.disconnect_button.clicked.connect(device.disconnect_device)
        self.switch_mode.clicked.connect(lambda: self.run_action('mode', '正在切换模式…', self.mode_picker.currentData()))
        self.start.clicked.connect(lambda: self.run_action('start', '正在启动仪器采集…'))
        self.stop.clicked.connect(lambda: self.run_action('stop', '正在停止仪器采集…'))
        device.addresses_found.connect(self.show_usb_addresses)
        device.state_changed.connect(self.update_connection)
        device.connected.connect(self.connection_changed)
        device.settings.connect(self.show_settings)
        device.sampling.connect(self.set_sampling)
        device.operation_finished.connect(self.operation_finished)
        self.show_mode(self.mode)
        self.update_channels()
        self.table.selectRow(0)

    def show_usb_addresses(self, addresses):
        address = self.address.currentText().strip()
        self.address.clear()
        self.address.addItems(addresses)
        if address in addresses or (address and not addresses):
            self.address.setCurrentText(address)

    def update_connection(self, state):
        self.connection.setText(state)
        if self.device.ready and self.device.current:
            settings = self.device.current
            mode = '录波模式' if settings['mode'].upper().startswith('REC') else '示波器模式'
            acquisition = '采集中' if settings['condition'] & 0x1007 else '空闲'
            self.connection.setText(f'{state} · {settings["identity"]} · {mode} · 最近回读：{acquisition}')
        self.update_buttons()

    def connection_changed(self, connected):
        self.pending = None
        self.has_sampling = False
        self.scope_readback.setText('等待回读采样率、时基和记录长度。')
        self.update_channels()
        self.status.setText('已连接，可以回读仪器设置。' if connected else '仪器已断开。')
        if connected and self.isVisible():
            self.request_read()

    def show_settings(self, settings):
        mode = 'RECORDER' if settings['mode'].upper().startswith('REC') else 'SCOPE'
        if self.mode != mode:
            self.has_sampling = False
        self.mode_picker.setCurrentIndex(self.mode_picker.findData(mode))
        self.show_mode(mode)
        self.update_connection(self.device.state)
        self.update_channels()

    def showEvent(self, event):
        super().showEvent(event)
        if self.device.ready and not self.has_sampling:
            self.request_read()

    def show_mode(self, mode):
        self.mode = mode
        recorder = mode == 'RECORDER'
        self.sampling_group.setTitle('采样设置 · 录波模式' if recorder else '采样设置 · 示波器模式')
        self.form.setRowVisible(self.rate, recorder)
        self.form.setRowVisible(self.scope_rate, not recorder)
        self.form.setRowVisible(self.duration, recorder)
        self.form.setRowVisible(self.tdiv, not recorder)
        self.form.setRowVisible(self.scope_readback, not recorder)
        self.form.setRowVisible(self.memory_note, recorder)

    def update_channels(self):
        channels = (self.device.current or {}).get('channels', {})
        for row, trace in enumerate(TRACES):
            current = channels.get(trace, {})
            label = current.get('label', '未回读').strip('"')
            probe = current.get('probe', '—')
            bandwidth = current.get('bwid', '—')
            half_range = '—'
            try:
                half_range = f'{float(current["vdiv"]) * 5:g}'
            except (KeyError, ValueError):
                pass
            values = (channel_name(trace), label, probe, half_range, bandwidth)
            for column, value in enumerate(values):
                self.table.setItem(row, column, W.QTableWidgetItem(value))
        self.select_channel()

    def select_channel(self):
        row = self.table.currentRow()
        channels = (self.device.current or {}).get('channels', {})
        self.channel_editor.load(channels.get(TRACES[row], {}) if row >= 0 else {})
        self.update_buttons()

    def update_buttons(self):
        usb_busy = self.device.worker is not None or self.device.usb_scan is not None
        self.address.setEnabled(not usb_busy)
        self.scan_button.setEnabled(not usb_busy)
        self.connect_button.setEnabled(not usb_busy)
        self.disconnect_button.setEnabled(self.device.worker is not None and not self.device.worker.isInterruptionRequested())
        available = self.device.ready and self.pending is None
        for widget in (self.mode_picker, self.switch_mode, self.start, self.stop):
            widget.setEnabled(available)
        self.refresh.setEnabled(available)
        sampling_enabled = available and self.has_sampling
        scope_selected = self.scope_rate.currentIndex() >= 0 and self.tdiv.currentIndex() >= 0
        self.apply.setEnabled(sampling_enabled and (self.mode == 'RECORDER' or scope_selected))
        row = self.table.currentRow()
        channels = (self.device.current or {}).get('channels', {})
        editable = available and row >= 0 and TRACES[row] in channels
        self.channel_editor.setEnabled(editable)
        self.edit.setEnabled(editable and self.channel_editor.is_complete())
        self.table.setEnabled(self.pending != 'channel')
        for widget in (self.rate, self.duration, self.scope_rate, self.tdiv):
            widget.setEnabled(sampling_enabled)

    def request_read(self):
        if self.run_action('sampling_read', '正在回读通道和采样参数…'):
            self.has_sampling = False

    def run_action(self, action, message, data=None):
        if self.pending is not None or not self.device.send(action, data, quiet=True):
            return False
        self.pending = action
        self.status.setText(message)
        self.update_buttons()
        return True

    def set_sampling(self, result):
        if self.pending not in ('sampling_read', 'acquire'):
            return
        self.show_mode(result['mode'])
        if self.mode == 'SCOPE':
            rate_index = preset_index(self.scope_rate, result['rate'])
            time_index = preset_index(self.tdiv, result['tdiv'])
            self.scope_rate.setCurrentIndex(rate_index)
            self.tdiv.setCurrentIndex(time_index)
            time_label = self.tdiv.itemText(time_index) if time_index >= 0 else f'{result["tdiv"]:g} s/div'
            self.scope_readback.setText(f'仪器回读 · {sample_rate_label(result["rate"])} · {time_label} · '
                                        f'记录长度档位 {result["record_length"]:,} 点')
            self.has_sampling = True
            if self.pending == 'sampling_read':
                self.status.setText('已回读通道和采样参数。' if rate_index >= 0 and time_index >= 0 else
                                    '当前值超出预设列表。请选择采样率和时基后再下发。')
            return

        time_value = result['duration']
        self.has_sampling = (self.duration.minimum() <= time_value <= self.duration.maximum()
                             and self.rate.minimum() <= result['rate'] <= self.rate.maximum())
        if self.has_sampling:
            self.rate.setValue(result['rate'])
            self.duration.setValue(time_value)
            self.status.setText('已回读通道和采样参数。')
        else:
            self.status.setText(f"当前采样率 {result['rate']:g} Hz，时间参数 {time_value:g} s，超出此窗口可设置的范围。")

    def apply_sampling(self):
        if not self.apply.isEnabled():
            return
        if self.mode == 'RECORDER':
            data = (self.mode, self.rate.value(), int(self.duration.value()), None)
        else:
            data = (self.mode, self.scope_rate.currentData(), None, self.tdiv.currentData())
        if self.run_action('acquire', '正在下发并核对采样参数…', data) and self.mode == 'SCOPE':
            self.has_sampling = False
            self.scope_readback.setText('等待回读采样率、时基和记录长度。')

    def apply_channel(self):
        if not self.edit.isEnabled():
            return
        trace = TRACES[self.table.currentRow()]
        self.run_action('channel', '正在下发并核对通道参数…', (trace, self.channel_editor.settings()))

    def operation_finished(self, action, error):
        if action != self.pending:
            return
        self.pending = None
        if error:
            self.status.setText(f'操作失败：{error}')
            if action == 'mode' or (action == 'acquire' and self.mode == 'RECORDER'):
                self.has_sampling = False
        elif action == 'mode':
            self.request_read()
        elif action in ('start', 'stop'):
            self.status.setText('仪器采集命令已完成，最新状态见上方回读。')
        elif action in ('acquire', 'channel'):
            self.status.setText('设置已下发并回读核对。')
        self.update_buttons()
