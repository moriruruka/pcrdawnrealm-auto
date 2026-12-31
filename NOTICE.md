# 项目来源与第三方声明

## 项目代码

[黎明界自动工具](https://github.com/moriruruka/pcrdawnrealm-auto) 由 **moriruruka** 维护，延续本仓库 1.x 分支。Windows 桌面客户端、模拟器适配、选队与得分策略、练度扫描改动、维护工具及其他由本仓库作者享有权利的新增与修改部分，按 [MIT](LICENSE) 提供。图标沿用本仓库 1.x 版。

本项目基于 **bwxnQAQ** 的 [xinlongniang-pcr](https://github.com/bwxnQAQ/xinlongniang-pcr) 改造，最初基线 V1.09。界面识别、迷宫状态机、模拟程序管理、操作流程、记录格式和公共数据等包含上游工作。上游仓库未见明确的开源许可。上游部分的版权及授权由原权利人保留，本仓库的 MIT 声明不授予上游部分的权利。再分发请分别核实相应授权，并保留本文件及相关版权声明。若对引用方式或署名有意见，欢迎通过仓库 Issues 联系维护者。

## 战斗模拟与数据

- [PCRCalculator](https://github.com/cc004/PCRCalculator) 由 **cc004** 等开发。本工具通过本地接口调用，不在源码包或便携包中分发计算器及其游戏数据库。安装需用户确认，请遵守所选版本的许可。当前适配的 v2.11.1 使用 [MZQ Noncommercial and Source-Sharing License 1.0](https://github.com/cc004/PCRCalculator/blob/v2.11.1/LICENSE)，仅限非商业用途。
- [priconne-database](https://github.com/SonderXiaoming/priconne-database) 由 **SonderXiaoming** 维护。可选的日服参考库由用户单独同步，限个人学习、研究与资料保存，不随本仓库和发行包提供。
- 选队模型部分参考 **Flysky701** 的 [LimingjieDesktop](https://github.com/Flysky701/LimingjieDesktop)。[vendor/LimingjieNN](vendor/LimingjieNN/) 包含同一作者 [LimingjieNN](https://github.com/Flysky701/LimingjieNN/tree/6dc79e8043b5d3eac857e83de5ff49140e3ee128) 的 R3 模型、配套处理模块、测试数据和说明文件节选。按 [CC BY-NC-SA 4.0](vendor/LimingjieNN/LICENSE) 原许可提供，保留原文件内容与相对路径，仅选择运行所需文件并独立存放。校验清单见 [desktop/nn-files.json](desktop/nn-files.json)。引用和再分发时请注明作者、作品、来源与改动，限非商业用途，并遵守相同方式共享条款。

游戏及角色名称、界面片段、图标和相关游戏数据的权利归各自权利人所有。项目与 Cygames、哔哩哔哩等无官方关联。请自行确认游戏规则及使用范围。

## Windows 便携版

运行库保留各组件原有许可与第三方声明。CPython 的许可见便携包中的 `runtime/LICENSE.txt`。Python 包的声明分别保存在 `runtime/Lib/site-packages` 下的包目录或对应的 `.dist-info` 目录。主要依赖与版本见 [requirements.txt](requirements.txt)。

- 程序使用动态加载的 **Qt、PySide6、Shiboken 6.12.1**。相关库采用 [GNU LGPL v3](licenses/LGPL-3.0-only.txt)，另附 [GNU GPL v3](licenses/GPL-3.0-only.txt)。这些库可单独替换或重新链接，允许为修改和调试这些库而进行逆向工程。本项目未修改上述库的源代码。对应版本源码可从 Qt 官方获取，包括 [Qt Base](https://download.qt.io/archive/qt/6.12/6.12.1/submodules/qtbase-everywhere-src-6.12.1.tar.xz)、[Qt SVG](https://download.qt.io/archive/qt/6.12/6.12.1/submodules/qtsvg-everywhere-src-6.12.1.tar.xz)、[Qt Image Formats](https://download.qt.io/archive/qt/6.12/6.12.1/submodules/qtimageformats-everywhere-src-6.12.1.tar.xz) 和 [Qt for Python](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/pyside-setup-everywhere-src-6.12.1.tar.xz)。请一并参阅 [Qt 许可指引](https://www.qt.io/development/open-source-lgpl-obligations)。
- **RapidOCR** 与随附的 OCR 模型按其 Apache 2.0 许可提供。模型版权和来源见 RapidOCR 安装目录随附的 `MODEL_LICENSES.md`。OCR 使用的通用 ONNX Runtime 与候选选队使用的可选 DirectML 后端分开加载，后者声明见 `runtime/accelerators/directml/onnxruntime/`。
- 便携包还使用 NumPy、OpenCV、Pillow、psutil、windows-capture 等组件。请保留随附许可、版权与第三方声明。涉及 LGPL 2.1 的组件可参阅[许可文本](licenses/LGPL-2.1-only.txt)。

本项目的许可不改变各第三方组件的条款。
