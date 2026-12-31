"""Unified PoseGate + PoseBusters conformer QC & DiffDock status helper (DrugLab 0.6.14).

Design guarantees:
- Works safely even when DiffDock / PoseBusters are NOT yet deployed on the desktop.
- Never fakes a "passed" result; unverified poses are explicitly marked 'unverified'.
- Never modifies V9 scripts, integrated_v9.json, or WSL2/DockingMD GROMACS environments.
"""
import json
import re
import subprocess
import sys
import threading
from pathlib import Path

from catalog import require

PB_LABELS = {
    "mol_pred_loaded": "配体构象加载",
    "sanitizable": "化学结构可净化",
    "all_atoms_connected": "原子完整连通",
    "bond_lengths": "键长合理性",
    "bond_angles": "键角合理性",
    "internal_steric_clash": "分子内空间碰撞",
    "aromatic_ring_flatness": "芳香环平面性",
    "double_bond_flatness": "双键平面性",
    "internal_energy": "内部构象能量比",
    "protein_ligand_maximum_distance": "蛋白–配体最大距离",
    "minimum_distance_to_protein": "蛋白–配体最小距离",
    "volume_overlap_with_protein": "蛋白–配体体积重叠",
    "stereo_preserved": "立体化学构型保留",
}

_PROBE_CACHE = {}
_PROBE_LOCK = threading.Lock()


def probe_posebusters(db, force=False):
    """Detect optional local PoseBusters environment under models/poseqc/site (no GPU / no WSL)."""
    root_key = str(Path(db.root).resolve())
    with _PROBE_LOCK:
        if not force and root_key in _PROBE_CACHE:
            return dict(_PROBE_CACHE[root_key])
    site = Path(db.root) / "models" / "poseqc" / "site"
    if not site.is_dir():
        info = {"available": False, "version": "", "source": "local", "note": "尚未部署独立 PoseBusters 环境"}
    else:
        code = "import sys; sys.path.insert(0, sys.argv[1]); import posebusters; print(getattr(posebusters,'__version__','installed'))"
        try:
            proc = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-c", code, str(site)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=20,
                creationflags=getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
            ver = proc.stdout.decode("utf-8", errors="replace").strip()
            if proc.returncode == 0 and ver:
                info = {"available": True, "version": ver[:28], "source": "local", "note": "已就绪"}
            else:
                info = {"available": False, "version": "", "source": "local", "note": "poseqc 目录未通过导入检查"}
        except Exception:
            info = {"available": False, "version": "", "source": "local", "note": "PoseBusters 探测失败"}
    with _PROBE_LOCK:
        _PROBE_CACHE[root_key] = dict(info)
    return info


def _normalize_bool(val):
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        lo = val.strip().lower()
        if lo in ("true", "pass", "passed", "ok", "1"):
            return True
        if lo in ("false", "fail", "failed", "0"):
            return False
    return None


def normalize_pose_qc(raw_pose, fallback_gate=None, scope="both"):
    """Normalize PoseGate + PoseBusters metadata for one docking run/pose.

    scope:
      - "dock": evaluate strictly by PoseBusters (docking-only mode; never returns 'partial')
      - "md": evaluate strictly by PoseGate (MD-only mode; never returns 'partial')
      - "both": require both PoseGate and PoseBusters (combined dock+MD mode)
    """
    scope = scope if scope in ("dock", "md", "both") else "both"
    qc = raw_pose.get("pose_qc") if isinstance(raw_pose.get("pose_qc"), dict) else {}
    pg_raw = qc.get("pose_gate") if isinstance(qc.get("pose_gate"), dict) else None
    pb_raw = qc.get("posebusters") if isinstance(qc.get("posebusters"), dict) else None
    if pb_raw is None and isinstance(raw_pose.get("posebusters"), dict):
        pb_raw = raw_pose["posebusters"]

    # PoseGate normalization
    if pg_raw is not None:
        pg_pass = _normalize_bool(pg_raw.get("passed", pg_raw.get("ok")))
        pg_reasons = [str(x)[:160] for x in (pg_raw.get("reasons") or pg_raw.get("failed_items") or []) if x]
        pg = {"checked": pg_pass is not None, "passed": pg_pass, "reasons": pg_reasons[:12]}
    elif fallback_gate is not None:
        pg_pass = _normalize_bool(fallback_gate)
        pg = {"checked": pg_pass is not None, "passed": pg_pass, "reasons": []}
    else:
        pg = {"checked": False, "passed": None, "reasons": []}

    # PoseBusters normalization
    if pb_raw is not None:
        raw_checks = pb_raw.get("checks") if isinstance(pb_raw.get("checks"), dict) else {}
        checks = {}
        failed_items = []
        for k, label in PB_LABELS.items():
            if k in raw_checks:
                ok = _normalize_bool(raw_checks[k])
                checks[k] = ok
                if ok is False:
                    failed_items.append(label)
        for extra in (pb_raw.get("failed_items") or []):
            s = str(extra)[:100]
            if s and s not in failed_items:
                failed_items.append(s)
        pb_pass = _normalize_bool(pb_raw.get("passed", pb_raw.get("all_passed")))
        if pb_pass is None and checks:
            vals = [v for v in checks.values() if v is not None]
            pb_pass = all(vals) if vals else None
        pb = {
            "checked": pb_pass is not None or bool(checks),
            "passed": pb_pass,
            "version": str(pb_raw.get("version") or "")[:28],
            "checks": checks,
            "failed_items": failed_items[:16],
        }
    else:
        pb = {"checked": False, "passed": None, "version": "", "checks": {}, "failed_items": []}

    # Overall verdict respects selected scope (never fakes pass when unverified)
    if scope == "dock":
        if pb["passed"] is False:
            overall = "failed"
        elif pb["checked"] and pb["passed"] is True:
            overall = "passed"
        else:
            overall = "unverified"
    elif scope == "md":
        if pg["passed"] is False:
            overall = "failed"
        elif pg["checked"] and pg["passed"] is True:
            overall = "passed"
        else:
            overall = "unverified"
    else:
        if pg["passed"] is False or pb["passed"] is False:
            overall = "failed"
        elif pg["checked"] and pb["checked"] and pg["passed"] is True and pb["passed"] is True:
            overall = "passed"
        elif (pg["checked"] and pg["passed"] is True) or (pb["checked"] and pb["passed"] is True):
            overall = "partial"
        else:
            overall = "unverified"

    return {"poseGate": pg, "poseBusters": pb, "overall": overall, "scope": scope}


def external_has_pose_gate(external_qc):
    """Return True when external pose_qc.json actually contains checked PoseGate results."""
    if not isinstance(external_qc, dict):
        return False
    for item in (external_qc.get("poses") or []):
        if not isinstance(item, dict):
            continue
        qc = item.get("pose_qc") if isinstance(item.get("pose_qc"), dict) else {}
        pg = qc.get("pose_gate") if isinstance(qc.get("pose_gate"), dict) else None
        if pg and _normalize_bool(pg.get("passed", pg.get("ok"))) is not None:
            return True
    return False


def summarize_job_qc(poses, external_qc=None, scope="both"):
    """Build job-level conformer QC summary attached to docking run_records."""
    scope = scope if scope in ("dock", "md", "both") else "both"
    ext_by_run = {}
    if isinstance(external_qc, dict):
        for item in (external_qc.get("poses") or []):
            if isinstance(item, dict) and type(item.get("run")) == int:
                ext_by_run[item["run"]] = item
    counts = {"total": len(poses), "passed": 0, "partial": 0, "failed": 0, "unverified": 0, "ai_poses": 0}
    items = []
    for p in poses:
        merged = dict(p)
        ext = ext_by_run.get(p.get("run"))
        if ext and not merged.get("pose_qc"):
            merged["pose_qc"] = ext.get("pose_qc") or ext
        qc = normalize_pose_qc(merged, scope=scope)
        p["qc614"] = qc
        counts[qc["overall"]] += 1
        if p.get("engine") == "diffdock" or p.get("ai_pose"):
            p["ai_pose"] = True
            counts["ai_poses"] += 1
        items.append({
            "run": p.get("run"),
            "ligand": p.get("ligand", ""),
            "receptor": p.get("receptor", ""),
            "engine": p.get("engine", "vina"),
            "seed": p.get("seed"),
            "ai_pose": bool(p.get("ai_pose")),
            "confidence": p.get("confidence"),
            "qc": qc,
        })
    return {
        "schema": "druglab.pose_qc.v1",
        "scope": scope,
        "counts": counts,
        "labels": PB_LABELS,
        "items": items[:200],
    }


def read_external_qc_file(job_dir):
    """Safely read optional sibling pose_qc.json generated by V9's PoseBusters+PoseGate runner."""
    path = Path(job_dir) / "pose_qc.json"
    if not path.is_file() or path.is_symlink():
        return None
    try:
        if path.stat().st_size > 4 * 1024 * 1024:
            return None
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        return doc if isinstance(doc, dict) else None
    except Exception:
        return None


def api(db, res_conn, u, d):
    op = d["op"]
    if op == "poseqc.status":
        local_pb = probe_posebusters(db)
        v9_cap = getattr(getattr(db, "v9", None), "cap", None) or {}
        return {
            "localPoseBusters": local_pb,
            "v9DiffDock": bool(v9_cap.get("diffdockReady")),
            "v9PoseBusters": bool(v9_cap.get("poseBustersReady")),
            "v9PoseGate": bool(v9_cap.get("poseGate")),
            "labels": PB_LABELS,
        }
    if op == "poseqc.inspect":
        import connectors, accounts
        t = connectors.task(db, d)
        require(accounts.rights(res_conn, u, t["id"]) or u["role"] in ("admin", "research", "guest"), "无权查看")
        jid = d.get("job")
        require(isinstance(jid, str) and re.fullmatch(r"dock_\d{8}_\d{6}_[a-f0-9]{6}", jid), "对接任务编号无效")
        found = connectors.load(db, t, "dock", jid)
        require(found, "未找到该对接记录")
        rec = found[0]
        ext = read_external_qc_file(connectors.native_root(db) / jid)
        has_md = "md" in (t.get("tools") or []) or any(
            (r.get("source65") or {}).get("job") == jid
            for r in (connectors.load(db, t, "md") or [])
            if isinstance(r, dict)
        )
        scope = "both" if (has_md or external_has_pose_gate(ext)) else "dock"
        if ext and rec.get("poses65"):
            return summarize_job_qc(list(rec["poses65"]), ext, scope=scope)
        if rec.get("poses65"):
            return summarize_job_qc(list(rec["poses65"]), scope=scope)
        return rec.get("poseQC614") or summarize_job_qc([], scope=scope)
    raise ValueError("未知的构象质检操作")
