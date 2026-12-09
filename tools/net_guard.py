"""网络只读体检 —— 只看，不动手。

铁律（写死在这里，别改）：
    本模块**只读**。不停网卡、不改网卡度量、不加删路由、不写注册表、不驱动 iKuuu 的界面、
    不碰虚拟网卡（TUN）模式。iKuuu 是刚需（GPT / Neon 全靠它），任何自动切换都会把线上服务搞断。

它只做三件事：
    1. 列出像隧道的网卡（iKuuuVPN / TUN / Clash …）和它们的状态；
    2. 列出模拟器 / 本工具对外建立的连接，标出哪些落在 fake-IP 段（198.18.0.0/15）；
    3. 对真实 IP 做一次 TCP 握手测 RTT（fake-IP 的 10ms 是本地代答的假数，不能当延迟看）。

用法：
    python tools\net_guard.py status
    python tools\net_guard.py status --json
"""

from __future__ import annotations

import json
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

# 看起来像隧道的网卡名 / 描述（只用来"认出来"，不做任何改动）
TUN_HINTS = ("ikuuu", "tap-", "tap_", "wintun", "wireguard", "clash", "v2ray",
              "xray", "singbox", "sing-box", "openvpn", "proxy", "tunnel")

# 只关心"模拟器 + 模拟程序"：浏览器自己也走 fake-IP，混进来只会把结论搅浑
PROC_HINTS = ("hd-player", "bstksvc", "bluestacks", "pcrcalculator")

# fake-IP 段（mihomo / clash 默认）—— 落在这一段说明流量进了隧道
FAKE_NETS = ("198.18.", "198.19.")

PORTS = (443, 80, 5222, 5223, 8080, 8443)

# RTT 对照：一个国内地址（快）比什么都直观
CONTROL_IP = "223.5.5.5"


def _ps(cmd: str, timeout: float = 20.0) -> str:
    """跑一段 PowerShell，UTF-8 回来。失败给空串（诊断工具不该因为一条命令挂掉）。"""
    try:
        p = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + cmd],
            capture_output=True, timeout=timeout,
        )
        return (p.stdout or b"").decode("utf-8", "replace").strip()
    except Exception:  # noqa: BLE001
        return ""


def _ps_json(cmd: str) -> Any:
    txt = _ps(cmd)
    if not txt:
        return []
    try:
        return json.loads(txt)
    except json.JSONDecodeError:
        return []


def adapters() -> list[dict[str, Any]]:
    """所有网卡（名字 / 描述 / 状态 / 序号 / 速率）。"""
    raw = _ps_json(
        "Get-NetAdapter | Select-Object Name,InterfaceDescription,Status,InterfaceIndex,"
        "LinkSpeed | ConvertTo-Json -Compress"
    )
    if isinstance(raw, dict):
        raw = [raw]
    out = []
    for a in raw or []:
        out.append({
            "name": a.get("Name") or "",
            "desc": a.get("InterfaceDescription") or "",
            "status": a.get("Status") or "",
            "index": a.get("InterfaceIndex"),
            "speed": a.get("LinkSpeed") or "",
        })
    return out


def is_tunnel(a: dict[str, Any]) -> bool:
    hay = ((a.get("name") or "") + " " + (a.get("desc") or "")).lower()
    return any(h in hay for h in TUN_HINTS)


def is_fake(ip: str) -> bool:
    return any(str(ip).startswith(n) for n in FAKE_NETS)


def _proc_names() -> dict[int, str]:
    raw = _ps_json("Get-Process | Select-Object Id,ProcessName | ConvertTo-Json -Compress")
    if isinstance(raw, dict):
        raw = [raw]
    return {int(p["Id"]): str(p.get("ProcessName") or "") for p in raw or [] if "Id" in p}


def connections() -> list[dict[str, Any]]:
    """模拟器 / 模拟程序 / 本工具 的对外连接（只读 Get-NetTCPConnection）。"""
    raw = _ps_json(
        "Get-NetTCPConnection -State Established -ErrorAction SilentlyContinue | "
        "Select-Object RemoteAddress,RemotePort,OwningProcess | ConvertTo-Json -Compress"
    )
    if isinstance(raw, dict):
        raw = [raw]
    names = _proc_names()
    want = []
    for c in raw or []:
        port = int(c.get("RemotePort") or 0)
        if port not in PORTS:
            continue
        pid = int(c.get("OwningProcess") or 0)
        name = (names.get(pid) or "").lower()
        if not any(h in name for h in PROC_HINTS):
            continue
        want.append({
            "process": names.get(pid) or str(pid),
            "pid": pid,
            "remote": str(c.get("RemoteAddress") or ""),
            "port": port,
            "fake": is_fake(str(c.get("RemoteAddress") or "")),
        })
    seen, uniq = set(), []
    for c in want:
        k = (c["process"], c["remote"], c["port"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(c)
    return uniq


def rtt(ip: str, port: int = 443, timeout: float = 3.0) -> float | None:
    """TCP 握手一次的毫秒数。走隧道时宿主侧会本地代答（~10ms），那种数没有意义。"""
    s = socket.socket()
    s.settimeout(timeout)
    t0 = time.perf_counter()
    try:
        s.connect((ip, port))
        return round((time.perf_counter() - t0) * 1000.0, 1)
    except OSError:
        return None
    finally:
        s.close()


def status(probe_rtt: bool = True) -> dict[str, Any]:
    ads = adapters()
    tunnels = [a for a in ads if is_tunnel(a)]
    conns = connections()
    fake = [c for c in conns if c["fake"]]
    real = [c for c in conns if not c["fake"]]

    rtts: dict[str, Any] = {}
    if probe_rtt:
        for ip in [c["remote"] for c in real][:4] + [CONTROL_IP]:
            if ip in rtts:
                continue
            ms = rtt(ip)
            rtts[ip] = "超时" if ms is None else ms

    if tunnels and fake:
        verdict = "模拟器流量进了隧道（fake-IP %d 条）" % len(fake)
    elif tunnels and conns:
        verdict = "隧道网卡开着；模拟器的连接在宿主侧是真实 IP（走不走节点由 iKuuu 的规则决定）"
    elif tunnels:
        verdict = "隧道网卡开着，模拟器当前没有对外连接"
    elif conns:
        verdict = "没有隧道网卡，模拟器直连"
    else:
        verdict = "没有隧道网卡，也没看到模拟器在连"

    return {
        "at": time.strftime("%H:%M:%S"),
        "verdict": verdict,
        "mode": "tun" if tunnels else "none",   # 只按"有没有隧道网卡"判断，不查 iKuuu
        "tunnels": tunnels,
        "connections": conns[:8],
        "fake": fake[:6],
        "rtt": rtts,
        "readonly": True,
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="网络只读体检（不改任何设置）")
    ap.add_argument("cmd", nargs="?", default="status", choices=("status",))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-rtt", action="store_true")
    a = ap.parse_args(argv)

    st = status(probe_rtt=not a.no_rtt)
    if a.json:
        print(json.dumps(st, ensure_ascii=False, indent=1))
        return 0
    print("结论：" + st["verdict"])
    print("（本工具只读：不会停网卡、不改路由、不碰 iKuuu）")
    for t in st["tunnels"]:
        print("隧道网卡：%s（%s，%s）" % (t["name"], t["desc"], t["status"]))
    for c in st["connections"]:
        print("· %s → %s:%s%s" % (c["process"], c["remote"], c["port"],
                                  "（fake-IP）" if c["fake"] else ""))
    if st["rtt"]:
        print("RTT：" + "，".join("%s %sms" % (k, v) for k, v in st["rtt"].items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
