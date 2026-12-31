# 开发与验证

## 项目结构

| 目录 | 内容 |
| --- | --- |
| `app/` | PySide6 窗口、战绩复盘、选项页、模型工作进程与共用后端 |
| `desktop/` | Windows x64 引导程序、清单与模型文件摘要 |
| `src/longniang_pcr/` | 设备、读图、练度、地图、决策、战斗模拟接口 |
| `src/tools/` | 扫描、迷宫和评分等任务的进程入口 |
| `tools/` | 构建、公共数据校验、战斗回放和离线对照 |
| `vendor/LimingjieNN/` | 校验过的 R3 推断文件及独立许可 |
| `tests/` | 无需连接游戏的自动化测试 |

## 本地开发

使用 Windows 10/11 x64 和 CPython 3.12 x64。请先在独立工作目录中创建虚拟环境。下面的离线测试使用临时数据，不需要登录游戏或安装 PCRCalculator。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:QT_QPA_PLATFORM = "offscreen"
.\.venv\Scripts\python.exe -B -X utf8 tests\smoke.py
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests
Remove-Item Env:QT_QPA_PLATFORM
.\.venv\Scripts\python.exe -X utf8 app\desktop.py
```

若要配置图形界面以外的选项，可将 `src/config/settings.example.json` 复制为同目录下的 `settings.json` 再修改。没有配置文件时使用 [config.py](../src/longniang_pcr/config.py) 中的默认值。单机同时运行两个实例可能互相干扰。

## Windows 本地构建

使用标准 Windows CPython 3.12 安装以及系统 .NET Framework 的 x64 C# 编译器。在**全新的项目副本和专用虚拟环境**中执行。构建脚本会从虚拟环境收集依赖到 `runtime/`，不清空已有运行环境。

```powershell
.\.venv\Scripts\python.exe -X utf8 tools\build_desktop.py
.\黎明界自动工具.exe --probe
```

已有完整运行库时可加 `--exe-only` 只编译引导程序。它会在同一进程内启动桌面 UI，任务由独立 Python 进程执行。离屏自检通过后，可在 `.build/qa/probe.json` 查看结果。不要将此目录加入发布包。

源码安装默认提供 ONNX CPU。要试用与本版相同的可选 GPU 后端，请在构建完毕后单独安装，避免覆盖 OCR 使用的运行库。

```powershell
.\.venv\Scripts\python.exe -m pip install --no-deps --target runtime\accelerators\directml onnxruntime-directml==1.24.4
```

使用「战斗数据 → 检测 GPU 与模型」验证实际后端。若没有适配设备，保留常规搜索即可。

## 发布前检查

- 从干净的 Git 快照开始。不要对正在使用的程序目录直接压缩。便携版应仅加入新编译的 EXE、已核验的运行库、所需源码与数据、说明和许可文件。
- 保留 `vendor/LimingjieNN` 文件原始字节，启动时会按 `desktop/nn-files.json` 逐项比对。
- 不要发布运行记录、账号练度、截图、备份、登录凭据、模拟程序、日服归档、国服游戏数据库和个人训练缓存。公开样例图必须由无账号的离屏环境生成并人工核对。
- 在另一个空目录解压便携包，运行离屏自检。在干净的源码目录运行离线测试。请保留 [第三方声明](../NOTICE.md)，为最终产物生成 SHA-256，发布后再核对附件。
