"""改蓝叠 5（BlueStacks 5 / NXT）的显示参数：分辨率、DPI、帧率上限。

为什么改这些是安全的：项目里所有版面坐标都是 1280×720 空间里的（longniang_pcr/ops/layout.py 顶部），
运行期按实际宽度等比缩放（ops/ocr.py 里 k = img.shape[1] / 1280.0），所以模拟器从 1920×1080 降到
1280×720 只是少渲染，点位不会错位；1920×1080 + 60 帧在这台机器上会把宿主机 CPU 吃满、模拟器卡。

改的是蓝叠自己的 bluestacks.conf（找法复用 ops/device/bluestacks.py 的 find_installs：注册表 / 进程 / 常见目录）
里的 bst.instance.<实例名>.fb_width、fb_height、max_fps、dpi。
做法是逐行正则替换：只改点名的键，其它所有行、注释、编码（UTF-8 / 带 BOM / GB18030）、换行（LF / CRLF）
原样保留，写完再逐行比对一次、确认只有目标行变了；改之前先备份成 bluestacks.conf.bak-YYYYmmdd-HHMMSS。

风险（改完必须重启实例才生效）：
  · 蓝叠只在启动实例时读这些键：正在运行的实例不会自己重新读，要在多开管理器里「重启实例」，
    或者先退出实例、再用 HD-Player.exe --instance <实例名> 打开。运行中的实例退出时还可能把旧值写回
    conf，所以「先关实例 → 再改 → 再开」最稳。
  · 这个工具只动 bluestacks.conf：不启动、不重启、不关模拟器，也不启动游戏。

命令行：python tools/bluestacks_tune.py status
        python tools/bluestacks_tune.py apply --width 1280 --height 720 --fps 30 [--dpi 160]
                                             [--instance 实例名] [--dry-run] [--conf 路径]
        python tools/bluestacks_tune.py revert [--instance 实例名] [--conf 路径]
"""
from __future__ import annotations

import argparse
import codecs
import hashlib
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# conf 里的行：'  key  =  "value"   \n'（引号、等号两边空白、行尾空白、换行都要原样留着）
LINE_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?P<key>[A-Za-z0-9_.\-]+)(?P<eq>[ \t]*=[ \t]*)(?P<rest>[^\r\n]*?)(?P<nl>\r\n|\n|\r)?$"
)
INSTANCE_RE = re.compile(r"^bst\.instance\.(?P<name>[^.]+)\.(?P<prop>[A-Za-z0-9_.]+)$")
LINES_RE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+")

BAK_STAMP = "%Y%m%d-%H%M%S"
# 读出来给人看的键（顺序就是打印顺序）；.prop 是 conf 里的键名
STATUS_KEYS = ("fb_width", "fb_height", "dpi", "max_fps", "graphics_engine", "graphics_renderer",
               "cpus", "ram", "enable_high_fps", "enable_vsync", "eco_mode_max_fps")
# apply 会改的键（revert 按 --instance 恢复时也只恢复这几个）
APPLY_KEYS = ("fb_width", "fb_height", "max_fps", "dpi")

# 分辨率 / 帧率的合理范围，超了直接报错，不写
WIDTH_RANGE = (320, 4096)
HEIGHT_RANGE = (240, 4096)
FPS_RANGE = (1, 240)
DPI_RANGE = (72, 640)


class TuneError(Exception):
    """这个工具说得清的问题：找不到 conf、键不存在、文件写不进去。上层统一打印，不抛栈。"""


# ---------------------------------------------------------------- 读写 conf（逐行、保格式）


@dataclass
class Line:
    """conf 里一行 key = "value" 拆开的样子（render 出来和原行逐字节相同）。"""
    indent: str
    key: str
    eq: str
    quote: str
    value: str
    tail: str
    nl: str


def parse_line(line: str) -> Line | None:
    """拆一行。不是 key=value、或者引号格式没见过（引号夹在中间、只开不闭），返回 None（那一行不碰）。"""
    m = LINE_RE.match(line)
    if not m:
        return None
    rest = m.group("rest")
    tail = rest[len(rest.rstrip(" \t")):]
    core = rest[: len(rest) - len(tail)]
    if len(core) >= 2 and core.startswith('"') and core.endswith('"'):
        return Line(m.group("indent"), m.group("key"), m.group("eq"), '"', core[1:-1], tail, m.group("nl") or "")
    if '"' in core:
        return None
    return Line(m.group("indent"), m.group("key"), m.group("eq"), "", core, tail, m.group("nl") or "")


def render(line: Line, value: str) -> str:
    """按原来的缩进 / 等号空白 / 引号 / 行尾空白 / 换行拼回去，只把值换掉。"""
    return f"{line.indent}{line.key}{line.eq}{line.quote}{value}{line.quote}{line.tail}{line.nl}"


def split_lines(text: str) -> list[str]:
    """按 \r\n / \n / \r 切行、保留行尾。拼不回原样就报错（绝不在没把握的时候写文件）。"""
    lines = LINES_RE.findall(text)
    if "".join(lines) != text:
        raise TuneError("按行拆分后拼不回原文件，停手不改（可能是文件里有少见的分行符）。")
    return lines


@dataclass
class Conf:
    """一份 conf：路径、原文、写回时要用的编码。"""
    path: Path
    text: str
    encoding: str
    raw: bytes

    @property
    def lines(self) -> list[str]:
        return split_lines(self.text)


def read_conf(path: Path) -> Conf:
    """读 conf，认出编码（UTF-8 / 带 BOM 的 UTF-8 / GB18030），并确认「解码再编码」能一字不差地还原。"""
    try:
        raw = path.read_bytes()
    except OSError as e:
        raise TuneError(f"读不了 {path}：{e}") from e
    if raw.startswith(codecs.BOM_UTF8):
        enc = "utf-8-sig"
    else:
        enc = "utf-8"
    try:
        text = raw.decode(enc)
    except UnicodeDecodeError:
        enc = "gb18030"
        try:
            text = raw.decode(enc)
        except UnicodeDecodeError as e:
            raise TuneError(f"{path} 既不是 UTF-8 也不是 GB18030，认不出编码，停手不改。") from e
    if text.encode(enc) != raw:
        raise TuneError(f"{path} 解码再编码和原文件对不上（编码 {enc}），停手不改。")
    return Conf(path, text, enc, raw)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def scan_instances(conf: Conf) -> dict[str, dict[str, str]]:
    """conf 里所有实例和它们的 bst.instance.<名字>.<键> 值（只收能认出来的行）。"""
    out: dict[str, dict[str, str]] = {}
    for line in conf.lines:
        parsed = parse_line(line)
        if parsed is None:
            continue
        m = INSTANCE_RE.match(parsed.key)
        if m:
            out.setdefault(m.group("name"), {})[m.group("prop")] = parsed.value
    return out


def rewrite(conf: Conf, changes: dict[str, dict[str, str]]) -> tuple[Conf, list[tuple[str, str, str, str]]]:
    """逐行改 changes 点名的键，返回（新 conf, [(实例, 键, 旧值, 新值)]）。
    点名的键找不到、或同一个键出现两次：直接报错（不猜、不补）。其它行一个字节都不动。"""
    want = {f"bst.instance.{i}.{p}": v for i, props in changes.items() for p, v in props.items()}
    hits: dict[str, int] = {}
    out: list[str] = []
    diffs: list[tuple[str, str, str, str]] = []
    for line in conf.lines:
        parsed = parse_line(line)
        if parsed is not None and parsed.key in want:
            hits[parsed.key] = hits.get(parsed.key, 0) + 1
            if hits[parsed.key] > 1:
                raise TuneError(f"{parsed.key} 在 conf 里出现了不止一次，不知道该改哪一行，停手不改。")
            new = want[parsed.key]
            m = INSTANCE_RE.match(parsed.key)
            assert m is not None
            if parsed.value != new:
                diffs.append((m.group("name"), m.group("prop"), parsed.value, new))
            out.append(render(parsed, new))
        else:
            out.append(line)
    missing = [k for k in want if k not in hits]
    if missing:
        raise TuneError("conf 里没有这些键，停手不改：" + "、".join(sorted(missing)))
    new_text = "".join(out)
    new_conf = Conf(conf.path, new_text, conf.encoding, new_text.encode(conf.encoding))
    check_only_targets(conf, new_conf, want)
    return new_conf, diffs


def check_only_targets(old: Conf, new: Conf, want: dict[str, str]) -> None:
    """逐行比对：除了点名的键，任何一行变了都算失败（写之前就该发现）。"""
    a, b = old.lines, new.lines
    if len(a) != len(b):
        raise TuneError(f"改完行数从 {len(a)} 变成 {len(b)}，停手不写。")
    for n, (x, y) in enumerate(zip(a, b), 1):
        if x == y:
            continue
        parsed = parse_line(x)
        if parsed is None or parsed.key not in want:
            raise TuneError(f"第 {n} 行不在改动范围里却变了（{x.strip()!r}），停手不写。")
        fresh = parse_line(y)
        if fresh is None or fresh.key != parsed.key or fresh.value != want[parsed.key]:
            raise TuneError(f"第 {n} 行改完对不上（{y.strip()!r}），停手不写。")


def write_conf(path: Path, raw: bytes) -> str:
    """先写同目录临时文件再换名（蓝叠占着文件换不了就原地写）。返回怎么写进去的。"""
    tmp = path.with_name(path.name + ".tmp-bluestacks_tune")
    try:
        tmp.write_bytes(raw)
        os.replace(tmp, path)
        return "换名写入"
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
    try:
        path.write_bytes(raw)
    except OSError as e:
        raise TuneError(f"写不进 {path}：{e}（备份还在，可以手动恢复）") from e
    return "原地写入"


# ---------------------------------------------------------------- 复位蓝叠的发现逻辑


@dataclass
class Install:
    """蓝叠装在哪、conf 在哪（都是从项目自己的发现逻辑里拿的）。"""
    root: Path | None
    conf: Path

    @property
    def player(self) -> Path | None:
        p = self.root / "HD-Player.exe" if self.root else None
        return p if p is not None and p.is_file() else None

    @property
    def multi(self) -> Path | None:
        p = self.root / "HD-MultiInstanceManager.exe" if self.root else None
        return p if p is not None and p.is_file() else None


def bluestacks_module():
    """项目的蓝叠模块（ops/device/bluestacks.py）——它里面 import 了 cv2/numpy，所以用到了才导。"""
    try:
        from longniang_pcr.ops.device import bluestacks
    except Exception as e:  # noqa: BLE001
        raise TuneError(f"导入 longniang_pcr.ops.device.bluestacks 失败（{e}）：要用项目自己的 Python 跑这个脚本。") from e
    return bluestacks


def resolve_install(conf_arg: str | None) -> Install:
    """找 conf：手动给了就用给的；否则按 ops/device/bluestacks.py 的 find_installs（进程 > 注册表 > 常见目录）。"""
    if conf_arg:
        p = Path(conf_arg).expanduser()
        if not p.is_file():
            raise TuneError(f"--conf 指的 {p} 不是文件。")
        return Install(None, p)
    bs = bluestacks_module()
    installs, _clues = bs.find_installs()
    for inst in installs:
        if inst.conf is not None and inst.conf.is_file():
            return Install(inst.root, inst.conf)
    raise TuneError("没找到 bluestacks.conf（注册表 / 进程 / 常见目录里都没有）：蓝叠没装，或者装的位置比较特别，用 --conf 指过去。")


def running_players() -> list[dict[str, object]]:
    """现在开着的 HD-Player 进程（改完要重启实例才生效，得先说清楚）。"""
    try:
        return bluestacks_module().processes()
    except TuneError:
        return []


def adb_ports(conf: Conf) -> dict[str, object]:
    """ADB 开关和各实例端口：直接用项目里解析 conf 的那个函数，不另写一套。"""
    try:
        return bluestacks_module().parse_conf(conf.path)
    except TuneError:
        return {"adb_enabled": None, "instances": {}}


# ---------------------------------------------------------------- 打印


def _val(props: dict[str, str], key: str) -> str:
    v = props.get(key)
    return v if v is not None and v != "" else "（conf 里没有这个键）"


def _int_or_none(props: dict[str, str], key: str) -> int | None:
    try:
        return int(props[key])
    except (KeyError, ValueError):
        return None


def human_mib(mib: int) -> str:
    return f"{mib / 1024:.1f} GiB" if mib >= 1024 else f"{mib} MiB"


def print_status(install: Install) -> int:
    conf = read_conf(install.conf)
    insts = scan_instances(conf)
    if not insts:
        raise TuneError(f"{conf.path} 里没有 bst.instance.<实例名>.* 这样的键，看着不像蓝叠的 conf。")
    ports = adb_ports(conf)
    procs = running_players()

    print(f"  conf：{conf.path}")
    print(f"        编码 {conf.encoding}，{len(conf.lines)} 行，{len(conf.raw)} 字节，sha256 {sha256(conf.raw)[:16]}…")
    if ports.get("adb_enabled") is not None:
        print(f"        ADB 总开关 bst.enable_adb_access={1 if ports.get('adb_enabled') else 0}")
    if procs:
        who = "、".join(f"PID {p.get('pid')} {p.get('name')}" for p in procs)
        print(f"  蓝叠正在运行：{who} —— 改完必须重启实例才生效。")
    else:
        print("  蓝叠没在运行：现在改，下次打开实例就是新参数。")

    for name in sorted(insts):
        props = insts[name]
        label = props.get("display_name") or ""
        w, h = _int_or_none(props, "fb_width"), _int_or_none(props, "fb_height")
        res = f"{w} × {h}" if w is not None and h is not None else "（conf 里没有这个键）"
        port = props.get("status.adb_port") or props.get("adb_port") or "?"
        print("")
        print(f"  ■ {name}" + (f"（{label}）" if label else "") + f"，ADB 端口 {port}")
        print(f"      分辨率      {res:<22} bst.instance.{name}.fb_width / .fb_height")
        print(f"      DPI         {_val(props, 'dpi'):<22} bst.instance.{name}.dpi")
        fps = _val(props, "max_fps")
        extra = "，".join(f"{k}={props.get(k, '?')}" for k in ("enable_high_fps", "eco_mode_max_fps", "enable_vsync") if k in props)
        print(f"      帧率上限    {fps:<22} bst.instance.{name}.max_fps" + (f"（{extra}）" if extra else ""))
        print(f"      图形引擎    {_val(props, 'graphics_engine'):<22} bst.instance.{name}.graphics_engine")
        print(f"      图形渲染器  {_val(props, 'graphics_renderer'):<22} bst.instance.{name}.graphics_renderer")
        print(f"      CPU 核数    {_val(props, 'cpus'):<22} bst.instance.{name}.cpus")
        ram = _int_or_none(props, "ram")
        print(f"      内存        {(human_mib(ram) if ram else _val(props, 'ram')):<22} bst.instance.{name}.ram")

    print("")
    print("  键名对照（蓝叠自己的写法，不是本工具起的名字）：")
    print("      fb_width / fb_height    分辨率（像素），不是 display_width/display_height")
    print("      dpi                     DPI，1920×1080 默认 160")
    print("      max_fps                 帧率上限；enable_high_fps=1 才允许高帧，eco_mode_max_fps 是省电模式的上限")
    print("      graphics_engine         图形引擎（BS5 默认 aga；gl=OpenGL、dx=DirectX 是另外两档）")
    print("      graphics_renderer       图形渲染器（vlcn=Vulkan、gl=OpenGL、dx=DirectX）")
    print("      cpus / ram              分到实例的 CPU 核数 / 内存（MiB）")
    return 0


def print_restart_hint(install: Install, names: list[str], running: bool) -> None:
    print("")
    print("  ! 这些键蓝叠只在「启动实例」时读一次：写进 conf 不会让正在跑的实例变。")
    if running:
        print("    蓝叠现在开着：必须重启实例才生效；而且运行中的实例退出时有可能把旧值写回 conf，")
        print("    最稳的顺序是：先退出实例 → 再跑一次 apply → 再打开实例。")
    else:
        print("    蓝叠现在没开：下次打开实例就是新参数，不用额外做什么。")
    multi = install.multi
    player = install.player
    print("    重启实例（挑一个）：")
    print(f"      · 多开管理器：{multi if multi else 'HD-MultiInstanceManager.exe'} → 选中实例 → 右侧「⋮」→「重启」")
    for n in names:
        exe = f'"{player}"' if player else "HD-Player.exe"
        print(f'      · 命令行：先退出实例，再 {exe} --instance {n}')
    print("    项目里没有启动 / 停止实例的函数（ops/device/bluestacks.py 只做发现和触控），")
    print("    所以这里只给命令：本工具不启动、不重启、不关模拟器，也不开游戏。")


# ---------------------------------------------------------------- 三个子命令


def _check(name: str, value: int, lo: int, hi: int) -> int:
    if not (lo <= value <= hi):
        raise TuneError(f"{name}={value} 不在 {lo}..{hi} 里，没改。")
    return value


def do_apply(args: argparse.Namespace) -> int:
    width = _check("--width", args.width, *WIDTH_RANGE)
    height = _check("--height", args.height, *HEIGHT_RANGE)
    fps = _check("--fps", args.fps, *FPS_RANGE)
    dpi = _check("--dpi", args.dpi, *DPI_RANGE) if args.dpi is not None else None

    install = resolve_install(args.conf)
    conf = read_conf(install.conf)
    insts = scan_instances(conf)
    if not insts:
        raise TuneError(f"{conf.path} 里没有 bst.instance.<实例名>.* 这样的键，看着不像蓝叠的 conf。")
    if args.instance:
        if args.instance not in insts:
            raise TuneError(f"没有叫 {args.instance} 的实例。conf 里有：" + "、".join(sorted(insts)))
        names = [args.instance]
    else:
        names = sorted(insts)

    changes: dict[str, dict[str, str]] = {}
    for n in names:
        props = {"fb_width": str(width), "fb_height": str(height), "max_fps": str(fps)}
        if dpi is not None:
            props["dpi"] = str(dpi)
        changes[n] = props

    print(f"  conf：{conf.path}（编码 {conf.encoding}，{len(conf.lines)} 行）")
    print(f"  实例：{'、'.join(names)}" + ("（没给 --instance，conf 里所有实例都改）" if not args.instance and len(names) > 1 else ""))
    print("")
    new_conf, diffs = rewrite(conf, changes)
    if not diffs:
        print("  ✓ 这些键现在就是这些值，没有要改的，什么都没动（也没备份）。")
        return 0

    shown: dict[str, list[tuple[str, str, str]]] = {}
    for inst, prop, old, new in diffs:
        shown.setdefault(inst, []).append((prop, old, new))
    for inst in names:
        print(f"  {inst}：")
        for prop, old, new in shown.get(inst, []):
            print(f"    bst.instance.{inst}.{prop:<14} {old:>5} → {new}")

    if args.dry_run:
        print("")
        print("  （--dry-run：只打印，没写文件、没备份）")
        print_restart_hint(install, names, bool(running_players()))
        return 0

    bak = backup_path(conf.path)
    try:
        shutil.copy2(conf.path, bak)
    except OSError as e:
        raise TuneError(f"备份失败（{bak}）：{e}，没改文件。") from e

    how = write_conf(new_conf.path, new_conf.raw)
    back = conf.path.read_bytes()
    if back != new_conf.raw:
        raise TuneError(f"写完再读回来和预期不一样（{conf.path}）。备份在 {bak}，可以直接 revert。")

    print("")
    print(f"  备份：{bak}")
    print(f"  ✓ 写好了（{len(diffs)} 处，{how}）：{conf.path}")
    print(f"    sha256 {sha256(conf.raw)[:16]}… → {sha256(back)[:16]}…，其它 {len(conf.lines) - len(diffs)} 行原样没动")
    print_restart_hint(install, names, bool(running_players()))
    return 0


def backup_path(conf: Path) -> Path:
    """conf 旁边一个还没用过的备份名：bluestacks.conf.bak-YYYYmmdd-HHMMSS（同一秒里再备份就加 -2、-3）。"""
    base = conf.with_name(f"{conf.name}.bak-{time.strftime(BAK_STAMP)}")
    p, n = base, 1
    while p.exists():
        n += 1
        p = base.with_name(f"{base.name}-{n}")
    return p


def latest_backup(conf: Path) -> Path | None:
    """最近的备份（按名字里的时间戳排）。.revert-* 是恢复前留的现场，不算备份。"""
    cands = [p for p in conf.parent.glob(f"{conf.name}.bak-*") if p.is_file()]
    return max(cands, key=lambda p: p.name) if cands else None


def do_revert(args: argparse.Namespace) -> int:
    install = resolve_install(args.conf)
    conf_path = install.conf
    bak = latest_backup(conf_path)
    if bak is None:
        raise TuneError(f"{conf_path} 旁边没有 {conf_path.name}.bak-* 备份，没得恢复（先跑一次 apply 才会有备份）。")

    stamp = time.strftime(BAK_STAMP)
    safety = conf_path.with_name(f"{conf_path.name}.revert-{stamp}")
    try:
        shutil.copy2(conf_path, safety)
    except OSError as e:
        raise TuneError(f"恢复前留现场失败（{safety}）：{e}，没动文件。") from e

    conf = read_conf(conf_path)
    insts = scan_instances(conf)
    bak_conf = read_conf(bak)
    bak_insts = scan_instances(bak_conf)
    mt = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(bak.stat().st_mtime))
    print(f"  用这个备份：{bak}（{mt}，{len(bak_conf.raw)} 字节）")
    print(f"  恢复前的现场另存：{safety}")

    if args.instance:
        if args.instance not in insts and args.instance not in bak_insts:
            raise TuneError(f"没有叫 {args.instance} 的实例。现在 conf 里有：{'、'.join(sorted(insts)) or '（空）'}")
        props = {k: bak_insts.get(args.instance, {})[k] for k in APPLY_KEYS if k in bak_insts.get(args.instance, {})}
        if not props:
            raise TuneError(f"备份里没有 {args.instance} 的 {' / '.join(APPLY_KEYS)}，没法只恢复这一个实例。")
        new_conf, diffs = rewrite(conf, {args.instance: props})
        if not diffs:
            print(f"  ✓ {args.instance} 的 {len(props)} 个键现在和备份里一样，什么都没动。")
            return 0
        for inst, prop, old, new in diffs:
            print(f"    bst.instance.{inst}.{prop:<14} {old:>5} → {new}")
        how = write_conf(new_conf.path, new_conf.raw)
        back = conf_path.read_bytes()
        if back != new_conf.raw:
            raise TuneError(f"写完再读回来和预期不一样（{conf_path}）。现场在 {safety}。")
        print(f"  ✓ {args.instance} 恢复好了（{len(diffs)} 处，{how}），其它实例没动。")
        print(f"    sha256 {sha256(conf.raw)[:16]}… → {sha256(back)[:16]}…")
        print_restart_hint(install, [args.instance], bool(running_players()))
        return 0

    how = write_conf(conf_path, bak_conf.raw)
    back = conf_path.read_bytes()
    if back != bak_conf.raw:
        raise TuneError(f"恢复后和备份对不上（{conf_path}）。现场在 {safety}。")
    print(f"  ✓ 整个文件恢复好了（{how}）：{conf_path}")
    print(f"    文件 sha256 {sha256(back)}")
    print(f"    备份 sha256 {sha256(bak_conf.raw)}  ← 两个一样才对")
    print_restart_hint(install, sorted(bak_insts), bool(running_players()))
    return 0


# ---------------------------------------------------------------- 窗口 1:1


def _measured_grab_ms(rep: int = 12) -> float | None:
    """量一下现在这条路截图要多久（毫秒）；量不出来返回 None。"""
    try:
        from longniang_pcr.ops.device.device import Device
        dev = Device.open(None)
        dev.screenshot()
        t0 = time.time()
        for _ in range(rep):
            dev.screenshot()
        return (time.time() - t0) / rep * 1000
    except Exception:  # noqa: BLE001
        return None


def do_window(args: argparse.Namespace) -> int:
    """把正在运行的那个蓝叠窗口的「画面区」调成和帧缓冲一样大（1:1）。

    为什么要 1:1：蓝叠默认把 1280×720 的帧铺满整个窗口（本机是 2456×1382），每帧都要 GPU 放大一遍，
    抓屏时还得把 5.9M 像素缩回 1280×720。窗口本身就是 1280×720 时：GPU 不用放大、PrintWindow 抓回来
    就是原尺寸（实测 52.8 ms/帧 → 17.6 ms/帧）。
    """
    import ctypes
    from ctypes import wintypes as wt

    from longniang_pcr.ops.device import bluestacks as BS, win32

    u32 = ctypes.WinDLL("user32", use_last_error=True)
    u32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    u32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    u32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))       # 几何按物理像素算，见 bluestacks._dpi_pixels

    rh, th = BS.find_render_window(16 / 9)
    if not rh:
        raise TuneError("没找到正在运行的蓝叠窗口（HD-Player）。先把实例打开。")
    before_c = win32.client_area(rh)
    before_t = win32.window_rect(th)
    print(f"  现在：画面区 {before_c[2]}×{before_c[3]}，窗口 {before_t[2] - before_t[0]}×{before_t[3] - before_t[1]}"
          f"（位置 {before_t[0]},{before_t[1]}）")

    if args.restore:
        w, h = before_c[2] if args.width <= 0 else args.width, before_c[3] if args.height <= 0 else args.height
    inst = None
    try:
        install, _ = BS.find_installs()
        inst = install[0] if install else None
    except Exception:  # noqa: BLE001
        inst = None
    w = args.width
    h = args.height
    if w <= 0 or h <= 0:
        conf = BS.parse_conf(inst.conf) if inst else {}
        sizes = [(v.get("fb_width"), v.get("fb_height")) for v in (conf.get("instances") or {}).values()]
        valid = [(a, b) for a, b in sizes if isinstance(a, int) and isinstance(b, int) and a > 0 and b > 0]
        if not valid:
            raise TuneError("没读到 conf 里的分辨率，用 --width / --height 明确指定。")
        w, h = valid[0]
    print(f"  目标：画面区 {w}×{h}（帧缓冲 1:1）")

    frame_w = (before_t[2] - before_t[0]) - before_c[2]
    frame_h = (before_t[3] - before_t[1]) - before_c[3]
    if not u32.SetWindowPos(th, 0, max(before_t[0], 0), max(before_t[1], 0), w + frame_w, h + frame_h,
                            0x0004 | 0x0010):                       # SWP_NOZORDER | SWP_NOACTIVATE
        raise TuneError("SetWindowPos 失败。")
    time.sleep(0.8)
    now = win32.client_area(rh)
    print(f"  改完：画面区 {now[2]}×{now[3]}")
    ms = _measured_grab_ms()
    if ms:
        print(f"  截图耗时：{ms:.1f} ms/帧")
    if not args.keep:
        print("  （窗口大小只是显示尺寸，不影响游戏分辨率；下次打开蓝叠会回到它自己记住的大小）")
    return 0


# ---------------------------------------------------------------- 入口


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="bluestacks_tune.py",
        description="看 / 改蓝叠 5 实例的分辨率、DPI、帧率（改 bluestacks.conf，改完要重启实例才生效）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="例：python tools/bluestacks_tune.py status\n"
               "    python tools/bluestacks_tune.py apply --width 1280 --height 720 --fps 30 --dry-run\n"
               "    python tools/bluestacks_tune.py revert",
    )
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("status", help="打印每个实例现在的分辨率 / DPI / 帧率 / 渲染器 / CPU 核数")
    s.add_argument("--conf", help="指定 bluestacks.conf（默认按 ops/device/bluestacks.py 的发现逻辑找）")
    s.set_defaults(func=print_status_wrapper)

    a = sub.add_parser("apply", help="改分辨率 / DPI / 帧率（先备份，逐行改，只动这几个键）")
    a.add_argument("--width", type=int, required=True, help=f"宽，{WIDTH_RANGE[0]}..{WIDTH_RANGE[1]}，如 1280")
    a.add_argument("--height", type=int, required=True, help=f"高，{HEIGHT_RANGE[0]}..{HEIGHT_RANGE[1]}，如 720")
    a.add_argument("--fps", type=int, required=True, help=f"帧率上限，{FPS_RANGE[0]}..{FPS_RANGE[1]}，如 30")
    a.add_argument("--dpi", type=int, help=f"顺便改 DPI（{DPI_RANGE[0]}..{DPI_RANGE[1]}），不给就不动")
    a.add_argument("--instance", help="只改这个实例；不给就改 conf 里所有实例")
    a.add_argument("--dry-run", action="store_true", help="只打印「旧值 → 新值」，不写文件、不备份")
    a.add_argument("--conf", help="指定 bluestacks.conf（默认按 ops/device/bluestacks.py 的发现逻辑找）")
    a.set_defaults(func=do_apply)

    w = sub.add_parser("window", help="把运行中的蓝叠窗口画面区调成帧缓冲大小（1:1，抓屏快 3 倍）")
    w.add_argument("--width", type=int, default=0, help="画面区宽，不给就用 conf 里的分辨率（如 1280）")
    w.add_argument("--height", type=int, default=0, help="画面区高，不给就用 conf 里的分辨率（如 720）")
    w.add_argument("--restore", action="store_true", help="占位：只为兼容，没实际作用")
    w.add_argument("--keep", action="store_true", help="不打印那句「只是显示尺寸」的说明")
    w.set_defaults(func=do_window)

    r = sub.add_parser("revert", help="从最近的备份恢复（给 --instance 就只恢复那个实例的几个键）")
    r.add_argument("--instance", help="只恢复这个实例的分辨率 / DPI / 帧率，别的实例不动")
    r.add_argument("--conf", help="指定 bluestacks.conf（默认按 ops/device/bluestacks.py 的发现逻辑找）")
    r.set_defaults(func=do_revert)
    return p


def print_status_wrapper(args: argparse.Namespace) -> int:
    return print_status(resolve_install(args.conf))


def main(argv: list[str] | None = None) -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "cmd", None):
        parser.print_help()
        return 1
    try:
        return int(args.func(args))
    except TuneError as e:
        print(f"  × {e}")
        return 2
    except KeyboardInterrupt:
        print("  × 中途停下了，文件没动。")
        return 130


if __name__ == "__main__":
    sys.exit(main())
