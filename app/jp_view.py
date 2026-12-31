"""日服资料窗口。切换此处的难度和版本只改变展示内容。"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QDialog, QHeaderView, QPlainTextEdit, QTabWidget, QWidget

from desktop_widgets import button, grid, fill, label, layout, row, panel
from longniang_pcr.sim import jp_reference as jp, labyrinth_reference as ref

HOME = Path(__file__).resolve().parents[1] / "state/jp_reference"
TRIALS = Path(__file__).resolve().parents[1] / "docs/verification/日服模拟.json"
TITLES = {
    "強敵出現": "出现强敌",
    "HELLマス出現": "出现 HELL 战斗格",
    "ダメージ減衰": "伤害衰减",
    "防御力（ダウン不可）アップ": "敌人物防、魔防增加，无法削减此部分",
    "全ダメージカット": "敌方受到的全伤害减少",
    "与ダメージアップ": "敌方伤害增加",
    "防御力アップ": "敌方防御提高",
    "クリティカルダウン": "我方暴击降低",
    "ＨＰ吸収ダウン": "我方生命吸收降低",
    "ＴＰダウンカット": "敌人抵抗 TP 削减",
    "ＨＰ回復量ダウン": "我方生命回复量下降",
    "アルファルピ獲得量ダウン": "战斗胜利所得金币减少",
    "継続ダメージ発生間隔/効果時間延長": "敌方所受持续伤害间隔与时长延长",
    "バトル時間制限": "战斗限时缩短",
}


def local_status(home=HOME):
    try:
        available = jp.local_versions(home)
        if available:
            return f"独立日服资料    {available[0]}    ·    本机 {len(available)} 版    ·    仅供查阅，不参与国服选队"
        return "还没有独立日服资料。可单独同步难度、首领和 HELL 关卡。"
    except OSError:
        return "暂时无法读取独立日服目录。国服数据不受影响。"


def load_for_window(folder, cn_version, sync=False, home=HOME):
    if sync:
        local, added = jp.update(home)
        msg = "已同步并校验" if added else "已是最新版本"
    else:
        local = jp.latest_local(home)
        if not local:
            raise ValueError("暂未下载独立资料，请先点「同步日服」。")
        msg = ""
    return local, ref.local_cn(folder, cn_version), msg


def _plain():
    text = QPlainTextEdit()
    text.setReadOnly(True)
    text.setObjectName("versionReport")
    return text


def _skill_text(cat, qid):
    from longniang_pcr.sim.labyrinth_skills import details

    enemies = details(cat, qid)
    if isinstance(enemies, str):
        return enemies
    rows = [
        "先列主敌人，再列同场部位和其他敌人。等级、行动序列和施法时间沿用原表数值。",
        "「动作」按技能引用顺序列出编号。「循环」指行动序列中重复的起止位置。",
    ]
    if cat.partial or cat.combat["enemies"].get("omitted"):
        rows.append("本版有部分未标识的列，缺少的等级以 — 表示。")
    for i, obj in enumerate(enemies):
        kind = "主敌人" if not i else f"同场 {i}"
        rows.extend(
            [
                "",
                f"{kind}    {obj['name']}    ·    HP {obj['hp']:,}    ·    敌方编号 {obj['id']}",
                f"单位 {obj['unit']}    ·    模型 {obj['model']}    ·    抗性组 {obj['resist'] or '—'}",
            ]
        )
        for p in obj["patterns"]:
            seq = [str(p[f"atk_pattern_{i}"]) for i in range(1, 21) if p.get(f"atk_pattern_{i}")]
            if seq:
                rows.append(
                    f"行动 {p['pattern_id']}    ·    循环 {p['loop_start']}～{p['loop_end']}    ·    "
                    + " → ".join(seq)
                )
        if not obj["skills"]:
            rows.append("无直接技能记录。")
        for s in obj["skills"]:
            level = s["level"] if s["level"] is not None else "—"
            rows.append(f"  {s['slot']}    {s['skill']}    ·    等级 {level}    ·    施法时间 {s['cast']:g}")
            rows.append("      动作    " + ("、".join(str(v["action_id"]) for v in s["actions"]) or "—"))
    rows.extend(["", "这里未展开召唤、嵌套触发、动画与引擎处理。完整数值见资料目录的 labyrinth.json。"])
    return "\n".join(rows)


def _combat_comparison(cmp):
    out = ["", "直接关联的技能与动作"]
    for key, name in (("enemies", "首领及 HELL 全员"), ("effects", "难度效果")):
        stats = cmp["combat"][key]
        if "error" in stats:
            out.append(f"{name}    数据不完整，跳过核对。" + stats["error"])
            continue
        data = stats["tables"]
        out.append(
            f"{name}    共有单位 {data['unit_enemy_data']['shared']}，技能 {data['skill_data']['shared']}，动作 {data['skill_action']['shared']}。"
        )
        changed = [(table, k) for table, r in data.items() for k in r["changed"]]
        extra = data["skill_action"]
        out.append(
            f"    共有记录的数值差异 {len(changed)} 条。动作编号国服独有 {len(extra['only_base'])} 个，日服独有 {len(extra['only_reference'])} 个。"
        )
        if changed:
            out.append("    差异编号    " + "、".join(f"{table} {i}" for table, i in changed[:10]))
        if stats["omitted"]:
            out.append("    部分字段未识别，未纳入核对。")
    out.append("两服列数可能不同。只在一侧出现的非零数值也列为差异。技能触发和实际结算仍需实测。")
    return out


def _changes(base, local, trial="", labels=None):
    ver, cn, note = base
    cat = local.catalog
    s = cat.stats()
    out = [
        f"日服  {local.release.version}    ·    {local.release.date}    ·    难度 1～{s['levels']}",
        f"首领 {s['bosses']} 关 / {s['boss_waves']} 个波次    ·    HELL {s['hell']} 关 / {s['hell_waves']} 个波次",
        f"全表 {s['quests']:,} 关    ·    {s['enemies']:,} 条敌方参数    ·    NPC {s['npc']} 人",
    ]
    last = s["last_npcs"]
    out.append("最近加入 NPC    " + "    ".join(f"{p['start']}  {p['name']}" for p in last))
    if trial and labels:
        out.extend(["", f"历史试算    {trial}"])
        for title, kind in (("首领", 3), ("HELL", 4)):
            ids = [i for i, q in cat.quests.items() if q["quest_type"] == kind]
            raw = sum(labels.get(i) == "原库可算" for i in ids)
            special = sum(labels.get(i) == "仅试验可算" for i in ids)
            out.append(
                f"{title}    原库 {raw} / {len(ids)} 关能返回结果    仅在临时模型试验中可算 {special} 关"
            )
        out.append("固定 NPC 队，含战败和超时。试验按楼层单独绑定共用模型，未启用于国服任务。")
    else:
        out.append("本版没有匹配的历史试算报告。")
    out.extend(["", f"国服  {ver or '未加载'}"])
    if note:
        out.append(note)
    if cn:
        cmp = ref.compare(cn, cat)
        q, b, e = cmp["quests"], cmp["bosses"], cmp["enemies"]
        levels = cmp["additional_levels"]
        out.append("日服额外难度    " + ("、".join(map(str, levels)) or "无"))
        out.append(
            f"共有 {q['shared']} 个关卡编号，日服多出 {len(q['only_reference'])} 个，国服独有 {len(q['only_base'])} 个。"
        )
        out.append(
            f"共有 {b['shared']} 条首领关，日服多出 {len(b['only_reference'])} 条。"
            f"共有首领中，关卡、波次或已知敌方参数不同的有 {len(b['changed'])} 条。"
        )
        out.append(
            "已知字段有变化的关卡、敌阵、难度、效果映射分别有 "
            f"{len(q['changed'])}、{len(cmp['waves']['changed'])}、{len(cmp['levels']['changed'])}、{len(cmp['modifiers']['changed'])} 条。"
        )
        if b["changed"]:
            out.append("差异首领关  " + "、".join(map(str, b["changed"][:30])))
        if cmp["same_stage"]:
            out.append("难度编号和 HELL 关卡编号相同。仍需逐项核对国服技能、敌人和计分规则。")
        else:
            out.append("难度或 HELL 关卡范围不同。可切换本机早期版本，查看分阶段更新的差异。")
        out.extend(_combat_comparison(cmp))
        out.extend(
            ["", f"共有敌方参数 {e['shared']:,} 条，已知数值不同 {len(e['changed'])} 条（含难度效果）。"]
        )
        for uid, keys in list(e["changed"].items())[:24]:
            old, new = cn.enemies[uid], cat.enemies[uid]
            fields = "    ".join(f"{k}  {old[k]} → {new[k]}" for k in keys[:4])
            out.append(f"  {uid}    {old['name']}    {fields}")
        if len(e["changed"]) > 24:
            out.append("仅展示前 24 行。")
    out.extend(
        [
            "",
            "数据范围",
            "按关卡、波次和敌方编号核对同名数值列，忽略名称翻译。中文别名仅用于阅读。",
            "战斗相关表一致也不能保证国服实战完全相同。国服任务仍由本机计算器和国服快照决定。",
        ]
    )
    if s["partial"]:
        out.append("这版缺少部分技能字段名称，未参与比较的列不作相同处理。")
    out.extend(
        [
            "",
            f"来源    {jp.REPO}    ·    个人研究用途",
            local.release.url,
            "SHA-256    " + local.release.sha256,
            "本机    " + str(local.folder),
        ]
    )
    return "\n".join(out)


def _effect_text(cat, d):
    group = [q for q in cat.effects.values() if q["difficulty"] == d]
    prev = {r["effect_name"] for r in cat.effects.values() if r["difficulty"] == d - 1}
    sorted_rows = sorted(group, key=lambda r: r["id"])
    lvl = cat.levels[d]
    out = [
        f"难度 {d}    ·    地图组 {lvl['map_group_id']}    ·    跳过奖励宝箱 {lvl['skip_reward_treasure_box']} 个",
        "以下为日服表内说明。新增指相对于上一难度出现的新名称，数值强化可能沿用原名称。",
        "",
    ]
    for x in sorted_rows:
        name = x["effect_name"]
        tag = "    ＋ 新增" if d > 1 and name not in prev else ""
        out.append(f"{x['id']}    {TITLES.get(name, name)}{tag}")
        out.append("    " + x["description"].replace("\\n", " "))
    mod = cat.modifiers[d]
    out.extend(["", "难度效果参数用敌人    " + "、".join(str(mod[k]) for k in ref.SLOTS if mod.get(k))])
    return "\n".join(out)


class ReferenceDialog(QDialog):
    def __init__(self, host, local, base, message="", home=HOME):
        super().__init__(host)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.setWindowTitle("日服黎明界资料")
        self.home = home
        self.base = base
        self.local = local
        self.names = ref.names_for(base[1])
        self._busy = False
        screen = host.screen().availableGeometry()
        self.resize(min(958, screen.width() - 50), min(735, screen.height() - 68))
        self.setStyleSheet(
            "QDialog {background:#f4f5fb;} QLabel#jpValue {color:#3e3970;font-size:18px;font-weight:600;}"
        )
        outer = layout(self, pad=18, gap=10)
        top = row(label("日服黎明界资料", "title"), None, label("资料版本", "dim"))
        self.version = QComboBox()
        self.version.setMinimumWidth(144)
        for v in jp.local_versions(home):
            self.version.addItem(v, v)
        self.version.setCurrentIndex(self.version.findData(local.release.version))
        top.addWidget(self.version)
        self.difficulty = QComboBox()
        self.difficulty.setMinimumWidth(120)
        top.addWidget(self.difficulty)
        outer.addLayout(top)
        self.stats = []
        cards = layout(side=True, gap=10)
        for title in ("收录日期", "得分倍率", "战斗限时", "首领关", "HELL 关"):
            block = panel(cards, pad=12, gap=3, stretch=1)
            block.addWidget(label(title, "dim"))
            field = label("", "jpValue")
            block.addWidget(field)
            self.stats.append(field)
        outer.addLayout(cards)
        self.tabs = QTabWidget()
        self.table = grid(["楼层", "主敌人", "等级", "主目标 HP", "基础物防", "基础魔防", "关卡编号"])
        self.table.verticalHeader().setDefaultSectionSize(32)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.hell = grid(["楼层", "主敌人", "等级", "主目标 HP", "同场敌人", "历史试算", "关卡编号"])
        self.hell.verticalHeader().setDefaultSectionSize(33)
        self.hell.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.hell.horizontalHeader().setStretchLastSection(True)
        self.desc = []
        self.ids = [[], []]
        for name, t in (("首领", self.table), ("HELL", self.hell)):
            page = QWidget()
            box = layout(page, gap=6)
            box.addWidget(t, 1)
            details = label("", "dim", True)
            details.setMinimumHeight(45)
            self.desc.append(details)
            box.addWidget(details)
            self.tabs.addTab(page, name)
        self.effects = _plain()
        self.cn = _plain()
        self.tabs.addTab(self.effects, "难度效果")
        self.tabs.addTab(self.cn, "对照国服")
        page = QWidget()
        group = layout(page, gap=8)
        self.pick = QComboBox()
        self.skills = _plain()
        group.addWidget(self.pick)
        group.addWidget(self.skills, 1)
        self.tabs.addTab(page, "技能与行动")
        self.pick.currentIndexChanged.connect(self.show_skills)
        self.tabs.currentChanged.connect(self.track_row)
        outer.addWidget(self.tabs, 1)
        self.status = label("", "dim", True)
        self.open_btn = button("打开资料目录", self.open_folder)
        self.close_btn = button("关闭", self.accept, "primary")
        foot = row(self.status, self.open_btn, self.close_btn)
        foot.setStretch(0, 1)
        outer.addLayout(foot)
        self.table.currentCellChanged.connect(lambda *_: self.detail(0))
        self.hell.currentCellChanged.connect(lambda *_: self.detail(1))
        self.version.currentIndexChanged.connect(self.switch)
        self.difficulty.currentIndexChanged.connect(self.refresh)
        self.load_content(local, message)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, "hell"):
            return
        width = max(650, self.width() - 58)
        for t, parts in (
            (self.table, (0.075, 0.18, 0.075, 0.18, 0.12, 0.12)),
            (self.hell, (0.07, 0.12, 0.07, 0.16, 0.25, 0.15)),
        ):
            for idx, f in enumerate(parts):
                t.setColumnWidth(idx, round(width * f))

    def open_folder(self):
        try:
            os.startfile(self.local.folder)
        except OSError as exc:
            self.status.setText(str(exc))

    def load_content(self, local, message):
        self.local = local
        cat = local.catalog
        old = self.difficulty.currentData()
        self.difficulty.blockSignals(True)
        self.difficulty.clear()
        for d in sorted(cat.levels, reverse=True):
            self.difficulty.addItem(f"难度 {d}", d)
        self.difficulty.setCurrentIndex(max(0, self.difficulty.findData(old)) if old else 0)
        self.difficulty.blockSignals(False)
        self.trial, self.labels = jp.trial_results(local, TRIALS)
        self.cn.setPlainText(_changes(self.base, local, self.trial, self.labels))
        self.status.setText(
            "  ".join(
                s
                for s in (
                    message,
                    local.warning,
                    "缺少部分技能字段，已标记。" if cat.partial else "",
                    "独立参考库。切换版本、难度不会改变国服设置。",
                )
                if s
            )
        )
        self.refresh()

    def switch(self):
        if self._busy or self.version.currentData() == self.local.release.version:
            return
        v = self.version.currentData()
        home = self.home
        self._busy = True
        for w in (self.version, self.difficulty, self.close_btn, self.open_btn):
            w.setEnabled(False)
        self.status.setText("正在校验选中的日服资料…")

        def worker():
            try:
                return jp.load(home, v)
            except Exception as e:
                return str(e)

        def receive(got):
            if isinstance(got, str):
                self.version.setCurrentIndex(self.version.findData(self.local.release.version))
                self.status.setText(f"未切换。{got}")
            else:
                self.load_content(got, "")
            self._busy = False
            for w in (self.version, self.difficulty, self.close_btn, self.open_btn):
                w.setEnabled(True)

        self.parent().background("正在校验日服版本…", worker, receive)

    def reject(self):
        if not self._busy:
            super().reject()

    def closeEvent(self, event):
        if self._busy:
            event.ignore()
        else:
            super().closeEvent(event)

    def refresh(self):
        d = self.difficulty.currentData()
        if d is None:
            return
        cat = self.local.catalog
        self.ids = [cat.bosses[d], cat.hell(d)]
        seconds = sorted({cat.quests[i]["limit_time"] for group in self.ids for i in group})
        fields = (
            self.local.release.date,
            f"× {cat.levels[d]['score_rate'] / 100:g}",
            " / ".join(map(str, seconds)) + " 秒",
            f"{len(self.ids[0])} 条",
            f"{len(self.ids[1])} 条",
        )
        for item, val in zip(self.stats, fields):
            item.setText(val)
        for num, widget in enumerate((self.table, self.hell)):
            records = []
            for i in self.ids[num]:
                e = cat.main(i)
                common = [
                    f"{i // 100000 % 10} 层",
                    ref.display_name(e, self.names),
                    e["level"],
                    f"{e['hp']:,}",
                ]
                if num == 0:
                    records.append(common + [f"{e['def']:,}", f"{e['magic_def']:,}", i])
                else:
                    adds = "、".join(x["name"] for x in cat.party(i) if x["enemy_id"] != e["enemy_id"])
                    records.append(common + [adds or "—", self.labels.get(i, "未复测"), i])
            widget.blockSignals(True)
            fill(widget, records)
            if records:
                widget.setCurrentCell(0, 0)
            widget.blockSignals(False)
            self.detail(num)
        self.effects.setPlainText(_effect_text(cat, d))
        self.pick.blockSignals(True)
        self.pick.clear()
        for ids in self.ids:
            for qid in ids:
                kind = ref.KINDS[cat.quests[qid]["quest_type"]]
                name = ref.display_name(cat.main(qid), self.names)
                self.pick.addItem(f"{qid // 100000 % 10} 层    {kind}    ·    {name}    ·    {qid}", qid)
        self.pick.blockSignals(False)
        self.track_row(self.tabs.currentIndex())
        self.show_skills()

    def track_row(self, index):
        if index in (0, 1):
            r = (self.table, self.hell)[index].currentRow()
            if 0 <= r < len(self.ids[index]):
                i = self.pick.findData(self.ids[index][r])
                if i >= 0:
                    self.pick.setCurrentIndex(i)

    def show_skills(self):
        qid = self.pick.currentData()
        if qid:
            self.skills.setPlainText(_skill_text(self.local.catalog, qid))

    def detail(self, index):
        i = (self.table, self.hell)[index].currentRow()
        if not 0 <= i < len(self.ids[index]):
            self.desc[index].setText("该版本所选难度没有收录 HELL 关卡。" if index else "选择一行查看敌阵。")
            return
        qid = self.ids[index][i]
        if self.tabs.currentIndex() == index:
            self.track_row(index)
        cat = self.local.catalog
        q = cat.quests[qid]
        e = cat.main(qid)
        names = "   /   ".join(m["name"] for m in cat.party(qid))
        note = self.labels.get(qid, "未复测")
        trial = f"{self.trial}    ·    {note}，仅验证能否返回结果" if self.trial else "本版没有对应的试算记录"
        self.desc[index].setText(
            f"波次 {q['wave_group_id']}    ·    主敌人 {e['name']}    ·    单位 {e['unit_id']}    ·    "
            f"基础物攻 {e['atk']:,}    ·    基础魔攻 {e['magic_str']:,}\n敌阵    {names}\n{trial}"
        )
