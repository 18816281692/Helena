"""Safe V9 PoseBusters auto-QC integration helper (dry-run by default).

Modes:
  python patch_v9_poseqc.py              # Dry-run inspection (safe, no changes)
  python patch_v9_poseqc.py --inspect    # Print exact hook context lines from progestin_web.py
  python patch_v9_poseqc.py --apply      # Backup + copy pose_qc_runner.py into V9 scripts/
  python patch_v9_poseqc.py --rehash     # Verify syntax, backup, and update integrated_v9.json SHA-256
"""
import argparse
import hashlib
import json
import py_compile
import shutil
import time
from pathlib import Path

CORE_SCRIPTS = ("progestin_web.py", "md_web.py", "lan_accounts.py", "task_center.py")


def sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def find_v9_web() -> Path:
    for cand in (Path(r"E:\docking\docking_web_windows"), Path(r"E:\docking")):
        if (cand / "scripts" / "integrated_v9.json").is_file():
            return cand
    raise FileNotFoundError("未找到 V9 目录（scripts/integrated_v9.json）")


def print_status(web: Path):
    scripts = web / "scripts"
    mark = json.loads((scripts / "integrated_v9.json").read_text(encoding="utf-8-sig"))
    print("Detected V9 root:", web)
    print("Core script hashes:")
    for name in CORE_SCRIPTS:
        fp = scripts / name
        actual = sha256_file(fp) if fp.is_file() else "MISSING"
        expected = (mark.get("files") or {}).get(name, "NONE")
        ok = actual == expected
        print(f"  {name}: {'OK' if ok else 'MISMATCH'} ({actual[:12]} / {expected[:12]})")
    return mark


def inspect_hooks(scripts: Path):
    pw = (scripts / "progestin_web.py").read_text(encoding="utf-8-sig")
    lines = pw.splitlines()
    keywords = ("/api/status", "/api/dock", "status = \"completed\"", "status=\"completed\"", "'completed'", '"completed"', "tools", "pose_qc", "posebusters")
    print("\n=== progestin_web.py hook snippets ===")
    shown = set()
    for i, line in enumerate(lines, 1):
        if any(k in line for k in keywords):
            lo = max(1, i - 2)
            hi = min(len(lines), i + 3)
            if i in shown:
                continue
            print(f"--- lines {lo}-{hi} ---")
            for j in range(lo, hi + 1):
                shown.add(j)
                print(f"{j:4d}: {lines[j-1]}")


def do_rehash(web: Path):
    scripts = web / "scripts"
    mark_file = scripts / "integrated_v9.json"
    mark = json.loads(mark_file.read_text(encoding="utf-8-sig"))
    files = dict(mark.get("files") or {})
    new_hashes = {}
    for name in CORE_SCRIPTS:
        fp = scripts / name
        if not fp.is_file():
            raise FileNotFoundError(f"缺少核心脚本：{fp}")
        py_compile.compile(str(fp), doraise=True)
        new_hashes[name] = sha256_file(fp)

    backup_dir = web / "backups" / f"before_rehash_{int(time.time())}"
    backup_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(mark_file, backup_dir / "integrated_v9.json")

    for name, h in new_hashes.items():
        old = files.get(name, "")
        files[name] = h
        print(f"  {name}: {old[:12]} -> {h[:12]}" + (" (changed)" if old != h else " (same)"))
    mark["files"] = files

    tmp = mark_file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(mark, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(mark_file)
    print(f"\nOK: 已备份原 integrated_v9.json 至 {backup_dir}，并更新 SHA-256。")
    print("现在请重启 DrugLab（Start_LAN.cmd），DrugLab 会自动重连 V9。")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--inspect", action="store_true", help="Print hook context lines from progestin_web.py")
    ap.add_argument("--apply", action="store_true", help="Backup and copy pose_qc_runner.py into V9 scripts/")
    ap.add_argument("--rehash", action="store_true", help="Verify syntax, backup, and update integrated_v9.json SHA-256")
    args = ap.parse_args()

    web = find_v9_web()
    scripts = web / "scripts"
    print_status(web)

    if args.inspect:
        inspect_hooks(scripts)
        return

    if args.rehash:
        do_rehash(web)
        return

    pw = (scripts / "progestin_web.py").read_text(encoding="utf-8-sig")
    print("\nHook points in progestin_web.py:")
    for kw in ("'/api/status'", "'/api/dock'", "def _run_dock", "pose_qc", "posebusters"):
        print(f"  {kw}: {'FOUND' if kw in pw else 'not found'}")

    runner_src = Path(__file__).resolve().parent / "pose_qc_runner.py"
    if not runner_src.is_file():
        raise FileNotFoundError(f"未找到同目录下的 pose_qc_runner.py：{runner_src}")

    if not args.apply:
        print("\n[DRY-RUN] 未修改任何文件。")
        print("下一步建议：")
        print("  1. 确认无排队/运行中的 V9 任务后运行：--apply（备份并复制 pose_qc_runner.py）")
        print("  2. 运行：--inspect（查看 progestin_web.py 实际钩子行号）")
        print("  3. 在 progestin_web.py 完成两处小改动后运行：--rehash（校验语法并更新哈希）")
        return

    backup_dir = web / "backups" / f"before_poseqc_{int(time.time())}"
    backup_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(scripts / "integrated_v9.json", backup_dir / "integrated_v9.json")
    shutil.copy2(scripts / "progestin_web.py", backup_dir / "progestin_web.py")
    shutil.copy2(runner_src, scripts / "pose_qc_runner.py")
    print(f"\n已备份至 {backup_dir}，并已复制 pose_qc_runner.py 至 {scripts}")
    print("接下来请运行 --inspect 查看实际钩子行号（贴出来我可以直接给你精确两段补丁），改完后运行 --rehash 更新哈希。")


if __name__ == "__main__":
    main()
