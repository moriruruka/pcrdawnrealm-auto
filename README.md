<div align="center">

<img src="app/assets/icon_256.png" width="100" alt="黎明界自动工具图标">

# 黎明界自动工具

**出发前定好目标。进迷宫后，每一层都重新算。**

《公主连结！Re:Dive》国服 · 黎明界迷宫 · Windows 桌面版

[![Release](https://img.shields.io/github/v/release/moriruruka/pcrdawnrealm-auto?style=flat-square&color=6255cb&label=Release)](https://github.com/moriruruka/pcrdawnrealm-auto/releases/latest)
[![Windows](https://img.shields.io/badge/Windows-10%20%2F%2011%20x64-147cba?style=flat-square)](#第一次使用)
[![离线回归](https://github.com/moriruruka/pcrdawnrealm-auto/actions/workflows/ci.yml/badge.svg)](https://github.com/moriruruka/pcrdawnrealm-auto/actions/workflows/ci.yml)

**[下载 Windows 便携版](https://github.com/moriruruka/pcrdawnrealm-auto/releases/download/v2.0.0/pcrdawnrealm-auto-2.0.0-windows-x64-portable.zip)**　·　[第一次使用](#第一次使用)　·　[刷分设置](#刷分设置)　·　[更新记录](CHANGELOG.md)　·　[反馈问题](https://github.com/moriruruka/pcrdawnrealm-auto/issues)

</div>

我做这个工具，最想省下的是刷分时反复看地图、换队和算金币的时间。到了最后一家商店，手里的钱够买一件遗物，还是该刷新去凑下一档分数？这版会把当前货架、剩余金币和离目标还差多少分放在一起算。

**2.0 把运行、选项、练度、战斗数据、战绩和日志装进了同一个桌面窗口。** 战斗交给本地 PCRCalculator 试算，工具通过模拟器画面识别和触摸操作走完五个区域。

<p align="center"><img src="docs/strategy.png" width="920" alt="桌面版选项页，展示冲榜目标、结算线和编队目标"></p>

## 第一次使用

> [!IMPORTANT]
> 下载文件名带 **windows-x64-portable.zip** 的便携包。解压到独立、可写的文件夹，保留完整目录，双击 **黎明界自动工具.exe**。GitHub 自动生成的 Source code 供开发使用。

1. **准备模拟器**　推荐 Windows 10/11 x64、蓝叠 5、横屏 1280 × 720，开启本机 ADB。让蓝叠和工具都以普通权限运行。保留 MuMu 适配，本版主要在蓝叠验证。
2. **安装战斗模拟程序**　在「战斗数据」点「下载或更新」，查看许可并确认安装 [PCRCalculator](https://github.com/cc004/PCRCalculator/releases)。也可以用「打开导入目录」和「导入官方包」。等模拟程序与国服库就绪。
3. **扫描练度**　游戏停在角色列表，打开「练度」选择「完整扫描」。已有档案时可以分项更新，中途停下可用「继续扫描」。刚抽到新角色通常只需更新「角色练度」。
4. **设置游戏**　关闭「角色加入动画」，建议同时关闭「技能动画」和「连结爆发动画（UB）」。把游戏停在黎明界迷宫首页。
5. **试跑一局**　在「选项」确认队列和是否结算，再到「运行」启动。首次建议先保留默认的手动结算，观察一局。随时按 **F12** 停止当前任务。

<details>
<summary>查看空白档案的运行界面</summary>

![运行界面](docs/home.png)

首次打开尚无练度和战绩。模拟程序就绪、练度扫描完成后再开始迷宫任务。

</details>

## 刷分设置

**结算线决定这局是否值得打掉最终首领，冲榜目标影响路线和购物选择。** 比如结算线设 51,000，冲榜目标设 53,000。预计能拿 51,600 时，差的 1,400 分不会单独触发重开。其他主动勾选的重开条件仍会生效。

| 我想做什么 | 建议设置 | 需要留意 |
| --- | --- | --- |
| 先跑通一局 | 保留「原有策略」，使用「常规搜索」 | 不勾「打掉最终首领并结算」，留给自己决定 |
| 日常刷分 | 咲恋救济院、难度 5、「稳分」，结算线可从 51,000 试起 | 路线和购物兼顾达标与均分，门槛越高，可能重开的次数越多 |
| 冲一次个人纪录 | 选「冲榜」，另外设置冲榜目标 | 二、三层会更积极走事件格，波动可能更大、耗时更久 |
| 用完通行证就停 | 勾「打掉最终首领并结算」和「无通行证不打并停止」 | 两个选项各管一件事，启动前再看一次确认框 |

稳分与冲榜主要围绕咲恋救济院难度 5 调整。地图、事件、角色练度和战斗随机性都会影响结果，示例分数不保证达成。暂不确定是否要提前撤退时，可以先用观察模式看日志。

## 这一版快在哪里

| 环节 | 改动 | 对照结果 |
| --- | --- | --- |
| 地图 | 减少重复拖动，确认画面移动后再读下一段 | 38 张历史地图离线回放，拖动从 192 次降到 119 次，重开判断与极难格数一致 |
| 角色扫描 | 品级条重新定位，同品级复用装备记录 | 同一顺序的 22 位角色，点击从 66 次降到 45 次，相邻记录中位间隔从 4.15 秒降到 2.54 秒 |
| 蓝叠截图 | 检查旧帧，必要时切换 Windows Graphics Capture 或 ADB，运行中再尝试恢复 | 「日志」可查看实际使用的截图方式及回退原因 |

前两行测的是特定环节，整局用时还取决于地图、战斗和重开次数。快速扫描按角色等级估算技能，装备取同品级首位角色的记录，未满练账号请留意估算偏差。

### 战斗怎么选队

- **常规搜索**适合先建立自己的成绩基线。公用、混合、本账号评分影响候选顺序，最后由本机战斗模拟核验。
- **快速搜索**会在部分普通战斗已有足够验证时提前结束。按需备队能减少简单战斗的后台计算。
- **ONNX CPU / GPU** 为模型支持的极难战推荐候选，首领战沿用常规搜索。可在「战斗数据 → 检测 GPU 与模型」核对实际后端。DirectML 是否更快取决于设备，显存和内存开销也会变化。

## 游戏更新之后

| 情况 | 去哪里处理 |
| --- | --- |
| 新角色还没出现 | 「战斗数据 → 重启并检查国服库」，再看「查看对照」并扫描角色练度。账号和 NPC 都缺数据时，暂缓该角色，其他角色可继续参与选队 |
| 新版界面识别变化 | 「检查更新 → 同步差异」更新六张公共表。界面布局变化有时还要更新工具本身 |
| 公主骑士强化有进展 | 单扫「公主骑士强化」。大师技能页的强化数、任务进度与五属性详情会交叉核对 |
| 想提前看后续首领 | 「同步日服 → 日服资料库」可查看难度、首领、HELL 与技能。日服资料单独保存，国服选队仍用国服库 |
| 蓝叠画面停住 | 查看日志里的截图方式，确认 ADB 开启，尽量别最小化模拟器。任务期间可保持亮屏，结束后恢复原电源行为 |

**从 1.x 升级**　先退出旧程序，保留旧目录，把 2.0 解压到新目录。最省心的是重新扫描。要沿用练度，请在两边都关闭时，将旧版 `data/` 中的 `account.json`、其他 `account_数字.json` 和 `accounts.json` 按需复制到新版 `src/data/`。不要整目录覆盖或同时启动两套任务。

## 从源码运行

Windows x64，Python 3.12。在仓库根目录的 PowerShell 中运行以下命令。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -X utf8 app\desktop.py
```

[开发、打包与离线测试](docs/development.md) · [组件来源与许可](NOTICE.md)

## 隐私与使用范围

程序在本机保存账号练度、界面设置、截图和运行记录。反馈问题时，请先移除账号信息、个人路径和模拟器标识。**不要直接上传 `state/`、`src/data/`、`src/logs/` 或完整排查包。**

感谢 [bwxnQAQ / xinlongniang-pcr](https://github.com/bwxnQAQ/xinlongniang-pcr)、[cc004 / PCRCalculator](https://github.com/cc004/PCRCalculator)、[Flysky701 / LimingjieDesktop](https://github.com/Flysky701/LimingjieDesktop)、[LimingjieNN](https://github.com/Flysky701/LimingjieNN) 和 [SonderXiaoming / priconne-database](https://github.com/SonderXiaoming/priconne-database)。

这是非官方个人项目。本仓库作者新增和修改部分按 [MIT](LICENSE) 发布，上游代码、游戏素材、模型与第三方组件的权利和适用条款分别见 [NOTICE](NOTICE.md)。请遵守各组件的使用条件和游戏规则，自动操作存在账号风险。
