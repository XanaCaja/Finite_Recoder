from PySide6 import QtGui, QtWidgets as W


BAUD_RATES = (9600, 19200, 38400, 57600, 115200)


def baud_picker(value):
    field = W.QComboBox()
    field.setEditable(True)
    field.setInsertPolicy(W.QComboBox.InsertPolicy.NoInsert)
    field.addItems([str(rate) for rate in BAUD_RATES])
    field.lineEdit().setValidator(QtGui.QIntValidator(300, 1000000, field))
    field.setEditText(str(value))
    field.setMaximumWidth(130)
    return field


def port_picker(value, ports=()):
    field = W.QComboBox()
    field.setEditable(True)
    field.setInsertPolicy(W.QComboBox.InsertPolicy.NoInsert)
    field.lineEdit().setPlaceholderText('选择或输入 COM 口')
    field.setMaximumWidth(115)
    field.addItems(ports)
    field.setEditText(value)
    return field


def refresh_port_picker(field, ports):
    selected = field.currentText()
    field.clear()
    field.addItems(ports)
    field.setEditText(selected)
