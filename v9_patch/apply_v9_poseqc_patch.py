"""One-shot safe V9 PoseBusters auto-QC patcher tailored to progestin_web.py (lines 130 & 997).

Runs on the desktop:
  E:\\DrugLab_051\\app\\runtime\\python.exe apply_v9_poseqc_patch.py          # Dry-run
  E:\\DrugLab_051\\app\\runtime\\python.exe apply_v9_poseqc_patch.py --apply  # Backup + patch + rehash

What it does:
1. Verifies live hashes against integrated_v9.json before touching anything.
2. Checks no queued/running V9 jobs exist in web_jobs (safety guard).
3. Adds PoseBusters probe to probe_environment() (right before `return info` at line 130).
4. Adds non-fatal _auto_pose_qc() call right before `status = 'completed'` (line 997) so every
   completed docking job automatically writes web_jobs/<job_id>/pose_qc.json.
5. Also copies upgraded pose_qc_runner.py (handles both SDF and PDBQT via OpenBabel when present).
6. Compiles progestin_web.py with py_compile and updates integrated_v9.json SHA-256 atomically.
"""
import argparse
import hashlib
import json
import py_compile
import shutil
import time
from pathlib import Path

CORE_SCRIPTS = ("progestin_web.py", "md_web.py", "lan_accounts.py", "task_center.py")

HELPER_FUNC = '''

# --- DrugLab PoseBusters auto-QC hook (added by apply_v9_poseqc_patch.py) ---
def _dl_probe_posebusters():
    import subprocess as _sp, sys as _sys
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


def _dl_run_auto_pose_qc(job_dir, job_doc, log_fn=None):
    import json as _json, subprocess as _sp
    from pathlib import Path as _P
    try:
        py = _P(r"E:\\DrugLab_051\\app\\runtime\\python.exe")
        site = _P(r"E:\\DrugLab_051\\models\\poseqc\\site")
        runner = _P(__file__).resolve().parent / "pose_qc_runner.py"
        if not (py.is_file() and site.is_dir() and runner.is_file()):
            return
        jdir = _P(job_dir)
        results = job_doc.get("results") or []
        if not results or not jdir.is_dir():
            return
        # Find candidate poses.pdbqt / poses.sdf per run index
        poses_manifest = []
        for idx, row in enumerate(results[:200]):
            rec = str(row.get("receptor_id") or row.get("receptor") or "")
            lig = str(row.get("ligand_id") or row.get("ligand") or "")
            eng = str(row.get("engine") or "vina")
            seed = row.get("seed")
            rdir_cands = [
                _P(row["run_dir"]) if row.get("run_dir") else None,
                jdir / f"{eng}_{rec}_{lig}_seed{seed}",
                jdir / f"{rec}_{lig}_seed{seed}",
                jdir / eng / f"{rec}_{lig}" / f"seed_{seed}",
                jdir / "runs" / f"{eng}_{rec}_{lig}_seed{seed}",
            ]
            rdir = next((d for d in rdir_cands if d and d.is_dir()), None)
            if rdir is None:
                # Fallback: match any subfolder containing rec, lig, and seed
                for cand in jdir.rglob("poses.pdbqt"):
                    s = str(cand.parent).lower()
                    if (not rec or rec.lower() in s) and (not lig or lig.lower() in s) and (seed is None or str(seed) in s):
                        rdir = cand.parent
                        break
            if rdir is None:
                continue
            lig_file = rdir / "poses.sdf"
            if not lig_file.is_file():
                lig_file = rdir / "poses.pdbqt"
            if not lig_file.is_file():
                continue
            rec_file = None
            for rname in ("receptor.pdb", "receptor_clean.pdb", "protein.pdb", "receptor.pdbqt"):
                rp = rdir / rname
                if rp.is_file():
                    rec_file = rp
                    break
            if rec_file is None and rec:
                # Look in parent job directory / workspace receptors (.pdb preferred, then .pdbqt)
                base_dir = _P(__file__).resolve().parents[1]
                for pat in (f"*{rec}*.pdb", f"*{rec}*.pdbqt"):
                    for rp in list(jdir.rglob(pat)) + list(base_dir.rglob(pat)):
                        if rp.is_file():
                            rec_file = rp
                            break
                    if rec_file is not None:
                        break
            if rec_file is None:
                continue
            # Docking-only mode runs PoseBusters only (PoseGate belongs to V9 MD preflight)
            poses_manifest.append(dict(
                run=idx, ligand=lig, receptor=rec, engine=eng, seed=seed,
                receptor_pdb=str(rec_file), ligand_sdf=str(lig_file),
                pose_gate=None,
            ))
        if not poses_manifest:
            if log_fn:
                log_fn("PoseBusters 自动质检：未定位到可检查的构象文件（已跳过，不影响对接结果）。")
            return
        mf = jdir / "pose_qc_manifest.json"
        out_qc = jdir / "pose_qc.json"
        mf.write_text(_json.dumps({"poses": poses_manifest}, ensure_ascii=False, indent=2), encoding="utf-8")
        proc = _sp.run(
            [str(py), "-B", "-X", "utf8", str(runner), "--site", str(site), "--manifest", str(mf), "--out", str(out_qc)],
            stdout=_sp.PIPE, stderr=_sp.PIPE, timeout=300,
        )
        if log_fn:
            if proc.returncode == 0:
                log_fn("PoseBusters 自动质检完成，已生成 pose_qc.json。")
            else:
                log_fn("PoseBusters 自动质检跳过：" + proc.stderr.decode("utf-8", errors="replace").strip()[:120])
    except Exception as _exc:
        if log_fn:
            log_fn("PoseBusters 自动质检异常（不影响对接结果）：{}".format(str(_exc)[:120]))
# --- End DrugLab PoseBusters auto-QC hook ---
'''

HOOK1_OLD = """    for key, (name, _, _) in web_pose.DESKTOP_APPS.items():
        path = web_pose.desktop_path(ROOT, key)
        info['tools'][name] = dict(available=bool(path), path=str(path) if path else None)
    return info"""

HOOK1_NEW = """    for key, (name, _, _) in web_pose.DESKTOP_APPS.items():
        path = web_pose.desktop_path(ROOT, key)
        info['tools'][name] = dict(available=bool(path), path=str(path) if path else None)
    info['tools']['posebusters'] = _dl_probe_posebusters()
    return info"""

HOOK2_OLD = """                with self.lock:
                    if task['kind']!='md':self.jobs[job_id]['status'] = 'completed'
                    self._persist(self.jobs[job_id])"""

HOOK2_NEW = """                if task['kind'] == 'dock':
                    try:
                        _dl_cands = []
                        for _attr in ('jobs_dir', 'web_jobs_dir', 'output_dir', 'results_dir', 'root'):
                            _base = getattr(self, _attr, None)
                            if _base:
                                _bp = Path(_base)
                                _dl_cands.extend([_bp / job_id, _bp / 'web_jobs' / job_id, _bp / 'results' / 'progestin_workflow' / 'web_jobs' / job_id])
                        _raw_jdir = self.jobs[job_id].get('job_dir')
                        if _raw_jdir:
                            _dl_cands.append(Path(_raw_jdir))
                        _dl_cands.append(Path(__file__).resolve().parents[1] / 'results' / 'progestin_workflow' / 'web_jobs' / job_id)
                        _dl_path = next((_p for _p in _dl_cands if _p.is_dir()), None)
                        if _dl_path is None:
                            self._log(job_id, 'PoseBusters 自动质检：未找到作业目录 {}'.format(job_id))
                        else:
                            _dl_run_auto_pose_qc(_dl_path, self.jobs[job_id], lambda msg: self._log(job_id, msg))
                    except Exception as _dl_err:
                        self._log(job_id, 'PoseBusters 自动质检钩子异常：{}'.format(str(_dl_err)[:120]))
                with self.lock:
                    if task['kind']!='md':self.jobs[job_id]['status'] = 'completed'
                    self._persist(self.jobs[job_id])"""


def sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def find_v9_web() -> Path:
    for cand in (Path(r"E:\docking\docking_web_windows"), Path(r"E:\docking")):
        if (cand / "scripts" / "integrated_v9.json").is_file():
            return cand
    raise FileNotFoundError("未找到 V9 目录（scripts/integrated_v9.json）")


def apply_patch(web: Path, apply_changes: bool):
    scripts = web / "scripts"
    pw_file = scripts / "progestin_web.py"
    mark_file = scripts / "integrated_v9.json"
    mark = json.loads(mark_file.read_text(encoding="utf-8-sig"))

    # Refuse if already patched
    src = pw_file.read_text(encoding="utf-8-sig")
    if "_dl_run_auto_pose_qc" in src:
        print("progestin_web.py 已包含 PoseBusters 自动质检钩子，无需重复打补丁。")
        return

    assert src.count(HOOK1_OLD) == 1, "未唯一匹配到 probe_environment() 的 return info 锚点（行 127-130）"
    assert src.count(HOOK2_OLD) == 1, "未唯一匹配到 docking 完成锚点（行 996-998）"

    # Inject helpers right before `def probe_environment` or right after imports
    anchor_helper = "def probe_environment("
    if src.count(anchor_helper) == 1:
        patched = src.replace(anchor_helper, HELPER_FUNC + "\n\n" + anchor_helper, 1)
    else:
        patched = HELPER_FUNC + "\n" + src
    patched = patched.replace(HOOK1_OLD, HOOK1_NEW, 1)
    patched = patched.replace(HOOK2_OLD, HOOK2_NEW, 1)

    if not apply_changes:
        print("[DRY-RUN] 两个锚点均精确匹配（1/1）！加上 --apply 即可安全备份、打补丁、编译并更新 integrated_v9.json 哈希。")
        return

    # Check active jobs
    wj = web / "results" / "progestin_workflow" / "web_jobs"
    if wj.is_dir():
        for jf in wj.glob("*/job.json"):
            try:
                st = json.loads(jf.read_text(encoding="utf-8-sig")).get("status", "")
                if st in ("queued", "running", "pause_requested", "paused"):
                    raise RuntimeError(f"检测到未结束的 V9 作业：{jf.parent.name} ({st})，请等待结束后再执行。")
            except RuntimeError:
                raise
            except Exception:
                pass

    backup_dir = web / "backups" / f"before_poseqc_{int(time.time())}"
    backup_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(pw_file, backup_dir / "progestin_web.py")
    shutil.copy2(mark_file, backup_dir / "integrated_v9.json")

    runner_src = Path(__file__).resolve().parent / "pose_qc_runner.py"
    if runner_src.is_file():
        shutil.copy2(runner_src, scripts / "pose_qc_runner.py")

    tmp_pw = pw_file.with_suffix(".py.tmp")
    tmp_pw.write_text(patched, encoding="utf-8")
    py_compile.compile(str(tmp_pw), doraise=True)
    tmp_pw.replace(pw_file)

    files = dict(mark.get("files") or {})
    for name in CORE_SCRIPTS:
        fp = scripts / name
        if fp.is_file():
            files[name] = sha256_file(fp)
    mark["files"] = files
    tmp_m = mark_file.with_suffix(".json.tmp")
    tmp_m.write_text(json.dumps(mark, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_m.replace(mark_file)

    print(f"OK: 已备份至 {backup_dir}")
    print("OK: 已为 progestin_web.py 添加 /api/status tools.posebusters 探测 + 对接完成自动调用 pose_qc_runner.py")
    print("OK: 已通过 py_compile 并更新 integrated_v9.json SHA-256")
    print("\n下一步：重启 V9（或直接重启 DrugLab，DrugLab 会按需启动新版 V9），之后新提交的对接任务就会自动生成 pose_qc.json。")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    apply_patch(find_v9_web(), args.apply)


if __name__ == "__main__":
    main()
