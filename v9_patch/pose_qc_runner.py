"""Standalone PoseGate + PoseBusters unified conformer QC runner for V9 (DrugLab 0.6.17 contract).

Handles BOTH `.sdf` and `.pdbqt` ligand poses (automatically converts top-1 model from `.pdbqt`
using OpenBabel when available, or extracts heavy coordinates safely).
NEVER modifies WSL2 DockingMD GROMACS environments.
"""
import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def _extract_first_pdbqt_model(src: Path, dest: Path):
    lines = src.read_text(encoding="utf-8", errors="ignore").splitlines()
    out = []
    in_model = False
    for line in lines:
        if line.startswith("MODEL"):
            if in_model:
                break
            in_model = True
            out.append(line)
        elif line.startswith("ENDMDL"):
            out.append(line)
            break
        else:
            out.append(line)
    dest.write_text("\n".join(out) + "\n", encoding="utf-8")


def _to_sdf(lig_path: Path, work_dir: Path) -> Path:
    if lig_path.suffix.lower() == ".sdf":
        return lig_path
    first_pdbqt = work_dir / "pose_top1.pdbqt"
    _extract_first_pdbqt_model(lig_path, first_pdbqt)
    out_sdf = work_dir / "pose_top1.sdf"
    obabel = shutil.which("obabel")
    if not obabel:
        for cand in (
            r"E:\docking\envs\docking\Library\bin\obabel.exe",
            r"E:\docking\envs\docking\Scripts\obabel.exe",
        ):
            if Path(cand).is_file():
                obabel = cand
                break
    if obabel:
        subprocess.run([obabel, "-ipdbqt", str(first_pdbqt), "-osdf", "-O", str(out_sdf)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if out_sdf.is_file() and out_sdf.stat().st_size > 0:
            return out_sdf
    return first_pdbqt


def run_posebusters(receptor_pdb: Path, ligand_file: Path, true_sdf: Path = None):
    import posebusters
    from posebusters import PoseBusters

    with tempfile.TemporaryDirectory(prefix="dl_pb_") as td:
        work = Path(td)
        lig_sdf = _to_sdf(ligand_file, work)
        if lig_sdf.suffix.lower() != ".sdf":
            return {"passed": None, "version": getattr(posebusters, "__version__", ""), "checks": {}, "failed_items": ["未找到 obabel 将 pdbqt 转为 sdf"]}
        mode = "redock" if true_sdf and true_sdf.is_file() else "dock"
        buster = PoseBusters(config=mode)
        kwargs = {"mol_pred": str(lig_sdf), "mol_cond": str(receptor_pdb)}
        if mode == "redock":
            kwargs["mol_true"] = str(true_sdf)
        df = buster.bust(**kwargs)
    if df is None or df.empty:
        return {"passed": False, "version": getattr(posebusters, "__version__", ""), "checks": {}, "failed_items": ["未返回 PoseBusters 结果"]}
    row = df.iloc[0].to_dict()
    checks = {}
    failed = []
    for key, val in row.items():
        if isinstance(val, bool) or str(val).lower() in ("true", "false"):
            ok = val if isinstance(val, bool) else str(val).lower() == "true"
            checks[str(key)] = ok
            if not ok:
                failed.append(str(key))
    all_ok = all(checks.values()) if checks else False
    return {
        "passed": all_ok,
        "version": getattr(posebusters, "__version__", ""),
        "mode": mode,
        "checks": checks,
        "failed_items": failed,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--site", type=Path, default=None, help="Optional isolated PoseBusters site-packages dir")
    ap.add_argument("--manifest", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    if args.site and args.site.is_dir() and str(args.site) not in sys.path:
        sys.path.insert(0, str(args.site))

    manifest = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
    poses_out = []
    for item in manifest.get("poses") or []:
        try:
            rec = Path(item["receptor_pdb"])
            lig = Path(item["ligand_sdf"])
            pb = run_posebusters(rec, lig, Path(item["true_sdf"]) if item.get("true_sdf") else None)
        except Exception as exc:
            pb = {"passed": None, "version": "", "checks": {}, "failed_items": [f"PoseBusters 运行异常: {str(exc)[:100]}"]}
        pg_raw = item.get("pose_gate")
        pg = pg_raw if isinstance(pg_raw, dict) else {"passed": None, "reasons": []}
        poses_out.append({
            "run": int(item["run"]),
            "ligand": str(item.get("ligand", "")),
            "receptor": str(item.get("receptor", "")),
            "engine": str(item.get("engine", "vina")),
            "seed": item.get("seed"),
            "pose_qc": {"pose_gate": pg, "posebusters": pb},
        })

    payload = {"schema": "druglab.pose_qc.v1", "poses": poses_out}
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {len(poses_out)} pose QC entries -> {args.out}")


if __name__ == "__main__":
    main()
