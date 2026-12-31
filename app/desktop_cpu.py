"""在 Qt 定时器上读取 Windows 的累计 CPU 时间，不阻塞界面。"""
from __future__ import annotations

import time

import psutil


def read_times(pid):
    """Windows 的中断和 DPC 已包含在内核时间中，无需再加一次。"""
    system = psutil.cpu_times()
    busy = system.user + system.system
    key, server = None, None
    if pid and pid > 0:
        try:
            proc = psutil.Process(pid)
            cpu = proc.cpu_times()
            key, server = (pid, proc.create_time()), cpu.user + cpu.system
        except (psutil.Error, OSError, ValueError):
            pass
    return busy + system.idle, busy, key, server


def percent(delta, total):
    if delta < 0 or total <= 0:
        return None
    return min(100., 100. * delta / total)


class CpuMeter:
    def __init__(self):
        self.previous = None
        self.updated = None
        self.pid = None
        self.system = self.simulation = None

    def sample(self, pid):
        now = time.monotonic()
        if self.updated is not None and now - self.updated < .9 and pid == self.pid:
            return False
        self.pid, self.updated = pid, now
        self.system = self.simulation = None
        try:
            current = read_times(pid)
        except (psutil.Error, OSError, ValueError):
            self.previous = None
            return True
        if self.previous:
            old_total, old_busy, old_key, old_server = self.previous
            total, busy, key, server = current
            self.system = percent(busy - old_busy, total - old_total)
            if key and key == old_key:
                self.simulation = percent(server - old_server, total - old_total)
        self.previous = current
        return True

    def text(self):
        def fmt(x):
            return "—" if x is None else f"{x:.1f}%"
        return f"CPU    整机 {fmt(self.system)}    ·    战斗模拟 {fmt(self.simulation)}"
