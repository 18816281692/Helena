"""Isolated RDKit subprocess worker for DrugLab 0.6.11 (1A + 1B shared molecule core).

Reuses the RDKit package already installed inside models/admet-2.0.1/site (no new
desktop install, no GPU access, no changes to WSL2/DockingMD or V9).

Modes:
- `--probe`          : check RDKit version and optional modules (SA_Score, Murcko, AllChem)
- `--query-fp <file>`: compute Morgan FP on_bits + canonical SMILES + InChIKey for one query SMILES
- `--smarts <file>`  : run SMARTS substructure matching over a list of {key, smiles} items
- `<request.json>`   : full profile computation (2D SVG, 3D conformer + SDF, descriptors,
                       steroid 6-6-6-5 core check, Morgan FP, Murcko scaffold)
"""
import json
import math
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL_SITE = ROOT / "models" / "admet-2.0.1" / "site"
MAX_MOLECULES = 25
MAX_SMARTS_ITEMS = 2000
MAX_SVG_BYTES = 180_000
MAX_SDF_BYTES = 120_000
FP_RADIUS = 2
FP_NBITS = 2048
MAX_3D_ATOMS = 160


def _attach_site():
    if MODEL_SITE.is_dir() and str(MODEL_SITE) not in sys.path:
        sys.path.insert(0, str(MODEL_SITE))


def _load_sa_scorer():
    try:
        from rdkit.Contrib.SA_Score import sascorer
        return sascorer
    except Exception:
        pass
    try:
        from rdkit import RDConfig
        sa_dir = Path(RDConfig.RDContribDir) / "SA_Score"
        if (sa_dir / "sascorer.py").is_file() and str(sa_dir) not in sys.path:
            sys.path.insert(0, str(sa_dir))
            import sascorer  # type: ignore
            return sascorer
    except Exception:
        pass
    return None


def _probe():
    _attach_site()
    import rdkit
    from rdkit import Chem  # noqa: F401
    from rdkit.Chem import AllChem, Crippen, Descriptors, QED, rdMolDescriptors  # noqa: F401
    murcko_ok = False
    try:
        from rdkit.Chem.Scaffolds import MurckoScaffold  # noqa: F401
        murcko_ok = True
    except Exception:
        pass
    return {
        "ok": True,
        "rdkit": getattr(rdkit, "__version__", "unknown"),
        "sa_available": _load_sa_scorer() is not None,
        "murcko_available": murcko_ok,
        "fp_radius": FP_RADIUS,
        "fp_nbits": FP_NBITS,
    }


def _sanitize_svg(svg_text):
    if not isinstance(svg_text, str):
        return ""
    svg_text = re.sub(r"<script[\s\S]*?</script>", "", svg_text, flags=re.I)
    svg_text = re.sub(r"\son[a-z]+\s*=\s*(['\"]).*?\1", "", svg_text, flags=re.I)
    svg_text = svg_text.replace("<?xml version='1.0' encoding='iso-8859-1'?>", "").strip()
    if len(svg_text.encode("utf-8")) > MAX_SVG_BYTES:
        return ""
    return svg_text if svg_text.startswith("<svg") else ""


def _num(val, digits=4):
    try:
        f = float(val)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(f):
        return None
    return round(f, digits)


def _morgan_on_bits(mol, radius=FP_RADIUS, nbits=FP_NBITS):
    try:
        from rdkit.Chem import rdFingerprintGenerator
        gen = rdFingerprintGenerator.GetMorganGenerator(radius=radius, fpSize=nbits, includeChirality=True)
        bv = gen.GetFingerprint(mol)
        return sorted(int(i) for i in bv.GetOnBits())
    except Exception:
        from rdkit.Chem import AllChem
        bv = AllChem.GetMorganFingerprintAsBitVect(mol, radius, nBits=nbits, useChirality=True)
        return sorted(int(i) for i in bv.GetOnBits())


def _murcko_scaffolds(mol):
    try:
        from rdkit.Chem.Scaffolds import MurckoScaffold
        core = MurckoScaffold.GetScaffoldForMol(mol)
        if core is None or core.GetNumAtoms() == 0:
            return {"murcko_smiles": "", "murcko_generic_smiles": "", "is_acyclic": True}
        from rdkit import Chem
        m_smi = Chem.MolToSmiles(core, isomericSmiles=False, canonical=True)
        try:
            gen = MurckoScaffold.MakeScaffoldGeneric(core)
            g_smi = Chem.MolToSmiles(gen, isomericSmiles=False, canonical=True) if gen and gen.GetNumAtoms() else ""
        except Exception:
            g_smi = ""
        return {"murcko_smiles": m_smi, "murcko_generic_smiles": g_smi, "is_acyclic": False}
    except Exception:
        return {"murcko_smiles": "", "murcko_generic_smiles": "", "is_acyclic": False, "error": "骨架计算模块不可用"}


def _conformer_3d(mol):
    from rdkit import Chem
    from rdkit.Chem import AllChem
    if mol.GetNumHeavyAtoms() > MAX_3D_ATOMS:
        return None, f"重原子数超过 {MAX_3D_ATOMS}，跳过 3D 构象生成"
    try:
        m3 = Chem.AddHs(mol)
        params = AllChem.ETKDGv3()
        params.randomSeed = 42
        params.numThreads = 1
        code = AllChem.EmbedMolecule(m3, params)
        if code != 0:
            params.useRandomCoords = True
            code = AllChem.EmbedMolecule(m3, params)
        if code != 0:
            return None, "RDKit 3D 构象嵌入失败"

        method = "ETKDGv3"
        energy = None
        try:
            if AllChem.MMFFHasAllMoleculeParams(m3):
                props = AllChem.MMFFGetMoleculeProperties(m3, mmffVariant="MMFF94")
                if props is not None:
                    ff = AllChem.MMFFGetMoleculeForceField(m3, props)
                    if ff is not None:
                        ff.Minimize(maxIts=300)
                        energy = _num(ff.CalcEnergy(), 2)
                        method = "ETKDGv3 + MMFF94"
        except Exception:
            pass
        if energy is None:
            try:
                ff = AllChem.UFFGetMoleculeForceField(m3)
                if ff is not None:
                    ff.Minimize(maxIts=300)
                    energy = _num(ff.CalcEnergy(), 2)
                    method = "ETKDGv3 + UFF"
            except Exception:
                pass

        # Export SDF with hydrogens for external tools (PyMOL / ChimeraX)
        sdf = Chem.MolToMolBlock(m3)
        if len(sdf.encode("utf-8")) > MAX_SDF_BYTES:
            sdf = ""

        # Compact coordinate payload for the offline HTML5 canvas viewer (heavy atoms + polar H)
        m_view = Chem.RemoveHs(m3, implicitOnly=False, updateExplicitCount=False, sanitize=True)
        # Keep polar Hs only if user toggles; actually store heavy atoms only + chiral tags for crisp rotation
        chiral_map = dict(Chem.FindMolChiralCenters(m_view, includeUnassigned=True, useLegacyImplementation=False))
        conf = m_view.GetConformer()
        n = m_view.GetNumAtoms()
        xs, ys, zs = [], [], []
        for i in range(n):
            p = conf.GetAtomPosition(i)
            xs.append(p.x); ys.append(p.y); zs.append(p.z)
        cx = sum(xs) / n if n else 0.0
        cy = sum(ys) / n if n else 0.0
        cz = sum(zs) / n if n else 0.0
        atoms = []
        for i in range(n):
            a = m_view.GetAtomWithIdx(i)
            p = conf.GetAtomPosition(i)
            atoms.append({
                "el": a.GetSymbol(),
                "x": round(p.x - cx, 4),
                "y": round(p.y - cy, 4),
                "z": round(p.z - cz, 4),
                "chiral": chiral_map.get(i, ""),
            })
        bonds = []
        for b in m_view.GetBonds():
            bt = b.GetBondTypeAsDouble()
            order = 4 if b.GetIsAromatic() else (3 if bt >= 2.5 else (2 if bt >= 1.5 else 1))
            bonds.append([b.GetBeginAtomIdx(), b.GetEndAtomIdx(), order])

        return {
            "method": method,
            "energy": energy,
            "unit": "kcal/mol" if energy is not None else "",
            "seed": 42,
            "atoms": atoms,
            "bonds": bonds,
            "sdf": sdf,
        }, ""
    except Exception as exc:
        return None, f"3D 构象生成失败：{str(exc)[:90]}"


def _steroid_core(mol, chiral_all=None):
    """Exact topological check for the cyclopentanoperhydrophenanthrene (6-6-6-5) carbon core.

    Verifies 4 fused all-carbon rings A(6)-B(6)-C(6)-D(5) with bent phenanthrene fusion
    (an atom in A∩B is bonded to B∩C, and an atom in B∩C is bonded to C∩D).
    Handles saturated, unsaturated, aromatic A-ring (estrogens), and spiro derivatives.
    """
    ri = mol.GetRingInfo()
    atom_rings = [set(r) for r in ri.AtomRings()]
    six_rings = [r for r in atom_rings if len(r) == 6 and all(mol.GetAtomWithIdx(i).GetAtomicNum() == 6 for i in r)]
    five_rings = [r for r in atom_rings if len(r) == 5 and all(mol.GetAtomWithIdx(i).GetAtomicNum() == 6 for i in r)]
    if len(six_rings) < 3 or len(five_rings) < 1:
        return False, "未检出 6-6-6-5 全碳四环母核", {}

    def bonded(s1, s2):
        for a in s1:
            atom = mol.GetAtomWithIdx(a)
            for nb in atom.GetNeighbors():
                if nb.GetIdx() in s2:
                    return True
        return False

    for i, a in enumerate(six_rings):
        for j, b in enumerate(six_rings):
            if i == j:
                continue
            ab = a & b
            if len(ab) != 2:
                continue
            for k, c in enumerate(six_rings):
                if k in (i, j):
                    continue
                bc = b & c
                if len(bc) != 2 or (a & c):
                    continue
                if not bonded(ab, bc):
                    continue
                for d in five_rings:
                    cd = c & d
                    if len(cd) != 2 or (a & d) or (b & d):
                        continue
                    if not bonded(bc, cd):
                        continue
                    core_atoms = a | b | c | d
                    aromatic_a = all(mol.GetAtomWithIdx(idx).GetIsAromatic() for idx in a)
                    chiral_list = chiral_all if chiral_all is not None else []
                    chiral_core = sum(1 for idx, _ in chiral_list if idx in core_atoms)
                    unassigned_core = sum(1 for idx, lbl in chiral_list if idx in core_atoms and lbl == "?")
                    return True, "检出 6-6-6-5 甾体四环母核", {
                        "aromatic_a_ring": aromatic_a,
                        "core_atoms": len(core_atoms),
                        "chiral_core_total": chiral_core,
                        "chiral_core_unassigned": unassigned_core,
                    }
    return False, "环系拓扑不符合 6-6-6-5 甾体母核（可能为线性稠环或其他四环骨架）", {}


def _compute_one(item, rdkit_ver, sa_scorer):
    from rdkit import Chem
    from rdkit.Chem import Crippen, Descriptors, QED, rdMolDescriptors

    key = str(item.get("key") or "").strip()
    raw_smiles = str(item.get("smiles") or "").strip()
    expected_ik = str(item.get("inchikey") or "").strip().upper()
    out = {
        "key": key,
        "input_smiles": raw_smiles,
        "expected_inchikey": expected_ik,
        "rdkit_ver": rdkit_ver,
        "status": "rejected",
        "warnings": [],
        "error": "",
        "svg": "",
    }
    if not raw_smiles or len(raw_smiles) > 1000:
        out["error"] = "缺少或过长的 SMILES 结构式"
        return out
    mol = Chem.MolFromSmiles(raw_smiles)
    if mol is None:
        out["error"] = "RDKit 无法解析该 SMILES 结构式"
        return out

    try:
        frags = Chem.GetMolFrags(mol)
        multi_fragment = len(frags) > 1
        canonical = Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True)
        try:
            computed_ik = Chem.MolToInchiKey(mol) or ""
        except Exception:
            computed_ik = ""
        formula = rdMolDescriptors.CalcMolFormula(mol)
        chiral_all = Chem.FindMolChiralCenters(mol, includeUnassigned=True, useLegacyImplementation=False)
        chiral_total = len(chiral_all)
        chiral_unassigned = sum(1 for _, label in chiral_all if label == "?")
        chiral_assigned = chiral_total - chiral_unassigned

        mw = _num(Descriptors.MolWt(mol), 3)
        exact_mw = _num(Descriptors.ExactMolWt(mol), 4)
        logp = _num(Crippen.MolLogP(mol), 3)
        tpsa = _num(rdMolDescriptors.CalcTPSA(mol), 2)
        hbd = int(rdMolDescriptors.CalcNumHBD(mol))
        hba = int(rdMolDescriptors.CalcNumHBA(mol))
        rotb = int(rdMolDescriptors.CalcNumRotatableBonds(mol))
        rings = int(rdMolDescriptors.CalcNumRings(mol))
        arom_rings = int(rdMolDescriptors.CalcNumAromaticRings(mol))
        fsp3 = _num(rdMolDescriptors.CalcFractionCSP3(mol), 3)
        heavy_atoms = int(mol.GetNumHeavyAtoms())
        qed = _num(QED.qed(mol), 4)

        sa = None
        if sa_scorer is not None:
            try:
                sa = _num(sa_scorer.calculateScore(mol), 3)
            except Exception:
                sa = None
                out["warnings"].append("SA 合成可及性评分计算失败")
        else:
            out["warnings"].append("当前 RDKit 环境未包含 SA_Score 模块")

        lipinski_violations = sum([
            1 if (mw is not None and mw > 500) else 0,
            1 if (logp is not None and logp > 5) else 0,
            1 if hbd > 5 else 0,
            1 if hba > 10 else 0,
        ])
        lipinski_pass = lipinski_violations <= 1
        veber_pass = bool(rotb <= 10 and tpsa is not None and tpsa <= 140)
        is_steroid, steroid_reason, steroid_meta = _steroid_core(mol, chiral_all)

        warnings = list(out["warnings"])
        status = "verified"
        if not is_steroid:
            warnings.append(f"非甾体类分子：{steroid_reason}（本期仅开放甾体类分子）")
            status = "non_steroid"
        if multi_fragment:
            warnings.append(f"检测到多组分/盐型结构（{len(frags)} 个片段），建议人工核对母体")
            if status == "verified":
                status = "warning"
        if expected_ik and computed_ik and expected_ik != computed_ik:
            warnings.append("计算得到的标准 InChIKey 与资料卡记录不一致，请核对立体构型或盐型")
            if status == "verified":
                status = "warning"
        if chiral_unassigned > 0:
            warnings.append(f"存在 {chiral_unassigned} 个未指定立体构型的手性中心（甾体分子需重点核对）")
            if status == "verified":
                status = "warning"
        if not computed_ik:
            warnings.append("未能生成标准 InChIKey")
            if status == "verified":
                status = "warning"

        # 2D SVG depiction
        svg = ""
        try:
            from rdkit.Chem.Draw import rdMolDraw2D
            drawer = rdMolDraw2D.MolDraw2DSVG(320, 220)
            opts = drawer.drawOptions()
            opts.clearBackground = True
            rdMolDraw2D.PrepareAndDrawMolecule(drawer, mol)
            drawer.FinishDrawing()
            svg = _sanitize_svg(drawer.GetDrawingText())
        except Exception:
            warnings.append("离线二维结构图渲染失败")

        # 1B: Morgan fingerprint (radius 2, 2048 bits, chiral-aware)
        morgan_fp = None
        try:
            morgan_fp = {"radius": FP_RADIUS, "nbits": FP_NBITS, "chirality": True, "on_bits": _morgan_on_bits(mol)}
        except Exception:
            warnings.append("Morgan 分子指纹计算失败")

        # 1B: Bemis-Murcko scaffold & generic framework
        scaffolds = _murcko_scaffolds(mol)

        # 1B: ETKDGv3 + MMFF94/UFF 3D conformer + SDF
        conformer3d, conf_warn = _conformer_3d(mol)
        if conf_warn:
            warnings.append(conf_warn)

        out.update({
            "status": status,
            "canonical_smiles": canonical,
            "inchikey": computed_ik,
            "formula": formula,
            "is_steroid": is_steroid,
            "steroid_reason": steroid_reason,
            "steroid_meta": steroid_meta,
            "multi_fragment": multi_fragment,
            "fragment_count": len(frags),
            "chiral_total": chiral_total,
            "chiral_assigned": chiral_assigned,
            "chiral_unassigned": chiral_unassigned,
            "descriptors": {
                "mw": mw,
                "exact_mw": exact_mw,
                "logp": logp,
                "tpsa": tpsa,
                "hbd": hbd,
                "hba": hba,
                "rotb": rotb,
                "rings": rings,
                "arom_rings": arom_rings,
                "fsp3": fsp3,
                "heavy_atoms": heavy_atoms,
                "qed": qed,
                "sa": sa,
                "lipinski_violations": lipinski_violations,
                "lipinski_pass": lipinski_pass,
                "veber_pass": veber_pass,
                "chiral_total": chiral_total,
                "chiral_unassigned": chiral_unassigned,
            },
            "morgan_fp": morgan_fp,
            "scaffolds": scaffolds,
            "conformer3d": conformer3d,
            "warnings": warnings,
            "svg": svg,
        })
        return out
    except Exception as exc:
        out["error"] = f"结构特征计算失败：{str(exc)[:120]}"
        return out


def _query_fp(req_path):
    from rdkit import Chem
    raw = json.loads(req_path.read_text(encoding="utf-8-sig"))
    smi = str(raw.get("smiles") or "").strip()
    if not smi or len(smi) > 1000:
        raise ValueError("查询 SMILES 缺失或过长")
    mol = Chem.MolFromSmiles(smi)
    if mol is None:
        raise ValueError("无法解析查询 SMILES")
    canonical = Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True)
    try:
        ik = Chem.MolToInchiKey(mol) or ""
    except Exception:
        ik = ""
    return {
        "ok": True,
        "canonical_smiles": canonical,
        "inchikey": ik,
        "radius": FP_RADIUS,
        "nbits": FP_NBITS,
        "on_bits": _morgan_on_bits(mol),
    }


def _smarts_search(req_path):
    from rdkit import Chem
    raw = json.loads(req_path.read_text(encoding="utf-8-sig"))
    smarts = str(raw.get("smarts") or "").strip()
    items = raw.get("items") or []
    if not smarts or len(smarts) > 300:
        raise ValueError("SMARTS 表达式缺失或过长（≤ 300 字符）")
    if not isinstance(items, list) or len(items) > MAX_SMARTS_ITEMS:
        raise ValueError(f"单次子结构检索上限 {MAX_SMARTS_ITEMS} 条")
    pat = Chem.MolFromSmarts(smarts)
    if pat is None:
        raise ValueError("无法解析 SMARTS 子结构表达式")
    matches = []
    invalid = 0
    for it in items:
        smi = str(it.get("smiles") or "").strip()
        mol = Chem.MolFromSmiles(smi) if smi else None
        if mol is None:
            invalid += 1
            continue
        hit = mol.GetSubstructMatches(pat)
        if hit:
            matches.append({"key": str(it.get("key") or ""), "count": len(hit)})
    return {"ok": True, "smarts": smarts, "matches": matches, "scanned": len(items), "invalid": invalid}


def main():
    os.environ.update(
        CUDA_VISIBLE_DEVICES="-1",
        OMP_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
        OPENBLAS_NUM_THREADS="1",
        NUMEXPR_NUM_THREADS="1",
    )
    if len(sys.argv) >= 2 and sys.argv[1] == "--probe":
        try:
            print(json.dumps(_probe(), ensure_ascii=False))
            return
        except Exception as exc:
            print(json.dumps({"ok": False, "error": str(exc)[:200]}, ensure_ascii=False))
            sys.exit(2)

    if len(sys.argv) == 3 and sys.argv[1] == "--query-fp":
        _attach_site()
        print(json.dumps(_query_fp(Path(sys.argv[2]).resolve()), ensure_ascii=False))
        return

    if len(sys.argv) == 3 and sys.argv[1] == "--smarts":
        _attach_site()
        print(json.dumps(_smarts_search(Path(sys.argv[2]).resolve()), ensure_ascii=False))
        return

    if len(sys.argv) != 2:
        sys.exit(2)
    req_path = Path(sys.argv[1]).resolve()
    raw = json.loads(req_path.read_text(encoding="utf-8-sig"))
    items = raw.get("items") or []
    if not isinstance(items, list) or not (1 <= len(items) <= MAX_MOLECULES):
        raise ValueError("待处理分子数量超出范围（1 至 25 条）")

    _attach_site()
    import rdkit
    rdkit_ver = getattr(rdkit, "__version__", "unknown")
    sa_scorer = _load_sa_scorer()
    results = [_compute_one(it, rdkit_ver, sa_scorer) for it in items]
    print(json.dumps({"ok": True, "rdkit": rdkit_ver, "results": results}, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except Exception as err:
        print(json.dumps({"ok": False, "error": str(err)[:200]}, ensure_ascii=False))
        sys.exit(1)
