"""Upgrade existing V9 PoseBusters auto-QC hook to use exact V9 layout (self.web_jobs_dir() + poses_rel + fixed.pdb).

Usage on desktop:
  E:\\DrugLab_051\\app\\runtime\\python.exe fix_v9_poseqc_hook.py --apply --backfill dock_20261231_084941_550e8f
  (omit --apply for dry-run check)
"""
import argparse
import hashlib
import json
import py_compile
import re
import shutil
import subprocess
import time
from pathlib import Path

CORE_SCRIPTS = ("progestin_web.py", "md_web.py", "lan_accounts.py", "task_center.py")

NEW_HELPER = '''# --- DrugLab PoseBusters auto-QC hook (v2 exact V9 layout) ---
def _dl_probe_posebusters():
    import subprocess as _sp
    from pathlib import Path as _P
    site = _P(r"E:\\DrugLab_051\\models\\poseqc\\site")
    py = _P(r"E:\\DrugLab_051\\app\\runtime\\python.exe")
    if not site.is_dir() or not py.is_file():
        return dict(available=False, path=None, version=None)
    code = "import sys; sys.path.insert(0, sys.argv[1]); import posebusters; print(getattr(posebusters,'__version__','installed'))"
    try:
        r = _sp.run([str(py), "-B", "-X", "utf8", "-c", code, str(site)],
                    stdout=_sp.PIPE, stderr=_sp.PIPE, timeout=15)
        ver = r.stdout.decode("utf-8", errors="replace").strip()
        if r.returncode == 0 and ver:
            return dict(available=True, path=str(site), version=ver[:28])
    except Exception:
        pass
    return dict(available=False, path=None, version=None)


def _dl_build_poseqc_manifest(job_dir, job_doc):
    from pathlib import Path as _P
    jdir = _P(job_dir)
    wf_root = jdir.parent.parent  # results/progestin_workflow
    results = job_doc.get("results") or []
    poses_manifest = []
    for idx, row in enumerate(results[:200]):
        rec = str(row.get("receptor_id") or row.get("receptor") or "")
        lig = str(row.get("ligand_id") or row.get("ligand") or "")
        eng = str(row.get("engine") or "vina")
        seed = row.get("seed")
        lig_file = None
        poses_rel = row.get("poses_rel")
        if poses_rel:
            cand = wf_root / str(poses_rel).replace("/", "\\\\")
            if cand.is_file():
                lig_file = cand
        if lig_file is None:
            rdir = jdir / "runs" / f"{rec}__{lig}__{eng}__seed{seed}"
            for name in ("poses.sdf", "poses.pdbqt"):
                if (rdir / name).is_file():
                    lig_file = rdir / name
                    break
        if lig_file is None:
            continue
        rec_file = None
        rd_dir = jdir / "receptors" / rec / "rd"
        for cand in (
            rd_dir / "fixed.pdb",
            rd_dir / "input.pdb",
            rd_dir / "prepared.pdbqt",
            lig_file.parent / "receptor.pdb",
            lig_file.parent / "receptor.pdbqt",
        ):
            if cand.is_file():
                rec_file = cand
                break
        if rec_file is None:
            continue
        # Docking-only mode runs PoseBusters only (PoseGate belongs to V9 MD preflight)
        poses_manifest.append(dict(
            run=idx, ligand=lig, receptor=rec, engine=eng, seed=seed,
            receptor_pdb=str(rec_file), ligand_sdf=str(lig_file),
            pose_gate=None,
        ))
    return poses_manifest


def _dl_run_auto_pose_qc(job_dir, job_doc, log_fn=None):
    import json as _json, subprocess as _sp
    from pathlib import Path as _P
    try:
        py = _P(r"E:\\DrugLab_051\\app\\runtime\\python.exe")
        site = _P(r"E:\\DrugLab_051\\models\\poseqc\\site")
        runner = _P(__file__).resolve().parent / "pose_qc_runner.py"
        if not (py.is_file() and site.is_dir() and runner.is_file()):
            if log_fn:
                log_fn("PoseBusters 自动质检跳过：缺少 python/site/runner。")
            return False
        jdir = _P(job_dir)
        if not jdir.is_dir():
            if log_fn:
                log_fn("PoseBusters 自动质检跳过：作业目录不存在。")
            return False
        poses_manifest = _dl_build_poseqc_manifest(jdir, job_doc)
        if not poses_manifest:
            if log_fn:
                log_fn("PoseBusters 自动质检：未定位到可检查的构象文件（不影响对接结果）。")
            return False
        mf = jdir / "pose_qc_manifest.json"
        out_qc = jdir / "pose_qc.json"
        mf.write_text(_json.dumps({"poses": poses_manifest}, ensure_ascii=False, indent=2), encoding="utf-8")
        proc = _sp.run(
            [str(py), "-B", "-X", "utf8", str(runner), "--site", str(site), "--manifest", str(mf), "--out", str(out_qc)],
            stdout=_sp.PIPE, stderr=_sp.PIPE, timeout=300,
        )
        if proc.returncode == 0 and out_qc.is_file():
            if log_fn:
                log_fn(f"PoseBusters 自动质检完成（{len(poses_manifest)} 个构象），已生成 pose_qc.json。")
            return True
        if log_fn:
            err = proc.stderr.decode("utf-8", errors="replace").strip()[:160]
            log_fn("PoseBusters 自动质检跳过：" + (err or f"exit={proc.returncode}"))
        return False
    except Exception as _exc:
        if log_fn:
            log_fn("PoseBusters 自动质检异常（不影响对接结果）：{}".format(str(_exc)[:140]))
        return False
# --- End DrugLab PoseBusters auto-QC hook ---'''

NEW_HOOK2 = """                if task['kind'] == 'dock':
                    try:
                        _dl_path = self.web_jobs_dir() / job_id
                        _dl_run_auto_pose_qc(_dl_path, self.jobs[job_id], lambda msg: self._log(job_id, msg))
                    except Exception as _dl_err:
                        self._log(job_id, 'PoseBusters 自动质检钩子异常：{}'.format(str(_dl_err)[:140]))"""


def sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def find_v9_web() -> Path:
    for cand in (Path(r"E:\docking\docking_web_windows"), Path(r"E:\docking")):
        if (cand / "scripts" / "integrated_v9.json").is_file():
            return cand
    raise FileNotFoundError("未找到 V9 目录（scripts/integrated_v9.json）")


def patch_source(src: str) -> str:
    helper_re = re.compile(
        r"# --- DrugLab PoseBusters auto-QC hook.*?# --- End DrugLab PoseBusters auto-QC hook ---",
        re.S,
    )
    hook2_re = re.compile(
        r"                if task\['kind'\] == 'dock':.*?(?=\r?\n                with self\.lock:)",
        re.S,
    )
    if not helper_re.search(src):
        raise AssertionError("未找到旧版 _dl_run_auto_pose_qc 钩子函数块")
    if not hook2_re.search(src):
        raise AssertionError("未找到旧版对接完成 HOOK2 块")
    out = helper_re.sub(lambda _m: NEW_HELPER, src, count=1)
    out = hook2_re.sub(lambda _m: NEW_HOOK2, out, count=1)
    return out


def backfill_job(web: Path, job_id: str):
    scripts = web / "scripts"
    runner = scripts / "pose_qc_runner.py"
    py = Path(r"E:\DrugLab_051\app\runtime\python.exe")
    site = Path(r"E:\DrugLab_051\models\poseqc\site")
    jdir = web / "results" / "progestin_workflow" / "web_jobs" / job_id
    jfile = jdir / "job.json"
    if not jfile.is_file():
        raise FileNotFoundError(f"未找到作业文件: {jfile}")
    job_doc = json.loads(jfile.read_text(encoding="utf-8-sig"))
    wf_root = jdir.parent.parent
    manifest = []
    for idx, row in enumerate((job_doc.get("results") or [])[:200]):
        rec = str(row.get("receptor_id") or row.get("receptor") or "")
        lig = str(row.get("ligand_id") or row.get("ligand") or "")
        eng = str(row.get("engine") or "vina")
        seed = row.get("seed")
        lig_file = None
        if row.get("poses_rel"):
            c = wf_root / str(row["poses_rel"]).replace("/", "\\")
            if c.is_file():
                lig_file = c
        if lig_file is None:
            rdir = jdir / "runs" / f"{rec}__{lig}__{eng}__seed{seed}"
            for name in ("poses.sdf", "poses.pdbqt"):
                if (rdir / name).is_file():
                    lig_file = rdir / name
                    break
        rd_dir = jdir / "receptors" / rec / "rd"
        rec_file = next((c for c in (rd_dir / "fixed.pdb", rd_dir / "input.pdb", rd_dir / "prepared.pdbqt") if c.is_file()), None)
        if lig_file and rec_file:
            manifest.append(dict(run=idx, ligand=lig, receptor=rec, engine=eng, seed=seed, receptor_pdb=str(rec_file), ligand_sdf=str(lig_file), pose_gate=None))
    if not manifest:
        raise RuntimeError(f"未能从 {job_id} 定位任何构象文件")
    mf = jdir / "pose_qc_manifest.json"
    out_qc = jdir / "pose_qc.json"
    mf.write_text(json.dumps({"poses": manifest}, ensure_ascii=False, indent=2), encoding="utf-8")
    proc = subprocess.run([str(py), "-B", "-X", "utf8", str(runner), "--site", str(site), "--manifest", str(mf), "--out", str(out_qc)],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)
    print(proc.stdout.decode("utf-8", errors="replace").strip())
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode("utf-8", errors="replace").strip()[:400])
    print(out_qc.read_text(encoding="utf-8"))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--backfill", default="")
    args = ap.parse_args()

    web = find_v9_web()
    scripts = web / "scripts"
    pw_file = scripts / "progestin_web.py"
    mark_file = scripts / "integrated_v9.json"
    src = pw_file.read_text(encoding="utf-8-sig")
    patched = patch_source(src)

    if not args.apply:
        print("[DRY-RUN] 两个旧版锚点均精确匹配！加上 --apply 即可升级为 V9 精确路径版钩子并更新哈希。")
        return

    backup = web / "backups" / f"before_poseqc_v2_{int(time.time())}"
    backup.mkdir(parents=True, exist_ok=True)
    shutil.copy2(pw_file, backup / "progestin_web.py")
    shutil.copy2(mark_file, backup / "integrated_v9.json")

    runner_src = Path(__file__).resolve().parent / "pose_qc_runner.py"
    if runner_src.is_file():
        shutil.copy2(runner_src, scripts / "pose_qc_runner.py")

    tmp = pw_file.with_suffix(".py.tmp")
    tmp.write_text(patched, encoding="utf-8")
    py_compile.compile(str(tmp), doraise=True)
    tmp.replace(pw_file)

    mark = json.loads(mark_file.read_text(encoding="utf-8-sig"))
    files = dict(mark.get("files") or {})
    for name in CORE_SCRIPTS:
        fp = scripts / name
        if fp.is_file():
            files[name] = sha256_file(fp)
    mark["files"] = files
    tmp_m = mark_file.with_suffix(".json.tmp")
    tmp_m.write_text(json.dumps(mark, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_m.replace(mark_file)

    print(f"OK: 已备份至 {backup}")
    print("OK: progestin_web.py 已升级为 self.web_jobs_dir() + poses_rel + receptors/{rec}/rd/fixed.pdb")
    print("OK: 已通过 py_compile 并更新 integrated_v9.json SHA-256")

    if args.backfill:
        print(f"\n正在为 {args.backfill} 补跑 PoseBusters...")
        backfill_job(web, args.backfill)


if __name__ == "__main__":
    main()
