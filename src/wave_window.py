"""Live plots, shared time axis, and saved waveform layouts."""

import math
from PySide6 import QtCore, QtWidgets as W
import pyqtgraph as pg

from alicat import FLOW_NAMES
from monitor import TRACES, channel_name
from numeric_widgets import spin
from wave_buffer import slice_frozen_history
from wave_layouts import MAX_ROWS, MAX_COLUMNS, WaveLayout


class WaveViewBox(pg.ViewBox):
    def linkedViewChanged(self, view, axis):
        if axis != self.XAxis:
            return super().linkedViewChanged(view, axis)
        if view is None or self.linksBlocked:
            return
        # Keep the same time limits even when a Y tick label changes the plot width.
        was_blocked = view.linksBlocked
        view.blockLink(True)
        try:
            self.setXRange(*view.viewRange()[axis], padding=0)
        finally:
            view.blockLink(was_blocked)

    def wheelEvent(self, event, axis=None):
        shift = event.modifiers() & QtCore.Qt.KeyboardModifier.ShiftModifier
        axis = self.YAxis if shift else self.XAxis
        if event.delta() == 0 or not self.mouseEnabled()[axis]:
            event.ignore()
            return

        low, high = self.viewRange()[axis]
        cursor = self.mapSceneToView(event.scenePos())
        position = cursor.y() if shift else cursor.x()
        center = min(high, max(low, position))
        factor = 1.02 ** (event.delta() * self.state['wheelScaleFactor'])
        set_range = self.setYRange if shift else self.setXRange
        set_range(center + (low - center) * factor, center + (high - center) * factor, padding=0)
        event.accept()
        self.sigRangeChangedManually.emit([not shift, bool(shift)])


class WaveWindow(W.QMainWindow):
    closed = QtCore.Signal(int)

    def __init__(self, owner, number, saved):
        super().__init__()
        self.owner = owner
        self.number = number
        self.setWindowTitle(f'DL350 · 波形窗口 {number}')
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        self.saved_normal_size = QtCore.QSize(saved.width, saved.height)
        self.saved_maximized = saved.maximized
        self.follow = True
        self.follow_seconds = saved.seconds
        self.frozen = False
        self.frozen_data = {}
        self.active_cells = ()
        self.drawn_data = {}
        self.drawn_range = None
        self.redraw = True
        root = W.QWidget()
        self.setCentralWidget(root)
        layout = W.QVBoxLayout(root)
        bar = W.QHBoxLayout()
        layout.addLayout(bar)
        self.rows = W.QSpinBox()
        self.rows.setRange(1, MAX_ROWS)
        self.rows.setValue(saved.rows)
        bar.addWidget(W.QLabel('行数'))
        bar.addWidget(self.rows)
        self.columns = W.QSpinBox()
        self.columns.setRange(1, MAX_COLUMNS)
        self.columns.setValue(saved.columns)
        bar.addWidget(W.QLabel('列数'))
        bar.addWidget(self.columns)
        self.seconds = spin(0.001, max(3600, saved.seconds), saved.seconds, 3)
        self.seconds.setSuffix(' s')
        bar.addWidget(W.QLabel('显示时长'))
        bar.addWidget(self.seconds)
        self.freeze = W.QPushButton('冻结画面')
        self.freeze.setCheckable(True)
        self.freeze.toggled.connect(self.freeze_view)
        bar.addWidget(self.freeze)
        live = W.QPushButton('返回实时')
        live.clicked.connect(self.live)
        bar.addWidget(live)
        self.status = W.QLabel('实时跟随；拖动后进入历史查看')
        bar.addWidget(self.status)
        layout.addWidget(W.QLabel('滚轮缩放时间轴  ·  Shift + 滚轮缩放鼠标所在图的 Y 轴'))
        body = W.QHBoxLayout()
        layout.addLayout(body)
        controls = W.QVBoxLayout()
        body.addLayout(controls)
        self.graph = pg.GraphicsLayoutWidget()
        body.addWidget(self.graph, 1)
        grid = W.QGroupBox('各位置显示的通道')
        controls.addWidget(grid)
        selectors = W.QGridLayout(grid)
        self.plots, self.curves, self.selectors, self.cells = [], [], [], []
        for i, channel in enumerate(saved.channels):
            row, column = divmod(i, MAX_COLUMNS)
            cell = W.QWidget()
            cell_layout = W.QVBoxLayout(cell)
            cell_layout.setContentsMargins(0, 0, 0, 0)
            cell_layout.addWidget(W.QLabel(self.cell_name(i)))
            selector = W.QComboBox()
            self.fill_selector(selector, channel)
            selector.currentIndexChanged.connect(lambda _index, position=i: self.change_channel(position))
            cell_layout.addWidget(selector)
            selectors.addWidget(cell, row, column)
            plot = pg.PlotItem(viewBox=WaveViewBox())
            plot.setLabel('bottom', '接收时间', units='s')
            plot.showGrid(x=True, y=True, alpha=0.2)
            curve = plot.plot(connect='finite')
            curve.setDownsampling(auto=True, method='peak')
            curve.setClipToView(True)
            if i:
                plot.setXLink(self.plots[0])
            plot.getViewBox().sigRangeChangedManually.connect(lambda axes, position=i: self.history(axes, position))
            self.plots.append(plot)
            self.curves.append(curve)
            self.selectors.append(selector)
            self.cells.append(cell)
            self.update_plot(i)
        controls.addWidget(W.QLabel('选择要调整的图'))
        self.position = W.QComboBox()
        self.position.currentIndexChanged.connect(self.update_y_controls)
        controls.addWidget(self.position)
        self.edit = W.QPushButton('读取 / 设置所选图的仪器通道')
        self.edit.clicked.connect(self.edit_channel)
        controls.addWidget(self.edit)
        self.auto = W.QCheckBox('Y轴自动量程')
        self.auto.setChecked(True)
        controls.addWidget(self.auto)
        self.ymin, self.ymax = spin(-1e9, 1e9, -5), spin(-1e9, 1e9, 5)
        controls.addWidget(W.QLabel('所选图 Y 下限 / 上限'))
        controls.addWidget(self.ymin)
        controls.addWidget(self.ymax)
        apply_y = W.QPushButton('应用显示范围')
        apply_y.clicked.connect(self.apply_y)
        controls.addWidget(apply_y)
        controls.addStretch()
        self.arrange_plots()
        self.rows.valueChanged.connect(self.change_grid)
        self.columns.valueChanged.connect(self.change_grid)
        self.seconds.valueChanged.connect(self.change_display_seconds)
        self.resize_save_timer = QtCore.QTimer(self)
        self.resize_save_timer.setSingleShot(True)
        self.resize_save_timer.setInterval(300)
        self.resize_save_timer.timeout.connect(self.save_layout)
        self.resize(self.saved_normal_size)
        if self.saved_maximized:
            self.setWindowState(QtCore.Qt.WindowState.WindowMaximized)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.render)
        self.timer.start(100)

    @staticmethod
    def cell_name(cell):
        row, column = divmod(cell, MAX_COLUMNS)
        return f'{row + 1} 行 {column + 1} 列'

    def configuration(self):
        channels = tuple(selector.currentData() for selector in self.selectors)
        if self.isMaximized() or self.isMinimized():
            size = self.normalGeometry().size()
            if size.isEmpty():
                size = self.saved_normal_size
        else:
            size = self.size()
        return WaveLayout(self.rows.value(), self.columns.value(), channels, self.follow_seconds,
                          size.width(), size.height(), self.saved_maximized)

    def save_layout(self):
        if not self.owner.wave_layouts.save(self.number, self.configuration()):
            self.statusBar().showMessage('布局保存失败，请检查配置文件权限。')

    def fill_selector(self, selector, channel):
        selector.addItem('空白', 0)
        for index, trace in enumerate(TRACES, 1):
            selector.addItem(channel_name(trace), index)
        for index, name in enumerate(FLOW_NAMES, len(TRACES) + 1):
            selector.addItem(name, index)
            if not self.owner.alicat.available:
                selector.model().item(index).setEnabled(False)
        for profile in self.owner.power.profiles.values():
            selector.addItem(f'{profile.name} 电压', f'{profile.uid}:voltage')
            selector.addItem(f'{profile.name} 电流', f'{profile.uid}:current')
        selected = selector.findData(channel)
        if selected < 0 and isinstance(channel, str):
            selector.addItem('已移除的电源通道', channel)
            selected = selector.count() - 1
            selector.model().item(selected).setEnabled(False)
        selector.setCurrentIndex(max(0, selected))

    def refresh_power_channels(self):
        for cell, selector in enumerate(self.selectors):
            channel = selector.currentData()
            with QtCore.QSignalBlocker(selector):
                selector.clear()
                self.fill_selector(selector, channel)
            if isinstance(channel, str):
                self.update_plot(cell)
        self.redraw = True

    def update_plot(self, cell):
        selector = self.selectors[cell]
        self.plots[cell].setTitle(f'{self.cell_name(cell)} · {selector.currentText()}')
        channel = selector.currentData()
        if channel:
            color = channel - 1 if isinstance(channel, int) else int(channel[:6], 16) % 12
            self.curves[cell].setPen(pg.intColor(color, 12))
        self.update_axis(cell)
        self.curves[cell].setData([], [])

    def update_axis(self, cell):
        channel = self.selectors[cell].currentData()
        plot = self.plots[cell]
        axis = plot.getAxis('left')
        units = ('', self.owner.alicat.config.mass_unit)
        if isinstance(channel, str):
            voltage = channel.endswith(':voltage')
            plot.setLabel('left', '电压' if voltage else '电流', units='V' if voltage else 'A', siPrefixEnableRanges=())
            axis.enableAutoSIPrefix(False)
        elif channel > len(TRACES):
            # PyQtGraph recalculates the scale even when auto prefixes are disabled.
            plot.setLabel('left', '流量', units=units[channel - len(TRACES) - 1], siPrefixEnableRanges=())
            axis.enableAutoSIPrefix(False)
        else:
            voltage = channel > 0
            plot.setLabel('left', '监测值', units='V' if voltage else None,
                          siPrefixEnableRanges=None if voltage else ())
            axis.enableAutoSIPrefix(voltage)

    def arrange_plots(self):
        active = self.configuration().cells
        for cell in self.active_cells:
            if cell not in active:
                self.curves[cell].setData([], [])
                self.graph.removeItem(self.plots[cell])
        for cell in active:
            if cell not in self.active_cells:
                row, column = divmod(cell, MAX_COLUMNS)
                self.graph.addItem(self.plots[cell], row=row, col=column)
        self.active_cells = active
        for cell, widget in enumerate(self.cells):
            widget.setVisible(cell in active)
        previous = self.position.currentData()
        with QtCore.QSignalBlocker(self.position):
            self.position.clear()
            for cell in active:
                self.position.addItem(self.cell_name(cell), cell)
            self.position.setCurrentIndex(active.index(previous) if previous in active else 0)
        self.update_y_controls()
        self.redraw = True

    def change_grid(self):
        self.arrange_plots()
        self.save_layout()

    def change_channel(self, cell):
        self.update_plot(cell)
        self.plots[cell].enableAutoRange(axis='y')
        self.update_y_controls()
        self.redraw = True
        self.save_layout()

    def update_y_controls(self):
        cell = self.position.currentData()
        if cell is None:
            return
        channel = self.selectors[cell].currentData()
        self.edit.setEnabled(isinstance(channel, int) and 0 < channel <= len(TRACES))
        view = self.plots[cell].getViewBox()
        self.auto.setChecked(bool(view.autoRangeEnabled()[1]))
        low, high = view.viewRange()[1]
        self.ymin.setValue(low)
        self.ymax.setValue(high)

    def edit_channel(self):
        channel = self.selectors[self.position.currentData()].currentData()
        if isinstance(channel, int) and 0 < channel <= len(TRACES):
            self.owner.edit_channel(TRACES[channel - 1])

    def apply_y(self):
        plot = self.plots[self.position.currentData()]
        if self.auto.isChecked():
            plot.enableAutoRange(axis='y')
        elif self.ymin.value() < self.ymax.value():
            plot.setYRange(self.ymin.value(), self.ymax.value(), padding=0)

    def change_display_seconds(self, seconds):
        self.follow_seconds = seconds
        if not self.follow or self.frozen:
            _, end = self.plots[0].getViewBox().viewRange()[0]
            self.plots[0].setXRange(end - seconds, end, padding=0)
        self.save_layout()

    def live(self):
        if not self.follow:
            low, high = self.plots[0].getViewBox().viewRange()[0]
            width = high - low
            if math.isfinite(width) and width > 0:
                self.follow_seconds = width
                with QtCore.QSignalBlocker(self.seconds):
                    self.seconds.setMaximum(max(3600, width))
                    self.seconds.setValue(width)
                self.save_layout()
        self.follow = True
        self.freeze.setChecked(False)
        self.status.setText('实时跟随')
        self.render()

    def history(self, axes, cell):
        if axes[1] and cell == self.position.currentData():
            self.update_y_controls()
        if not axes[0]:
            return
        self.follow = False
        self.status.setText('历史查看；后台继续查询')

    def plotted_channels(self):
        for cell in self.active_cells:
            channel = self.selectors[cell].currentData()
            if isinstance(channel, str):
                source, kind = channel.split(':', 1)
                yield cell, source, 1 if kind == 'voltage' else 2
            elif channel:
                source = int(channel > len(TRACES))
                yield cell, source, channel - source * len(TRACES)

    def freeze_view(self, checked):
        self.frozen = checked
        self.frozen_data.clear()
        if checked:
            sources = {0, 1} | {source for _, source, _ in self.plotted_channels()}
            for source in sources:
                buffer = self.owner.wave_buffer(source)
                if buffer:
                    self.frozen_data[source] = buffer.freeze()
        self.redraw = True
        self.render()

    def render(self):
        if not self.isVisible():
            return
        channels = list(self.plotted_channels())
        selected = {source for _, source, _ in channels}
        if self.frozen:
            bounds = tuple(self.plots[0].getViewBox().viewRange()[0])
            if not self.redraw and bounds == self.drawn_range:
                return
            sources = {source: slice_frozen_history(self.frozen_data[source], *bounds)
                       for source in selected if source in self.frozen_data}
        else:
            buffers = {source: self.owner.wave_buffer(source) for source in selected}
            buffers = {source: buffer for source, buffer in buffers.items() if buffer}
            if self.follow and buffers:
                end = max(buffer.latest[0] for buffer in buffers.values())
                bounds = (end - self.follow_seconds, end)
                if bounds != tuple(self.plots[0].getViewBox().viewRange()[0]):
                    self.plots[0].setXRange(*bounds, padding=0)
            else:
                bounds = tuple(self.plots[0].getViewBox().viewRange()[0])
            sources = {source: buffer.window(*bounds) for source, buffer in buffers.items()}
        for cell, source, column in channels:
            data = sources.get(source)
            if self.redraw or data is not self.drawn_data.get(source):
                if data is None:
                    self.curves[cell].setData([], [])
                else:
                    self.curves[cell].setData(data[:, 0], data[:, column])
        self.drawn_data = sources
        self.drawn_range = bounds
        self.redraw = False

    def reset_source(self, source):
        self.drawn_data.pop(source, None)
        self.frozen_data.pop(source, None)
        if source == 1:
            for cell in range(len(self.plots)):
                self.update_axis(cell)
        self.redraw = True

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self.isMaximized() and not self.isMinimized():
            self.saved_normal_size = event.size()
        if self.isVisible():
            self.resize_save_timer.start()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.Type.WindowStateChange and not self.isMinimized():
            self.saved_maximized = self.isMaximized()
            if self.isVisible():
                self.resize_save_timer.start()

    def closeEvent(self, event):
        self.resize_save_timer.stop()
        self.save_layout()
        self.timer.stop()
        self.graph.clear()
        self.curves.clear()
        self.plots.clear()
        self.closed.emit(self.number)
        super().closeEvent(event)
