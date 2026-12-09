<p align="center"><img src="assets/icon-512.png" width="160" alt="黎明界自动工具"></p>

# 黎明界自动工具

公主连结国服「黎明界迷宫」的本地自动化工具：读屏幕、发触摸、调用本地战斗模拟程序计算队伍与三选一，不碰游戏客户端、内存、封包或服务器接口。

## 支持环境

Windows 10/11 64 位、Python 3.12。建议分辨率 1280×720、帧率上限 60；蓝叠 5 可用 `python tools/bluestacks_tune.py apply --width 1280 --height 720 --fps 60` 一键修改（改前自动备份）。

| 设备 / 模拟器 | 方式 | 验证状态 |
| --- | --- | --- |
| 蓝叠 5 | 窗口截图 + evdev 触控 + ADB 兜底 | 作者长期实测 |
| MuMu | 保留原有适配代码 | 作者无该环境，未复测 |
| 其它 ADB 设备 | 通用 ADB 后端（能跑但明显更慢） | 未验证 |

## 需要什么

- Python 3.12 与依赖：`numpy`、`opencv-python`、`psutil`、`onnxruntime`、`rapidocr`
- 战斗模拟程序 PCRCalculator（约一百余 MB，MZQ Noncommercial License 1.0，非商业）：首次运行会提示下载，也可把官方 win-x64 包放进「导入」文件夹本地导入。不修改、不随仓库分发，只通过本机 HTTP `18200` 端口调用。

## 安装

```bat
git clone https://github.com/moriruruka/pcrdawnrealm-auto.git
cd pcrdawnrealm-auto
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## 首次使用三件事

1. 安装战斗模拟程序（按首次运行提示下载，或本地导入官方包）。
2. 游戏停在角色列表页，用「扫描角色和练度」把练度写入 `data/account.json`（约半小时，可中断续扫）。
3. 游戏内把黎明界迷宫的「角色加入动画」设为不播放。

## 运行

**双击 exe（推荐给不装 Python 的人）**：到 [Releases](https://github.com/moriruruka/pcrdawnrealm-auto/releases) 下载 `pcrdawnrealm-auto-1.10.1-windows-x64-portable.zip`（约 126 MB），解压后双击里面的 `黎明界.exe`。包内自带 Python 3.12 与全部依赖，不用另装环境。

**从源码跑**：装好依赖后双击仓库根目录的 `启动界面.cmd`，或者手动执行下面这条（图形界面，推荐）：

图形界面（用 `python tools\gui.py`，不要用 `python -m tools.gui`）：

```bat
python tools\gui.py
```

命令行（没有通行证也能打完五个区域，只是结算拿不到奖励）：

```bat
python tools\maze.py --queue "刷分:1" --spend
```

## 常用参数

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--queue "公会:局数"` | `刷分:1` | 执行队列与局数 |
| `--spend` / `--no_ticket_stop` | — | 打掉最终首领并结算 / 没有通行证就不打 |
| `--settle N` | `48000` | 分数线，没到就撤退重开 |
| `--resume` | — | 接手进行中的一局 |
| `--objective` | `speed` | 策略目标：`speed`、`legacy`、`robust` |
| `--perf` | `高` | 性能档位：`低`、`中`、`高` |
| `--think 秒` / `--boss_think 秒` | `5` / `30` | 普通战 / 首领战的思考时长 |
| 其它开关 | — | `--fast_clicks`、`--rush`、`--keep_team`、`--high_star`、`--marks1`、`--shop2`、`--boss3`、`--ex4`、`--recover` |

## 日志与排查

- 每局日志在 `logs/laps/<时间戳>_<序号>_<公会>/`（`log.txt`、`events.jsonl`、`battles.jsonl` 与逐步截图）；界面有「导出排查包」。
- 模拟程序与缓存位于 `%LOCALAPPDATA%\xinlongniang-pcr`；仓库内 `data/account*.json`、`data/learned`、`logs` 不入库。
- 模拟程序无响应时，确认 PCRCalculator 已装好、本机 `18200` 端口可用。
- 识别或点击异常时，核对分辨率 1280×720、帧率上限 60，以及是否已关闭「角色加入动画」。

## 自测建议

1. **能不能截到图**：画面清晰不黑屏，分辨率 1280×720。
2. **点击落点对不对**：触控落点和按钮实际位置一致。
3. **模拟程序能不能算**：单次编队或三选一判断能在设定时限内出结果。
4. **整局能不能走完**：从开局到撤退或结算完整跑通一遍。

## 致谢

- [bwxnQAQ/xinlongniang-pcr](https://github.com/bwxnQAQ/xinlongniang-pcr)：上游项目（起点）
- [cc004/PCRCalculator](https://github.com/cc004/PCRCalculator)：战斗模拟
- [Flysky701/LimingjieDesktop](https://github.com/Flysky701/LimingjieDesktop)：分层思路参考

## 许可

新增与修改部分采用 MIT 许可，第三方许可见 [NOTICE.md](NOTICE.md)。

自动化操作可能违反游戏用户协议，风险自负。