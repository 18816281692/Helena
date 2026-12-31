"""One-click isolated PoseBusters installer for DrugLab/V9 desktop (CPU-only).

Installs `posebusters` into E:\\docking\\envs\\poseqc (if conda exists) OR
E:\\DrugLab_051\\models\\poseqc\\site (using DrugLab's bundled Python + pip wheel)
WITHOUT modifying WSL2 DockingMD GROMACS or existing V9 Python environments.
"""
import hashlib
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(r"E:\DrugLab_051")
SITE = ROOT / "models" / "poseqc" / "site"
PIP_URL = "https://files.pythonhosted.org/packages/44/3c/d717024885424591d5376220b5e836c2d5293ce2011523c9de23ff7bf068/pip-25.3-py3-none-any.whl"
PIP_SHA = "9655943313a94722b7774661c21049070f6bbb0a1516bf02f7c8d5d9201514cd"


def main():
    print("=== 安装独立 PoseBusters 构象质检环境（CPU-only，不动 WSL2 / DockingMD） ===")
    SITE.mkdir(parents=True, exist_ok=True)
    whl = SITE.parent / "pip.whl"
    if not whl.is_file():
        print("下载 pip.whl ...")
        with urllib.request.urlopen(PIP_URL, timeout=60) as r:
            b = r.read(4 * 1024 * 1024)
        if hashlib.sha256(b).hexdigest() != PIP_SHA:
            sys.exit("pip.whl 校验失败，已停止。")
        whl.write_bytes(b)

    print(f"安装 posebusters 到独立目录：{SITE}")
    cmd = [
        sys.executable, "-B", "-X", "utf8", "-c",
        "import runpy,sys;sys.path.insert(0,sys.argv.pop(1));runpy.run_module('pip',run_name='__main__')",
        str(whl), "--isolated", "--disable-pip-version-check", "--no-cache-dir",
        "install", "--target", str(SITE), "posebusters",
    ]
    subprocess.run(cmd, check=True)
    print("自检 PoseBusters ...")
    check = [
        sys.executable, "-B", "-X", "utf8", "-c",
        "import sys; sys.path.insert(0, sys.argv[1]); import posebusters; print('OK posebusters', getattr(posebusters, '__version__', 'installed'))",
        str(SITE),
    ]
    subprocess.run(check, check=True)
    print("完成！请重启 DrugLab，计算队列 -> 运行环境 会自动显示 PoseBusters: 已就绪。")


if __name__ == "__main__":
    main()
