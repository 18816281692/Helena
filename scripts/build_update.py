# -*- coding: utf-8 -*-
"""Build a digest-checked DrugLab update zip directly from Git source (no historical zips needed).

Compatible with Python 3.7+ and Python 3.13+.

Examples:
    # Build v0.6.19 update package upgrading from v0.6.18 baseline:
    python scripts/build_update.py --version 0.6.19 --from-version 0.6.18

    # Build and also record updater/baselines/0.6.19.json for the next release:
    python scripts/build_update.py --version 0.6.19 --from-version 0.6.18 --record-baseline

    # Include a newly added module in app/ as part of the managed payload:
    python scripts/build_update.py --version 0.6.19 --from-version 0.6.18 --extra-file newmod619.py
"""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
V9_PATCH_DIR = ROOT / "v9_patch"
UPDATER_DIR = ROOT / "updater"
BASELINES_DIR = UPDATER_DIR / "baselines"
DOCS_DIR = ROOT / "docs"
DEFAULT_OUT_DIR = ROOT / "dist"


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def version_to_tag(version):
    """Convert '0.6.18' -> '0618'; keep safe chars for custom tags like '0.6.19-rc1'."""
    cleaned = version.strip()
    if re.fullmatch(r"\d+(\.\d+)+", cleaned):
        return cleaned.replace(".", "")
    return re.sub(r"[^A-Za-z0-9_-]+", "_", cleaned)


def load_baseline(spec):
    """Load a baseline JSON dict either by version name ('0.6.18') or explicit file path."""
    cand = Path(spec)
    if not cand.is_file():
        cand = BASELINES_DIR / (spec if spec.endswith(".json") else "{}.json".format(spec))
    if not cand.is_file():
        raise FileNotFoundError("未找到基线清单: {} (检查 updater/baselines/)".format(spec))
    data = json.loads(cand.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not data:
        raise ValueError("基线清单格式无效: {}".format(cand))
    return cand.stem, data


def list_default_latest_baseline(exclude_version=None):
    """Pick the highest semver baseline in updater/baselines/ (optionally excluding target version)."""
    files = sorted(BASELINES_DIR.glob("*.json"))
    if exclude_version:
        filtered = [p for p in files if p.stem != exclude_version]
        if filtered:
            files = filtered
    if not files:
        raise FileNotFoundError("updater/baselines/ 中没有任何可用基线 JSON")

    def sort_key(p):
        nums = [int(x) for x in re.findall(r"\d+", p.stem)]
        return (nums, p.stem)

    files.sort(key=sort_key)
    return files[-1].stem


def render_update_py(version, tag, from_label, previous_dicts, file_keys):
    tpl_path = UPDATER_DIR / "update_template.py"
    src = tpl_path.read_text(encoding="utf-8")
    src = src.replace('VERSION = "__VERSION__"', "VERSION = {}".format(repr(version)))
    src = src.replace('BACKUP_DIR = "__BACKUP_DIR__"', "BACKUP_DIR = {}".format(repr("before-" + tag)))
    src = src.replace('FROM_LABEL = "__FROM_LABEL__"', "FROM_LABEL = {}".format(repr(from_label)))
    src = src.replace("PREVIOUS = []  # __PREVIOUS__", "PREVIOUS = {}".format(repr(previous_dicts)))
    src = src.replace("FILES = ()  # __FILES__", "FILES = {}".format(repr(tuple(file_keys))))
    compile(src, "update.py", "exec")
    return src.encode("utf-8")


def resolve_release_notes(version, tag, from_label, notes_arg):
    if notes_arg:
        p = Path(notes_arg)
        if not p.is_file():
            raise FileNotFoundError("未找到指定的更新说明文件: {}".format(p))
        return p.read_text(encoding="utf-8")
    for cand in (
        DOCS_DIR / "Guide_{}.txt".format(tag),
        DOCS_DIR / "Guide_{}.md".format(tag),
    ):
        if cand.is_file():
            return cand.read_text(encoding="utf-8")
    return (
        "DrugLab {ver} 增量更新包\n\n"
        "适用版本：适用于原版 DrugLab {frm} 升级（基于 E:\\DrugLab_051）。\n\n"
        "安装方式：\n"
        "1. 关闭正在运行的 DrugLab。\n"
        "2. 解压本压缩包至 E:\\DrugLab_051\\（或临时目录）。\n"
        "3. 双击 Update_{tag}.cmd 执行升级，完成后重新启动 DrugLab。\n"
        "4. 如需回退，双击解压目录中的 Rollback.cmd。\n\n"
        "注：本更新不修改 WSL2 DockingMD GROMACS 环境，也不改动已有数据库记录。\n"
    ).format(ver=version, frm=from_label, tag=tag)


def build_package(
    version,
    from_versions,
    app_dir=APP_DIR,
    v9_patch_dir=V9_PATCH_DIR,
    out_dir=DEFAULT_OUT_DIR,
    extra_files=None,
    notes_arg=None,
    record_baseline=False,
):
    app_dir = Path(app_dir)
    v9_patch_dir = Path(v9_patch_dir)
    out_dir = Path(out_dir)
    extra_files = list(extra_files or [])

    if not from_versions:
        from_versions = [list_default_latest_baseline(exclude_version=version)]

    previous_dicts = []
    from_labels = []
    key_order = []
    for fv in from_versions:
        label, bdict = load_baseline(fv)
        from_labels.append(label)
        previous_dicts.append(bdict)
        for k in bdict.keys():
            if k not in key_order:
                key_order.append(k)

    for ef in extra_files:
        name = Path(ef).name
        if name not in key_order:
            key_order.append(name)

    tag = version_to_tag(version)
    from_label = " / ".join(from_labels)

    entries = {}
    checks = {}
    for name in key_order:
        src_path = app_dir / name
        if not src_path.is_file():
            raise FileNotFoundError("payload 文件缺失: {}".format(src_path))
        raw = src_path.read_bytes()
        if name.endswith(".py"):
            compile(raw, name, "exec")
        entries["payload/" + name] = raw
        checks[name] = sha256_bytes(raw)

    # Bundle all v9_patch tools (skip __pycache__ / *.pyc)
    if v9_patch_dir.is_dir():
        for p in sorted(v9_patch_dir.iterdir()):
            if not p.is_file() or p.suffix.lower() in (".pyc", ".pyo"):
                continue
            raw = p.read_bytes()
            if p.suffix.lower() == ".py":
                compile(raw, p.name, "exec")
            entries["v9_patch/" + p.name] = raw

    entries["update.py"] = render_update_py(version, tag, from_label, previous_dicts, key_order)
    entries["checks.json"] = json.dumps(checks, ensure_ascii=True).encode("ascii")
    entries["Update_{}.cmd".format(tag)] = (UPDATER_DIR / "Update_0618.cmd").read_bytes()
    entries["Rollback.cmd"] = (UPDATER_DIR / "Rollback.cmd").read_bytes()
    entries["Readme.txt"] = resolve_release_notes(version, tag, from_label, notes_arg).encode("utf-8-sig")

    out_dir.mkdir(parents=True, exist_ok=True)
    zip_name = "DrugLab_{}_Update.zip".format(tag)
    out_zip = out_dir / zip_name
    prefix = "DrugLab_{}/".format(tag)

    with ZipFile(str(out_zip), "w", ZIP_DEFLATED) as z:
        for rel, data in entries.items():
            z.writestr(prefix + rel, data)

    with ZipFile(str(out_zip), "r") as z:
        assert z.testzip() is None

    digest = sha256_bytes(out_zip.read_bytes())
    sha_file = out_zip.with_suffix(".zip.sha256")
    sha_file.write_text("{}  {}\n".format(digest, out_zip.name), encoding="ascii")

    if record_baseline:
        BASELINES_DIR.mkdir(parents=True, exist_ok=True)
        bfile = BASELINES_DIR / "{}.json".format(version)
        bfile.write_text(json.dumps(checks, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
        print("[OK  ] 已写入新基线清单: {}".format(bfile.relative_to(ROOT)))

    print(
        "[PASS] 打包完成: {} ({} bytes, sha256={}, payload={} 文件, from={})".format(
            out_zip.name, out_zip.stat().st_size, digest[:16] + "...", len(key_order), from_label
        )
    )
    return out_zip, sha_file, checks


def main():
    default_ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    parser = argparse.ArgumentParser(description="从 Git 源码直接构建 DrugLab 增量更新包（不依赖历史 zip）")
    parser.add_argument("--version", default=default_ver, help="目标版本号（默认读取 VERSION，例如 0.6.19）")
    parser.add_argument(
        "--from-version",
        action="append",
        dest="from_versions",
        help="允许升级的源版本（可重复指定多个，默认取 updater/baselines/ 最新基线）",
    )
    parser.add_argument(
        "--extra-file",
        action="append",
        dest="extra_files",
        help="新版本在 app/ 新增的 payload 文件名（可重复指定）",
    )
    parser.add_argument("--notes", default="", help="可选：指定本版更新说明文件（默认查找 docs/Guide_<tag>.txt）")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="输出目录（默认 dist/）")
    parser.add_argument("--app-dir", default=str(APP_DIR), help="可选：自定义 app/ 源目录（测试用）")
    parser.add_argument(
        "--record-baseline",
        action="store_true",
        help="打包后将新版本 payload SHA-256 写入 updater/baselines/<version>.json",
    )
    args = parser.parse_args()

    build_package(
        version=args.version,
        from_versions=args.from_versions or [],
        app_dir=args.app_dir,
        out_dir=args.out_dir,
        extra_files=args.extra_files or [],
        notes_arg=args.notes or None,
        record_baseline=args.record_baseline,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
