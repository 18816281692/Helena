"""Isolated DiffDock AI pose prediction adapter for V9 (DrugLab 0.6.14 contract).

Runs DiffDock in its own dedicated GPU environment (e.g., E:\\docking\\envs\\diffdock)
so it never conflicts with WSL2 DockingMD GROMACS or Windows AutoDock/Vina environments.

Safety: checks GPU / MD busy guard before launching DiffDock inference.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path


def check_gpu_idle():
    """Refuse to start DiffDock while WSL2 DockingMD is actively running."""
    try:
        out = subprocess.check_output(["wsl.exe", "--list", "--running", "--quiet"], timeout=8)
        text = out.decode("utf-16-le" if b"\0" in out else "utf-8-sig", errors="ignore").lower()
        if "dockingmd" in text:
            raise RuntimeError("DockingMD 正在运行，已暂缓启动 DiffDock，避免与 GROMACS 争抢 RTX 4070 显存。")
    except FileNotFoundError:
        pass


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--diffdock-dir", type=Path, required=True, help="Local DiffDock repo path")
    ap.add_argument("--protein-pdb", type=Path, required=True)
    ap.add_argument("--ligand-smiles", type=str, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--samples", type=int, default=10)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    check_gpu_idle()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = args.out_dir / "diffdock_input.csv"
    csv_path.write_text(
        f"complex_name,protein_path,ligand_description,protein_sequence\n"
        f"pose,{args.protein_pdb},{args.ligand_smiles},\n",
        encoding="utf-8",
    )
    cmd = [
        sys.executable,
        str(args.diffdock_dir / "inference.py"),
        "--protein_ligand_csv", str(csv_path),
        "--out_dir", str(args.out_dir),
        "--samples_per_complex", str(args.samples),
        "--inference_steps", "20",
        "--actual_steps", "18",
        "--no_final_step_noise",
    ]
    subprocess.run(cmd, cwd=str(args.diffdock_dir), check=True)
    # Emit normalized summary stub; V9 parses rank1_confidence*.sdf & invokes pose_qc_runner.py
    summary = {
        "engine": "diffdock",
        "ai_pose": True,
        "seed": args.seed,
        "samples": args.samples,
        "out_dir": str(args.out_dir),
    }
    (args.out_dir / "diffdock_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
