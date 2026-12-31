"""常驻的可选选队助手。仅发送局面数字，超时或缺件继续走原有搜索。"""
from __future__ import annotations
import json
import os
from pathlib import Path
from queue import Queue, Empty
import subprocess
import threading
import time


def provider_name(status):
    if not status.get("ready"):
        return "不可用"
    names = status.get("provider") or []
    if "DmlExecutionProvider" in names:
        return "DirectML"
    if names == ["CPUExecutionProvider"]:
        return "CPU"
    return "未知"


def diagnose(root):
    """与实战共用工作进程入口及模型测试，不启动游戏或战斗模拟。"""
    worker = Candidates(root, "onnx_dml")
    try:
        if not worker.ready.wait(timeout=35):
            raise TimeoutError("选队模型自检超时，仍可使用常规搜索。")
        if not worker.status.get("ready"):
            raise ValueError("模型不可用，已保留常规搜索。" + str(worker.status.get("reason", ""))[:140])
        return dict(worker.status, backend=provider_name(worker.status))
    finally:
        worker.close(force=not worker.ready.is_set())


class Candidates:
    def __init__(self, root, mode, log=None):
        self.log = log
        self.proc = None
        self.responses = Queue()
        self.ready = threading.Event()
        self.status = {}
        self.last = {}
        root = Path(root).resolve().parent
        script = root / "app/nn_worker.py"
        python = root / "runtime/python.exe"
        if not script.is_file() or not python.is_file():
            self.status = dict(ready=False, reason="缺少独立运行环境")
            self.ready.set()
            return
        try:
            self.proc = subprocess.Popen([str(python), "-IB", "-X", "utf8", "-u", str(script), mode],
                                         cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            threading.Thread(target=self._reader, name="onnx-reader", daemon=True).start()
        except OSError as e:
            self.status = dict(ready=False, reason=str(e))
            self.ready.set()

    def _reader(self):
        p = self.proc
        try:
            self.status = json.loads(p.stdout.readline())
            self.ready.set()
            for line in p.stdout:
                self.responses.put(json.loads(line))
        except (OSError, ValueError) as e:
            self.status = dict(ready=False, reason=str(e))
        finally:
            self.ready.set()
            self.responses.put({})

    def rank(self, sit, quest, seed, timeout=.25):
        start = time.monotonic()
        teams, reason = [], ""
        p = self.proc
        try:
            if not self.ready.is_set() or not self.status.get("ready") or p is None or p.poll() is not None:
                reason = self.status.get("reason") or "模型尚未就绪"
                return []
            data = dict(qid=quest.id, enemies=[e.id for e in quest.enemies], hp=sum(e.hp for e in quest.enemies),
                        time=quest.limit_time, roster=sit.roster, relics=sit.relics, difficulty=sit.difficulty,
                        coins=sit.coins, seed=seed)
            p.stdin.write(json.dumps(data) + "\n")
            p.stdin.flush()
            response = self.responses.get(timeout=timeout)
            reason = response.get("reason", "")
            for team in response.get("teams", ()):
                if len(team) == len(set(team)) == 5 and set(team) <= set(sit.roster):
                    teams.append(tuple(sorted(team)))
            return teams
        except Empty:
            reason = "推断超时，已切回常规搜索"
            self.close(force=True)
            return []
        except (OSError, TypeError, ValueError, AttributeError) as e:
            reason = str(e)[:160]
            self.close(force=True)
            return []
        finally:
            self.last = dict(quest=quest.id, count=len(teams), provider=self.status.get("provider"),
                             elapsed_ms=round((time.monotonic()-start)*1000, 1), reason=reason,
                             backend=provider_name(self.status))
            if self.log is not None:
                self.log.event("onnx_candidates", **self.last)

    def close(self, force=False):
        p, self.proc = self.proc, None
        if not p:
            return
        try:
            if p.poll() is None and force:
                p.terminate()
            p.stdin.close()
            p.wait(timeout=1.5)
        except (OSError, subprocess.TimeoutExpired):
            if p.poll() is None:
                p.kill()
                p.wait(timeout=2)
        finally:
            if p.poll() is not None:
                p.stdout.close()
