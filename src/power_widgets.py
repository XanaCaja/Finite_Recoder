from uuid import uuid4

from PySide6 import QtCore, QtGui, QtWidgets as W

from command_widgets import DeviceCommandPanel, command_label
from numeric_widgets import CompactSpinBox
from power_models import MODELS, MODEL_NAMES
from power_rtu import PowerProfile
from serial_widgets import baud_picker, port_picker, refresh_port_picker

POWER_MIME = 'application/x-dl350-power-card'


class DragHandle(W.QLabel):
    def __init__(self, uid):
        super().__init__('⠿ 拖动排序')
        self.uid = uid
        self.origin = None
        self.setCursor(QtCore.Qt.CursorShape.OpenHandCursor)

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.origin = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (self.origin is None or not event.buttons() & QtCore.Qt.MouseButton.LeftButton
                or (event.position().toPoint() - self.origin).manhattanLength() < W.QApplication.startDragDistance()):
            return
        self.origin = None
        drag = QtGui.QDrag(self)
        data = QtCore.QMimeData()
        data.setData(POWER_MIME, self.uid.encode('ascii'))
        drag.setMimeData(data)
        drag.exec(QtCore.Qt.DropAction.MoveAction)


class PowerCard(W.QGroupBox):
    remove = QtCore.Signal(str)
    move = QtCore.Signal(str, str, bool)

    def __init__(self, profile, ports=()):
        super().__init__()
        self.uid = profile.uid
        self.setAcceptDrops(True)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(4)
        header = W.QHBoxLayout()
        layout.addLayout(header)
        header.addWidget(DragHandle(self.uid))
        self.enabled = W.QCheckBox('加入采集')
        self.enabled.setChecked(profile.enabled)
        header.addWidget(self.enabled)
        header.addWidget(W.QLabel('寄存器地址段'))
        self.base = W.QComboBox()
        for address in (0x0000, 0x1000):
            self.base.addItem(f'0x{address:04X}', address)
        self.base.setCurrentIndex(max(0, self.base.findData(profile.base)))
        self.base.setToolTip('寄存器编号的起点。例如实际电压相对偏移 0x0002，两段对应 0x0002 或 0x1002。')
        header.addWidget(self.base)
        self.status = W.QLabel()
        self.status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        header.addWidget(self.status, 1)
        delete = W.QPushButton('移除')
        delete.clicked.connect(lambda: self.remove.emit(self.uid))
        header.addWidget(delete)
        grid = W.QGridLayout()
        grid.setVerticalSpacing(4)
        layout.addLayout(grid)
        self.name = W.QLineEdit(profile.name)
        self.name.setMaxLength(36)
        self.name.setMaximumWidth(125)
        self.model = W.QComboBox()
        self.model.addItem('选择型号', '')
        for model in MODEL_NAMES:
            self.model.addItem(model, model)
        self.model.setCurrentIndex(max(0, self.model.findData(profile.model)))
        self.model.setMaximumWidth(140)
        self.port = port_picker(profile.port, ports)
        self.baud = baud_picker(profile.baud)
        self.address = W.QComboBox()
        for address in range(6):
            self.address.addItem(str(address), address)
        if profile.address > 5:
            self.address.addItem(f'{profile.address}（已保存）', profile.address)
        self.address.setCurrentIndex(self.address.findData(profile.address))
        self.address.setMaximumWidth(115)
        self.address.setToolTip('选择电源实际使用的通讯地址。')
        self.interval = CompactSpinBox()
        self.interval.setRange(0.2, 60)
        self.interval.setValue(profile.interval)
        self.interval.setMaximumWidth(100)
        for index, (label, field) in enumerate((('名称', self.name), ('型号', self.model), ('COM 口', self.port),
                                                 ('波特率', self.baud), ('通讯地址', self.address), ('周期 (s)', self.interval))):
            row, side = divmod(index, 3)
            grid.addWidget(W.QLabel(label), row, 2 * side)
            grid.addWidget(field, row, 2 * side + 1)

    def profile(self):
        try:
            baud = int(self.baud.currentText().strip())
        except ValueError:
            raise ValueError(f'{self.name.text()}：请填写有效波特率') from None
        return PowerProfile(self.uid, self.name.text().strip(), self.model.currentData(), self.port.currentText().strip().upper(),
                            baud, self.address.currentData(), self.base.currentData(), self.interval.value(), self.enabled.isChecked())

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat(POWER_MIME):
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        if event.mimeData().hasFormat(POWER_MIME):
            event.acceptProposedAction()

    def dropEvent(self, event):
        if event.mimeData().hasFormat(POWER_MIME):
            source = bytes(event.mimeData().data(POWER_MIME)).decode('ascii', errors='ignore')
            self.move.emit(source, self.uid, event.position().y() < self.height() / 2)
            event.acceptProposedAction()


class PowerCards(W.QWidget):
    refresh_ports = QtCore.Signal()

    def __init__(self, serial_available):
        super().__init__()
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        header = W.QHBoxLayout()
        header.addWidget(W.QLabel('Modbus RTU · 8N1 · 每台使用独立串口'))
        header.addStretch()
        refresh = W.QPushButton('刷新串口')
        refresh.setEnabled(serial_available)
        refresh.clicked.connect(self.refresh_ports)
        header.addWidget(refresh)
        button = W.QPushButton('添加电源')
        button.clicked.connect(self.add_default)
        header.addWidget(button)
        layout.addLayout(header)
        self.cards_layout = W.QVBoxLayout()
        layout.addLayout(self.cards_layout)
        self.cards = []
        self.ports = []

    def set_ports(self, ports):
        self.ports = ports
        for card in self.cards:
            refresh_port_picker(card.port, ports)

    def add_default(self):
        names = {card.name.text() for card in self.cards}
        number = next(index for index in range(1, len(names) + 2) if f'电源 {index}' not in names)
        self.add(PowerProfile(uuid4().hex, f'电源 {number}'))

    def add(self, profile):
        card = PowerCard(profile, self.ports)
        card.remove.connect(self.remove)
        card.move.connect(self.reorder)
        self.cards.append(card)
        self.cards_layout.addWidget(card)

    def remove(self, uid):
        card = next((card for card in self.cards if card.uid == uid), None)
        if card is not None:
            self.cards.remove(card)
            self.cards_layout.removeWidget(card)
            card.hide()
            card.deleteLater()

    def load(self, profiles):
        for card in list(self.cards):
            self.remove(card.uid)
        for profile in profiles:
            self.add(profile)

    def reorder(self, source, target, before):
        if source == target:
            return
        card = next((card for card in self.cards if card.uid == source), None)
        anchor = next((card for card in self.cards if card.uid == target), None)
        if card is None or anchor is None:
            return
        self.cards.remove(card)
        index = self.cards.index(anchor) + int(not before)
        self.cards.insert(index, card)
        self.cards_layout.removeWidget(card)
        self.cards_layout.insertWidget(index, card)

    def profiles(self):
        return tuple(card.profile() for card in self.cards)

    def show_status(self, uid, message):
        for card in self.cards:
            if card.uid == uid:
                card.status.setText(message)
                break


class PowerCommands(W.QDialog):
    def __init__(self, owner, manager):
        super().__init__(owner)
        self.setWindowTitle('电源命令下发')
        self.resize(740, 490)
        self.manager = manager
        self.controls = {}
        self.profiles = {}
        layout = W.QVBoxLayout(self)
        layout.addWidget(command_label('按 CV 使用，电流为限流设定。下发电压和限流不会切换电源模式或启停输出。'))
        self.empty = command_label('请先在「波形监测设置」添加并应用电源。')
        layout.addWidget(self.empty)
        scroll = W.QScrollArea()
        scroll.setWidgetResizable(True)
        body = W.QWidget()
        self.rows = W.QVBoxLayout(body)
        self.rows.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)
        close = W.QDialogButtonBox(W.QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.close)
        layout.addWidget(close)
        manager.changed.connect(self.reload)
        manager.status.connect(self.show_status)
        manager.result.connect(self.show_result)
        manager.readback.connect(self.show_readback)
        self.reload()

    def reload(self):
        previous = self.controls
        profiles = self.manager.profiles
        while self.rows.count():
            self.rows.takeAt(0)
        self.controls = {}
        self.empty.setVisible(not profiles)
        for uid, profile in profiles.items():
            if profile == self.profiles.get(uid):
                card = previous.pop(uid)
            else:
                card = self.build_card(profile)
            self.rows.addWidget(card)
            self.controls[uid] = card
        for card in previous.values():
            card.hide()
            card.deleteLater()
        self.profiles = profiles.copy()

    def build_card(self, profile):
        card = DeviceCommandPanel(profile.name, ('实测电压', '实测电流', '设备设定电压', '设备限流设定'))
        card.target.setText(f'{profile.model or "未选型号"} · {profile.port or "未设串口"} · 地址 {profile.address}')
        try:
            profile.validate()
        except ValueError as error:
            configured = False
            card.status.setText('通讯配置待完成')
            card.set_result(str(error))
        else:
            configured = True
            card.status.setText('待命')

        model = MODELS.get(profile.model)
        for key, label in (('voltage', '电压'), ('current', '限流')):
            row = W.QHBoxLayout()
            field = W.QLineEdit('0')
            field.setMaximumWidth(100)
            button = W.QPushButton(f'下发{label}')
            button.setAutoDefault(False)
            button.clicked.connect(lambda _=False, uid=profile.uid, target=key, edit=field: self.submit(uid, target, edit.text()))
            if model:
                spec = getattr(model, key)
                field.setToolTip(f'允许范围 0～{spec.maximum} {spec.unit}')
                label = f'{label} ({spec.unit})'
            field.setEnabled(configured)
            button.setEnabled(configured)
            row.addWidget(field)
            row.addWidget(button)
            row.addStretch()
            card.form.addRow(label, row)
        return card

    def submit(self, uid, key, value):
        try:
            self.manager.submit(uid, key, value)
            message = '正在下发并读取设定值…'
        except (ValueError, KeyError) as error:
            message = str(error)
        self.controls[uid].set_result(message)

    def show_status(self, uid, message):
        if uid in self.controls:
            self.controls[uid].status.setText(message)

    def show_result(self, uid, message, success):
        if uid in self.controls:
            self.controls[uid].set_result(message)

    def show_readback(self, uid, values):
        if uid not in self.controls:
            return
        model = MODELS[self.manager.profiles[uid].model]
        readings = []
        for code, quantity in zip((*values[2:], *values[:2]), (model.voltage, model.current) * 2):
            value = code * quantity.step
            readings.append(f'{value:g} {quantity.unit}' if value else f'0 {quantity.unit}')
        self.controls[uid].set_readings(*readings)
