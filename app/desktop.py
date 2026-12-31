"""原生 Qt 桌面端。没有浏览器、页面端口或 UI 令牌。"""
from __future__ import annotations

from collections import deque
import json
import os
from pathlib import Path
import sys
import threading
import time
import traceback

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
STATE = ROOT / "state"
for folder in (SRC, SRC / "tools", ROOT / "tools", ROOT / "app"):
    sys.path.insert(0, str(folder))
os.environ["LNPCR_RUNTIME"] = str(STATE)
for env in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[env] = "1"
os.environ["OPENCV_FOR_THREADS_NUM"] = "2"
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
os.environ["PYTHONNOUSERSITE"] = "1"

from PySide6.QtCore import Qt, QTimer, Signal, QLockFile
from PySide6.QtGui import QIcon, QTextCursor, QPixmap
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QStackedWidget, QFrame, QPlainTextEdit, QLineEdit,
    QWidget, QMessageBox, QComboBox, QInputDialog, QProgressBar, QFileDialog,
    QButtonGroup, QTabWidget, QGridLayout, QHeaderView, QDialog, QSpinBox, QCheckBox,
)

import server
import sync_upstream
from desktop_cpu import CpuMeter
from desktop_widgets import CHOICE, Options, layout, panel, label, button, row, grid, fill, scroll
from longniang_pcr import config, __version__
from longniang_pcr.ui.active_maze import ActiveMaze
from longniang_pcr.sim import install, versions
from longniang_pcr.sim.availability import UnitCoverage
from longniang_pcr.sim.simulator import cn_time_text, default_cache_dir
from longniang_pcr.judge import personal

PAGES = ["运行", "选项", "练度", "战斗数据", "战绩", "日志"]
TITLES = ["迷宫任务", "运行选项", "账号与练度", "战斗数据", "战绩记录", "运行日志"]
TIPS = ["选择公会和局数", "排队、计算与结算", "扫描和本地评分", "国服库、识别表与模拟程序", "查看每次运行", "诊断与交互"]
ICONS = ROOT / "app/assets"


def maze_start_message(queue: str, policy: str, threshold: str, spend: bool) -> str:
    action = "允许自动结算，有票时将消耗通行证。" if spend else "到最终首领前停止，不结算。"
    return (
        f"{queue}\n{policy}\n结算线  {threshold}\n{action}\n\n"
        "请停在黎明界迷宫首页，并关闭「角色加入动画」。\n"
        "为加快战斗，建议关闭「技能动画」和「连结爆发动画」（UB）。\n"
        "这两项设置从下一场战斗起生效。"
    )


class Desktop(QMainWindow):
    done = Signal(object)

    def __init__(self, backend):
        super().__init__()
        self.api = backend
        self.la = backend.launcher
        self.sim = self.la.sim
        self.menu_data = backend.menu()
        self.next = 0
        self.lines = deque(maxlen=4000)
        self.previous_running = False
        self.check_result = {}
        self.task = self.callback = None
        self.closing = False
        self._last_sim = None
        self.setWindowTitle("黎明界自动工具")
        self.setWindowIcon(QIcon(str(ICONS / "icon.ico")))
        self.setMinimumSize(880, 600)
        screen = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1136, screen.width() - 50), min(765, screen.height() - 64))
        main = QWidget()
        self.setCentralWidget(main)
        outer = layout(main, side=True, gap=0)
        rail = QFrame()
        rail.setObjectName("rail")
        rail.setFixedWidth(195)
        outer.addWidget(rail)
        side = layout(rail, pad=18, gap=7)
        side.addSpacing(8)
        logo = label()
        logo.setPixmap(QPixmap(str(ICONS / "icon_256.png")).scaled(46, 46, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        brand = layout(gap=2)
        brand.addWidget(label("黎明界", "brand"))
        brand.addWidget(label("自动工具  " + __version__))
        line = row(logo)
        line.addLayout(brand)
        side.addLayout(line)
        side.addSpacing(23)
        side.addWidget(label("   工作区", "caption"))
        self.nav = QButtonGroup(self)
        for i, name in enumerate(PAGES):
            if i == 4:
                side.addSpacing(14)
                side.addWidget(label("   历史", "caption"))
            item = button("  " + name, lambda i=i: self.select(i))
            item.setCheckable(True)
            item.setToolTip(TIPS[i])
            self.nav.addButton(item, i)
            side.addWidget(item)
        side.addStretch()
        self.rail_status = label("等待模拟", "railStatus")
        self.rail_detail = label("本地计算", "", True)
        side.addWidget(self.rail_status)
        side.addWidget(self.rail_detail)
        side.addSpacing(8)
        side.addWidget(label("F12   停止当前任务"))
        body = layout(pad=25, gap=15)
        outer.addLayout(body, 1)
        self.title = label("", "title")
        self.badge = label("就绪", "status")
        body.addLayout(row(self.title, None, self.badge))
        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)
        self.options = Options(self.menu_data["maze"], self.save)
        for w in (self.home(), self.options, self.profiles(), self.data_page(), self.history(), self.logs()):
            self.stack.addWidget(w)
        ask = panel(body, "ask", 10)
        self.ask = ask.parentWidget()
        self.question = label("", "", True)
        self.reply = QLineEdit()
        self.reply.setPlaceholderText("输入回答，按回车发送")
        self.reply.returnPressed.connect(self.send)
        ask.addWidget(self.question)
        ask.addLayout(row(self.reply, button("发送", self.send)))
        self.ask.hide()
        self.note = label("请关闭角色加入动画。建议同时关闭技能动画和连结爆发动画（UB）。", "dim", True)
        self.note.setMaximumHeight(46)
        self.note.setToolTip("详细进度见日志")
        self.stop_btn = button("停止任务", self.stop_task)
        self.force_btn = button("强制结束", self.force, "danger")
        foot = row(self.note, self.stop_btn, self.force_btn)
        foot.setStretch(0, 1)
        body.addLayout(foot)
        self.done.connect(self.complete)
        self.refresh_accounts()
        self.refresh_stats()
        self.select(0)
        self.tick()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(500)

    def select(self, i):
        self.stack.setCurrentIndex(i)
        self.nav.button(i).setChecked(True)
        self.title.setText(TITLES[i])
        if i == 0:
            self.summary()
        elif i == 2:
            self.refresh_accounts()
        elif i == 3:
            self.refresh_data()
        elif i == 4:
            self.refresh_stats()

    def go_options(self, index):
        self.options.tabs.setCurrentIndex(index)
        self.select(1)

    def home(self):
        view, box = scroll()
        top = panel(box, "accent", 22, 10)
        self.job_name = label("准备出发", "value")
        self.elapsed = label("00:00", "heading")
        self.cpu = CpuMeter()
        self.cpu_label = label(self.cpu.text(), "dim")
        self.cpu_label.setToolTip("约每秒更新，均以整机 CPU 总时间为分母。战斗模拟是整机中的 PCRCalculator 占用。\n"
                                  "不含安卓模拟器、OCR 或模型进程。暂无可比较的样本时显示横线。")
        top.addLayout(row(self.job_name, None, self.cpu_label, self.elapsed))
        self.doing = label("", "", True)
        self.doing.setMaximumHeight(66)
        top.addWidget(self.doing)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        top.addWidget(self.progress)
        self.start_btn = button("开始任务", lambda: self.launch("maze"), "primary")
        top.addLayout(row(self.start_btn, button("调整选项", lambda: self.select(1)), None,
                          button("查看日志", lambda: self.select(5))))
        metrics = row()
        box.addLayout(metrics)
        self.values = []
        for name in ("当前练度", "结算线", "判断时间"):
            cell = panel(metrics, stretch=1)
            cell.addWidget(label(name, "dim"))
            self.values.append(label("", "value"))
            cell.addWidget(self.values[-1])
        q = panel(box)
        q.addLayout(row(label("本次队列", "heading"), None, button("编辑队列", lambda: self.go_options(0))))
        self.queue = label("", "", True)
        self.policy = label("", "dim", True)
        q.addWidget(self.queue)
        q.addWidget(self.policy)
        q = panel(box)
        q.addLayout(row(label("最近运行", "heading"), None, button("全部战绩", lambda: self.select(4))))
        self.recent = label("", "dim", True)
        q.addWidget(self.recent)
        box.addStretch()
        return view

    def summary(self):
        v = self.options.values()
        self.values[0].setText(f"{self.accounts.currentData(257) or 0} 个角色")
        self.values[1].setText((f"{v['settle']:,} 分" if v["settle"] else "不限分") if v["spend"] else "不结算")
        self.values[2].setText(f"{v['think']} / {v['boss_think']} 秒")
        self.queue.setText("   →   ".join(f"{g} × {n} 局" for g, n in v["queue"]))
        text = [self.accounts.currentText().split(" · ")[0], v["perf"] + "档", CHOICE[v["objective"]],
                CHOICE[v["retry_policy"]], CHOICE[v["prior_mode"]], "无票即停" if v["no_ticket_stop"] else "无票继续"]
        if self.emulator.currentData() != "auto":
            text.append(self.emulator.currentText())
        if v.get("score_mode", "original") != "original":
            text.append(CHOICE[v["score_mode"]] + (f" {v['peak_score']:,}" if v["score_mode"] == "record" else ""))
        if v["search_mode"] != "standard":
            text.append(CHOICE[v["search_mode"]])
        if v["resume"]:
            text.append("接手残局")
        self.policy.setText("   ·   ".join(text))

    def profiles(self):
        view, box = scroll()
        c = panel(box)
        c.addWidget(label("当前练度", "heading"))
        self.accounts = QComboBox()
        self.accounts.activated.connect(lambda i: self.profile_op("select"))
        c.addLayout(row(self.accounts, button("新建", lambda: self.profile_op("new")),
                        button("改名", lambda: self.profile_op("rename")),
                        button("删除", lambda: self.profile_op("delete"), "danger")))
        self.scan_info = label("", "dim", True)
        c.addWidget(self.scan_info)
        c = panel(box)
        self.emulator = QComboBox()
        for key, title in (("auto", "自动选择"), ("bluestacks", "仅蓝叠"), ("mumu", "仅 MuMu")):
            self.emulator.addItem(title, key)
        self.emulator.setCurrentIndex(self.emulator.findData(self.la.emulator()))
        self.emulator.activated.connect(self.change_device)
        c.addLayout(row(label("从模拟器读取", "heading"), None, label("游戏与扫描使用", "dim"), self.emulator))
        c.addWidget(label("完整扫描从游戏角色列表开始。只更新单项时，将鼠标停在按钮上查看起始页面。", "dim", True))
        scan_grid = QGridLayout()
        scan_grid.setSpacing(10)
        self.scans = {}
        for f in self.menu_data["scan"]:
            key = f["key"]
            if key == "personal":
                continue
            w = button(f["title"], lambda key=key: self.launch(key))
            w.setToolTip(f["desc"])
            i = len(self.scans)
            scan_grid.addWidget(w, i // 3, i % 3)
            self.scans[key] = w
        c.addLayout(scan_grid)
        c = panel(box)
        c.addWidget(label("本账号评分", "heading"))
        self.personal_status = label("等待模拟程序就绪。", "hint", True)
        c.addWidget(self.personal_status)
        c.addWidget(label("只用本机战斗模拟生成候选排名，不操作游戏。更换练度或主库后需重新生成。", "dim", True))
        self.scans["personal"] = button("生成或继续计算", lambda: self.launch("personal"), "primary")
        c.addLayout(row(self.scans["personal"], button("选择评分来源", lambda: self.go_options(1)), None))
        box.addStretch()
        return view

    def change_device(self, index):
        if not self.result(self.la.select_emulator(self.emulator.itemData(index))):
            self.emulator.setCurrentIndex(self.emulator.findData(self.la.emulator()))
        self.summary()

    def refresh_accounts(self):
        acc = self.api.menu()["accounts"]
        self.accounts.clear()
        for i, x in enumerate(acc["list"]):
            self.accounts.addItem(f"{x['name']} · {x['units']} 个角色", x["file"])
            self.accounts.setItemData(i, x["units"], 257)
            if x["file"] == acc["current"]:
                self.accounts.setCurrentIndex(i)
                self.scan_info.setText(f"最后扫描    {x['scanned'] or '尚未扫描'}")
        p = acc["progress"]
        self.can_continue = bool(p.get("on"))
        if self.can_continue:
            self.scan_info.setText(self.scan_info.text() + f"    ·    进度 {p['done']}/{p['total']}")
        self.summary()
        self.personal_ready = False
        sim, account = self.sim.sim, self.sim.account()
        if sim is not None and sim.ready and account and account.units:
            difficulty = config.load()["maze"]["difficulty"]
            self.personal_ready = bool(personal.read(SRC, sim, account, difficulty))
            self.personal_status.setText("评分可用，与当前练度和国服库匹配。" if self.personal_ready else "当前练度还没有匹配的评分。")
        else:
            self.personal_status.setText("请先准备模拟程序并扫描练度。")

    def profile_op(self, op):
        if not self.idle():
            self.refresh_accounts()
            return
        file, name = self.accounts.currentData(), ""
        if op in ("new", "rename"):
            name, ok = QInputDialog.getText(self, "账号练度", "练度名称")
            if not ok:
                return
        if op == "delete" and not self.confirm("删除练度", "将删除选中练度和对应扫描进度，此操作无法撤销。"):
            return
        ok, msg = self.api.accounts(dict(op=op, file=file, name=name))
        self.result((ok, msg))
        self.refresh_accounts()
        if ok and op != "rename":
            self.sim.warm_async()

    def data_page(self):
        view, box = scroll()
        info = panel(box)
        info.addLayout(row(label("模拟程序与国服库", "heading"), None,
                           button("重启并检查国服库", lambda: self.sim_action("restart"))))
        self.sim_state = label("", "hint", True)
        self.sim_meta = label("", "dim", True)
        info.addWidget(self.sim_state)
        info.addWidget(self.sim_meta)
        info.addWidget(label("启动时由 PCRCalculator 获取国服版本。网络异常时可导入官方程序包，主库仍由模拟程序管理。", "dim", True))
        info.addLayout(row(button("下载或更新", lambda: self.sim_action("sync")),
                           button("打开导入目录", lambda: self.sim_action("import_open")),
                           button("导入官方包", lambda: self.sim_action("import")),
                           button("重建本地快照", self.rebuild), None))
        coverage = panel(box)
        self.coverage_info = label("等待本机国服库和账号练度。", "dim", True)
        self.compare_btn = button("查看对照", self.compare_versions)
        self.compare_btn.setToolTip("查看暂缓角色、国服两版差异和本机日服缓存。只读，不会修改数据。")
        coverage.addLayout(row(label("角色与版本对照", "heading"), None, self.compare_btn))
        coverage.addWidget(self.coverage_info)
        from jp_view import local_status
        self.jp_info = label(local_status(), "dim", True)
        self.jp_view = button("日服资料库", self.show_jp)
        self.jp_view.setToolTip("查看已保存的日服难度、首领、HELL 和国服参数对照。")
        self.jp_sync = button("同步日服", lambda: self.show_jp(True))
        self.jp_sync.setToolTip("单独检查和下载日服参考库，不重启国服模拟程序。")
        jp_row = row(self.jp_info, self.jp_view, self.jp_sync)
        jp_row.setStretch(0, 1)
        coverage.addLayout(jp_row)
        data = panel(box)
        data.addLayout(row(label("识别表与公用评分", "heading"), None,
                           button("检查更新", self.check_updates)))
        self.fact_info = label("尚未检查上游数据。检查只读取 GitHub 公开清单。", "", True)
        data.addWidget(self.fact_info)
        self.prior_info = label("", "dim", True)
        data.addWidget(self.prior_info)
        self.update_button = button("同步差异", self.apply_updates, "primary")
        self.update_button.setEnabled(False)
        data.addLayout(row(self.update_button, button("本地体检", self.validate),
                           button("恢复上次备份", self.rollback), button("打开备份", self.show_backups), None))
        self.maintenance = label("更新仅替换校验通过的数据文件，不覆盖本机练度与代码。", "dim", True)
        data.addWidget(self.maintenance)
        model = panel(box)
        model.addLayout(row(label("ONNX 选队模型", "heading"), None, button("检测 GPU 与模型", self.check_model)))
        self.model_status = label("可选功能。检测会加载本地模型并核对预测结果，不会连接游戏。", "dim", True)
        model.addWidget(self.model_status)
        box.addStretch()
        return view

    def show_jp(self, sync=False):
        if not self.idle(allow_sim=True):
            return
        from jp_view import ReferenceDialog, load_for_window, local_status
        if sync and not self.confirm(
                "同步日服参考库",
                "将查询 SonderXiaoming/priconne-database 的日服清单。\n有新版时从 GitHub 下载约 50 MB 的数据库，核对文件和关卡后单独保存。\n"
                "保留已存版本，不更改计算器缓存、国服数据或任务设置。继续吗？"):
            return
        service = self.sim.sim
        gd = getattr(service, "gamedata", None)
        folder = Path(getattr(service, "cfg", {}).get("persistent_data_path") or default_cache_dir())
        version = str(getattr(gd, "version", "") or "")
        def display(result):
            self.jp_info.setText(local_status())
            self.jp_dialog = ReferenceDialog(self, *result)
            self.jp_dialog.open()
        self.background("正在同步日服参考库，已有资料仍会保留…" if sync else "正在读取独立日服资料…",
                        lambda: load_for_window(folder, version, sync), display)

    def version_report(self):
        sim = self.sim.sim
        gd = getattr(sim, "gamedata", None)
        account = self.sim.account()
        if gd is None or not account or not account.units:
            raise ValueError("需要可读的国服快照和本机练度。")
        folder = Path(sim.cfg.get("persistent_data_path") or default_cache_dir())
        return versions.report(gd, account, sim.snapshot_dir(), folder, sim.deferred_for(account))

    def version_dialog(self, report):
        dlg = QDialog(self)
        dlg.setWindowTitle("角色与版本对照")
        dlg.setAttribute(Qt.WA_DeleteOnClose, True)
        screen = self.screen().availableGeometry()
        dlg.resize(min(730, screen.width() - 40), min(575, screen.height() - 62))
        frame = layout(dlg, pad=20)
        frame.addLayout(row(label("角色与版本对照", "heading"), None, label("只读   ·   国服 " + cn_time_text(report["cn"]), "dim")))
        tabs = QTabWidget()
        frame.addWidget(tabs, 1)
        for title, content in versions.sections(report).items():
            view = QPlainTextEdit()
            view.setReadOnly(True)
            view.setObjectName("versionReport")
            view.setPlainText(content)
            tabs.addTab(view, title)
        footer = row(label("补齐练度后重开任务。若预热复查失败，重启模拟程序可重新测试。", "dim", True),
                     button("关闭", dlg.accept, "primary"))
        footer.setStretch(0, 1)
        frame.addLayout(footer)
        return dlg

    def compare_versions(self):
        if self.idle():
            self.background("正在核对本机国服资料和日服缓存…", self.version_report,
                            lambda result: self.version_dialog(result).open())

    def check_model(self):
        if not self.idle():
            return
        from longniang_pcr.judge.nn_client import diagnose
        self.model_status.setText("正在检测模型与 DirectML…")

        def check():
            try:
                return diagnose(SRC)
            except (OSError, ValueError, RuntimeError) as e:
                return {"error": str(e)}

        def show(row):
            if row.get("error"):
                self.model_status.setText(row["error"])
                self.la.note(row["error"])
                return
            provider = "DirectML 可用，允许部分 CPU 运算" if row["backend"] == "DirectML" else "GPU 不可用，可用 CPU"
            db = str(row["db"])
            text = (f"{provider}   ·   已核对 {row['cases']} 组样例   ·   模型数据 {db[:4]}-{db[4:6]}-{db[6:8]}。"
                    "仅筛选兼容的极难战，最终由本机模拟复核。")
            self.model_status.setText(text)
            self.la.note(text)
        self.background("正在检查本地 ONNX 模型…", check, show)

    def refresh_data(self):
        info = self.sim.info()
        self.sim_state.setText(info["text"] + ("   " + info["reason"] if info["reason"] else ""))
        service = self.sim.sim
        gd = getattr(service, "gamedata", None)
        parts = ["PCRCalculator " + (info.get("version") or "未安装")]
        if gd:
            parts.extend(["国服 " + info["cn"], f"{len(gd.quests)} 关", f"角色表 {len(gd.units)} 条记录"])
        if info["newer"]:
            parts.append("可更新至 " + info["latest"])
        self.sim_meta.setText("   ·   ".join(parts))
        account = self.sim.account()
        can_compare = bool(gd and account and account.units)
        self.compare_btn.setEnabled(can_compare)
        if can_compare:
            status = UnitCoverage.read(gd, account, service.deferred_for(account)).summary()
            if not service.ready:
                status = "当前仅能查看本机快照。 " + status
            self.coverage_info.setText(status)
        else:
            self.coverage_info.setText("请先准备国服库和当前账号练度。")
        try:
            data = json.loads((SRC / "data/train/v3/单人分_满练/训练数据.json").read_text("utf-8"))
            ver = next(v for v in data["version"]["data"].split(",") if len(v) == 12)
            warn = "   ·   与当前国服库不同，仅用于初筛" if gd and gd.version != ver else ""
            self.prior_info.setText(f"公用单人评分基于 {ver[:4]}-{ver[4:6]}-{ver[6:8]} 的国服数据{warn}")
        except (OSError, ValueError, TypeError, KeyError, StopIteration, AttributeError):
            self.prior_info.setText("公用评分缺失或格式异常，请检查更新。")

    def sim_action(self, op):
        if op == "import_open":
            self.result(self.api.sim_op(op))
            return
        if not self.idle():
            return
        if op in ("sync", "import"):
            msg = ("将安装并启动 PCRCalculator，仅供非商业用途。\n"
                   "来源  github.com/cc004/PCRCalculator\n"
                   "许可  " + install.LICENSE_NAME + "\n"
                   + ("请确认导入目录中只有可信的官方 Windows x64 包。" if op == "import" else "将从 GitHub 下载官方 Windows x64 包。"))
            if not self.confirm("安装模拟程序", msg):
                return
        self.background("正在准备模拟程序…", lambda: self.api.sim_op(op), self.result)

    def show_backups(self):
        path = SRC / "data/backup"
        path.mkdir(exist_ok=True, parents=True)
        os.startfile(path)

    def check_updates(self):
        if not self.idle():
            return
        def check():
            sim = install.check_update(config.load(), force=True)
            return sim, self.api.data_check(fresh=True)
        def receive(value):
            self.sim.update, result = value
            self.set_check(result)
            u = self.sim.update
            self.maintenance.setText(u.get("error") or "模拟程序官方版本  " + u.get("latest", "未知") + "    ·    " + u.get("checked", ""))
            self.refresh_data()
        self.background("正在检查模拟程序和辅助数据…", check, receive)

    def set_check(self, result):
        self.check_result = result
        if result.get("error") or not result.get("tag"):
            self.fact_info.setText("未能确认版本，继续使用本地数据。" + result.get("error", ""))
        else:
            diff = result.get("behind_paths", [])
            absent = [r["path"] for r in result["data"] if r["state"] == "上游没有"]
            detail = ("有差异    " + "、".join(diff)) if diff else "未发现文件差异"
            if absent:
                detail += "    上游缺少 " + "、".join(absent)
            self.fact_info.setText(f"{result['tag']}   ·   {result['at']}   ·   {detail}")
        self.update_button.setEnabled(bool(result.get("behind")))

    def apply_updates(self):
        if not self.idle() or not self.check_result.get("behind"):
            return
        if not self.confirm("同步辅助数据", "将备份并替换以下文件。\n" + "\n".join(self.check_result["behind_paths"])):
            return
        tag, rows = self.check_result["tag"], self.check_result["data"]
        def work():
            # 使用用户刚看到的逐文件清单，避免确认与下载之间上游标签改变。
            sync_upstream.apply(SRC, tag, rows, assume_yes=True)
            return True, "已同步并复核所选版本，旧文件已备份。"
        self.background("正在下载并校验…", work, self.data_changed)

    def data_changed(self, value):
        self.api.data_cache = {}
        self.check_result = {}
        self.update_button.setEnabled(False)
        self.fact_info.setText("本地数据已经变更。再次检查可查看与上游的差异。")
        self.result(value)
        self.maintenance.setText(value[1])
        self.refresh_data()

    def rollback(self):
        if not self.idle():
            return
        try:
            record = sync_upstream.backup_info(SRC)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.result((False, str(exc)))
            return
        msg = ("从 " + record["backup"] + " 恢复以下文件。当前版本也将自动备份。\n"
               + "\n".join(record["before"]))
        if self.confirm("恢复公共数据", msg):
            def restore():
                n = sync_upstream.restore_last(SRC, record["backup"])
                return True, f"已复核并恢复 {n} 个文件，当前版本已备份。"
            self.background("正在恢复公共数据…", restore, self.data_changed)

    def rebuild(self):
        if not self.idle():
            return
        version = getattr(getattr(self.sim.sim, "status", None), "cn_version", "")
        def work():
            sync_upstream.derived(SRC, version)
            return True, "已从本地数据库重建快照，旧文件已备份。"
        self.background("检查数据库并重建快照…", work, self.result)

    def validate(self):
        if not self.idle():
            return
        import validate_data
        def receive(checks):
            lines = [f"{c.level}  {c.name}    {c.info}" for c in checks]
            for line in lines:
                self.la.note(line)
            n = sum(c.level == "FAIL" for c in checks)
            w = sum(c.level == "WARN" for c in checks)
            self.maintenance.setText(f"{len(checks)} 项检查，{n} 项失败，{w} 项提醒。详情见日志。")
            self.result((not n, self.maintenance.text()))
        self.background("正在体检本地数据…", lambda: validate_data.run(SRC), receive)

    def history(self):
        result = QWidget()
        box = layout(result)
        self.records = QTabWidget()
        self.runs = grid(["时间", "功能", "用时 / 分", "分数", "结束原因"])
        self.runs.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        for i, width in enumerate((130, 150, 95, 85)):
            self.runs.horizontalHeader().setSectionResizeMode(i, QHeaderView.Interactive)
            self.runs.setColumnWidth(i, width)
        self.guilds = grid(["公会", "次数", "最高", "平均", "用时 / 分"])
        self.records.addTab(self.runs, "运行记录")
        self.records.addTab(self.guilds, "公会成绩")
        self.records.addTab(self.review_page(), "战斗复盘")
        self.records.addTab(self.efficiency_page(), "刷分效率")
        self.runs.cellDoubleClicked.connect(lambda i, j: QMessageBox.information(self, "运行小结", self.reports[i]["text"]))
        box.addWidget(self.records, 1)
        box.addLayout(row(label("导入、导出及清空不影响战斗复盘", "dim"), None, button("导出", self.export_stats),
                          button("导入", self.import_stats), button("清空", self.clear_stats, "danger")))
        return result

    def efficiency_page(self):
        page = QWidget()
        box = layout(page, pad=12)
        self.score_jobs = []
        self.score_scope = QComboBox()
        self.score_scope.addItem("全部运行", 0)
        self.score_scope.addItem("最近 10 次运行", 10)
        self.score_scope.addItem("最近 20 次运行", 20)
        self.score_scope.addItem("最近 50 次运行", 50)
        self.score_line = QSpinBox()
        self.score_line.setRange(0, 99999)
        self.score_line.setSingleStep(200)
        self.score_line.setValue(self.options.values()["settle"] or 51000)
        self.score_line.setSuffix(" 分")
        self.score_line.setToolTip("仅用于比较历史成绩，不会改变结算设置。")
        self.score_line.setAccessibleName("战绩统计分数线")
        self.read_only_scores = QCheckBox("达标只算实分")
        self.read_only_scores.setToolTip("勾选后，达标数、每小时达标数和结算均分只使用结算页实分。")
        self.score_summary = label("", "heading", True)
        self.score_detail = label("", "dim", True)
        self.score_times = label("", "hint", True)
        self.efficiency_details = button("效率明细", lambda: self.efficiency_dialog().open())
        box.addLayout(row(self.score_scope, label("统计线"), self.score_line, self.read_only_scores, None,
                          self.efficiency_details))
        box.addWidget(self.score_summary)
        box.addWidget(self.score_detail)
        box.addWidget(self.score_times)
        self.score_table = grid(["策略 / 结算线", "任务", "小时", "到终点", "终点均分", "最高", "结算", "实分", "结算均分", "达标", "达标/h"])
        header = self.score_table.horizontalHeader()
        for col,width in enumerate((166,54,65,65,82,75,54,54,82,54,74)):
            header.setSectionResizeMode(col,QHeaderView.Interactive)
            self.score_table.setColumnWidth(col,width)
        header.setStretchLastSection(True)
        box.addWidget(self.score_table,1)
        box.addWidget(label("终点均分和最高包含未结算的终点估分。实分列为读到结算页分数的局数。"
                            "每小时达标数按达标结算次数除以任务总时长，包含重开和中断，排除任务外的空闲。", "dim", True))
        self.score_scope.currentIndexChanged.connect(self.refresh_efficiency)
        self.score_line.valueChanged.connect(self.refresh_efficiency)
        self.read_only_scores.toggled.connect(self.refresh_efficiency)
        return page

    def efficiency_selection(self):
        scope = self.score_scope.currentData()
        if isinstance(scope, str):
            return [t for t in self.score_jobs if t.when.date().isoformat() >= scope]
        return self.score_jobs[:scope] if scope else self.score_jobs

    def efficiency_dialog(self):
        from score_review import aggregate, bands, costs
        tasks = self.efficiency_selection()
        line, actual = self.score_line.value(), self.read_only_scores.isChecked()
        m = aggregate(tasks, line, actual)
        d = QDialog(self)
        d.setAttribute(Qt.WA_DeleteOnClose)
        d.setWindowTitle("刷分效率明细")
        d.resize(686, 518)
        box = layout(d, pad=18, gap=12)
        box.addWidget(label(f"{self.score_scope.currentText()}    ·    {len(tasks)} 次任务    ·    "
                            f"{m['hours']:.2f} 小时    ·    到终点 {m['reached']} 局", "heading", True))
        tabs = QTabWidget()
        box.addWidget(tabs, 1)
        def add(name, headers, data, hint):
            page = QWidget()
            body = layout(page, pad=12)
            table = grid(headers)
            table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Interactive)
            table.setColumnWidth(0, 166)
            fill(table, data)
            body.addWidget(table, 1)
            body.addWidget(label(hint, "dim", True))
            tabs.addTab(page, name)
        add("撤退耗时", ["原因", "趟数", "有耗时记录", "约合分钟", "时间占比"], costs(tasks),
            f"共 {m['early'] + m['short']} 趟撤退，约 {m['wasted']} 分钟。按小结记录的整趟用时统计，"
            "含撤退前的游玩时间。各趟分钟数已取整，占比仅在已记录用时的撤退中计算。")
        add("各档得分", ["至少达到", "终点局数", "占全部终点", "达标结算", "每小时达标"],
            bands(tasks, line, actual),
            ("达标结算只算读到的实分。" if actual else "达标结算包含已打通但未读到实分的估分。") +
            "终点局数包含未结算的终点估分。各行按同一批历史记录累计，不能预测改变结算线后的效率。")
        box.addLayout(row(None, button("关闭", d.accept, "primary")))
        return d

    def refresh_efficiency(self):
        from score_review import rows, aggregate, contrast
        tasks = self.efficiency_selection()
        self.efficiency_details.setEnabled(bool(tasks))
        line, actual = self.score_line.value(), self.read_only_scores.isChecked()
        m = aggregate(tasks, line, actual)
        rate = f"{m['rate']:.2f}" if m["rate"] is not None else "—"
        self.score_summary.setText(f"每小时达标 {rate} 局    ·    达标结算 {m['hit']} 局    ·    运行 {m['hours']:.2f} 小时"
                                   if tasks else "还没有迷宫任务记录。")
        self.score_detail.setText(f"终点分数不足 {m['short']} 趟，途中撤退 {m['early']} 趟，"
                                  f"合计约 {m['wasted']} 分钟。异常结束 {m['interrupted']} 次。")
        self.score_times.setText(contrast(self.score_jobs, tasks, self.battles, line, actual))
        fill(self.score_table,rows(tasks,line,actual) if tasks else [])

    def load_efficiency(self):
        from score_review import load
        self.score_jobs, skipped = load(SRC)
        if skipped:
            self.la.note(f"刷分效率跳过 {skipped} 条不完整记录。")
        w = self.score_scope
        saved = w.currentData()
        w.blockSignals(True)
        while w.count() > 4:
            w.removeItem(w.count()-1)
        for date in sorted({t.when.date().isoformat() for t in self.score_jobs}, reverse=True):
            w.addItem(date+" 起",date)
        w.setCurrentIndex(max(0,w.findData(saved)))
        w.blockSignals(False)
        self.refresh_efficiency()

    def review_page(self):
        page = QWidget()
        box = layout(page, pad=12)
        self.review_scope, self.review_mode = QComboBox(), QComboBox()
        for title,n in (("全部记录",0), ("最近 100 场",100), ("最近 500 场",500)):
            self.review_scope.addItem(title,n)
        self.review_mode.addItem("全部搜索模式","")
        self.review_mode.addItem("旧版记录","legacy")
        for mode in ("standard","economy","onnx_cpu","onnx_dml"):
            self.review_mode.addItem(CHOICE[mode],mode)
        self.review_title=label("", "hint")
        box.addLayout(row(self.review_scope, self.review_mode, None, self.review_title))
        self.battle_stats = grid(["战斗", "次数", "获胜", "胜率", "游戏秒", "现实秒", "选队秒"])
        self.battle_stats.setFixedHeight(158)
        box.addWidget(self.battle_stats)
        self.risk_label=label("", "heading")
        box.addWidget(self.risk_label)
        self.risks=grid(["时间", "层", "敌人", "关卡", "模拟通过率", "验证数", "游戏秒"])
        for index,width in ((0,112),(2,132),(3,100)):
            self.risks.horizontalHeader().setSectionResizeMode(index,QHeaderView.Interactive)
            self.risks.setColumnWidth(index,width)
        box.addWidget(self.risks,1)
        box.addWidget(label("按本机战斗日志统计，重打单列一场。用时为胜场中位数，选队时间按全部有记录的场次计算。旧日志未记验证次数。", "dim", True))
        self.review_scope.currentIndexChanged.connect(self.refresh_review)
        self.review_mode.currentIndexChanged.connect(self.refresh_review)
        return page

    def refresh_review(self):
        from battle_review import summary
        n, losses, grid_rows, risks, detail = summary(self.battles, self.review_mode.currentData(), self.review_scope.currentData())
        self.review_title.setText(f"{n:,} 场  ·  失利 {losses}")
        self.risk_label.setText(f"模拟判赢但实战失利   {risks} 场" + ("（显示最近 80 场）" if risks>80 else ""))
        fill(self.battle_stats,grid_rows)
        fill(self.risks,detail)

    def refresh_stats(self):
        from battle_review import load
        try:
            self.battles, skipped = load(SRC / "logs/battles.jsonl")
            if skipped:
                self.la.note(f"战斗复盘跳过 {skipped} 行不完整的记录。")
        except OSError as exc:
            self.battles=[]
            self.la.note(f"读取战斗日志失败，{exc}")
        self.refresh_review()
        self.load_efficiency()
        st = self.api.stats()
        self.reports = st["runs"]
        fill(self.runs, [[r["at"], r["name"], r["minutes"], r["score"], r["head"]] for r in self.reports])
        fill(self.guilds, [[g["name"], g["runs"], g["best"], g["avg"], g["minutes"]] for g in st["guilds"]])
        last = next((r for r in self.reports if r["score"]), None)
        if last:
            self.recent.setText(f"{last['at']}   ·   {last['score']:,} 分   ·   {last['minutes'] or '—'} 分钟   ·   {last['head']}")
        else:
            self.recent.setText("还没有可显示的分数。")

    def export_stats(self):
        data, name = self.api.stats_export()
        file, _ = QFileDialog.getSaveFileName(self, "导出战绩", str(ROOT / name), "JSON (*.json)")
        if file:
            try:
                from longniang_pcr.sim.snapshots import atomic_write
                atomic_write(Path(file), data)
                self.notify("战绩已导出。")
            except OSError as exc:
                self.result((False, f"战绩导出失败，{exc}"))

    def import_stats(self):
        if not self.idle():
            return
        file, _ = QFileDialog.getOpenFileName(self, "导入战绩", str(ROOT), "JSON (*.json)")
        if not file:
            return
        try:
            data = json.loads(Path(file).read_text("utf-8-sig"))
            if not isinstance(data, dict):
                raise ValueError("文件应为战绩对象")
        except (OSError, ValueError) as exc:
            self.result((False, f"战绩文件无法读取，{exc}"))
            return
        mode, ok = QInputDialog.getItem(self, "导入战绩", "导入前将备份已有记录。", ["合并并去重", "覆盖已有记录"], 0, False)
        if ok:
            self.result(self.api.stats_import({"mode": "merge" if mode.startswith("合并") else "replace", "data": data}))
            self.refresh_stats()

    def clear_stats(self):
        if self.idle() and self.confirm("清空战绩", "已保存的公会成绩和运行记录将先备份再清空。确认继续？"):
            self.result(self.api.stats_reset({}))
            self.refresh_stats()

    def logs(self):
        result = QWidget()
        box = layout(result)
        self.search = QLineEdit()
        self.search.setPlaceholderText("筛选日志")
        self.console = QPlainTextEdit()
        self.console.setReadOnly(True)
        self.console.setMaximumBlockCount(4000)
        self.search.textChanged.connect(self.filter_logs)
        box.addLayout(row(self.search, button("日志目录", lambda: os.startfile(SRC / "logs")),
                          button("导出排查包", lambda: self.launch("export"))))
        box.addWidget(self.console, 1)
        box.addLayout(row(label("排查包可能含截图和练度，仅保存在本机。", "dim"), None,
                          button("恢复初始状态", lambda: self.launch("reset"), "danger")))
        return result

    def filter_logs(self):
        key = self.search.text().casefold()
        self.console.setPlainText("\n".join(x for x in self.lines if key in x.casefold()))
        self.console.moveCursor(QTextCursor.End)

    def save(self):
        self.result(self.api.prefs({"maze": self.options.values()}))
        self.summary()

    def notify(self, message):
        self.note.setText(message[:115])
        self.note.setToolTip(message)

    def confirm(self, title, message):
        return QMessageBox.question(self, title, message, QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes

    def result(self, pair):
        ok, msg = pair[:2]
        if msg:
            self.notify(msg)
        if not ok:
            QMessageBox.warning(self, "操作未完成", msg or "请查看运行日志。")
        return ok

    def idle(self, allow_sim=False):
        if self.task or self.la.running() or ActiveMaze.current(SRC) or (not allow_sim and self.sim.job):
            self.notify("已有任务正在运行，请稍后再试。")
            return False
        return True

    def background(self, text, worker, receive):
        if self.task:
            return
        self.notify(text)
        self.callback = receive
        def run():
            try:
                value = worker()
            except Exception as e:
                traceback.print_exc()
                value = e
            self.done.emit(value)
        self.task = threading.Thread(target=run, daemon=True)
        self.task.start()
        self.tick()

    def complete(self, value):
        self.task = None
        if self.closing:
            self.close()
            return
        if isinstance(value, Exception):
            self.result((False, str(value)))
            return
        self.notify("操作已完成。")
        self.callback(value)

    def launch(self, key):
        if not self.idle(allow_sim=key == "export"):
            return
        opts = self.options.values()
        if key == "maze":
            if not self.accounts.currentData(257):
                self.select(2)
                self.result((False, "请先在练度页扫描当前账号。"))
                return
            if opts["prior_mode"] != "public" and not self.personal_ready:
                self.select(2)
                self.result((False, "账号评分不匹配，请生成评分或切回公用评分。"))
                return
            self.summary()
            message = maze_start_message(self.queue.text(), self.policy.text(), self.values[1].text(), opts["spend"])
            if not self.confirm("开始迷宫任务", message):
                return
        else:
            feature = self.api.G.FT.all_features(SRC)[key]
            prompt = feature.confirm or (feature.desc if feature.group == "scan" else "")
            if prompt and not self.confirm(feature.title, prompt):
                return
        if self.result(self.api.run({"key": key, "opts": opts if key == "maze" else None})):
            if key == "maze":
                self.options.controls["resume"].setChecked(False)
            self.notify("任务已启动，按 F12 可停止。")
            self.select(0 if key == "maze" else 5)
            self.tick()

    def stop_task(self):
        if self.api.monitor.job is not None:
            self.result(self.api.monitor.stop(STATE))
        else:
            self.result(self.la.stop())

    def force(self):
        if self.confirm("强制结束", "强制停止可能中断写入。确定结束任务？"):
            self.result(self.la.stop(True))

    def send(self):
        if self.result(self.la.send(self.reply.text())):
            self.reply.clear()
            self.ask.hide()

    def tick(self):
        if self.closing:
            return
        s = self.api.state(self.next)
        self.next = s["next"]
        running = s["running"]
        sim = s["sim"]
        service = self.sim.sim
        if self.cpu.sample(service.status.pid if service else None):
            self.cpu_label.setText(self.cpu.text())
        if s["lines"]:
            self.lines.extend(s["lines"])
            key = self.search.text().casefold()
            hits = [x for x in s["lines"] if key in x.casefold()]
            if hits:
                self.console.appendPlainText("\n".join(hits))
        if self.previous_running and not running:
            self.summary()
            self.refresh_accounts()
            self.refresh_stats()
            self.refresh_data()
            self.notify(s["why"] or s["last"] or "运行已结束。")
        self.previous_running = running
        marker = (sim["state"], sim["busy"], sim["data"])
        if marker != self._last_sim:
            self._last_sim = marker
            self.refresh_accounts()
            self.refresh_data()
        self.rail_status.setText("模拟就绪" if not sim["blocked"] else ("模拟准备中" if sim["busy"] else "模拟未连接"))
        self.rail_detail.setText("国服 " + sim["data"][:10] if sim["data"] else "本地计算")
        if self.stack.currentIndex() == 3:
            self.sim_state.setText(sim["text"] + ("   " + self.sim.reason if self.sim.reason else ""))
        external = s.get("external", False)
        if external:
            self.queue.setText(s["queue"])
        self.badge.setText("后台运行中" if external else "等待回答" if s["asking"] else "运行中" if running else "处理中" if self.task else "待命")
        self.job_name.setText(s["name"] or ("准备出发" if not sim["blocked"] else "等待模拟程序"))
        self.doing.setText((s["doing"] or sim["text"] if running else self.sim.reason or sim["text"])[:125])
        self.elapsed.setText(f"{s['seconds']//60:02d}:{s['seconds']%60:02d}")
        self.progress.setVisible(bool(sim["busy"]))
        if sim["busy"]:
            done, total = self.sim.warm if self.sim.job == "warm" else (0, 0)
            self.progress.setRange(0, total)
            self.progress.setValue(done)
        self.ask.setVisible(s["asking"])
        if s["asking"]:
            self.question.setText(s["tail"][-250:])
        self.stop_btn.setVisible(running)
        self.stop_btn.setEnabled(not s["stop_asked"])
        self.force_btn.setVisible(bool(s["stop_asked"]) and not external)
        ready = not (running or sim["blocked"] or self.task)
        self.start_btn.setEnabled(ready)
        self.start_btn.setToolTip(sim["blocked"])
        self.accounts.setEnabled(not running and not sim["busy"] and not self.task)
        self.emulator.setEnabled(not running and not self.task)
        for k, w in self.scans.items():
            w.setEnabled(ready and (k != "scan_continue" or self.can_continue) and
                         (k != "personal" or bool(self.accounts.currentData(257))))

    def closeEvent(self, event):
        if self.closing:
            event.accept()
            return
        if self.task:
            self.notify("后台数据操作正在进行，完成后可关闭。")
            event.ignore()
            return
        if not self.la.running() and ActiveMaze.current(SRC) and self.sim.sim and self.sim.sim.status.owner:
            self.notify("后台迷宫任务正在使用当前模拟程序，请等待任务结束或先停止任务。")
            event.ignore()
            return
        if self.la.running() and not self.confirm("退出", "将停止当前任务并关闭本工具启动的模拟程序。确定退出？"):
            event.ignore()
            return
        self.closing = True
        self.timer.stop()
        self.hide()
        self.api.close()
        event.accept()


def main():
    probe = "--probe" in sys.argv or "--probe-sim" in sys.argv
    if probe:
        os.environ["QT_QPA_PLATFORM"] = "windows"
    STATE.mkdir(parents=True, exist_ok=True)
    guard = QLockFile(str(STATE / "desktop.lock"))
    guard.setStaleLockTime(0)
    app = QApplication([sys.argv[0]])
    app.setApplicationName("黎明界自动工具")
    app.setStyle("Fusion")
    app.setStyleSheet((ROOT / "app/desktop.qss").read_text("utf-8"))
    if not guard.tryLock(0):
        if not probe:
            QMessageBox.information(None, "黎明界", "已有一个窗口正在运行。")
        return 3 if probe else 0
    sync_upstream.recover(SRC)
    backend = server.App(ROOT, desktop=True)
    window = Desktop(backend)
    errors = []
    def failure(cls, value, tb):
        traceback.print_exception(cls, value, tb)
        errors.append(str(value))
        if not probe:
            QMessageBox.warning(window, "操作失败", str(value)[:350])
    sys.excepthook = failure
    if probe:
        window.setAttribute(Qt.WA_DontShowOnScreen, True)
    window.show()
    if not probe or "--probe-sim" in sys.argv:
        backend.launcher.sim.start_async()
    if probe:
        from desktop_probe import verify
        try:
            verify(app, window, "--probe-sim" in sys.argv)
        finally:
            window.close()
        if errors:
            raise RuntimeError(errors)
        return 0
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
