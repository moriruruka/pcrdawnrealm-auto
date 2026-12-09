# -*- coding: utf-8 -*-
"""看模拟器这条网线到底卡在哪：guest MTU / 路径 MTU（PMTU）/ 到游戏服的 RTT。

只读。不改 iKuuu、不改路由、不碰网卡。要改 guest MTU 需要蓝叠开 root
（bst.instance.Pie64.enable_root_access="1"，重启实例后 adbd 才是 root）。

用法：
  python tools\net_fix.py                 # 体检（默认）
  python tools\net_fix.py --json
  python tools\net_fix.py --set-mtu 1400  # 需要 root，失败会说清为什么
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ADB_CANDIDATES = (
    r"C:\Program Files\BlueStacks_nxt\HD-Adb.exe",
    r"C:\Program Files\BlueStacks_nxt\HD-Adb",
    "HD-Adb.exe",
    "adb.exe",
)
GAME_IPS = ("155.102.209.206", "155.102.209.203", "43.132.83.245")
CONTROL_IP = "223.5.5.5"          # 国内对照：阿里公共 DNS
PROBE_SIZES = (1472, 1440, 1400, 1300)


def find_adb() -> str:
    for c in ADB_CANDIDATES:
        p = Path(c)
        if p.is_file():
            return str(p)
        if not p.is_absolute():
            try:
                out = subprocess.run(["where", c], capture_output=True, text=True, timeout=10)
                if out.returncode == 0:
                    return out.stdout.splitlines()[0].strip()
            except Exception:
                pass
    return ""


PREFER_SERIAL = "127.0.0.1:5555"


def pick_serial(adb: str) -> str:
    """蓝叠的 adb 常常同时看到 127.0.0.1:5555 和 emulator-5554，必须指定一个。"""
    try:
        out = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=15,
                             encoding="utf-8", errors="replace").stdout or ""
    except Exception:
        return ""
    serials = [ln.split()[0] for ln in out.splitlines()[1:] if ln.strip().endswith("device")]
    if PREFER_SERIAL in serials:
        return PREFER_SERIAL
    return serials[0] if serials else ""


def sh(adb: str, cmd: str, timeout: int = 25) -> str:
    serial = pick_serial(adb)
    base = [adb] + (["-s", serial] if serial else [])
    try:
        r = subprocess.run(base + ["shell", cmd], capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
    except Exception as e:
        return f"__ERR__ {type(e).__name__}: {e}"
    return (r.stdout or "") + (r.stderr or "")


def num(text: str, pat: str) -> float | None:
    m = re.search(pat, text)
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def ping_rtt(adb: str, ip: str, size: int | None = None, count: int = 3) -> dict:
    cmd = f"ping -c {count} -W 2 " + (f"-M do -s {size} " if size else "") + ip
    out = sh(adb, cmd)
    got = out.count("bytes from")
    sent = count
    rtt = num(out, r"min/avg/max/mdev = ([\d.]+)/")
    return {"ip": ip, "size": size, "sent": sent, "got": got, "rtt_ms": rtt, "raw": out[:200]}


def check() -> dict:
    adb = find_adb()
    info: dict = {"adb": adb, "ok": bool(adb)}
    if not adb:
        info["error"] = "没找到 HD-Adb.exe（蓝叠的 adb）"
        return info
    dev = sh(adb, "id")
    info["uid"] = "root" if "uid=0" in dev else ("shell" if "uid=2000" in dev else "?")
    mtu_txt = sh(adb, "cat /sys/class/net/eth0/mtu").strip()
    info["guest_mtu"] = int(mtu_txt) if mtu_txt.isdigit() else None
    info["control"] = ping_rtt(adb, CONTROL_IP)
    info["game"] = ping_rtt(adb, GAME_IPS[0])
    info["pmtu"] = []
    for size in PROBE_SIZES:
        r = ping_rtt(adb, GAME_IPS[0], size=size, count=1)
        info["pmtu"].append({"size": size, "ok": r["got"] > 0})
    ok = [x["size"] for x in info["pmtu"] if x["ok"]]
    info["path_mtu"] = (max(ok) + 28) if ok else None
    notes = []
    gm = info.get("guest_mtu")
    pm = info.get("path_mtu")
    if gm and pm and gm > pm + 40:
        notes.append(f"guest MTU {gm} 比路径 MTU {pm} 大 {gm - pm} 字节：大包会被黑洞丢掉，"
                     "表现就是「能连上但一顿一顿」。建议把 eth0 MTU 降到 1400（需蓝叠开 root）。")
    if info["game"].get("rtt_ms") and info["control"].get("rtt_ms"):
        g, c = info["game"]["rtt_ms"], info["control"]["rtt_ms"]
        if g > c * 8:
            notes.append(f"到游戏服 {g:.0f}ms，到国内对照 {c:.0f}ms：这段延迟是游戏服自己的 POP 决定的，"
                         "关掉 iKuuu 也一样（实测直连 236ms / 走隧道 239ms）。")
    info["notes"] = notes
    return info


def set_mtu(mtu: int) -> int:
    adb = find_adb()
    if not adb:
        print("没找到 HD-Adb.exe")
        return 2
    if "uid=0" not in sh(adb, "id"):
        print("guest 里 adbd 不是 root，改不了 MTU。\n"
              "  做法：蓝叠设置 → 高级 → 开启「Android 调试」旁的 root（或改 "
              "bluestacks.conf 的 bst.instance.Pie64.enable_root_access=\"1\" + bst.feature.rooting=\"1\"），\n"
              "  重启实例后 adb root，再回来跑这条命令。")
        return 3
    sh(adb, f"ip link set eth0 mtu {mtu}")
    now = sh(adb, "cat /sys/class/net/eth0/mtu").strip()
    print(f"eth0 mtu -> {now}（要恢复原状：ip link set eth0 mtu 1500）")
    return 0 if now == str(mtu) else 1


def main(argv: list[str]) -> int:
    args = argv[1:]
    if "--set-mtu" in args:
        i = args.index("--set-mtu")
        try:
            mtu = int(args[i + 1])
        except (IndexError, ValueError):
            print("--set-mtu 后面要跟一个数字，比如 1400")
            return 2
        return set_mtu(mtu)
    info = check()
    if "--json" in args:
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    print(f"adb      : {info.get('adb') or '—'}")
    print(f"guest uid: {info.get('uid')}    eth0 MTU: {info.get('guest_mtu')}")
    c, g = info.get("control") or {}, info.get("game") or {}
    print(f"到 {CONTROL_IP}（国内对照）: {c.get('rtt_ms')} ms  {c.get('got')}/{c.get('sent')}")
    print(f"到 {g.get('ip')}（游戏服）: {g.get('rtt_ms')} ms  {g.get('got')}/{g.get('sent')}")
    pm = " ".join(f"{x['size']}{'✓' if x['ok'] else '✗'}" for x in info.get("pmtu") or [])
    print(f"路径 MTU 探测（-M do）: {pm}  → 路径 MTU ≈ {info.get('path_mtu')}")
    for n in info.get("notes") or []:
        print("· " + n)
    if not info.get("notes"):
        print("· 没看出明显问题。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
