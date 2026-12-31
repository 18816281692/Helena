# -*- coding: utf-8 -*-
"""Run DrugLab repository self-checks (Python syntax, HTML/JS syntax, unit tests, safety scan)."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_EXTS = {
    ".sqlite", ".sqlite3", ".db", ".zip", ".gz", ".tsv", ".7z",
    ".pem", ".key", ".crt", ".pfx", ".p12", ".pyc", ".pyo",
}
FORBIDDEN_PARTS = {
    "runtime", "trial", "database", "logs", "backups", "results",
    "updates", "__pycache__", "node_modules",
}


def find_node():
    exe = shutil.which("node")
    if exe:
        return exe
    cand = Path(r"C:\Program Files\nodejs\node.exe")
    return str(cand) if cand.is_file() else None


def check_python_syntax():
    py_files = []
    for folder in ("app", "v9_patch", "updater", "scripts", "tests"):
        base = ROOT / folder
        if base.is_dir():
            for p in sorted(base.rglob("*.py")):
                if "__pycache__" not in p.parts:
                    py_files.append(p)
    for p in py_files:
        compile(p.read_bytes(), str(p), "exec")
    print("[PASS] Python 语法检查通过 ({} 个文件, Python {})".format(
        len(py_files), sys.version.split()[0]
    ))


def check_html_js_syntax():
    node = find_node()
    if not node:
        raise RuntimeError("未找到 node，无法执行前端 JS 语法检查")
    center = (ROOT / "app" / "center.html").read_text(encoding="utf-8")
    desk = (ROOT / "app" / "desk.html").read_text(encoding="utf-8")
    html = center.replace("<!--RESEARCH-->", desk)
    scripts = "\n".join(re.findall(r"<script>(.*?)</script>", html, flags=re.S))
    with tempfile.TemporaryDirectory(prefix="druglab_js_") as tmp:
        js_path = Path(tmp) / "scripts.js"
        js_path.write_text(scripts, encoding="utf-8")
        subprocess.run([node, "--check", str(js_path)], check=True)
    print("[PASS] 前端合并脚本 node --check 通过")


def check_tests():
    test_file = ROOT / "tests" / "test618.py"
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    subprocess.run([sys.executable, "-B", str(test_file)], cwd=str(ROOT), env=env, check=True)
    print("[PASS] tests/test618.py 回归测试通过")


def check_hygiene():
    issues = []
    for p in ROOT.rglob("*"):
        if ".git" in p.parts or not p.is_file():
            continue
        rel = p.relative_to(ROOT)
        if any(part in FORBIDDEN_PARTS for part in rel.parts):
            issues.append("禁止目录: {}".format(rel))
        if p.suffix.lower() in FORBIDDEN_EXTS:
            issues.append("禁止后缀: {}".format(rel))
        if p.stat().st_size > 1024 * 1024:
            issues.append("文件超过 1MB ({} B): {}".format(p.stat().st_size, rel))
    if issues:
        raise RuntimeError("仓库卫生检查发现问题:\n  - " + "\n  - ".join(issues))
    print("[PASS] 仓库文件卫生与大文件检查通过")


def main():
    check_python_syntax()
    check_html_js_syntax()
    check_tests()
    check_hygiene()
    print("[OK  ] DrugLab 仓库自检全部通过")


if __name__ == "__main__":
    main()
