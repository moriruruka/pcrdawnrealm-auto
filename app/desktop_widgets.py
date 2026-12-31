"""Qt 控件与运行选项，所有选项以 RunOptions 为准。"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFrame, QHBoxLayout, QHeaderView,
    QLabel, QPushButton, QScrollArea, QSpinBox, QTableWidget, QTableWidgetItem,
    QTabWidget, QVBoxLayout, QWidget,
)


def label(text="", style="", wrap=False):
    w = QLabel(str(text))
    w.setTextFormat(Qt.PlainText)
    w.setObjectName(style)
    w.setWordWrap(wrap)
    w.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return w


def button(text, handler, style=""):
    w = QPushButton(text)
    w.setObjectName(style)
    w.setCursor(Qt.PointingHandCursor)
    w.clicked.connect(lambda checked=False: handler())
    return w


def layout(parent=None, *, side=False, pad=0, gap=10):
    box = QHBoxLayout(parent) if side else QVBoxLayout(parent)
    box.setContentsMargins(pad, pad, pad, pad)
    box.setSpacing(gap)
    return box


def row(*widgets):
    box = layout(side=True)
    for w in widgets:
        if w is None:
            box.addStretch()
        else:
            box.addWidget(w)
    return box


def panel(owner, name="card", pad=18, gap=10, stretch=0):
    widget = QFrame()
    widget.setObjectName(name)
    owner.addWidget(widget, stretch)
    return layout(widget, pad=pad, gap=gap)


def scroll():
    view = QScrollArea()
    view.setWidgetResizable(True)
    view.setFrameShape(QFrame.NoFrame)
    view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    body = QWidget()
    body.setObjectName("body")
    view.setWidget(body)
    box = layout(body, gap=14)
    box.setContentsMargins(0, 0, 8, 4)
    return view, box


def grid(headers):
    w = QTableWidget(0, len(headers))
    w.setHorizontalHeaderLabels(headers)
    w.verticalHeader().hide()
    w.verticalHeader().setDefaultSectionSize(39)
    w.setSelectionBehavior(QAbstractItemView.SelectRows)
    w.setSelectionMode(QAbstractItemView.SingleSelection)
    w.setEditTriggers(QAbstractItemView.NoEditTriggers)
    w.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    w.setAlternatingRowColors(True)
    w.setShowGrid(False)
    return w


def fill(table, rows):
    table.setRowCount(len(rows))
    for i, values in enumerate(rows):
        for j, value in enumerate(values):
            item = QTableWidgetItem("—" if value is None else str(value))
            item.setToolTip(item.text())
            item.setTextAlignment(Qt.AlignCenter)
            table.setItem(i, j, item)


CHOICE = {
    "speed": "竞速", "robust": "稳健", "legacy": "经典",
    "adaptive": "按需备队", "always": "每战备队",
    "standard": "常规搜索", "economy": "快速搜索", "onnx_cpu": "快速 + ONNX CPU", "onnx_dml": "快速 + ONNX GPU",
    "public": "公用评分", "personal": "本账号评分", "mixed": "混合评分",
    "off": "关闭", "observe": "只记录", "on": "允许早撤",
    "prob": "达标概率", "ub": "乐观估分",
    "original": "原有策略", "steady": "稳分", "record": "冲榜",
}
NOTES = {
    "spend": "开启后允许自动结算并使用通行证，关闭则停在最终首领前。",
    "settle": "0 表示不限分。有分数线但无法估分时停在最终首领前。",
    "resume": "接手时缺少前半程记录。设有分数线时，将在最终首领前停下。",
    "no_ticket_stop": "通行证为 0 时不出发，关闭后可继续刷分。",
    "perf": "中档使用半数逻辑处理器，后台模拟限额 20%。",
    "objective": "竞速偏向快速获胜，稳健更重视多次模拟的一致性。",
    "prior_mode": "混合与本账号模式需先在「练度」生成匹配的账号评分。",
    "search_mode": "快速模式会提前结束通过复核的小关。ONNX 为已识别的极难战筛队。GPU 使用 DirectML，不可用时回退。",
    "abort_early": "控制估分早撤及第四层路线门槛，独立勾选的重开条件仍生效。",
    "abort_rule": "原策略按统计估计，可能误撤。咲恋难度 5 的稳分和冲榜在第五层按剩余可购分数上限判断。稳分还会核对末店实价，刚好到线会继续。",
    "keep_team": "普通战沿用上一队，省去重新编组的时间。",
    "rush": "缩短点击间隔，画面不稳定时建议关闭。",
    "fast_clicks": "减少操作等待，可能增加漏点。",
}


class Options(QWidget):
    def __init__(self, maze, save):
        super().__init__()
        self.maze = maze
        self.controls, self.rows = {}, []
        box = layout(self)
        self.tabs = tabs = QTabWidget()
        box.addWidget(tabs)
        pages = {}
        for key, name in (("main", "队列与结算"), ("pick", "战斗与奖励"), ("perf", "计算性能"), ("reroll", "重开条件")):
            view, pages[key] = scroll()
            tabs.addTab(view, name)
            pages[key] = panel(pages[key], gap=12)
        c = pages["main"]
        c.addLayout(row(label("公会队列", "heading"), None, button("添加一行", self.add_row)))
        self.queue = layout()
        c.addLayout(self.queue)
        specs = maze["specs"]
        for s in specs:
            k = s["key"]
            v = s["value"]
            if k == "queue":
                for guild, n in v:
                    self.add_row(guild, n)
                continue
            if s["group"] == "dev":
                continue
            group = "pick" if k in ("equip", "keep_team", "recover", "objective", "retry_policy", "prior_mode") else s["group"]
            line = layout(side=True, gap=15)
            note = NOTES.get(k, s["note"])
            if s["kind"] == "bool":
                w = QCheckBox(s["label"])
                w.setChecked(v)
                w.setMinimumWidth(204)
                line.addWidget(w)
                line.addWidget(label(note, "dim", True), 1)
            else:
                title = label(s["label"])
                title.setMinimumWidth(144)
                line.addWidget(title)
                if s["kind"] == "int":
                    w = QSpinBox()
                    w.setRange(s["lo"], s["hi"])
                    w.setValue(v)
                    w.setSuffix(" 分" if k in ("settle", "peak_score") else " 秒")
                    if k == "peak_score":
                        w.setSingleStep(200)
                else:
                    w = QComboBox()
                    for key in s["choices"]:
                        w.addItem(CHOICE.get(key, key), key)
                    w.setCurrentIndex(w.findData(v))
                w.setFixedWidth(156)
                line.addWidget(w)
                hint = label(note, "dim", True)
                line.addWidget(hint, 1)
                if k == "peak_score":
                    self.peak_note = hint
            w.setToolTip(note)
            w.setAccessibleName(s["label"])
            self.controls[k] = w
            pages[group].addLayout(line)
        if "peak_score" in self.controls:
            self.controls["score_mode"].currentIndexChanged.connect(self.update_peak)
            self.controls["settle"].valueChanged.connect(self.update_peak)
            self.controls["peak_score"].valueChanged.connect(self.update_peak)
            self.update_peak()
        for page in pages.values():
            page.addStretch()
        box.addLayout(row(label("启动时使用当前选项并自动保存。", "dim"), None, button("保存选项", save, "primary")))

    def update_peak(self):
        peak = self.controls["peak_score"]
        settle = self.controls["settle"].value()
        record = self.controls["score_mode"].currentData() == "record"
        peak.setEnabled(record)
        if not record:
            text = "选择「冲榜」后可设置目标。结算线在「队列与结算」中单独设置。"
        elif peak.value() <= settle:
            text = "目标没有高于结算线，沿用稳分路线和商店策略。"
        else:
            line = f"结算线仍为 {settle:,} 分" if settle else "当前结算不限分"
            text = f"{line}。冲榜目标只影响路线和购物，未到目标也不会因此重开。"
        self.peak_note.setText(text)

    def add_row(self, guild="刷分", count=1):
        widget = QWidget()
        line = layout(widget, side=True)
        guilds, n = QComboBox(), QSpinBox()
        guilds.addItems(self.maze["guilds"])
        guilds.setCurrentText(guild)
        from longniang_pcr.maze.options import LAPS_MAX
        n.setRange(1, LAPS_MAX)
        n.setValue(count)
        n.setSuffix(" 局")
        n.setFixedWidth(116)
        line.addWidget(guilds, 1)
        line.addWidget(n)
        remove = button("移除", lambda: self.remove_row(widget))
        line.addWidget(remove)
        self.queue.addWidget(widget)
        self.rows.append((widget, guilds, n, remove))
        for r in self.rows:
            r[-1].setEnabled(len(self.rows) > 1)

    def remove_row(self, widget):
        if len(self.rows) > 1:
            self.rows = [r for r in self.rows if r[0] is not widget]
            widget.hide()
            self.queue.removeWidget(widget)
            widget.deleteLater()
            for r in self.rows:
                r[-1].setEnabled(len(self.rows) > 1)

    def values(self):
        result = {"queue": [[guild.currentText(), n.value()] for _, guild, n, _ in self.rows]}
        for k, w in self.controls.items():
            result[k] = w.isChecked() if isinstance(w, QCheckBox) else w.value() if isinstance(w, QSpinBox) else w.currentData()
        return result
