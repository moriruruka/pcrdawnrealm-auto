<p align="center"><img src="assets/logo_256.png" width="200" alt="黎明界 · 自动工具"></p>

<h1 align="center">黎明界 · 自动工具</h1>

<p align="center">公主连结国服「黎明界迷宫」自动挂机客户端 · 自定义分支（蓝叠主力 / 通用 ADB 兜底）</p>

<p align="center">
  <img alt="platform" src="https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078D4">
  <img alt="python" src="https://img.shields.io/badge/python-3.12-3776AB">
  <img alt="license" src="https://img.shields.io/badge/license-MIT-green">
</p>

## 先说结论：能不能用

| 环境 | 截图 | 触摸 | 状态 |
| --- | --- | --- | --- |
| **蓝叠 5**（Pie64 等安卓实例） | PrintWindow 窗口截图，失败退 ADB | evdev 直接写内核输入 | **主力，作者长期实测** |
| **MuMu 模拟器** | MuMu 接口 | MuMu IPC | 代码保留，作者没有 MuMu，未复测 |
| 雷电 / 夜神 / 逍遥 / 真机（任何 adb 连得上的设备） | adb exec-out screencap | adb shell input motionevent（老系统退 input swipe） | 通用后端，**明显更慢**；作者未验证 |

分辨率：1280×720 与 1920×1080 都能跑（版面坐标按 1280×720 写，运行期按实际宽度缩放）。蓝叠建议 **1280×720 + 60fps**，理由在下面「CPU 花在哪」。

> **本仓库只提供源码，不做兼容性承诺。** 作者只在蓝叠 5 上长期跑过，其余环境请自行验证——四步自测清单（约 20 分钟）在 [docs/manual.md](docs/manual.md) 第 10 节。

> 只做三件事：**读屏幕、发触摸、调本地模拟程序**。不碰游戏客户端、内存、封包、服务器接口，也不进抽卡 / 付费 / 实名页面——见到这类画面就停下等人。

## 一局的流程长什么样

`~~~text
窗口截图（预取 / 卡死自愈 / ADB 兜底）
  ↓
页面识别：模板匹配 templates.npz 定页面 + RapidOCR 读数字
  ↓
状态机 maze/：出发 → 地图 → 编队 → 战斗 → 遗物 / 事件 / 商店 → 结算
  ↓ 任何「选哪个更好」的问题
判断层 judge/：候选池 → 高斯过程粗排 → 分批真模拟 → 逐次减半 → 种子复验
  ↓
PCRCalculator（本地 HTTP，18200 端口，结果按请求指纹落 sqlite）
  ↓
拟人化点击：反应时间抖动、按压时长、落点散布，点完立刻复核页面变了没
~~~

判断层不放任何手调的「谁强谁弱」表。每一支候选队伍、每一个三选一，都是拿**你自己的练度**在本地模拟器里真跑一遍再比。练度越准（扫描得对、专武与 EX 没漏），结论越准。

## CPU 花在哪：一次实测把锅分清楚

最难的不是「算得准」，是「算得准还不把机器烤了」。这个分支最先做的其实是取证：

| 事实 | 实测值 | 结论 |
| --- | --- | --- |
| 模拟程序稳态吞吐 | **219.7 场/秒**，96 场 10.1 核·秒，折合 **0.05 核·秒/场** | 单场很便宜，贵在「一场打几百次」 |
| 单次决策的模拟场数 | 100~450 场（选人 108 / 216 / 360，印记 132 / 416，遗物 358） | 正常 |
| 最坏单题 | **2304 场 / 12.76 秒**（限时 3 秒） | **跑飞了**：超时判据没兜住，白烧十几核·秒 |
| 蓝叠渲染 | 1080p + max_fps=240 时长期吃满 | 大头在这里，不在判断层 |
| 截图 + 模板匹配 | 点击后的空等里本来可以提前抓帧 | 187ms/眼 → **13ms/眼** |

对应的四刀，全部落在代码里：

1. **单题硬上限**：模拟场数与墙钟双闸，超了直接收；后台预计算让路（前台信号量），不再和当场答题抢模拟程序。
2. **逐次减半**：24 队 × 2 种子取前 6，前 3 补到 5 种子复验，约 78 场/题顶住质量红线。
3. **速率闸门**：PCRCalculator 关进 Job Object，后台最多占整机 30%（16 线程 ≈ 4.8 线程），当场答题放开到 100%。用的是 JOBOBJECT_CPU_RATE_CONTROL_INFORMATION 的 **8 字节**形态——写 12 / 16 字节 Windows 会回 ERROR_BAD_LENGTH 且静默不生效，坑记在 ops/perf.py 注释里。
4. **降渲染开销**：`tools/bluestacks_tune.py apply --width 1280 --height 720 --fps 60` 直接改 bluestacks.conf（改前备份、逐行比对、写后回读 + sha256 双证）。**故意不压到 30fps**：这游戏战斗逻辑跟渲染帧走，压到 30 等于把整局时间翻倍。

性能档位（`--perf 低|中|高`，默认高）只动模拟程序的亲和性与优先级，不动游戏画面。

## 这一个分支相对上游改了什么

| 方向 | 做法 | 结果 |
| --- | --- | --- |
| 模拟器 | 新增蓝叠后端（窗口截图 / evdev / ADB 兜底），再往下加了一层通用 ADB 后端 | 换机器不用改代码 |
| 编队目标 | objective=speed：胜率不降的前提下挑**用时最短**的队（迷宫金币按剩余秒数给） | 同一关 43.3s → **25.1s**，换独立种子复验 44.2s → 28.9s |
| 首领战 | 5 个种子全胜就一队即停，打不死才升级接力 | 少编 2 队，少点十几下 |
| 编队点击 | 认出成员栏，只换差的几个人，不整队重编 | 14 队场景 11 下/场 → **7.5 下/场** |
| 通行证 | 首页读数 / 公会确认页红字 / 「返回（有报酬）」置灰，三处命中就停 | 0 票时段不白烧 |
| 截图 | 点击前的空等里预取下一帧；窗口截图卡住就切 ADB，30 秒后试回 | 187ms → 13ms/眼 |
| 稳定性 | 首领战页签死循环、成员栏 1~4 人误开打、battle stuck 毒丸隔离 | 不再整批重发白等 3 分钟 |

一次完整的难度 5 实测（本机 8 核 16 线程 + 蓝叠，0 张通行证）：**27 分钟**跑完 31 格（普通 6 + 极难 6 + 首领 2），436 下点击，估分 49,400，编队判断 9 场全部在时限内（普通 ≤3.8s / 极难 ≤3.6s / 首领 ≤17.5s）。

> 0 张通行证照样能出发、能打完五个区域，只是结算拿不到奖励（游戏自己在公会确认页写「由于未持有迷宫通行证，无法获得报酬」）。

## 装

需要 64 位 Windows 10 / 11、Python **3.12**、一个开着 ADB 调试的模拟器实例、以及进过「冒险 → 黎明界迷宫」的国服账号。

`~~~powershell
git clone https://github.com/moriruruka/pcrdawnrealm-auto.git
cd pcrdawnrealm-auto
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe tools\gui.py
~~~

依赖只有五个：numpy、opencv-python、psutil、onnxruntime、rapidocr。入口脚本自己会插 sys.path，所以**用 `python tools\gui.py`，不要用 `-m tools.gui`**（tools/ 没有 __init__.py）。操作细节、选项含义、自测清单都在 [docs/manual.md](docs/manual.md)。

首次运行要办三件事：

1. **装战斗模拟程序**：「模拟程序」一栏会说明来源、体积（约一百余 MB）与 MZQ 非商业许可，同意后自动下载、试算一场确认可用。GitHub 连不上就把官方 `win-x64.zip` 放进 `导入` 文件夹点「本地导入」。
2. **扫描角色与练度**：游戏停在角色列表页，工具把等级 / 品级 / 星级 / 好感 / 专武 / EX 读进 `data/account.json`（三百余名，约半小时，可中断续扫）。**这是你的账号数据，别提交。**
3. **游戏内设置**：黎明界迷宫「角色加入动画」设为不播放，能省掉一大段等待。

## 用

界面左侧六栏：运行 / 选项 / 练度 / 模拟程序 / 记录 / 日志。「运行」里排公会与局数 → 点开始；跑到一半想接手就点停，工具会在下一次安全落点退出。

命令行适合排程或远程：

`~~~powershell
# 打一局：五个区域全跑、打掉最终首领并结算，判断放快一点
.venv\Scripts\python.exe tools\maze.py --queue "刷分:1" --spend --settle 48000 --think 3 --boss_think 20 --fast_clicks

# 接手游戏里正在进行的一局
.venv\Scripts\python.exe tools\maze.py --resume --queue "刷分:1"
~~~

### 参数速查

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--queue 公会:局数` | `刷分:1` | 逗号分隔多组；刷分 = 由工具挑分最高的公会 |
| `--spend` | 关 | 打掉最终首领并结算；不勾则到首领前停下交给你 |
| `--settle N` | 48000 | 分数线；没到就撤退重开（不耗票），0 = 不限 |
| `--resume` | 关 | 接手进行中的一局 |
| `--no_ticket_stop` | 关 | 没有通行证就不打，直接退出 |
| `--objective speed / legacy / robust` | `speed` | 求快 / 旧口径 / 防翻车 |
| `--perf 低 / 中 / 高` | `高` | 模拟程序可用算力（亲和性 + 优先级 + 速率闸门） |
| `--think 秒` / `--boss_think 秒` | 5 / 30 | 普通题 / 首领题的时间预算（2~120、5~600） |
| `--fast_clicks` | 关 | 只把点击前停顿减半，约省 30 秒/局 |
| `--rush` | 关 | 连稳定判据一起压；画面跟不上别开 |
| `--keep_team` | 关 | 普通战不换队：快，分数略低 |
| `--equip` / `--high_star` | 关 | 编完队自动装特别装备 / 遗物只挑最高星 |
| `--marks1 --shop2 --boss3 --ex4` | 关 | 四个重开条件：双印记 / 避店打极难 / 首领一队过 / 双极难 |
| `--recover` | 关 | 换日或掉线后自己走回迷宫 |

改默认值去 `config/settings.json`：`sim.port`（默认 18200）、`judge.seconds`、`limits.poll` / `limits.settle`、`human.*`、`logs.keep_laps`。

## 卡住了看哪里

- **每局日志**：`logs/laps/<时间戳>_<序号>_<公会>/`，里面有 log.txt、events.jsonl、battles.jsonl，以及每一步的截图。同一个画面连点 3 次没变，工具会自己停并写出它以为的页面。
- **排查包**：界面「导出排查包」会把日志、截图、环境信息压成一个 zip。
- **CPU 归因**：`tools/cpu_trace.py --seconds 120` 按进程采样 CPU（含模拟程序），输出 CSV。
- **蓝叠调参**：`tools/bluestacks_tune.py status` 看当前分辨率 / DPI / 帧率上限；`apply` 改、`revert` 回滚，都是改前备份 + 写后回读校验。
- **窗口截图一直是旧图**：蓝叠渲染表面偶尔卡住，工具会切 ADB 抓屏继续跑（每眼从 33ms 变成一两百毫秒，慢但正确），30 秒后试回。
- **杀软删了模拟程序**：PCRCalculatorServer.exe 是第三方程序，容易被误报，加信任区。
- **rapidocr 报「依赖冲突 (Shapely)」**：多半是下载失败不是真冲突，换镜像重装。

## 仓库里有什么

`~~~text
longniang_pcr/
  account/   练度读取、存储、扫描后的整理
  judge/     判断层：搜索（onet/search）、首领（boss）、先验（prior）、高斯过程（gp）
  maze/      迷宫状态机：出发、地图、编队、战斗、遗物、事件、商店、结算
  ops/       截图与触摸后端（device/）、视觉识别（vision/）、OCR、拟人化、性能闸门
  sim/       模拟程序管理、请求构造、结果缓存、下载进度监听
  ui/        控制台与通知
tools/       GUI、扫描、环境准备、更新、排查包、蓝叠调参、CPU 采样、图标导出
assets/      页面模板与图标
config/      设置
data/        游戏事实数据与先验权重
docs/        使用手册、来源与许可
~~~

| 路径 | 内容 | 进仓库 |
| --- | --- | --- |
| `data/train/v3/先验.json` | 判断层先验（角色单人分、开局偏好），只决定先试谁 | ✅ 缺了判断明显变慢 |
| `data/train/v3/单人分_*/训练数据.json` | 先验的样本，便于复现 | ✅ |
| `data/enemies.json` / `events.json` / `faces.json` | 敌人名、事件、头像索引 | ✅ |
| `assets/pages/*.npz` | 页面 / 按钮模板图 | ✅ |
| `assets/logo_256.png` / `assets/app.ico` | 程序图标（沿用窗口一直在用的那张）与 ico 导出，`tools/make_icon.py` 可重新生成 | ✅ |
| `data/gamedata/*.json` | 国服主库快照 | ❌ 首次运行从模拟程序数据库自动生成 |
| `data/account*.json`、`data/learned/`、`logs/`、`排查包/` | **你的账号与练度**、扫描结果、运行记录 | ❌ 已在 .gitignore |

## 已知边界

- 只做国服、只做黎明界迷宫（难度可调，作者长期实测难度 5）。
- 通用 ADB 后端每次触摸是一次 adb shell 往返，比蓝叠 evdev（~1ms）与 MuMu IPC 慢一到两个数量级，只适合「能跑就行」；主力还是两个专用后端。
- 战斗等待占整局 22%~30%，由游戏 30fps 上限与 UB 演出决定，工具侧压不动。
- 判断质量取决于扫描到的练度：技能没升满、装备与同品级标准配置不同的角色，模拟结果会偏乐观。
- 720p 版面是按 1280×720 参数化缩放出来的，若某台实例的 UI 不是等比缩放，需要实测校准模板。
- 更新通道 `tools/update.py` 指向本仓库 Releases；没有新 tag 时不会替换任何文件。

## 致谢

- [bwxnQAQ/xinlongniang-pcr](https://github.com/bwxnQAQ/xinlongniang-pcr)：起点。页面识别、迷宫状态机、模拟程序管理与 GUI 的骨架来自这里，改造基线是 V1.09。
- [cc004/PCRCalculator](https://github.com/cc004/PCRCalculator)：战斗模拟核心。只通过本地 HTTP 调用，不修改、不分发。
- [Flysky701/LimingjieDesktop](https://github.com/Flysky701/LimingjieDesktop)：分层思路的参考——模型负责粗排、真模拟负责终审，本分支的高斯过程 + 逐次减半就是这个结构的手工版。
- 在群里贴日志、帮忙复现的玩家。

## 许可

新增与修改部分以 [MIT](LICENSE) 发布；上游代码版权归原作者（该仓库未声明许可证），第三方许可与来源逐条列在 [NOTICE.md](NOTICE.md)。PCRCalculator 是 **MZQ Noncommercial License 1.0**，不随本仓库分发，因此本项目整体不得用于商业用途。自动化操作可能违反游戏用户协议，风险自负。
