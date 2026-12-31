"""离屏桌面回归。不会按下启动、扫描或写账号的按钮。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from PySide6.QtWidgets import QTabWidget
import psutil


def verify(app, window, run_sim):
    backend = window.api
    root = backend.root
    out = root / ".build/qa"
    out.mkdir(parents=True, exist_ok=True)
    assert backend.httpd is None
    image_path = Path(psutil.Process().exe()).resolve()
    assert image_path.samefile(root / "黎明界自动工具.exe"), image_path
    assert not backend.launcher.running()
    assert backend.launcher.python == str(root / "runtime/python.exe")
    report = dict(pid=os.getpid(), exe=str(image_path), worker=backend.launcher.python,
                  gui_http=False, version=backend.menu()["app"]["version"], sim=None)
    window.resize(1120, 750)
    app.processEvents()
    if run_sim:
        end = time.time() + 180
        while time.time() < end:
            app.processEvents()
            if not window.sim.job and window.sim.sim:
                break
            time.sleep(0.1)
        window.tick()
        info = window.sim.info()
        assert not info["blocked"] and window.sim.sim.ready and not window.sim.warm_error, info
        from longniang_pcr.sim import install
        health = install.health_check(window.sim.sim, "v" + info["version"])
        assert health["ok"], health
        # 与真实游戏任务相同的独立解释器和工作目录。不得另开服务。
        attachment = """
import json,sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
from longniang_pcr import config
from longniang_pcr.sim.simulator import Simulator
from longniang_pcr.account import profiles
from longniang_pcr.account.store import Account
from longniang_pcr.judge.personal import read
from longniang_pcr.ops import perf
cfg=config.load()
sim=Simulator(cfg)
try:
    assert sim.start(attach_only=True) and not sim.status.owner, sim.status.reason
    acc=Account.load(profiles.active_path(Path.cwd()))
    ok=bool(acc and read(Path.cwd(),sim,acc,cfg["maze"]["difficulty"]))
    gate=perf.Gate(sim.status.pid)
    try:
        verified=gate.active and gate.set_rate(.2) and gate.set_priority(perf.BELOW_NORMAL) and gate.set_rate(.5)
    finally:
        reset=gate.close()
    print(json.dumps(dict(pid=sim.status.pid,db=sim.status.cn_version,personal=ok,
                          gate=bool(verified and reset["ok"]),detail=gate.why)))
finally:
    sim.close()
"""
        worker = subprocess.run([backend.launcher.python, "-IB", "-X", "utf8", "-c", attachment],
                                cwd=root/"src", timeout=45, capture_output=True, text=True, encoding="utf8",
                                creationflags=subprocess.CREATE_NO_WINDOW)
        assert worker.returncode == 0, worker.stderr
        worker_info = json.loads(worker.stdout.strip().splitlines()[-1])
        assert worker_info["pid"] == window.sim.sim.status.pid and worker_info["db"] == window.sim.sim.status.cn_version
        assert worker_info["personal"] == window.personal_ready and window.sim.sim.ready
        report["worker_attached"] = True
        report["worker_cpu_gate"] = worker_info["gate"]
        assert report["worker_cpu_gate"], worker_info
        if (root / "vendor/LimingjieNN").is_dir():
            window.check_model()
            timeout = time.monotonic() + 45
            while window.task and time.monotonic() < timeout:
                app.processEvents()
                time.sleep(0.03)
            assert not window.task and "已核对" in window.model_status.text(), window.model_status.text()
            report["model"] = window.model_status.text()
        report["sim"] = dict(version=info["version"], db=info["cn"], warm=info["warm"], health=health["ok"],
                             pid=window.sim.sim.status.pid, personal=window.personal_ready,
                             failures=window.sim.sim.warm_failed, recovered=window.sim.sim.warm_recovered,
                             suspended=list(window.sim.sim.warm_deferred))
    window.tick()
    if run_sim:
        deadline = time.monotonic() + 3
        while window.cpu.simulation is None and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.03)
        assert 0 <= window.cpu.system <= 100 and 0 <= window.cpu.simulation <= 100
        assert window.cpu_label.text() == window.cpu.text()
        report["cpu_meter"] = True
        from PySide6.QtCore import Qt
        from unittest.mock import patch
        dialogs = []
        show = window.version_dialog
        def hidden(info):
            dlg = show(info)
            dlg.setAttribute(Qt.WA_DontShowOnScreen, True)
            report["versions"] = {"usable": info["usable"], "deferred": len(info["deferred"]),
                                  "previous": info["change"].get("previous"), "jp": info["jp"].get("version")}
            dialogs.append(dlg)
            return dlg
        window.select(3)
        service = window.sim.sim
        # 验证摘要和详情对同一条临时预热错误给出一致提示，不向状态文件写入测试记录。
        from longniang_pcr.sim.availability import UnitCoverage
        account = window.sim.account()
        current = UnitCoverage.read(service.gamedata, account)
        trial_id = min(current.usable & current.npc)
        baseline = window.coverage_info.text()
        with patch.object(service, "deferred_for", return_value=(trial_id,)):
            window.refresh_data()
            trial = window.version_report()
            assert window.coverage_info.text() == UnitCoverage.read(service.gamedata, account, (trial_id,)).summary()
            assert trial["usable"] == len(current.usable)-1
            assert any(str(trial_id) in why and "复查" in why for why in trial["deferred"])
        window.refresh_data()
        assert window.coverage_info.text() == baseline
        report["verified_suspension"] = True
        with patch.object(window, "version_dialog", side_effect=hidden):
            window.compare_btn.click()
            timeout = time.monotonic() + 10
            while window.task and time.monotonic() < timeout:
                app.processEvents()
                time.sleep(.02)
        assert len(dialogs) == 1 and not window.task, window.note.text()
        dlg = dialogs[0]
        tabs = dlg.findChild(QTabWidget)
        assert [tabs.tabText(i) for i in range(tabs.count())] == ["角色可用性", "国服变动", "日服参考"]
        for n in range(3):
            tabs.setCurrentIndex(n)
            app.processEvents()
            assert tabs.currentWidget().isReadOnly()
            assert tabs.currentWidget().toPlainText()
            dlg.grab().save(str(out / f"versions-{n}.png"))
        dlg.accept()
        app.processEvents()
    for index in (1, 0):
        window.go_options(index)
        assert window.stack.currentIndex() == 1 and window.options.tabs.currentIndex() == index
    window.options.add_row()
    assert len(window.options.rows) > 1
    window.options.rows[-1][-1].click()
    assert window.options.values()["queue"] == backend.menu()["maze"]["specs"][0]["value"]
    assert len(window.options.values()) == sum(s["group"] != "dev" for s in backend.menu()["maze"]["specs"])
    for i in range(6):
        window.nav.button(i).click()
        assert window.stack.currentIndex() == i
        app.processEvents()
        window.grab().save(str(out / f"page-{i}.png"))
        if i == 3:
            from PySide6.QtCore import Qt
            from unittest.mock import patch
            from jp_view import ReferenceDialog, HOME
            from longniang_pcr.sim.jp_reference import local_versions
            available = local_versions(HOME)
            if available:
                saved = window.options.values()
                def wait_jp():
                    end = time.monotonic() + 25
                    while window.task and time.monotonic() < end:
                        app.processEvents()
                        time.sleep(.02)
                    app.processEvents()
                    assert not window.task, "日服核对超时"
                def offscreen(*args, **kwargs):
                    dialog = ReferenceDialog(*args, **kwargs)
                    dialog.setAttribute(Qt.WA_DontShowOnScreen, True)
                    return dialog
                with patch("jp_view.ReferenceDialog", side_effect=offscreen):
                    window.jp_view.click()
                    wait_jp()
                dlg = window.jp_dialog
                cat = dlg.local.catalog
                assert dlg.version.currentData() == dlg.local.release.version
                for d in sorted(cat.levels):
                    dlg.difficulty.setCurrentIndex(dlg.difficulty.findData(d))
                    assert dlg.table.rowCount() == len(cat.bosses[d])
                    assert dlg.hell.rowCount() == len(cat.hell(d))
                    if dlg.labels and dlg.hell.rowCount():
                        assert dlg.hell.item(0,5).text() == dlg.labels.get(cat.hell(d)[0], "未复测")
                for n in range(dlg.tabs.count()):
                    dlg.tabs.setCurrentIndex(n)
                    app.processEvents()
                    dlg.grab().save(str(out / f"jp-{n}.png"))
                if dlg.local.release.version == "10071920":
                    dlg.tabs.setCurrentIndex(1)
                    dlg.hell.setCurrentCell(1,0)
                    dlg.tabs.setCurrentIndex(4)
                    assert "3137103" in dlg.skills.toPlainText() and "3137113" not in dlg.skills.toPlainText()
                    dlg.pick.setCurrentIndex(dlg.pick.findData(770522810))
                    assert "3137113" in dlg.skills.toPlainText() and "3137103" not in dlg.skills.toPlainText()
                    assert "299800701" in dlg.cn.toPlainText() or "共有敌方参数" not in dlg.cn.toPlainText() or "202612111840" not in dlg.cn.toPlainText()
                dlg.tabs.setCurrentIndex(0)
                dlg.resize(805, 555)
                app.processEvents()
                dlg.grab().save(str(out / "jp-compact.png"))
                if len(available)>1:
                    dlg.version.setCurrentIndex(dlg.version.findData(available[-1]))
                    wait_jp()
                    assert dlg.local.release.version == available[-1]
                    previous = dlg.hell.rowCount()
                    if dlg.local.release.version == "10070200":
                        assert not dlg.labels and not previous and dlg.local.catalog.partial
                    dlg.version.setCurrentIndex(dlg.version.findData(available[0]))
                    wait_jp()
                    assert dlg.local.release.version == available[0]
                    report["jp_early_hell"] = previous
                report["jp_library"] = {"version": dlg.version.currentData(), "levels": len(cat.levels),
                                        "boss": dlg.table.rowCount(), "hell": dlg.hell.rowCount()}
                dlg.accept()
                app.processEvents()
                with patch.object(window, "confirm", return_value=False):
                    window.jp_sync.click()
                    assert not window.task
                with patch("jp_view.ReferenceDialog",side_effect=offscreen), \
                     patch.object(window, "confirm", return_value=True), \
                     patch("jp_view.jp.releases",return_value=[dlg.local.release]), \
                     patch("jp_view.jp._fetch",side_effect=AssertionError("不应下载")):
                    window.jp_sync.click()
                    wait_jp()
                    synced=window.jp_dialog
                    assert synced is not dlg and "已是最新版本" in synced.status.text()
                    synced.accept()
                    app.processEvents()
                assert saved == window.options.values()
        if i == 4:
            window.records.setCurrentIndex(2)
            app.processEvents()
            window.grab().save(str(out / "battle-review.png"))
            report["battles"] = len(window.battles)
            window.records.setCurrentIndex(3)
            saved = window.options.values()
            window.score_line.setValue(53000)
            window.read_only_scores.setChecked(True)
            assert window.options.values() == saved
            window.read_only_scores.setChecked(False)
            window.score_line.setValue(51000)
            app.processEvents()
            window.grab().save(str(out / "score-review.png"))
            report["score_jobs"] = len(window.score_jobs)
            if window.score_jobs:
                from PySide6.QtCore import Qt
                dialog = window.efficiency_dialog()
                dialog.setAttribute(Qt.WA_DontShowOnScreen, True)
                dialog.open()
                inner = dialog.findChild(QTabWidget)
                assert inner.count() == 2
                for n in range(2):
                    inner.setCurrentIndex(n)
                    app.processEvents()
                    dialog.grab().save(str(out / f"details-{n}.png"))
                dialog.accept()
                app.processEvents()
            if len(window.score_jobs) > 1 and window.score_scope.count() > 4:
                window.score_scope.setCurrentIndex(4)
                app.processEvents()
                window.grab().save(str(out / "score-period.png"))
                window.score_scope.setCurrentIndex(0)
            window.records.setCurrentIndex(0)
        if i == 1:
            tabs = window.options.findChild(QTabWidget)
            for n in range(tabs.count()):
                tabs.setCurrentIndex(n)
                app.processEvents()
                window.grab().save(str(out / f"options-{n}.png"))
            saved = window.options.values()
            controls = window.options.controls
            mode, peak = controls["score_mode"], controls["peak_score"]
            tabs.setCurrentIndex(1)
            for v in ("original", "steady", "record"):
                mode.setCurrentIndex(mode.findData(v))
                assert peak.isEnabled() == (v == "record")
            peak.setValue(53000)
            assert controls["settle"].value() == saved["settle"]
            controls["settle"].setValue(51000)
            assert "51,000" in window.options.peak_note.text()
            app.processEvents()
            window.grab().save(str(out / "options-record.png"))
            peak.setValue(51000)
            assert "稳分" in window.options.peak_note.text()
            for k in ("peak_score", "settle"):
                controls[k].setValue(saved[k])
            mode.setCurrentIndex(mode.findData(saved["score_mode"]))
            assert saved == window.options.values()
            report["score_options"] = True
    window.resize(880, 600)
    for i in range(6):
        window.select(i)
        app.processEvents()
        window.grab().save(str(out / f"compact-{i}.png"))
        if i == 4:
            window.records.setCurrentIndex(3)
            app.processEvents()
            window.grab().save(str(out / "compact-scores.png"))
    assert not backend.launcher.running()
    command = [backend.launcher.python, "-IB", "-X", "utf8", "-c",
               "import sys;sys.path.insert(0,'src');import cv2,numpy,onnxruntime,rapidocr;from longniang_pcr.maze import run"]
    subprocess.run(command, check=True, cwd=root, timeout=40, creationflags=subprocess.CREATE_NO_WINDOW)
    report["pages"] = 6
    report["records"] = len(window.reports)
    report["workers_tested"] = True
    (out / ("probe-sim.json" if run_sim else "probe.json")).write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
