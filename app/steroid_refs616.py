"""PubChem-cross-verified steroid reference structures & expanded human receptor metadata (DrugLab 0.6.16).

Every (ChEMBL ID, PubChem CID, InChIKey, IsomericSMILES) tuple below was cross-verified
bidirectionally against PubChem PUG REST (CID -> xrefs/RegistryID -> ChEMBL ID) on 2026-12-30.
"""

STEROID_REFS = {
    "CHEMBL103": {
        "cid": "5994",
        "zh": "孕酮",
        "formula": "C21H30O2",
        "inchikey": "RJKFOVLPORLFTN-LEKSSAKUSA-N",
        "smiles": "CC(=O)[C@H]1CC[C@@H]2[C@@]1(CC[C@H]3[C@H]2CCC4=CC(=O)CC[C@]34C)C",
        "class": "孕激素",
    },
    "CHEMBL1389": {
        "cid": "13109",
        "zh": "左炔诺孕酮",
        "formula": "C21H28O2",
        "inchikey": "WWYNJERNGUHSAO-XUDSTZEESA-N",
        "smiles": "CC[C@]12CC[C@H]3[C@H]([C@@H]1CC[C@]2(C#C)O)CCC4=CC(=O)CC[C@H]34",
        "class": "孕激素",
    },
    "CHEMBL717": {
        "cid": "6279",
        "zh": "醋酸甲羟孕酮",
        "formula": "C24H34O4",
        "inchikey": "PSGAAPLEWMOORI-PEINSRQWSA-N",
        "smiles": "C[C@H]1C[C@@H]2[C@H](CC[C@]3([C@H]2CC[C@@]3(C(=O)C)OC(=O)C)C)[C@@]4(C1=CC(=O)CC4)C",
        "class": "孕激素",
    },
    "CHEMBL1509": {
        "cid": "68873",
        "zh": "屈螺酮",
        "formula": "C24H30O3",
        "inchikey": "METQSPRSQINEEU-HXCATZOESA-N",
        "smiles": "C[C@]12CCC(=O)C=C1[C@@H]3C[C@@H]3[C@@H]4[C@@H]2CC[C@]5([C@H]4[C@@H]6C[C@@H]6[C@@]57CCC(=O)O7)C",
        "class": "孕激素",
    },
    "CHEMBL1162": {
        "cid": "6230",
        "zh": "炔诺酮",
        "formula": "C20H26O2",
        "inchikey": "VIKNJXKGJWUCNN-XGXHKTLJSA-N",
        "smiles": "C[C@]12CC[C@H]3[C@H]([C@@H]1CC[C@]2(C#C)O)CCC4=CC(=O)CC[C@H]34",
        "class": "孕激素",
    },
    "CHEMBL135": {
        "cid": "5757",
        "zh": "雌二醇",
        "formula": "C18H24O2",
        "inchikey": "VOXZDWNPVJITMN-ZBRFXRBCSA-N",
        "smiles": "C[C@]12CC[C@H]3[C@H]([C@@H]1CC[C@@H]2O)CCC4=C3C=CC(=C4)O",
        "class": "雌激素",
    },
    "CHEMBL386630": {
        "cid": "6013",
        "zh": "睾酮",
        "formula": "C19H28O2",
        "inchikey": "MUMGGOZAMZWBJJ-DYKIIFRCSA-N",
        "smiles": "C[C@]12CC[C@H]3[C@H]([C@@H]1CC[C@@H]2O)CCC4=CC(=O)CC[C@]34C",
        "class": "雄激素",
    },
    "CHEMBL389621": {
        "cid": "5754",
        "zh": "氢化可的松",
        "formula": "C21H30O5",
        "inchikey": "JYGXADMDTFJGBT-VWUMJDOOSA-N",
        "smiles": "C[C@]12CCC(=O)C=C1CC[C@@H]3[C@@H]2[C@H](C[C@]4([C@H]3CC[C@@]4(C(=O)CO)O)C)O",
        "class": "糖皮质激素",
    },
    "CHEMBL384467": {
        "cid": "5743",
        "zh": "地塞米松",
        "formula": "C22H29FO5",
        "inchikey": "UREBDLICKHMUKA-CXSFZGCWSA-N",
        "smiles": "C[C@@H]1C[C@H]2[C@@H]3CCC4=CC(=O)C=C[C@@]4([C@]3([C@H](C[C@@]2([C@]1(C(=O)CO)O)C)O)F)C",
        "class": "糖皮质激素",
    },
    "CHEMBL1393": {
        "cid": "5833",
        "zh": "螺内酯",
        "formula": "C24H32O4S",
        "inchikey": "LXMSZDCAJNLERA-ZHYRCANASA-N",
        "smiles": "CC(=O)S[C@@H]1CC2=CC(=O)CC[C@@]2([C@@H]3[C@@H]1[C@@H]4CC[C@]5([C@]4(CC3)C)CCC(=O)O5)C",
        "class": "盐皮质激素拮抗剂",
    },
    "CHEMBL1276308": {
        "cid": "55245",
        "zh": "米非司酮",
        "formula": "C29H35NO2",
        "inchikey": "VKHAHZOOUSRJNA-GCNJZUOMSA-N",
        "smiles": "CC#C[C@@]1(CC[C@@H]2[C@@]1(C[C@@H](C3=C4CCC(=O)C=C4CC[C@@H]23)C5=CC=C(C=C5)N(C)C)C)O",
        "class": "孕激素受体调节剂",
    },
    "CHEMBL139835": {
        "cid": "9880",
        "zh": "醋酸环丙孕酮",
        "formula": "C24H29ClO4",
        "inchikey": "UWFYSQMTEOIJJG-FDTZYFLXSA-N",
        "smiles": "CC(=O)[C@]1(CC[C@@H]2[C@@]1(CC[C@H]3[C@H]2C=C(C4=CC(=O)[C@@H]5C[C@@H]5[C@]34C)Cl)C)OC(=O)C",
        "class": "孕激素/抗雄激素",
    },
    "CHEMBL1201864": {
        "cid": "68861",
        "zh": "地诺孕素",
        "formula": "C20H25NO2",
        "inchikey": "AZFLJNIPTRTECV-FUMNGEBKSA-N",
        "smiles": "C[C@]12CCC3=C4CCC(=O)C=C4CC[C@H]3[C@@H]1CC[C@]2(CC#N)O",
        "class": "孕激素",
    },
    "CHEMBL1476022": {
        "cid": "91668",
        "zh": "醋酸诺美孕酮",
        "formula": "C23H30O4",
        "inchikey": "IIVBFTNIGYRNQY-YQLZSBIMSA-N",
        "smiles": "CC1=C[C@@H]2[C@H](CC[C@]3([C@H]2CC[C@@]3(C(=O)C)OC(=O)C)C)[C@@H]4C1=CC(=O)CC4",
        "class": "孕激素",
    },
    "CHEMBL1390": {
        "cid": "10631",
        "zh": "甲羟孕酮",
        "formula": "C22H32O3",
        "inchikey": "FRQMUZJSZHZSGN-HBNHAYAOSA-N",
        "smiles": "C[C@H]1C[C@@H]2[C@H](CC[C@]3([C@H]2CC[C@@]3(C(=O)C)O)C)[C@@]4(C1=CC(=O)CC4)C",
        "class": "孕激素",
    },
}

BY_CID = {v["cid"]: (k, v) for k, v in STEROID_REFS.items()}

# UniProt-verified human steroid / nuclear receptor & steroidogenesis enzyme panel for V9 expansion
EXPANDED_RECEPTORS = {
    "PR": ("P06401", "PGR", ("1A28", "3D90", "1SQN", "1SR7")),
    "AR": ("P10275", "AR", ("2AMA", "2AM9", "1E3G", "1GS4")),
    "MR": ("P08235", "NR3C2", ("2AA2", "2A3I", "2AA5", "1Y9R")),
    "GR": ("P04150", "NR3C1", ("1M2Z", "1P93", "3BQD", "3CLD")),
    "ERa": ("P03372", "ESR1", ("1A52", "1ERE", "1ERR", "1G50")),
    "ERb": ("Q92731", "ESR2", ("1L2J", "1NDE", "1QKM", "1U3Q")),
    "SHBG": ("P04278", "SHBG", ("1D2S", "1F5F", "1KDK", "1LHN")),
    "CYP17A1": ("P05093", "CYP17A1", ("3RUK", "3SWZ", "4NKV", "4NKW")),
    "CYP19A1": ("P11511", "CYP19A1", ("3EQM", "3S79", "3S7S", "4GL5")),
}


def lookup(key="", cid="", chembl=""):
    """Find a verified built-in steroid reference by key, ChEMBL ID, or PubChem CID."""
    for cand in (str(key or "").strip().upper(), str(chembl or "").strip().upper()):
        if cand in STEROID_REFS:
            return cand, STEROID_REFS[cand]
    c = str(cid or "").strip()
    if c in BY_CID:
        return BY_CID[c]
    return "", None
