"""只读验证识别表和评分表。更新只接收白名单中的完整 JSON。"""
from __future__ import annotations

import base64
import json
import math
import re
from pathlib import Path

FILES = ("data/enemies.json", "data/events.json", "data/faces.json", "data/train/v3/先验.json",
         "data/train/v3/单人分_满练/训练数据.json", "data/train/v3/单人分_低练度/训练数据.json")
MAX_BYTES = 12 * 1024 * 1024


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def scores(d):
    return (isinstance(d, dict) and d and all(re.fullmatch("[0-9]{6}", uid) and
            type(v) in (float, int) and math.isfinite(v) for uid, v in d.items()))


def parse(rel, raw):
    check(rel in FILES and 0 < len(raw) <= MAX_BYTES, "文件不在允许范围或大小异常")
    d = json.loads(raw.decode("utf-8-sig"))
    check(isinstance(d, dict), "应为 JSON 对象")
    if rel == FILES[0]:
        rows = d.get("enemies")
        check(isinstance(rows, dict) and len(rows) >= 20, "敌人表不完整")
        for r in rows.values():
            check(isinstance(r, dict) and isinstance(r.get("alias"), list) and r["alias"]
                  and all(isinstance(a, str) and a.strip() for a in r["alias"]), "敌人别名缺失")
    elif rel == FILES[1]:
        required = {"arena", "lost", "box", "tablet", "guild_office", "venue", "janken", "fishing", "picnic", "slot"}
        rows = d.get("events")
        check(isinstance(rows, list) and all(isinstance(x, dict) for x in rows), "事件表缺失")
        check(required <= {x.get("id") for x in rows} and len({x.get("id") for x in rows}) == len(rows), "事件缺失或重复")
        for item in rows:
            options = item.get("options")
            check(isinstance(options, list) and options and all(isinstance(x, dict) for x in options), "事件候选缺失")
            pick = item.get("default", {}).get("pick", 1)
            check(type(pick) is int and 1 <= pick <= len(options), "事件默认选择越界")
    elif rel == FILES[2]:
        rows = d.get("faces")
        check(d.get("version") == 1 and isinstance(rows, dict) and len(rows) >= 250, "头像库不完整或版本未知")
        for key, item in rows.items():
            check(key.isdigit() and isinstance(item, dict), "头像编号异常")
            entries = item.get("seen", []) + item.get("icon", [])
            check(entries and all(len(base64.b64decode(x, validate=True)) == 816 for x in entries), "头像指纹损坏")
    elif rel == FILES[3]:
        rows = d.get("elite")
        check(isinstance(rows, dict) and len(rows) >= 50 and all(k.isdigit() and scores(v) for k, v in rows.items()), "先验表不完整")
        check(isinstance(d.get("borrowed"), dict) and all(k.isdigit() and isinstance(teams, list)
              and all(isinstance(t, list) and 1 <= len(t) <= 5 and all(type(x) is int for x in t) for t in teams)
              for k, teams in d["borrowed"].items()), "候选队伍表异常")
    else:
        ver = d.get("version")
        check(isinstance(ver, dict) and isinstance(ver.get("data"), str)
              and type(ver.get("request")) is int and ver["request"] > 0
              and any(re.fullmatch("[0-9]{12}", x) for x in ver["data"].split(",")), "训练版本信息缺失")
        rows = d.get("targets")
        check(d.get("complete") is True and isinstance(rows, dict)
              and len(rows) == d.get("targets_done") == d.get("targets_total") and len(rows) >= 50, "训练数据不完整")
        check(all(k.isdigit() and isinstance(t, dict) and scores(t.get("z")) and len(t["z"]) >= 250
                  for k, t in rows.items()), "单人评分表损坏")
    return d


def validate(src: Path, overlay=None):
    overlay = overlay or {}
    tables = {}
    for rel in FILES:
        try:
            tables[rel] = parse(rel, overlay[rel] if rel in overlay else (src / rel).read_bytes())
        except (ValueError, AttributeError, KeyError, TypeError, OverflowError, OSError) as e:
            raise ValueError(f"{rel} 校验失败，{e}") from e
    full, low = (tables[r] for r in FILES[4:])
    check(set(full["targets"]) == set(low["targets"]), "两份训练表关卡不同")
    check(full["version"]["data"] == low["version"]["data"], "两份训练表国服版本不同")
    check(full["version"]["request"] == low["version"]["request"], "两份训练表请求格式不同")
    return tables
