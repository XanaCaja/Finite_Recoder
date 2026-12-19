import sys
from pathlib import Path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / 'vendor'))
import time

from PySide6 import QtCore, QtWidgets as W

from alicat_panel import AlicatCommands, AlicatPanel
from dl350_session import Dl350Session
from dl350_window import SamplingDialog
from monitor import TRACES, channel_name
from monitor_profiles import load_profile, save_profile
from monitor_settings import MonitorSettingsDialog
from monitor_storage import MonitorStorage
from power_rtu import PowerManager
from power_widgets import PowerCommands
from wave_buffer import WaveBuffer
from wave_layouts import MAX_WINDOWS, WaveLayouts
from wave_window import WaveWindow


class MainWindow(W.QMainWindow):
    def __init__(self, layout_path=None):
        super().__init__()
        self.samples = WaveBuffer(len(TRACES))
        self.alicat_samples = WaveBuffer(2)
        self.power_samples = {}
        self.alicat_break = False
        self.dl350_break = False
        self.monitoring = False
        self.waiting_for_data_save = False
        self.origin = time.monotonic()
        self.waves = {}
        config_path = Path(layout_path) if layout_path else PROJECT_ROOT / 'config' / 'wave_layouts.ini'
        data_directory = config_path.with_name('data') if layout_path else PROJECT_ROOT / 'data'
        self.wave_layouts = WaveLayouts(config_path)
        self.monitor_profile = load_profile(self.wave_layouts.settings)
        profile = self.monitor_profile
        self.dl350 = Dl350Session(profile.period, profile.traces, self)
        self.power = PowerManager(self.monitor_profile.supplies, self)
        self.monitor_storage = MonitorStorage(data_directory, [channel_name(trace) for trace in TRACES], self)
        self.setWindowTitle('多设备监测与控制')
        self.resize(850, 590)
        root = W.QWidget()
        self.setCentralWidget(root)
        layout = W.QVBoxLayout(root)
        devices = W.QGroupBox('设备')
        device_layout = W.QGridLayout(devices)
        layout.addWidget(devices)
        monitoring = W.QGroupBox('监测与记录')
        monitor_layout = W.QVBoxLayout(monitoring)
        layout.addWidget(monitoring)
        row = W.QHBoxLayout()
        monitor_layout.addLayout(row)
        self.monitor_button = W.QPushButton('开始监测')
        self.monitor_button.clicked.connect(lambda: self.request_monitor(not self.monitoring))
        row.addWidget(self.monitor_button)
        for text, callback in [('波形监测设置', lambda: self.open_monitor_settings()), ('波形显示', lambda: self.open_wave())]:
            button = W.QPushButton(text)
            button.clicked.connect(callback)
            row.addWidget(button)
        layouts = W.QPushButton('波形布局')
        self.wave_menu = W.QMenu(layouts)
        self.wave_menu.aboutToShow.connect(self.refresh_wave_menu)
        layouts.setMenu(self.wave_menu)
        row.addWidget(layouts)
        row.addStretch()
        self.monitor_status = W.QLabel('未开始监测')
        self.monitor_status.setWordWrap(True)
        monitor_layout.addWidget(self.monitor_status)
        storage_row = W.QHBoxLayout()
        monitor_layout.addLayout(storage_row)
        self.storage_button = W.QPushButton('新建数据文件')
        self.storage_button.setEnabled(False)
        self.storage_button.setToolTip('中止保存后可新建文件继续记录，监测和波形缓存继续运行。')
        self.storage_button.clicked.connect(self.monitor_storage.toggle)
        self.storage_status = W.QLabel('开始监测后自动保存数据')
        self.storage_status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.storage_status.setWordWrap(True)
        self.storage_status.setToolTip(str(self.monitor_storage.directory))
        storage_row.addWidget(self.storage_button)
        storage_row.addWidget(self.storage_status, 1)
        self.monitor_storage.changed.connect(self.update_storage_status)
        self.monitor_storage.writer.finished.connect(self.finish_storage_shutdown)
        self.values = W.QLabel('等待 MONITOR 数据')
        self.values.setWordWrap(True)
        monitor_layout.addWidget(self.values)
        self.log = W.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(1000)
        self.monitor_storage.message.connect(self.log.appendPlainText)
        self.alicat = AlicatPanel(self, profile.alicat, profile.collect_flow)
        self.alicat.message.connect(self.log.appendPlainText)
        self.alicat.sample.connect(self.receive_alicat)
        self.alicat.source_changed.connect(self.reset_alicat_data)
        self.alicat.stopped.connect(self.mark_alicat_break)
        flow_status = W.QLabel(self.alicat.status_text)
        flow_status.setWordWrap(True)
        flow_status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.alicat.status_changed.connect(flow_status.setText)
        self.monitor_dialog = MonitorSettingsDialog(self, self.alicat)
        self.sampling_dialog = SamplingDialog(self.dl350, self)
        self.alicat_commands = AlicatCommands(self, self.alicat)
        self.power_commands = PowerCommands(self, self.power)
        self.dl350_status = W.QLabel(self.dl350.state)
        self.power_summary = W.QLabel()
        for index, (name, status, buttons) in enumerate((
            ('DL350 · USB', self.dl350_status, (('设备控制…', self.open_sampling),)),
            ('Alicat · 串口', flow_status, (('通讯设置…', lambda: self.open_monitor_settings(1)),
                                          ('命令下发…', lambda: self.show_command_window(self.alicat_commands)))),
            ('电源 · 串口', self.power_summary, (('通讯设置…', lambda: self.open_monitor_settings(2)),
                                               ('命令下发…', lambda: self.show_command_window(self.power_commands)))),
        )):
            device_layout.addWidget(W.QLabel(name), index, 0)
            device_layout.addWidget(status, index, 1)
            for column, (caption, callback) in enumerate(buttons, 2):
                button = W.QPushButton(caption)
                button.clicked.connect(callback)
                device_layout.addWidget(button, index, column)
        device_layout.setColumnStretch(1, 1)
        self.dl350.message.connect(self.log.appendPlainText)
        self.dl350.state_changed.connect(self.dl350_status.setText)
        self.dl350.connected.connect(self.dl350_connection_changed)
        self.dl350.source_changed.connect(self.reset_dl350_data)
        self.dl350.sample.connect(self.receive)
        self.dl350.monitor_changed.connect(self.update_monitor_status)
        self.dl350.monitor_channels_changed.connect(self.monitor_channels_applied)
        self.power.sample.connect(self.receive_power)
        self.power.changed.connect(self.refresh_power_sources)
        self.power.status.connect(self.monitor_dialog.powers.show_status)
        self.power.result.connect(self.log_power_result)
        self.alicat.command_result.connect(self.log_alicat_result)
        log = W.QGroupBox('运行日志')
        W.QVBoxLayout(log).addWidget(self.log)
        layout.addWidget(log, 1)
        self.update_power_summary()
        self.update_monitor_status()

    def reset_dl350_data(self):
        self.samples.clear()
        for wave in self.waves.values():
            wave.reset_source(0)

    def dl350_connection_changed(self, connected):
        self.dl350_break = True
        if self.monitor_profile.traces:
            self.values.setText('等待 MONITOR 数据' if connected else 'DL350 已断开')
        self.sync_dl350_monitor()

    def sync_dl350_monitor(self):
        requested = self.monitoring and bool(self.monitor_profile.traces)
        self.dl350.request_monitor(requested)
        self.update_monitor_status()

    def request_monitor(self, enabled):
        if enabled == self.monitoring:
            return
        profile = self.monitor_profile
        serial_selected = self.alicat.available and (profile.collect_flow or any(power.enabled for power in profile.supplies))
        if enabled and not (serial_selected or (self.dl350.ready and profile.traces)):
            message = '请连接 DL350 并选择监测通道，或在设备设置中启用已配置的流量计、电源。'
            self.monitor_status.setText(message)
            self.log.appendPlainText(message)
            return
        self.monitoring = enabled
        self.monitor_button.setText('暂停监测' if enabled else '开始监测')
        if not enabled:
            self.dl350_break = True
        self.monitor_storage.set_monitoring(enabled)
        self.alicat.follow_monitor(enabled)
        self.power.follow_monitor(enabled)
        self.sync_dl350_monitor()

    def update_monitor_status(self, *_args):
        if not self.monitoring:
            self.monitor_status.setText('监测已暂停' if self.monitor_storage.last_path else '未开始监测')
            return
        profile = self.monitor_profile
        if not profile.traces:
            dl350_status = '未选通道'
        elif not self.dl350.ready:
            dl350_status = '等待连接'
        else:
            dl350_status = self.dl350.monitor_state
        flow_status = '已选' if profile.collect_flow else '未选'
        if not self.alicat.available:
            flow_status = '串口依赖不可用'
        count = sum(power.enabled for power in profile.supplies)
        self.monitor_status.setText(f'监测中 · DL350 {dl350_status} · 流量计 {flow_status} · 电源已选 {count} 台')

    def update_power_summary(self):
        total = len(self.power.profiles)
        selected = sum(profile.enabled for profile in self.power.profiles.values())
        self.power_summary.setText(f'已配置 {total} 台 · 加入监测 {selected} 台')

    def open_monitor_settings(self, page=0):
        if not self.monitor_dialog.isVisible():
            self.monitor_dialog.reload(self.monitor_profile)
        self.monitor_dialog.tabs.setCurrentIndex(page)
        self.show_command_window(self.monitor_dialog)

    def apply_monitor_profile(self, profile):
        profile.validate()
        owners = {worker.profile.port: uid for uid, worker in self.power.workers.items()}
        if self.alicat.worker is not None:
            owners[self.alicat.worker.config.port] = 'Alicat'
        for port, owner in [(profile.alicat.port, 'Alicat'), *((power.port, power.uid) for power in profile.supplies)]:
            if port in owners and owners[port] != owner:
                raise ValueError(f'{port} 正由另一设备使用，请暂停并等待关闭串口后再换给其他设备')
        if not save_profile(self.wave_layouts.settings, profile):
            raise OSError('监测设置未能保存，请检查配置文件的写入权限')
        previous = self.monitor_profile
        prior_supplies = {power.uid: power for power in previous.supplies}
        for power in profile.supplies:
            prior = prior_supplies.get(power.uid)
            if prior is not None and (prior.model, prior.port, prior.address, prior.base) != (power.model, power.port, power.address, power.base):
                self.power_samples.pop(power.uid, None)
                for wave in self.waves.values():
                    wave.reset_source(power.uid)
        self.monitor_profile = profile
        self.alicat.apply(profile.alicat, profile.collect_flow)
        self.power.apply(profile.supplies)
        self.alicat_commands.refresh()
        self.dl350.configure_monitor(profile.period, profile.traces)
        self.sync_dl350_monitor()
        if not profile.traces or (self.dl350.ready and self.samples):
            self.show_monitor_values(self.samples.latest[1:] if self.samples else ())
        else:
            self.values.setText('等待 MONITOR 数据' if self.dl350.ready else 'DL350 未连接')

    def show_command_window(self, window):
        if window is self.alicat_commands:
            window.refresh()
        window.showNormal()
        window.raise_()
        window.activateWindow()

    def log_alicat_result(self, message, success):
        self.log.appendPlainText(f'Alicat：{message}')

    def log_power_result(self, uid, message, success):
        target = self.power.profiles.get(uid)
        name = target.name if target else uid
        self.log.appendPlainText(f'{name}：{message}')

    def monitor_channels_applied(self, traces):
        if not traces:
            self.dl350_break = True

    def update_storage_status(self, status):
        self.storage_status.setText(status)
        path = self.monitor_storage.path
        self.storage_button.setText('中止保存' if path is not None else '新建数据文件')
        self.storage_button.setEnabled(self.monitor_storage.monitoring)
        self.storage_status.setToolTip(str(path or self.monitor_storage.last_path or self.monitor_storage.directory))

    def finish_storage_shutdown(self):
        if self.waiting_for_data_save:
            self.waiting_for_data_save = False
            self.close()

    def open_sampling(self):
        self.show_command_window(self.sampling_dialog)

    def receive(self, timestamp, values):
        self.monitor_storage.record(timestamp, 'DL350', values)
        elapsed = timestamp - self.origin
        self.samples.append(elapsed, values, max_gap=self.monitor_profile.period * 3, interrupted=self.dl350_break)
        self.dl350_break = False
        self.show_monitor_values(values)

    def show_monitor_values(self, values):
        selected = self.monitor_profile.traces
        if not selected:
            self.values.setText('DL350 当前未选中监测通道')
            return
        self.values.setText('   '.join(f'{channel_name(trace)}: {v:.6g}' for trace, v in zip(TRACES, values)
                                      if trace in selected))

    def receive_alicat(self, timestamp, reading):
        config = self.alicat.config
        values = (reading.volume, reading.mass)
        self.monitor_storage.record(timestamp, 'Alicat', values, ('', config.mass_unit), reading.status)
        elapsed = timestamp - self.origin
        self.alicat_samples.append(elapsed, values, max_gap=3 / config.frequency, interrupted=self.alicat_break)
        self.alicat_break = False

    def mark_alicat_break(self):
        self.alicat_break = True

    def reset_alicat_data(self):
        self.alicat_samples.clear()
        for wave in self.waves.values():
            wave.reset_source(1)

    def receive_power(self, uid, timestamp, voltage, current):
        profile = self.power.profiles[uid]
        values = (voltage, current)
        self.monitor_storage.record(timestamp, 'Power', values, device=(uid, profile.name, profile.model))
        elapsed = timestamp - self.origin
        if uid not in self.power_samples:
            self.power_samples[uid] = WaveBuffer(2)
        self.power_samples[uid].append(elapsed, values, max_gap=profile.interval * 3)

    def wave_buffer(self, source):
        if source == 0:
            return self.samples
        if source == 1:
            return self.alicat_samples
        return self.power_samples.get(source)

    def refresh_power_sources(self):
        self.update_power_summary()
        for uid in set(self.power_samples) - self.power.profiles.keys():
            self.power_samples.pop(uid, None)
            for wave in self.waves.values():
                wave.reset_source(uid)
        for wave in self.waves.values():
            wave.refresh_power_channels()

    def refresh_wave_menu(self):
        self.wave_menu.clear()
        for number in range(1, MAX_WINDOWS + 1):
            wave = self.waves.get(number)
            layout = wave.configuration() if wave else self.wave_layouts.load(number)
            state = '已打开' if wave else '已保存' if self.wave_layouts.contains(number) else '默认'
            action = self.wave_menu.addAction(f'窗口 {number} · {layout.rows} 行 {layout.columns} 列 · {state}')
            action.triggered.connect(lambda _checked=False, slot=number: self.open_wave(slot))

    def open_wave(self, number=None):
        if number is None:
            number = next((slot for slot in range(1, MAX_WINDOWS + 1) if slot not in self.waves), None)
        if number is None:
            message = f'最多可同时打开 {MAX_WINDOWS} 个波形窗口，请先关闭一个。'
            self.statusBar().showMessage(message, 5000)
            self.log.appendPlainText(message)
            return
        if number not in self.waves:
            wave = WaveWindow(self, number, self.wave_layouts.load(number))
            wave.closed.connect(self.forget_wave)
            self.waves[number] = wave
        wave = self.waves[number]
        if wave.isMinimized():
            wave.setWindowState(wave.windowState() & ~QtCore.Qt.WindowState.WindowMinimized)
        wave.show()
        wave.raise_()
        wave.activateWindow()

    def forget_wave(self, number):
        self.waves.pop(number, None)

    def edit_channel(self, trace):
        self.open_sampling()
        self.sampling_dialog.table.selectRow(TRACES.index(trace))

    def closeEvent(self, event):
        if self.dl350.usb_scan is not None:
            self.log.appendPlainText('USB 查找尚未结束，请稍后关闭')
            event.ignore()
            return
        self.request_monitor(False)
        if self.dl350.worker is not None:
            self.dl350.disconnect_device()
            self.log.appendPlainText('正在完成当前通信并断开，请稍后再次关闭；不会自动停止仪器。')
            event.ignore()
            return
        alicat_busy = self.alicat.shutdown()
        power_busy = self.power.shutdown()
        if alicat_busy or power_busy:
            self.log.appendPlainText('正在关闭设备串口，请稍后再次关闭。')
            event.ignore()
            return
        self.waiting_for_data_save = True
        if self.monitor_storage.shutdown():
            self.log.appendPlainText('正在写完监测数据文件…')
            event.ignore()
            return
        self.waiting_for_data_save = False
        self.sampling_dialog.close()
        self.monitor_dialog.close()
        self.alicat_commands.close()
        self.power_commands.close()
        for wave in list(self.waves.values()):
            wave.close()
        event.accept()


if __name__ == '__main__':
    application = W.QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(application.exec())
