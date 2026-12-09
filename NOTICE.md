# NOTICE · 来源与第三方许可

本仓库是 [bwxnQAQ/xinlongniang-pcr](https://github.com/bwxnQAQ/xinlongniang-pcr) 的改造分支（改造基线：V1.09，2026-12-06）。
以下按依赖关系逐条说明来源与许可，便于使用者判断「哪一部分能用、怎么用」。

## 1. 上游项目：xinlongniang-pcr（bwxnQAQ）

- 仓库：https://github.com/bwxnQAQ/xinlongniang-pcr
- 本仓库的目录结构、页面识别方案、迷宫状态机、模拟程序管理、GUI、控制台输出与运行记录格式都源自该项目；大量真机行为结论（页面时序、按钮位置、通行证语义等）也是在上游工作基础上得到的。
- 上游仓库**没有附带显式的开源许可证文件**，因此其代码的版权归原作者所有、默认保留所有权利。本仓库对上游代码的引用属于「在其基础上改造并公开」，不主张对上游部分的版权。
- 如果原作者对本仓库的公开方式有任何异议，请在 Issues 中提出，我会立即调整（包括但不限于补充署名方式、调整授权范围或下线仓库）。

## 2. 本仓库新增与修改的部分

- 新增/重写的主要文件：`longniang_pcr/ops/device/bluestacks.py`、`longniang_pcr/judge/{gp,onet,search,boss,prior,pools}.py`、`tools/bluestacks_tune.py`、`tools/cpu_trace.py`，以及 `maze/`、`ops/`、`sim/` 下的大量修改。
- 这些部分以 **MIT** 发布，见 [LICENSE](LICENSE)。
- 第三方在再分发时，请同时保留本文件与 [LICENSE](LICENSE)，以免把上游代码误标成 MIT。

## 3. 战斗模拟程序：PCRCalculator（cc004）

- 仓库：https://github.com/cc004/PCRCalculator
- 许可：**MZQ Noncommercial License 1.0**（非商业许可）。
- 本仓库**不包含、不分发**它的任何二进制或源代码。程序首次运行时会向使用者说明来源、体积和许可，由使用者自行确认后从官方发布页下载，本项目只按它的本地 HTTP 接口调用。
- 因此：本项目整体**不得用于任何商业用途**；把 PCRCalculator 的二进制一并打包分发也不行。

## 4. 思路参考

- [Flysky701/LimingjieDesktop](https://github.com/Flysky701/LimingjieDesktop)：把「规则评分 + ONNX 代理模型重排」分层的做法。本仓库没有内置它的模型权重，判断层采用的是「高斯过程粗排 + 真模拟终审」。

## 5. 游戏素材与事实数据

- `assets/pages/`（模板图）：界面识别所需的界面片段，不含完整游戏资源。
- `assets/brand-512.png` / `assets/brand-256.png`：本项目自绘图标（深色圆角底 + 六边形回廊 + 星），由 `tools/make_logo.py` 用 Pillow 直接绘制，不含任何游戏素材；`assets/app.ico` 由 `tools/make_icon.py` 从 `brand-256.png` 导出（只做格式转换）。三者随本仓库以 MIT 发布。
- `data/enemies.json`、`data/events.json`、`data/faces.json`、`data/gamedata/` 快照：游戏事实数据（敌人名、事件、头像索引、关卡与角色主数据），用于识别与模拟，不含美术资源本体。
- 游戏名称、角色名称与相关素材的版权归 Cygames / bilibili 所有；本项目与二者无关联，也未获其授权。

## 6. 使用风险

自动化操作可能违反游戏用户协议并导致账号被处罚。本项目仅供个人学习研究、在自己的账号上使用；由此产生的任何后果由使用者自行承担。
