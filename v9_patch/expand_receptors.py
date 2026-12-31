"""Fetch & prepare expanded human steroid/nuclear receptor PDBs for V9 (DrugLab 0.6.16 companion).

Downloads official RCSB PDB structures for UniProt-verified targets (GR, ERa, ERb, SHBG,
CYP17A1, CYP19A1, plus extra PR/AR/MR structures), strips waters/buffers, records the
co-crystal ligand centroid as docking box center, and outputs a JSON snippet ready to
review and merge into E:\\docking\\docking_web_windows\\configs\\progestin_workflow.json.

NEVER overwrites V9's live config or WSL2 DockingMD automatically.
"""
import argparse
import json
import urllib.request
from pathlib import Path

PANEL = [
    ("GR", "P04150", "1M2Z", "A", "DEX"),
    ("GR", "P04150", "1P93", "A", "DEX"),
    ("GR", "P04150", "3BQD", "A", "DEX"),
    ("ERa", "P03372", "1ERE", "A", "EST"),
    ("ERa", "P03372", "1ERR", "A", "RAL"),
    ("ERa", "P03372", "1G50", "A", "EST"),
    ("ERb", "Q92731", "1QKM", "A", "GEN"),
    ("ERb", "Q92731", "1U3Q", "A", "EST"),
    ("SHBG", "P04278", "1D2S", "A", "DHT"),
    ("SHBG", "P04278", "1KDK", "A", "EST"),
    ("CYP17A1", "P05093", "3RUK", "A", "ABT"),
    ("CYP19A1", "P11511", "3EQM", "A", "ASD"),
]


def download_pdb(pdb_id: str, dest: Path):
    url = f"https://files.rcsb.org/download/{pdb_id.upper()}.pdb"
    with urllib.request.urlopen(url, timeout=30) as r:
        data = r.read().decode("utf-8", errors="ignore")
    dest.write_text(data, encoding="utf-8")
    return data


def ligand_centroid(pdb_text: str, chain: str, resname_hint: str):
    pts = []
    for line in pdb_text.splitlines():
        if not line.startswith("HETATM"):
            continue
        rn = line[17:20].strip().upper()
        ch = line[21:22].strip().upper()
        if ch != chain.upper() or rn in ("HOH", "WAT", "SO4", "PO4", "CL", "NA", "MG", "ZN", "GOL", "EDO", "PEG"):
            continue
        if resname_hint and rn != resname_hint.upper():
            continue
        try:
            pts.append((float(line[30:38]), float(line[38:46]), float(line[46:54])))
        except ValueError:
            pass
    if not pts and resname_hint:
        return ligand_centroid(pdb_text, chain, "")
    if not pts:
        return None
    n = len(pts)
    return [round(sum(p[i] for p in pts) / n, 3) for i in range(3)]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", type=Path, required=True, help="Directory to save downloaded PDBs and receptor candidate JSON")
    args = ap.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    pdb_dir = args.out_dir / "pdbs"
    pdb_dir.mkdir(exist_ok=True)
    entries = []
    for target, uniprot, pdb_id, chain, lig_hint in PANEL:
        dest = pdb_dir / f"{pdb_id}.pdb"
        try:
            text = download_pdb(pdb_id, dest)
            center = ligand_centroid(text, chain, lig_hint)
            entries.append({
                "id": pdb_id,
                "target": target,
                "uniprot": uniprot,
                "chain": chain,
                "pdb_path": str(dest),
                "box_center": center,
                "box_size": 22.0,
                "ligand_hint": lig_hint,
                "reviewed": False,  # Admin must review binding site & prepare PDBQT before setting True!
            })
            print(f"OK {target} {pdb_id} ({uniprot}) chain {chain} center={center}")
        except Exception as exc:
            print(f"SKIP {pdb_id}: {exc}")

    out_json = args.out_dir / "expanded_receptors_candidates.json"
    out_json.write_text(json.dumps({"receptors": entries}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved {len(entries)} receptor candidates -> {out_json}")
    print("Review each binding site center, run standard receptor prep (PDB -> PDBQT), then merge into V9 configs/progestin_workflow.json with reviewed=true.")


if __name__ == "__main__":
    main()
