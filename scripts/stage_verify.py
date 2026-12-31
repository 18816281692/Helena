# -*- coding: utf-8 -*-
"""Cross-platform isolated upgrade / idempotency / tamper-guard / rollback / reinstall verifier.

Does NOT touch any desktop directory or historical zip files.
Runs cleanly on both Windows and Linux (GitHub Actions CI).
"""

import hashlib
import importlib.util
import json
import shutil
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_update  # noqa: E402


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_sandbox(base_dir, app_src):
    """Create a minimal synthetic DrugLab_051 installation directory."""
    install_root = base_dir / "DrugLab_051"
    app_dir = install_root / "app"
    db_dir = install_root / "database"
    app_dir.mkdir(parents=True, exist_ok=True)
    db_dir.mkdir(parents=True, exist_ok=True)

    for p in app_src.iterdir():
        if p.is_file():
            shutil.copy2(str(p), str(app_dir / p.name))

    (install_root / "DrugLab-0.5.2.txt").write_text("0.5.2\n", encoding="ascii")
    (app_dir / "demo.html").write_text("<!-- synthetic demo placeholder -->\n", encoding="utf-8")
    (db_dir / "catalog.sqlite3").write_bytes(b"SQLite format 3\x00synthetic-baseline-db")
    return install_root


def assert_payload_matches(app_dir, expected_hashes):
    for name, expected in expected_hashes.items():
        p = app_dir / name
        assert p.is_file(), "缺少文件: {}".format(name)
        assert sha256_file(p) == expected, "哈希不匹配: {}".format(name)


def main():
    current_ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    baseline_file = ROOT / "updater" / "baselines" / "{}.json".format(current_ver)

    with tempfile.TemporaryDirectory(prefix="druglab_stage_") as raw_tmp:
        tmp = Path(raw_tmp).resolve()

        # 1. Verify current baseline hashes match repo app/ when baseline file exists
        if baseline_file.is_file():
            recorded = json.loads(baseline_file.read_text(encoding="utf-8"))
            assert_payload_matches(ROOT / "app", recorded)
            print("[PASS] 仓库 app/ 与基线 updater/baselines/{}.json 逐字节一致".format(current_ver))

        # 2. Build a synthetic next-version candidate from current app/ without any historical zips
        cur_baseline_path = tmp / "current_baseline.json"
        if baseline_file.is_file():
            cur_keys = list(json.loads(baseline_file.read_text(encoding="utf-8")).keys())
        else:
            latest = build_update.list_default_latest_baseline()
            _, latest_map = build_update.load_baseline(latest)
            cur_keys = list(latest_map.keys())

        cur_hashes = {k: sha256_file(ROOT / "app" / k) for k in cur_keys}
        cur_baseline_path.write_text(json.dumps(cur_hashes, indent=2), encoding="utf-8")

        next_app = tmp / "next_app"
        shutil.copytree(str(ROOT / "app"), str(next_app), ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        # Apply a harmless synthetic code change to verify real file replacement & rollback
        target_mod = next_app / "pose_qc614.py"
        target_mod.write_text(
            target_mod.read_text(encoding="utf-8") + "\n# synthetic stage_verify marker\n",
            encoding="utf-8",
        )

        out_dir = tmp / "dist"
        zip_path, sha_path, next_checks = build_update.build_package(
            version=current_ver + "-ci",
            from_versions=[str(cur_baseline_path)],
            app_dir=next_app,
            out_dir=out_dir,
        )
        assert sha256_file(zip_path) == sha_path.read_text(encoding="ascii").split()[0]

        # Inspect required zip contents
        with ZipFile(str(zip_path), "r") as z:
            names = set(z.namelist())
            tag = build_update.version_to_tag(current_ver + "-ci")
            prefix = "DrugLab_{}/".format(tag)
            for req in (
                prefix + "update.py",
                prefix + "checks.json",
                prefix + "Update_{}.cmd".format(tag),
                prefix + "Rollback.cmd",
                prefix + "Readme.txt",
                prefix + "v9_patch/apply_v9_poseqc_patch.py",
                prefix + "v9_patch/pose_qc_runner.py",
            ):
                assert req in names, "更新包缺少关键条目: {}".format(req)

        # 3. Extract into isolated sandbox & execute upgrade -> idempotent -> rollback -> reinstall
        sandbox_root = make_sandbox(tmp / "sandbox_ok", ROOT / "app")
        db_hash_before = sha256_file(sandbox_root / "database" / "catalog.sqlite3")
        with ZipFile(str(zip_path), "r") as z:
            z.extractall(str(sandbox_root))

        updater_mod = load_module(sandbox_root / ("DrugLab_" + tag) / "update.py", "dl_updater_ci")

        # 3a. Normal upgrade
        updater_mod.apply(sandbox_root, revert=False)
        assert_payload_matches(sandbox_root / "app", next_checks)
        assert sha256_file(sandbox_root / "database" / "catalog.sqlite3") == db_hash_before
        print("[PASS] 隔离沙盒升级成功且数据库哈希不变")

        # 3b. Repeat install (idempotency)
        updater_mod.apply(sandbox_root, revert=False)
        assert_payload_matches(sandbox_root / "app", next_checks)
        print("[PASS] 重复安装幂等校验通过")

        # 3c. Rollback
        updater_mod.apply(sandbox_root, revert=True)
        assert_payload_matches(sandbox_root / "app", cur_hashes)
        assert sha256_file(sandbox_root / "database" / "catalog.sqlite3") == db_hash_before
        print("[PASS] 回退成功且完全恢复到原版本")

        # 3d. Reinstall after rollback
        updater_mod.apply(sandbox_root, revert=False)
        assert_payload_matches(sandbox_root / "app", next_checks)
        print("[PASS] 回退后重新升级通过")

        # 4. Tamper guard: modified local file must block upgrade without touching app/
        tampered_root = make_sandbox(tmp / "sandbox_tampered", ROOT / "app")
        (tampered_root / "app" / "server.py").write_text("# tampered\n", encoding="utf-8")
        with ZipFile(str(zip_path), "r") as z:
            z.extractall(str(tampered_root))
        tampered_mod = load_module(tampered_root / ("DrugLab_" + tag) / "update.py", "dl_updater_tampered")
        blocked = False
        try:
            tampered_mod.apply(tampered_root, revert=False)
        except ValueError as err:
            blocked = "不匹配" in str(err)
        assert blocked, "本地文件被篡改时未拦截升级！"
        print("[PASS] 本地修改防覆盖拦截校验通过")

        # 5. Also verify building the real current version package (e.g. 0.6.17 -> 0.6.18) if previous baseline exists
        all_baselines = sorted(p.stem for p in (ROOT / "updater" / "baselines").glob("*.json"))
        prev_baselines = [b for b in all_baselines if b != current_ver]
        if prev_baselines:
            real_out = tmp / "real_dist"
            build_update.build_package(
                version=current_ver,
                from_versions=[prev_baselines[-1]],
                out_dir=real_out,
            )
            print("[PASS] 实版打包校验通过 ({} -> {})".format(prev_baselines[-1], current_ver))

    print("[OK  ] stage_verify 全流程演练通过（无历史 zip 依赖）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
