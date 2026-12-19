"""Configuration for the monitoring session and serial devices."""

from PySide6 import QtCore, QtWidgets as W

from monitor import TRACES, channel_name
from monitor_profiles import MonitorProfile
from numeric_widgets import spin
from power_widgets import PowerCards


class MonitorSettingsDialog(W.QDialog):
    def __init__(self, owner, alicat):
        super().__init__(owner)
        self.owner = owner
        self.alicat = alicat
        self.setWindowTitle('波形监测设置')
        self.resize(710, 540)
        layout = W.QVBoxLayout(self)
        self.tabs = W.QTabWidget()
        layout.addWidget(self.tabs, 1)
        monitor_page = W.QWidget()
        monitor_layout = W.QVBoxLayout(monitor_page)
        self.tabs.addTab(monitor_page, '监测范围')
        dl350_group = W.QGroupBox('DL350 MONITOR 轮询')
        dl350_layout = W.QVBoxLayout(dl350_group)
        period_row = W.QHBoxLayout()
        self.interval = spin(0.02, 60, 0.5, 2)
        self.interval.setSuffix(' s')
        period_label = W.QLabel('MONITOR 查询周期')
        period_label.setBuddy(self.interval)
        self.rate = W.QLabel()
        self.rate.setToolTip('每轮只查询已勾选的通道，实际周期取决于仪器应答时间。')
        for widget in (period_label, self.interval, self.rate):
            period_row.addWidget(widget)
        period_row.addStretch()
        dl350_layout.addLayout(period_row)
        dl350_layout.addWidget(W.QLabel('监测通道'))
        channel_grid = W.QGridLayout()
        self.checks = {}
        for index, trace in enumerate(TRACES):
            check = W.QCheckBox(channel_name(trace))
            check.setChecked(True)
            check.toggled.connect(self.update_rate)
            channel_grid.addWidget(check, index // 4, index % 4)
            self.checks[trace] = check
        dl350_layout.addLayout(channel_grid)
        monitor_layout.addWidget(dl350_group)
        hint = W.QLabel('流量计和电源的采集开关、轮询频率与串口参数在对应设备页设置。')
        hint.setWordWrap(True)
        monitor_layout.addWidget(hint)
        monitor_layout.addStretch()
        alicat_page = W.QWidget()
        alicat_layout = W.QVBoxLayout(alicat_page)
        alicat_layout.addWidget(alicat)
        alicat_layout.addStretch()
        self.tabs.addTab(alicat_page, 'Alicat 通讯与采集')
        power_page = W.QScrollArea()
        power_page.setWidgetResizable(True)
        body = W.QWidget()
        power_page.setWidget(body)
        power_layout = W.QVBoxLayout(body)
        self.powers = PowerCards(alicat.available)
        self.powers.refresh_ports.connect(alicat.refresh_ports)
        alicat.ports_changed.connect(self.powers.set_ports)
        power_layout.addWidget(self.powers)
        power_layout.addStretch()
        self.tabs.addTab(power_page, '电源通讯与采集')
        self.status = W.QLabel('点击 Apply 保存并应用。')
        self.status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = W.QDialogButtonBox()
        apply_button = buttons.addButton('Apply', W.QDialogButtonBox.ButtonRole.ApplyRole)
        buttons.addButton('Close', W.QDialogButtonBox.ButtonRole.RejectRole)
        apply_button.clicked.connect(self.apply)
        buttons.rejected.connect(self.close)
        layout.addWidget(buttons)
        self.interval.valueChanged.connect(self.update_rate)
        self.update_rate()

    def selected_traces(self):
        return tuple(trace for trace, check in self.checks.items() if check.isChecked())

    def update_rate(self):
        count = len(self.selected_traces())
        text = f'目标 {1 / self.interval.value():.3g} 轮/秒 · {count} 路' if count else '当前未选中 DL350 通道'
        self.rate.setText(text)

    def reload(self, profile):
        self.interval.setValue(profile.period)
        for trace, check in self.checks.items():
            check.setChecked(trace in profile.traces)
        self.alicat.restore_fields()
        self.powers.load(profile.supplies)
        self.status.setText('点击 Apply 保存并应用。')
        self.update_rate()

    def apply(self):
        try:
            profile = MonitorProfile(self.interval.value(), self.selected_traces(), self.alicat.draft(),
                                     self.alicat.enabled.isChecked(), self.powers.profiles())
            self.owner.apply_monitor_profile(profile)
        except (ValueError, OSError) as error:
            self.status.setText(str(error))
            return
        self.status.setText('DL350、流量计和电源设置已保存并应用。')
