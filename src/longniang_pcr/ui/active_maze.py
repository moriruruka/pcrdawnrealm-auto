"""把已启动的迷宫任务和整次运行的输出对应起来，供同一工程的桌面窗口查看。"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import math
import os
from pathlib import Path
import re
import time

import psutil


@dataclass(frozen=True)
class ActiveMaze:
    pid: int
    started: float
    log: str
    stop: str
    queue: str

    @staticmethod
    def path(src: Path) -> Path:
        return src / "logs" / "active-maze.json"

    def publish(self, src: Path) -> None:
        dest = self.path(src)
        tmp = dest.with_suffix(f".{self.pid}.tmp")
        tmp.write_text(json.dumps(asdict(self), ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, dest)

    def live(self, src: Path) -> bool:
        # 不凭日志时间猜测。战斗、读图以及局间休息都可能几十秒没有输出。
        if (type(self.pid) is not int or self.pid <= 0 or not isinstance(self.started, (float, int))
                or not math.isfinite(self.started) or not isinstance(self.stop, str)
                or not isinstance(self.queue, str) or not isinstance(self.log, str)
                or not re.fullmatch(r"[0-9]{8}-[0-9]{6}_maze\.txt", self.log)):
            return False
        worker = psutil.Process(self.pid)
        if abs(worker.create_time() - self.started) > 2:
            return False
        if not re.fullmatch(rf"stop_{worker.ppid()}_[0-9]+\.flag", self.stop):
            return False
        args = worker.cmdline()
        return len(args) >= 2 and Path(args[1]).resolve() == (src / "tools/maze.py").resolve()

    @classmethod
    def current(cls, src: Path):
        try:
            item = cls(**json.loads(cls.path(src).read_text(encoding="utf-8")))
            return item if item.live(src) else None
        except (OSError, ValueError, TypeError, psutil.Error, OverflowError):
            return None

    def finish(self, src: Path) -> None:
        try:
            dest = self.path(src)
            if json.loads(dest.read_text(encoding="utf-8")) == asdict(self):
                dest.unlink()
        except (OSError, ValueError):
            pass


class Monitor:
    """日志和本地启动器的行号各自独立。切换任务和重开迷宫均不丢行。"""
    def __init__(self, src: Path):
        self.src = src
        self.job = None
        self.offset = 0
        self.latest = ""

    def _read(self, job: ActiveMaze) -> list[str]:
        path = self.src / "logs" / "输出" / job.log
        try:
            if path.is_symlink() or path.resolve().parent != (self.src / "logs/输出").resolve():
                return []
            with path.open("rb") as f:
                if f.seek(0, 2) < self.offset:
                    self.offset = 0
                f.seek(self.offset)
                data = f.read()
            # 只消费整行，以免一段中文正好写到一半。
            complete = data[:data.rfind(b"\n") + 1]
            self.offset += len(complete)
            return complete.decode("utf-8-sig", errors="replace").splitlines()[-4000:]
        except OSError:
            return []

    def poll(self, state: dict, runtime: Path) -> None:
        if state["running"]:
            self.job = None
            return
        job = ActiveMaze.current(self.src)
        if job is None:
            if self.job is not None:
                state["lines"].extend(self._read(self.job))
                state.update(why="", last="后台任务已结束，请查看本次日志和战绩。")
                self.job = None
            return
        if job != self.job:
            self.job, self.offset, self.latest = job, 0, "后台任务已启动"
            state["lines"].append("—— 后台迷宫任务 · " + job.queue + " ——")
        lines = self._read(job)
        state["lines"].extend(lines)
        self.latest = next((s.strip() for s in reversed(lines) if s.strip()), self.latest)
        state.update(external=True, running=True, key="maze", name="后台迷宫任务", queue=job.queue,
                     doing=self.latest, asking=False, stop_asked=(runtime / job.stop).exists(),
                     seconds=max(0, round(time.time() - job.started)), why="", last="")

    def stop(self, runtime: Path) -> tuple[bool, str]:
        if self.job is None or self.job != ActiveMaze.current(self.src):
            return False, "后台任务已结束或已切换。"
        try:
            with (runtime / self.job.stop).open("x", encoding="utf-8") as f:
                f.write("stop")
        except FileExistsError:
            return True, "已发送停止请求。"
        except OSError as exc:
            return False, f"停止请求未送达，{exc}"
        return True, "已请求后台任务在下一步之前停止。"
