"""Editable numeric fields that suppress insignificant trailing zeros."""

from PySide6 import QtWidgets as W


class CompactSpinBox(W.QDoubleSpinBox):
    def textFromValue(self, value):
        shown = super().textFromValue(value)
        locale = self.locale()
        whole, point, fraction = shown.partition(locale.decimalPoint())
        fraction = fraction.rstrip(locale.zeroDigit())
        return f'{whole}{point}{fraction}' if fraction else whole


def spin(low, high, value, decimals=3):
    widget = CompactSpinBox()
    widget.setDecimals(decimals)
    widget.setRange(low, high)
    widget.setValue(value)
    return widget
