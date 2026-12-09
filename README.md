<p align="center"><img src="assets/logo_256.png" width="220" alt="黎明界自动工具"></p>

<h1 align="center">黎明界自动工具</h1>

<p align="center">公主连结（国服）「黎明界迷宫」全自动挂机工具 · 蓝叠 / MuMu 双端适配分支</p>

<p align="center">
  <img alt="platform" src="https://img.shields.io/badge/platform-Windows%2010%20%2F%2011-0078D4">
  <img alt="python" src="https://img.shields.io/badge/python-3.12-3776AB">
  <img alt="license" src="https://img.shields.io/badge/license-MIT-green">
  <img alt="emulator" src="https://img.shields.io/badge/emulator-BlueStacks%205%20%7C%20MuMu-6C5CE7">
</p>

---

## 这是什么

把「黎明界迷宫」的重复劳动交给机器：识别屏幕截图 → 判断现在是什么页面 → 决定点哪里 → 发出触摸。走图、编队、战斗、选角色、选遗物、买商店，一轮难度 5 的完整流程不需要人看着。

每一场战斗派哪五个人、每道三选一选哪个，都不是拍脑袋的规则表，而是交给本地运行的 [PCRCalculator](https://github.com/cc004/PCRCalculator) 战斗模拟程序，按**你自己的角色与练度**真算一遍再决定。

本仓库是 [bwxnQAQ/xinlongniang-pcr](https://github.com/bwxnQAQ/xinlongniang-pcr)（V1.09）的改造分支：在原项目「只支持 MuMu、判断层偏保守」的基础上，补齐了蓝叠适配、编队竞速、无人值守相关的能力，并把判断层的搜索与调度重写了一遍。

> **只用截图和触摸**：不修改游戏客户端、不读写游戏内存、不抓包、不直接调用游戏服务器接口，也不碰抽卡 / 宝石 / 付费商店。遇到验证码、实名、支付类画面一律停下交给人。

## 相对上游做了什么

| 方向 | 上游 V1.09 | 本分支 |
| --- | --- | --- |
| 模拟器 | 仅 MuMu（1920×1080） | 新增**蓝叠 5** 后端：窗口截图 + evdev 触控 + ADB 兜底；1280×720 同样可用（版面坐标按 1280×720 参数化缩放），实测更省 CPU |
| 编队目标 | 只看胜率，时间只作次要参考 | 新增 **`objective=speed`（竞速）**：胜率不变的前提下选**用时最短**的队——迷宫金币随剩余秒数增长，快就是多赚。离线对照：同一关 43.3s → **25.1s**，独立种子复验 44.2s → 28.9s |
| 首领战 | 固定配 3 队接力 | **一队即停**：5 个种子全胜就只编 1 队、按用时竞速；打不死才升级为接力（保险队只在重打时配） |
| 编队点击 | 每次整队重编 | **差异编辑**：认出成员栏，只换掉差的那几个人（14 队场景 `dlg_team` 从 11 下/场降到 **7.5 下/场**） |
| 通行证 | 无票照打、无提示 | 新增**无通行证不打并停止**：首页读数 / 公会确认页红字 / 地图右下角「返回（有报酬）」置灰，三处任一命中就退出来，不白烧一局 |
| 截图 | 单一后端 | **预取 + 卡死自愈**：点击后的等待窗口里提前抓下一帧（实测 187ms → **13ms**/眼）；窗口截图卡死时自动切 ADB 抓屏并在 30 秒后尝试切回 |
| 判断层 | 爬山 + 单种子 | 高斯过程候选排序、逐次减半收敛、多种子复验、`battle stuck` 毒丸隔离（模拟程序卡死某一场时不再整批重发、白等 3 分钟） |
| 资源占用 | 无闸门 | Job Object 速率闸门 + 亲和性 + 进程优先级；OpenBLAS 固定单线程（小矩阵多线程实测慢 500 倍） |
| 稳定性 | — | 首领战队伍页签死循环、成员栏 1~4 人误开打、"战斗开始"连点等一批真机 bug 的修复与护拦 |

## 实测数据（单机，难度 5，0 张通行证）

| 指标 | 数值 |
| --- | --- |
| 整局墙钟 | **27 分钟**（31 格，普通 6 + 极难 6 + 首领 2） |
| 点击次数 | 436 下（按住中位 73ms，无抬手过晚） |
| 估算分数 | 49,400（角色 51 / 遗物 22） |
| 编队判断 | 9 场快速判断全部在时限内：普通 ≤3.8s、极难 ≤3.6s、首领 ≤17.5s |
| 登录判断卡顿 | 0 次（修复前出现过 191 秒的单次卡顿） |

> 0 张通行证也能出发、能打完五个区域，只是结算拿不到奖励（游戏自己在公会确认页写着「由于未持有迷宫通行证，无法获得报酬」）。

## 工作原理

```
蓝叠 / MuMu 窗口
      │  截图（窗口截图 → 预取 → 失败时 ADB）
      ▼
页面识别（模板匹配 templates.npz + RapidOCR 读字）
      │  page = map / dlg_team / battle / relic_pick / ...
      ▼
页面状态机（maze/*.py：出发、走图、编队、战斗、商店、结算）
      │  需要决策时 →
      ▼
判断层（judge/*.py）
      │  候选池 → 高斯过程粗排 → 分批真模拟 → 逐次减半 → 种子复验
      ▼
PCRCalculator 模拟程序（本地 HTTP，批量请求，结果落 sqlite 缓存）
      │  选出的队伍 / 选项
      ▼
拟人化点击（human.py：反应时间抖动、按压时长、落点散布）
```

三句话版本：

1. **看**：模板匹配认页面，OCR 只负责读文字（金币、遗物名、按钮文案）。
2. **算**：任何需要「哪支队伍更好」的地方，都真发给战斗模拟器跑，缓存按请求指纹去重。
3. **点**：拿到页面 + 目标后，按人类节奏点下去，并在点完立刻复核页面有没有变。

## 环境要求

- 64 位 Windows 10 / 11
- 模拟器（二选一）：
  - **蓝叠 5**：Android 实例（如 `Pie64`），分辨率 1280×720 或 1920×1080，开启「Android 调试(ADB)」，端口默认 `5555`
  - **MuMu 模拟器**：1920×1080，开启 ADB 调试
- 游戏：公主连结国服，已进入过「冒险 → 黎明界迷宫」
- 磁盘：程序本体约 6 MB；PCRCalculator 模拟程序及其下载的战斗资源另需 1 GB 以上

依赖（`requirements.txt`）：`numpy`、`opencv-python`、`psutil`、`onnxruntime`、`rapidocr`。

## 快速开始

```powershell
# 1) 取代码
git clone https://github.com/moriruruka/pcr-dawnrealm-autotool.git
cd pcr-dawnrealm-autotool

# 2) 建虚拟环境并装依赖
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 3) 图形界面（推荐）
.\.venv\Scripts\python.exe tools\gui.py
```

首次运行要点：

1. 主界面的「模拟程序」一栏会让你下载 PCRCalculator 的模拟程序（约一百余 MB，MZQ 非商业许可），同意后自动下载、试算一场确认可用。无法访问 GitHub 时可把官方 `win-x64.zip` 放进 `导入` 文件夹再点「本地导入」。
2. 「扫描角色和练度」：把游戏停在角色列表页，工具会把等级、品级、好感、星级、专有装备等读进 `data/account.json`（三百余名角色约半小时，可中断续扫）。**这份文件是你的账号数据，不要提交到仓库。**
3. 游戏内把黎明界迷宫的「角色加入动画」设成「不播放」，可以省掉大量等待。
4. 回到主界面「黎明界迷宫」一栏，设好公会与局数，点「开始」。

命令行也能跑（适合排程 / 远程）：

```powershell
# 打一局：跑满五个区域、打掉最终首领并结算
python tools\maze.py --spend --settle 48000 --queue '刷分:1' --perf 中 --think 3 --boss_think 20 --fast_clicks --recover

# 接手进行中的一局
python -m tools.maze --resume ...
```

## 选项

命令行参数与界面选项一一对应（`--help` 可看全量）。

| 选项 | 默认 | 说明 |
| --- | --- | --- |
| `--queue 公会:局数` | `刷分:1` | 每行一个公会；`刷分` 表示由工具挑分最高的公会 |
| `--spend` | 关 | 打掉最终首领并结算；不勾则走到首领前停下交给你 |
| `--settle N` | 48000 | 到多少分才结算；没到分数线就撤退重开（不耗票），0 = 不限 |
| `--resume` | 关 | 接手游戏里进行中的一局 |
| `--no_ticket_stop` | 关 | 无通行证就不打、直接退出（推荐 0 票时段打开） |
| `--objective speed\|legacy\|robust` | `speed` | 编队目标：求快（金币）、求稳、旧口径 |
| `--perf 高\|中\|低` | 中 | 模拟程序可用 CPU 档位（亲和性 + 优先级 + 速率闸门） |
| `--think 秒` / `--boss_think 秒` | 5 / 30 | 普通判断 / 首领判断的时间预算 |
| `--fast_clicks` | 关 | 只把点击前的停顿减半（换约 30 秒/局） |
| `--rush` | 关 | 连同稳定判据一起压（画面跟不上时别开） |
| `--keep_team` | 关 | 普通战不换队：快，但分数略低 |
| `--equip` | 关 | 编完队自动装备特别装备 |
| `--high_star` | 关 | 遗物奖励只选高星 |
| `--marks1` `--shop2` `--boss3` `--ex4` | 关 | 四个重开条件（双印记 / 避店打极难 / 首领一队过 / 双极难） |
| `--recover` | 关 | 换日或掉线后自动走回迷宫继续 |

关键配置在 `config/settings.json`：`sim.port`（模拟程序端口，默认 18200）、`judge.seconds`（各类判断时限）、`limits.poll / settle`（页面轮询与稳定判据）、`human.*`（拟人化参数）、`logs.keep_laps`（保留多少局的日志与截图）。

## 数据与模型

| 路径 | 内容 | 进仓库吗 |
| --- | --- | --- |
| `data/train/v3/先验.json` | 判断层的先验权重（角色单人分、开局偏好） | ✅ 保留，缺了判断质量会明显下降 |
| `data/train/v3/单人分_*\训练数据.json` | 先验的训练样本 | ✅ 保留以便复现 |
| `data/enemies.json` `data/events.json` `data/faces.json` | 敌人名、事件、头像索引（事实数据） | ✅ |
| `assets/pages/*.npz` | 页面 / 按钮模板图（界面识别用） | ✅ |
| `data/gamedata/*.json` | 国服主库快照 | ❌ 首次运行从 PCRCalculator 的数据库自动生成 |
| `data/account*.json` | **你的账号与练度** | ❌ 已在 `.gitignore` |
| `data/learned/` `logs/` `排查包/` | 扫描学习结果、运行记录与截图 | ❌ 已在 `.gitignore` |

## 目录结构

```
longniang_pcr/
  account/    账号与练度的读取、存储、扫描后的整理
  judge/      判断层：搜索（onet/search）、首领（boss）、先验（prior）、高斯过程（gp）
  maze/       迷宫状态机：出发、地图、编队、战斗、遗迹、商店、结算
  ops/        底层：截图与触摸后端（device/）、视觉识别（vision/）、OCR、拟人化、性能档位
  sim/        战斗模拟程序的管理、请求构造、结果缓存、下载进度监听
  ui/         控制台输出与通知
tools/        GUI、扫描、环境准备、更新、排查包导出、蓝叠调参（bluestacks_tune.py）
assets/       页面模板与图标
config/       设置
data/         事实数据与先验权重
```

## 已知限制

- 只支持国服、只支持黎明界迷宫（难度可调，实测难度 5）。
- 模拟器只做了蓝叠 5 与 MuMu；其它模拟器没有适配，也不保证能认出来。
- 战斗等待占了整局 22%~30%：游戏是 30 fps 上限，4 倍速已经开满，其中大头是 UB（必杀）演出，工具侧压不动，想更快只能在游戏里关掉演出。
- 判断质量依赖扫描到的练度准确度；技能未升满、装备与同品级第一人不同的角色，模拟结果会偏乐观。
- 没有做自动更新发布通道：`tools/update.py` 指向本仓库的 Releases，没有新 tag 时不会替换任何文件。

## 常见问题

**认不出画面 / 卡在某一页不动？**
先看 `logs/laps/<时间>/log.txt`。工具在「同一个画面连点 3 次都没变」时会自己停，并写出它以为的页面；把 `导出排查包` 的压缩包留下来就能复盘。

**窗口截图突然一直是同一张旧图？**
蓝叠的渲染表面偶尔会卡住，工具会切到 ADB 抓屏继续跑（每眼从 33ms 变成约 200ms，慢但正确），并在 30 秒后尝试切回。

**杀软报毒 / 模拟程序被删？**
PCRCalculator 的 `PCRCalculatorServer.exe` 是第三方程序，容易被误报。把它们加入信任区（排除项），或从隔离区恢复。

**rapidocr 安装报「依赖冲突 (Shapely)」？**
多数是下载失败而不是真冲突，换镜像或开代理重装一次。

## 致谢

- [**bwxnQAQ/xinlongniang-pcr**](https://github.com/bwxnQAQ/xinlongniang-pcr)：本项目的起点。页面识别、迷宫状态机、模拟程序管理、GUI 与大量真机踩坑结论都来自这个仓库，V1.09 是本次改造的基线。
- [**cc004/PCRCalculator**](https://github.com/cc004/PCRCalculator)：战斗模拟的核心。本项目只通过本地 HTTP 接口原样调用它，不修改、不随仓库分发。
- [**Flysky701/LimingjieDesktop**](https://github.com/Flysky701/LimingjieDesktop)：两条腿走路（规则 + ONNX 代理模型）的思路参考，其中「用模型做候选粗排、真模拟做终审」的分层设计对本分支的判断层很有启发。
- MuMu 模拟器与 BlueStacks 的开发者，以及所有在群里贴日志、帮忙复现问题的玩家。

## 许可与合规

- 本项目**新增与修改的部分**以 [MIT](LICENSE) 发布；上游 `xinlongniang-pcr` 的代码版权归其作者所有（该仓库未声明许可证），如果原作者有不同意见，我会立刻调整授权方式或下线相关内容，见 [NOTICE.md](NOTICE.md)。
- **不随仓库分发** PCRCalculator（MZQ Noncommercial License 1.0）：首次运行时由使用者确认许可后自行下载，本项目只按它的公开接口调用，并遵守其非商业限制。
- 仓库内不含游戏客户端、游戏资源本体或任何绕过校验的内容；`assets/pages/` 里的模板图是界面识别所需的界面片段，`data/` 里是公开的游戏事实数据与模拟得分统计。
- 自动化操作可能违反游戏用户协议，存在被封禁的风险；本项目仅供个人学习研究与自己的账号使用，请自行评估并承担后果，不要用于任何商业用途。

## 更新记录

### 1.10

- 新增蓝叠 5 后端（窗口截图 / evdev 触控 / ADB 兜底）与 `tools/bluestacks_tune.py` 调参工具。
- 判断层重写：高斯过程候选排序、逐次减半、种子复验、首领一队即停、`objective=speed` 竞速口径。
- 编队差异编辑、成员栏人数护栏、首领战页签流程修复、无通行证停止、截图预取与卡死自愈、模拟程序 `battle stuck` 隔离。
- 资源调度：Job Object 速率闸门、OpenBLAS 单线程、性能档位与后台预计算让路。

### 上游 V1.09 及更早

见 [docs/manual.md](docs/manual.md) 的「更新记录」。
