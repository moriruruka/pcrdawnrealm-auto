"""在项目目录构建可复制的 Windows x64 程序。不会打包或发布任何个人文件。"""
from pathlib import Path
import shutil
import subprocess
import sys
import os

ROOT = Path(__file__).resolve().parents[1]
RT = ROOT / "runtime"
EXE = ROOT / "黎明界自动工具.exe"


def embed():
    if sys.version_info[:2] != (3, 12) or sys.base_prefix == sys.prefix:
        raise SystemExit("请用已安装依赖的 Python 3.12 虚拟环境构建")
    src = Path(sys.base_prefix)
    if not (src / "python312.dll").is_file():
        raise SystemExit("需要 Windows 64 位版 Python 3.12")
    RT.mkdir(exist_ok=True)
    for file in ("python.exe", "python3.dll", "python312.dll", "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt"):
        if (src / file).exists():
            shutil.copy2(src / file, RT / file)
    for name in ("Lib", "DLLs"):
        shutil.copytree(src / name, RT / name, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("test", "tests", "idlelib", "tkinter", "__pycache__", "ensurepip", "site-packages"))
    packages = Path(sys.prefix) / "Lib/site-packages"
    exclude = shutil.ignore_patterns("__pycache__", "*.pyc", "pip", "pip-*", "setuptools*", "PyInstaller*",
                                     "pyinstaller*", "_pyinstaller*", "_virtualenv*", "pefile*", "altgraph*", "win32ctypes*",
                                     "pywin32_ctypes*", "qml", "translations", "examples", "designer.exe", "assistant.exe",
                                     "linguist.exe", "lrelease.exe", "lupdate.exe", "qml*.exe", "rcc.exe", "uic.exe")
    shutil.copytree(packages, RT / "Lib/site-packages", dirs_exist_ok=True, ignore=exclude)
    subprocess.run([str(RT / "python.exe"), "-IB", "-c",
                    "from PySide6 import QtWidgets;import cv2,numpy,rapidocr,onnxruntime,psutil"], cwd=ROOT, check=True)


if __name__ == "__main__":
    if "--exe-only" not in sys.argv:
        embed()
    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([str(csc), "/nologo", "/target:winexe", "/platform:x64", "/codepage:65001", "/optimize+",
                    "/r:System.Windows.Forms.dll", "/win32icon:" + str(ROOT / "app/assets/icon.ico"), "/win32manifest:" + str(ROOT / "desktop/app.manifest"),
                    "/out:" + str(EXE), str(ROOT / "desktop/Program.cs")], cwd=ROOT, check=True)
    print(EXE)
