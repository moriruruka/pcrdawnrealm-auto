"""adbtouch 的单元测试：不接真设备，用一个假的 Adb 记录下发了什么命令。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from longniang_pcr.ops.device.adbtouch import AdbTouch  # noqa: E402


class FakeAdb:
    def __init__(self, reply: str = ""):
        self.reply = reply
        self.calls: list[str] = []
        self.serial = "127.0.0.1:5555"

    def shell(self, cmd: str, timeout: float = 20.0) -> str:
        self.calls.append(cmd)
        return self.reply


def test_motionevent_probe_ok():
    adb = FakeAdb("")
    t = AdbTouch(adb)
    assert t.probe() is True
    assert adb.calls == ["input motionevent UP 1 1"]


def test_motionevent_probe_old_android():
    adb = FakeAdb("Error: Unknown command: motionevent")
    t = AdbTouch(adb)
    assert t.probe() is False


def test_down_move_up_sequence():
    adb = FakeAdb("")
    t = AdbTouch(adb)
    t.probe()
    adb.calls.clear()
    t.touch_down(100, 200)
    t.touch_down(120, 240)          # 按住时再来一次 = MOVE
    t.touch_up()
    assert adb.calls == [
        "input motionevent DOWN 100 200",
        "input motionevent MOVE 120 240",
        "input motionevent UP 120 240",
    ]


def test_swipe_fallback_on_old_android():
    adb = FakeAdb("Unknown command")
    t = AdbTouch(adb)
    t.probe()
    adb.calls.clear()
    t.touch_down(10, 20)
    t.touch_up()
    assert len(adb.calls) == 1
    cmd = adb.calls[0]
    assert cmd.startswith("input swipe 10 20 10 20 ")
    ms = int(cmd.rsplit(" ", 1)[1])
    assert ms >= 60


def test_up_without_down_is_noop():
    adb = FakeAdb("")
    t = AdbTouch(adb)
    t.probe()
    adb.calls.clear()
    t.touch_up()
    assert adb.calls == []


def test_pinned_is_false():
    assert AdbTouch(FakeAdb()).pinned is False


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
    print("all good")
