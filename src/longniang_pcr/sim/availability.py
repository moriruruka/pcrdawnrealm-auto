"""国服角色的识别与可模拟性。只使用本次加载的国服快照和账号，不持久化缺失名单。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class UnitCoverage:
    names: dict[int, str]
    npc: frozenset[int]
    account: frozenset[int]
    usable: frozenset[int]
    no_build: frozenset[int]
    not_listed: frozenset[int]
    incompatible: frozenset[int] = frozenset()

    @property
    def deferred(self):
        return self.no_build | self.not_listed | self.incompatible

    @classmethod
    def read(cls, gd, account, blocked=()):
        npc = frozenset(gd.npc)
        own = frozenset(account.units)
        names = {u: info.name for u, info in gd.units.items()
                 if info.playable or u in npc}
        known = frozenset(names)
        ready = known & (npc | own)
        suspended = ready.intersection(blocked)
        return cls(names, npc, own, ready - suspended, known - npc - own, (npc | own) - known, suspended)

    def allows(self, uid: int, borrowed: bool = False) -> bool:
        return type(uid) is int and uid in self.usable and (not borrowed or uid in self.npc)

    def roster(self, units: Iterable[int], borrowed=()) -> tuple[int, ...]:
        return tuple(u for u in units if self.allows(u, u in borrowed))

    def reason(self, uid, borrowed=False) -> str:
        if type(uid) is not int:
            return "未识别角色"
        who = f"{self.names[uid]}（{uid}）" if uid in self.names else str(uid)
        if uid not in self.names:
            return f"{who} 不在当前国服可用角色表"
        if uid in self.incompatible:
            return f"{who} 在两组预热复查中均触发相同错误，本次暂缓，重启模拟程序后重测"
        if borrowed and uid not in self.npc:
            return f"{who} 是借用卡，国服缺少 NPC 练度"
        if uid in self.no_build:
            return f"{who} 在账号和国服 NPC 表里都没有练度"
        return ""

    def summary(self) -> str:
        count = len(self.deferred)
        return (f"{len(self.usable)} 人有可用练度，其中 {len(self.usable - self.account)} 人由 NPC 表补足。"
                + (f"暂缓 {count} 人，其余角色照常选用。" if count else "当前没有因缺资料暂缓的角色。"))

    def details(self) -> list[str]:
        return [self.reason(u) for u in sorted(self.deferred)]


def prepare_batch(battles, coverage: UnitCoverage):
    """不让坏队伍影响同批的可用队伍。绝不从出战阵容中删人后冒充原队的结果。"""
    from dataclasses import replace
    clean, invalid, owned_cache = list(battles), {}, {}
    for i, battle in enumerate(battles):
        lent = battle.borrowed
        if not battle.team:
            invalid[i] = "没有可出战角色"
            continue
        for u in battle.team:
            if not coverage.allows(u, u in lent):
                invalid[i] = coverage.reason(u, u in lent)
                break
        if i in invalid:
            continue
        # 一次搜索通常有数百组候选，共享同一份已招募名单和借用名单。
        key = (tuple(battle.owned), tuple(lent))
        if key not in owned_cache:
            owned = coverage.roster(battle.owned, lent)
            borrowed = tuple(u for u in lent if coverage.allows(u, True))
            owned_cache[key] = (owned, borrowed)
        owned, borrowed = owned_cache[key]
        if owned != battle.owned or borrowed != lent:
            clean[i] = replace(battle, owned=owned, borrowed=borrowed)
    return clean, invalid
