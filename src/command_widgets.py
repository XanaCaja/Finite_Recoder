"""Shared controls and device readings for the command dialogs."""

from PySide6 import QtCore, QtWidgets as W


def command_label(text=''):
    label = W.QLabel(text)
    label.setTextFormat(QtCore.Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


class DeviceCommandPanel(W.QGroupBox):
    def __init__(self, title, measurements):
        super().__init__(title)
        self.setStyleSheet('''
            QLabel[commandRole="subtle"] { color: palette(placeholder-text); }
            QLabel[commandRole="heading"] { font-weight: 600; }
            QLabel[commandRole="reading"] { font-weight: 600; }
            QLabel[commandRole="status"] {
                background-color: palette(alternate-base);
                border-radius: 6px;
                padding: 3px 8px;
            }
            QFrame[commandRole="readout"] {
                background-color: palette(base);
                border: 1px solid palette(midlight);
                border-radius: 8px;
            }
        ''')
        layout = W.QVBoxLayout(self)
        layout.setSpacing(10)
        header = W.QHBoxLayout()
        self.target = command_label()
        self.target.setProperty('commandRole', 'subtle')
        self.status = command_label()
        self.status.setProperty('commandRole', 'status')
        self.status.setMaximumWidth(220)
        header.addWidget(self.target, 1)
        header.addWidget(self.status)
        layout.addLayout(header)

        columns = W.QHBoxLayout()
        columns.setSpacing(14)
        controls = W.QWidget()
        self.form = W.QFormLayout(controls)
        self.form.setContentsMargins(0, 8, 8, 8)
        self.form.setFieldGrowthPolicy(W.QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        controls_heading = command_label('设定与下发')
        controls_heading.setProperty('commandRole', 'heading')
        self.form.addRow(controls_heading)
        readings = W.QFrame()
        readings.setProperty('commandRole', 'readout')
        readout = W.QFormLayout(readings)
        readings_heading = command_label('最近设备回读')
        readings_heading.setProperty('commandRole', 'heading')
        readout.addRow(readings_heading)
        self.values = []
        for name in measurements:
            value = command_label('—')
            value.setProperty('commandRole', 'reading')
            self.values.append(value)
            readout.addRow(name, value)
        self.timestamp = command_label('等待设备回读')
        self.timestamp.setProperty('commandRole', 'subtle')
        readout.addRow(self.timestamp)
        columns.addWidget(controls, 3)
        columns.addWidget(readings, 2)
        layout.addLayout(columns)

        self.result = command_label()
        self.result.hide()
        layout.addWidget(self.result)

    def set_result(self, text):
        self.result.setText(text)
        self.result.setVisible(bool(text))

    def set_readings(self, *readings):
        for label, text in zip(self.values, readings):
            label.setText(text)
        self.timestamp.setText(f'回读时间 {QtCore.QTime.currentTime().toString("HH:mm:ss")}')

    def clear_readings(self):
        for label in self.values:
            label.setText('—')
        self.timestamp.setText('等待设备回读')
