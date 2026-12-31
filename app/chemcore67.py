"""Shared 1A + 1B molecule profile & RDKit verification core for DrugLab 0.6.11.

Single source of truth for:
- Structure resolution (cards63 -> curation56 -> legacy built-in 3 references)
- RDKit descriptors, 2D SVG, 3D conformer (+ SDF), Morgan fingerprint, Murcko scaffold
- Similarity search (Tanimoto), SMARTS substructure search, common scaffold grouping
- Parent / derivative / evolution relation graph (mol_relations611)
- Linking molecule profiles with ADMET, docking, MD, and literature records
"""
import json
import re
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
from collections import defaultdict
from contextlib import closing
from pathlib import Path

import accounts
from admet_ref import MAX_BATCH, REFERENCES
from catalog import BASE, COLS, require, stamp

SCHEMA = """
CREATE TABLE IF NOT EXISTS mol_profiles67(
  compound TEXT NOT NULL,
  smiles TEXT NOT NULL,
  inchikey TEXT NOT NULL,
  rdkit_ver TEXT NOT NULL,
  source TEXT NOT NULL,
  rev TEXT NOT NULL,
  status TEXT NOT NULL,
  doc TEXT NOT NULL,
  computed_at TEXT NOT NULL,
  PRIMARY KEY(compound, smiles, inchikey, rdkit_ver)
);
CREATE INDEX IF NOT EXISTS mol_profiles67_key ON mol_profiles67(compound, computed_at DESC);
CREATE TABLE IF NOT EXISTS mol_relations611(
  rid TEXT PRIMARY KEY,
  parent_key TEXT NOT NULL,
  child_key TEXT NOT NULL,
  rel_type TEXT NOT NULL,
  note TEXT NOT NULL,
  source TEXT NOT NULL,
  actor TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(parent_key, child_key, rel_type)
);
CREATE INDEX IF NOT EXISTS mol_rel611_p ON mol_relations611(parent_key);
CREATE INDEX IF NOT EXISTS mol_rel611_c ON mol_relations611(child_key);
"""

REL_TYPES = ('母体-衍生物', '前药', '代谢物', '立体异构体', '结构优化', '类似物', '其他')
SMILES_BAD = re.compile(r"[\s\x00-\x1f]")
IK_RE = re.compile(r"^[A-Z]{14}-[A-Z]{10}-[A-Z]$")
_PROBE_CACHE = {}
_PROBE_LOCK = threading.Lock()
COMPUTE_HOOK = None   # Optional test hook: callable(items) -> {'ok': True, 'rdkit': ver, 'results': [...]}
QUERY_FP_HOOK = None  # Optional test hook: callable(smiles) -> {'ok': True, 'on_bits': [...], ...}
SMARTS_HOOK = None    # Optional test hook: callable(smarts, items) -> {'ok': True, 'matches': [...], ...}


def initialize(db):
    with closing(accounts.conn(db)) as c, c:
        c.executescript(SCHEMA)


def _table_exists(conn, name):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def _safe_smiles(val):
    if not isinstance(val, str):
        return ""
    s = val.strip()
    if not s or len(s) > 1000 or SMILES_BAD.search(s):
        return ""
    return s


def _safe_ik(val):
    if not isinstance(val, str):
        return ""
    s = val.strip().upper()
    return s if IK_RE.fullmatch(s) else ""


def _safe_id(key):
    cleaned = re.sub(r"[^A-Za-z0-9_.:-]", "_", str(key or ""))[:64]
    return cleaned or "MOL"


def _run_worker(db, args, payload=None, timeout=120):
    with tempfile.TemporaryDirectory(prefix="dl611_chem_") as td:
        cmd = [sys.executable, "-B", "-X", "utf8", str(BASE / "chem_worker67.py")] + list(args)
        if payload is not None:
            req_file = Path(td) / "request.json"
            req_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            cmd.append(str(req_file))
        proc = subprocess.run(
            cmd,
            cwd=str(Path(db.root)),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        data = json.loads(proc.stdout.decode("utf-8", errors="replace").strip() or "{}")
        return proc.returncode, data


def probe_rdkit(db, force=False):
    if COMPUTE_HOOK is not None:
        return {"ok": True, "rdkit": "mock-rdkit", "sa_available": True, "murcko_available": True, "fp_radius": 2, "fp_nbits": 2048}
    root_key = str(Path(db.root).resolve())
    with _PROBE_LOCK:
        if not force and root_key in _PROBE_CACHE:
            return dict(_PROBE_CACHE[root_key])
    site = Path(db.root) / "models" / "admet-2.0.1" / "site"
    if not site.is_dir():
        info = {"ok": False, "error": "尚未安装包含 RDKit 的模型目录（models/admet-2.0.1/site）"}
    else:
        try:
            rc, payload = _run_worker(db, ["--probe"], timeout=30)
            if rc == 0 and payload.get("ok"):
                info = {
                    "ok": True,
                    "rdkit": str(payload.get("rdkit", "")),
                    "sa_available": bool(payload.get("sa_available")),
                    "murcko_available": bool(payload.get("murcko_available")),
                    "fp_radius": payload.get("fp_radius", 2),
                    "fp_nbits": payload.get("fp_nbits", 2048),
                }
            else:
                info = {"ok": False, "error": str(payload.get("error") or "RDKit 探测失败")[:160]}
        except Exception:
            info = {"ok": False, "error": "RDKit 运行环境探测失败"}
    with _PROBE_LOCK:
        _PROBE_CACHE[root_key] = dict(info)
    return info


def _latest_card(cat_conn, key):
    if not _table_exists(cat_conn, "cards63"):
        return None
    row = cat_conn.execute(
        "SELECT batch, doc FROM cards63 WHERE k=? ORDER BY batch DESC LIMIT 1", (key,)
    ).fetchone()
    if not row:
        return None
    try:
        doc = json.loads(row[1])
    except Exception:
        return None
    if not isinstance(doc, dict):
        return None
    doc["_batch"] = row[0]
    return doc


def _latest_curation(res_conn, key):
    if not _table_exists(res_conn, "curation56"):
        return None
    row = res_conn.execute(
        "SELECT revno, snapshot, status, smiles, ikey, source, edition "
        "FROM curation56 WHERE compound=? ORDER BY revno DESC LIMIT 1",
        (key,),
    ).fetchone()
    if not row:
        return None
    return {
        "revno": row[0], "snapshot": row[1] or "", "status": row[2] or "",
        "smiles": row[3] or "", "ikey": row[4] or "", "source": row[5] or "", "edition": row[6] or "",
    }


def _row_to_profile(row):
    try:
        doc = json.loads(row[7])
    except Exception:
        return None
    return {
        "compound": row[0],
        "smiles": row[1],
        "inchikey": row[2],
        "rdkit_ver": row[3],
        "source": row[4],
        "rev": row[5],
        "status": row[6],
        "computed_at": row[8],
        **doc,
    }


def _cached_profile(res_conn, compound, smiles="", inchikey="", rdkit_ver=""):
    if not _table_exists(res_conn, "mol_profiles67"):
        return None
    if smiles and inchikey and rdkit_ver:
        row = res_conn.execute(
            "SELECT compound, smiles, inchikey, rdkit_ver, source, rev, status, doc, computed_at "
            "FROM mol_profiles67 WHERE compound=? AND smiles=? AND inchikey=? AND rdkit_ver=?",
            (compound, smiles, inchikey, rdkit_ver),
        ).fetchone()
    elif smiles:
        row = res_conn.execute(
            "SELECT compound, smiles, inchikey, rdkit_ver, source, rev, status, doc, computed_at "
            "FROM mol_profiles67 WHERE compound=? AND smiles=? ORDER BY computed_at DESC LIMIT 1",
            (compound, smiles),
        ).fetchone()
    else:
        row = res_conn.execute(
            "SELECT compound, smiles, inchikey, rdkit_ver, source, rev, status, doc, computed_at "
            "FROM mol_profiles67 WHERE compound=? ORDER BY computed_at DESC LIMIT 1",
            (compound,),
        ).fetchone()
    return _row_to_profile(row) if row else None


def _all_latest_profiles(res_conn):
    if not _table_exists(res_conn, "mol_profiles67"):
        return []
    rows = res_conn.execute(
        "SELECT compound, smiles, inchikey, rdkit_ver, source, rev, status, doc, computed_at "
        "FROM mol_profiles67 ORDER BY computed_at DESC"
    ).fetchall()
    seen = set()
    out = []
    for row in rows:
        k = row[0]
        if k in seen:
            continue
        seen.add(k)
        prof = _row_to_profile(row)
        if prof and prof.get("status") != "rejected":
            out.append(prof)
    return out


def _names_map(db, keys):
    if not keys:
        return {}
    out = {}
    with closing(sqlite3.connect(db.file.as_uri() + "?mode=ro", uri=True)) as cat_conn:
        for i in range(0, len(keys), 500):
            chunk = list(keys[i:i + 500])
            ph = ",".join("?" for _ in chunk)
            for k, name in cat_conn.execute(f"SELECT key, name FROM items WHERE grp='compound' AND key IN ({ph})", chunk):
                out[k] = name
    return out


def _legacy_ref_map():
    import connectors
    return connectors.REF


def resolve_one(cat_conn, res_conn, item, require_steroid=True):
    """Resolve one catalog compound snapshot into a verified entry or exclusion reason."""
    key = str(item.get("key") or "")
    name = str(item.get("name") or key)
    sig = str(item.get("signature") or "")
    smiles = ""
    inchikey = ""
    src = ""
    rev = ""
    card_mismatch = False

    card = _latest_card(cat_conn, key)
    if card:
        c_smiles = _safe_smiles(card.get("smiles"))
        c_ik = _safe_ik(card.get("ik"))
        pc_ik = _safe_ik(card.get("pcKey"))
        if c_ik and pc_ik and c_ik != pc_ik:
            card_mismatch = True
        elif c_smiles:
            smiles = c_smiles
            inchikey = c_ik or pc_ik
            src = f"cards63 (ChEMBL {card.get('revision') or ''})".strip()
            rev = f"batch:{card.get('_batch')}"

    if not smiles and not card_mismatch:
        cur = _latest_curation(res_conn, key)
        if cur:
            if cur["snapshot"] != sig:
                return None, {"key": key, "name": name, "reason": "目录快照已变动，原人工补录已过期，请重新核对"}
            if cur["status"] != "已核对":
                return None, {"key": key, "name": name, "reason": f"人工补录状态为“{cur['status'] or '待核对'}”，尚未通过审核"}
            c_smiles = _safe_smiles(cur["smiles"])
            if c_smiles:
                smiles = c_smiles
                inchikey = _safe_ik(cur["ikey"])
                src = cur["source"] or "curation56"
                rev = f"rev:{cur['revno']}"

    # Priority 3: PubChem-cross-verified steroid reference library (15 classic steroids, incl. V9's 5 ligands)
    if not smiles and not card_mismatch:
        import steroid_refs616
        sref_k, sref = steroid_refs616.lookup(key=key, cid=item.get("cid"), chembl=item.get("chembl"))
        if sref:
            smiles = sref["smiles"]
            inchikey = sref["inchikey"]
            src = f"内置核对甾体库 ({sref['class']})"
            rev = "pubchem-2026-12-30"

    # Priority 4: built-in 3 legacy reference molecules
    if not smiles and not card_mismatch:
        ref = _legacy_ref_map().get(key)
        if ref and (item.get("cid"), item.get("cas")) == ref[1:] and item.get("chembl") == key and item.get("source") == "ChEMBL":
            smiles = REFERENCES[ref[0]]
            src = "DrugLab 内置参考"
            rev = str(item.get("rev") or "ref")

    if card_mismatch:
        return None, {"key": key, "name": name, "reason": "跨库资料卡中 ChEMBL 与 PubChem InChIKey 不一致"}
    if not smiles:
        return None, {"key": key, "name": name, "reason": "缺少已核验的 SMILES 结构式（需先在化合物补全或补录审核中确认）"}

    prof = _cached_profile(res_conn, key, smiles=smiles)
    if prof and prof.get("status") == "rejected":
        return None, {"key": key, "name": name, "reason": prof.get("error") or "RDKit 结构核验未通过"}

    if require_steroid:
        if not prof:
            return None, {"key": key, "name": name, "reason": "待核验甾体母核：请先点击「生成/刷新分子档案（RDKit）」确认 6-6-6-5 甾体四环母核"}
        if prof.get("is_steroid") is not True:
            detail = prof.get("steroid_reason") or "未检出 6-6-6-5 甾体四环母核"
            return None, {"key": key, "name": name, "reason": f"非甾体类分子（本期仅开放甾体类）：{detail}"}

    effective_smiles = (prof.get("canonical_smiles") if prof and prof.get("canonical_smiles") else smiles)
    effective_ik = inchikey or (prof.get("inchikey") if prof else "")
    warnings = list(prof.get("warnings") or []) if prof else []
    multi_fragment = bool(prof.get("multi_fragment")) if prof else ("." in effective_smiles)
    if multi_fragment and not prof:
        warnings.append("SMILES 含多组分/盐型（未完成 RDKit 深度校验）")

    return {
        "key": key,
        "id": _safe_id(key),
        "name": name,
        "smiles": effective_smiles,
        "input_smiles": smiles,
        "inchikey": effective_ik,
        "source": src,
        "rev": rev,
        "snapshot": sig,
        "is_steroid": bool(prof and prof.get("is_steroid") is True),
        "multi_fragment": multi_fragment,
        "verified": bool(prof and prof.get("status") in ("verified", "warning")),
        "warnings": warnings,
    }, None


def resolve_inputs(db, res_conn, t, selected_keys=None, require_steroid=True):
    """Resolve all compounds in task version `t` into (eligible, excluded, truncated)."""
    compounds = [x for x in t.get("items", []) if x.get("group") == "compound"]
    changed = {c.get("key") for c in (t.get("changes") or []) if c.get("group") == "compound"}
    wanted = set(selected_keys) if selected_keys else None

    eligible = []
    excluded = []
    with closing(sqlite3.connect(db.file.as_uri() + "?mode=ro", uri=True)) as cat_conn:
        cat_conn.execute("PRAGMA trusted_schema=OFF")
        for item in compounds:
            k = item["key"]
            if wanted is not None and k not in wanted:
                continue
            if k in changed:
                excluded.append({"key": k, "name": item.get("name", k), "reason": "目录条目已更新，请先核对任务快照并另存新版本"})
                continue
            ok_item, err_item = resolve_one(cat_conn, res_conn, item, require_steroid=require_steroid)
            if err_item:
                excluded.append(err_item)
            else:
                eligible.append(ok_item)

    truncated = 0
    if len(eligible) > MAX_BATCH:
        truncated = len(eligible) - MAX_BATCH
        for extra in eligible[MAX_BATCH:]:
            excluded.append({"key": extra["key"], "name": extra["name"], "reason": f"超过单批上限（{MAX_BATCH} 条），请分批提交"})
        eligible = eligible[:MAX_BATCH]

    return eligible, excluded, truncated


def compute_profiles(db, res_conn, items):
    """Run isolated RDKit worker for items, cache in mol_profiles67, return dict key -> profile."""
    require(items and len(items) <= 25, "单次最多计算 25 个分子的结构档案")
    if COMPUTE_HOOK is not None:
        payload = COMPUTE_HOOK(items)
    else:
        probe = probe_rdkit(db)
        require(probe.get("ok"), probe.get("error") or "RDKit 环境不可用")
        rc, payload = _run_worker(db, [], payload={"items": items}, timeout=150)
        require(rc == 0 and payload.get("ok"), payload.get("error") or "RDKit 结构计算未完成")

    rdkit_ver = str(payload.get("rdkit") or "unknown")
    now = stamp()
    by_key = {x["key"]: x for x in items}
    out = {}
    res_conn.executescript(SCHEMA)
    for r in payload.get("results") or []:
        k = r.get("key")
        src_item = by_key.get(k) or {}
        ik = r.get("inchikey") or src_item.get("inchikey") or ""
        smiles = src_item.get("smiles") or r.get("input_smiles") or ""
        doc = {k2: v2 for k2, v2 in r.items() if k2 not in ("key", "rdkit_ver")}
        res_conn.execute(
            "INSERT OR REPLACE INTO mol_profiles67 VALUES(?,?,?,?,?,?,?,?,?)",
            (
                k, smiles, ik, rdkit_ver,
                str(src_item.get("source") or ""), str(src_item.get("rev") or ""),
                str(r.get("status") or "rejected"),
                json.dumps(doc, ensure_ascii=False, allow_nan=False),
                now,
            ),
        )
        out[k] = {
            "compound": k, "smiles": smiles, "inchikey": ik, "rdkit_ver": rdkit_ver,
            "source": str(src_item.get("source") or ""), "rev": str(src_item.get("rev") or ""),
            "status": str(r.get("status") or "rejected"), "computed_at": now, **doc,
        }
    return out


def druggability_map(res_conn, compounds):
    """Return cached RDKit profiles for a list of compound keys (strips heavy SDF for list views)."""
    if not compounds or not _table_exists(res_conn, "mol_profiles67"):
        return {}
    out = {}
    for k in dict.fromkeys(compounds):
        p = _cached_profile(res_conn, k)
        if p:
            slim = dict(p)
            if isinstance(slim.get("conformer3d"), dict) and "sdf" in slim["conformer3d"]:
                c3 = dict(slim["conformer3d"])
                c3.pop("sdf", None)
                slim["conformer3d"] = c3
            out[k] = slim
    return out


def _tanimoto(bits_a, bits_b):
    if not bits_a and not bits_b:
        return 0.0
    sa = set(bits_a)
    sb = set(bits_b)
    inter = len(sa & sb)
    union = len(sa) + len(sb) - inter
    return round(inter / union, 4) if union else 0.0


def _card_summary(prof, name="", extra=None):
    desc = prof.get("descriptors") or {}
    scaf = prof.get("scaffolds") or {}
    out = {
        "key": prof["compound"],
        "name": name or prof["compound"],
        "smiles": prof.get("canonical_smiles") or prof.get("smiles") or "",
        "inchikey": prof.get("inchikey") or "",
        "formula": prof.get("formula") or "",
        "is_steroid": prof.get("is_steroid") is True,
        "has_3d": bool(prof.get("conformer3d") and (prof["conformer3d"].get("atoms") or [])),
        "has_fp": bool(prof.get("morgan_fp") and prof["morgan_fp"].get("on_bits") is not None),
        "murcko_smiles": scaf.get("murcko_smiles") or "",
        "murcko_generic_smiles": scaf.get("murcko_generic_smiles") or "",
        "mw": desc.get("mw"),
        "logp": desc.get("logp"),
        "tpsa": desc.get("tpsa"),
        "qed": desc.get("qed"),
        "sa": desc.get("sa"),
        "chiral_unassigned": desc.get("chiral_unassigned", 0),
        "svg": prof.get("svg") or "",
    }
    if extra:
        out.update(extra)
    return out


def _relations(db, res_conn, key):
    if not _table_exists(res_conn, "mol_relations611"):
        return {"parents": [], "children": []}
    parents = [
        dict(rid=r[0], key=r[1], rel_type=r[2], note=r[3], source=r[4], actor=r[5], created_at=r[6])
        for r in res_conn.execute(
            "SELECT rid, parent_key, rel_type, note, source, actor, created_at FROM mol_relations611 WHERE child_key=? ORDER BY created_at DESC",
            (key,),
        )
    ]
    children = [
        dict(rid=r[0], key=r[1], rel_type=r[2], note=r[3], source=r[4], actor=r[5], created_at=r[6])
        for r in res_conn.execute(
            "SELECT rid, child_key, rel_type, note, source, actor, created_at FROM mol_relations611 WHERE parent_key=? ORDER BY created_at DESC",
            (key,),
        )
    ]
    names = _names_map(db, [x["key"] for x in parents + children])
    for x in parents + children:
        x["name"] = names.get(x["key"], x["key"])
    return {"parents": parents, "children": children}


def linked_records(res_conn, u, key):
    """Summarize visible run_records (ADMET, docking, MD) & measured55 entries for a compound key."""
    admet_runs = []
    v9_runs = []
    measured = []
    if _table_exists(res_conn, "tasks") and _table_exists(res_conn, "owners54"):
        perm = """ FROM tasks t JOIN owners54 o ON o.task=t.id
          WHERE (?='admin' OR o.login=? OR EXISTS(SELECT 1 FROM grants54 g WHERE g.task=t.id AND
            ((g.kind='user' AND g.target=?) OR (g.kind='team' AND g.target=? AND g.target<>'')))) """
        args = (u["role"], u["login"], u["login"], u.get("team", ""))
        if _table_exists(res_conn, "run_records"):
            q = (
                "WITH visible AS (SELECT t.id, t.version, t.title " + perm + ") "
                "SELECT v.id, v.version, v.title, r.kind, r.jid, r.doc "
                "FROM visible v JOIN run_records r ON v.id=r.task AND v.version=r.ver "
                "ORDER BY r.rowid DESC LIMIT 200"
            )
            for row in res_conn.execute(q, args):
                try:
                    doc = json.loads(row[5])
                except Exception:
                    continue
                if row[3] == "admet":
                    if any(x.get("compound") == key for x in (doc.get("rows") or [])):
                        admet_runs.append({
                            "task": row[0], "version": row[1], "title": row[2],
                            "job": row[4], "state": doc.get("state", ""),
                            "model": doc.get("model", ""), "seen": doc.get("seen", ""),
                        })
                elif row[3] in ("dock", "md"):
                    objs = doc.get("objects65") or {}
                    ligs = objs.get("ligands") or []
                    if key in json.dumps(doc, ensure_ascii=False) or any(str(x) == key for x in ligs):
                        v9_runs.append({
                            "task": row[0], "version": row[1], "title": row[2],
                            "kind": row[3], "job": row[4], "state": doc.get("state", ""),
                            "seen": doc.get("seen", ""),
                        })
        if _table_exists(res_conn, "measured55"):
            q2 = (
                "WITH visible AS (SELECT t.id, t.version, t.title " + perm + ") "
                "SELECT v.id, v.version, v.title, m.endpoint, m.reading, m.unit, m.ref, m.conditions, m.at "
                "FROM visible v JOIN measured55 m ON v.id=m.task AND v.version=m.ver "
                "WHERE m.compound=? AND m.revoked IS NULL ORDER BY m.rowid DESC LIMIT 100"
            )
            for row in res_conn.execute(q2, args + (key,)):
                measured.append({
                    "task": row[0], "version": row[1], "title": row[2],
                    "endpoint": row[3], "reading": row[4], "unit": row[5],
                    "ref": row[6], "conditions": row[7], "at": row[8],
                })
    return {"admet": admet_runs[:30], "v9": v9_runs[:30], "measured": measured[:50]}


def _search(db, res_conn, d):
    mode = d.get("mode", "similarity")
    require(mode in ("similarity", "substructure", "scaffold"), "未知检索模式")
    steroid_only = d.get("steroid_only", True) is True
    profiles = _all_latest_profiles(res_conn)
    if steroid_only:
        profiles = [p for p in profiles if p.get("is_steroid") is True]
    names = _names_map(db, [p["compound"] for p in profiles])

    if mode == "similarity":
        threshold = d.get("threshold", 0.3)
        require(type(threshold) in (int, float) and 0 <= threshold <= 1, "相似性阈值须在 0 至 1 之间")
        limit = d.get("limit", 30)
        require(type(limit) == int and 1 <= limit <= 100, "返回数量须在 1 至 100 之间")
        q_key = accounts.clean(d, "key", 80, True)
        q_smi = _safe_smiles(d.get("smiles", ""))
        query_label = ""
        query_bits = None
        if q_key:
            qp = _cached_profile(res_conn, q_key)
            require(qp and qp.get("morgan_fp"), "该分子尚无 Morgan 指纹缓存，请先计算分子档案")
            query_bits = qp["morgan_fp"].get("on_bits") or []
            query_label = f"{names.get(q_key, q_key)}（{q_key}）"
        elif q_smi:
            if QUERY_FP_HOOK is not None:
                res = QUERY_FP_HOOK(q_smi)
            else:
                probe = probe_rdkit(db)
                require(probe.get("ok"), probe.get("error") or "RDKit 环境不可用")
                rc, res = _run_worker(db, ["--query-fp"], payload={"smiles": q_smi}, timeout=30)
                require(rc == 0 and res.get("ok"), res.get("error") or "查询 SMILES 解析失败")
            query_bits = res.get("on_bits") or []
            query_label = res.get("canonical_smiles") or q_smi
        else:
            raise ValueError("请输入查询化合物编号或 SMILES")

        scored = []
        skipped_no_fp = 0
        for p in profiles:
            fp = p.get("morgan_fp")
            if not fp or fp.get("on_bits") is None:
                skipped_no_fp += 1
                continue
            sim = _tanimoto(query_bits, fp["on_bits"])
            if sim >= threshold:
                scored.append((sim, _card_summary(p, names.get(p["compound"]), {"tanimoto": sim, "self": p["compound"] == q_key})))
        scored.sort(key=lambda x: (-x[0], x[1]["key"]))
        return {
            "mode": "similarity",
            "query": query_label,
            "threshold": threshold,
            "rows": [x[1] for x in scored[:limit]],
            "total": len(scored),
            "scanned": len(profiles) - skipped_no_fp,
            "skipped_no_fp": skipped_no_fp,
        }

    if mode == "substructure":
        smarts = str(d.get("smarts") or "").strip()
        require(1 <= len(smarts) <= 300, "请输入有效的 SMARTS 子结构表达式（≤ 300 字符）")
        items = [{"key": p["compound"], "smiles": p.get("canonical_smiles") or p.get("smiles") or ""} for p in profiles]
        if not items:
            return {"mode": "substructure", "smarts": smarts, "rows": [], "total": 0, "scanned": 0}
        if SMARTS_HOOK is not None:
            res = SMARTS_HOOK(smarts, items)
        else:
            probe = probe_rdkit(db)
            require(probe.get("ok"), probe.get("error") or "RDKit 环境不可用")
            rc, res = _run_worker(db, ["--smarts"], payload={"smarts": smarts, "items": items}, timeout=60)
            require(rc == 0 and res.get("ok"), res.get("error") or "子结构检索失败")
        by_key = {p["compound"]: p for p in profiles}
        rows = []
        for m in res.get("matches") or []:
            p = by_key.get(m.get("key"))
            if p:
                rows.append(_card_summary(p, names.get(p["compound"]), {"match_count": m.get("count", 1)}))
        rows.sort(key=lambda x: (-x["match_count"], x["key"]))
        return {
            "mode": "substructure",
            "smarts": smarts,
            "rows": rows[:100],
            "total": len(rows),
            "scanned": res.get("scanned", len(items)),
        }

    # scaffold grouping (Bemis-Murcko)
    groups = defaultdict(list)
    generic_map = {}
    missing = 0
    for p in profiles:
        sc = p.get("scaffolds")
        if not sc:
            missing += 1
            continue
        label = "(无环分子)" if sc.get("is_acyclic") else (sc.get("murcko_smiles") or "")
        if not label:
            missing += 1
            continue
        groups[label].append(_card_summary(p, names.get(p["compound"])))
        if label not in generic_map and sc.get("murcko_generic_smiles"):
            generic_map[label] = sc["murcko_generic_smiles"]
    ordered = [
        {
            "scaffold": scaf,
            "generic": generic_map.get(scaf, ""),
            "count": len(members),
            "members": sorted(members, key=lambda x: x["key"])[:50],
        }
        for scaf, members in groups.items()
    ]
    ordered.sort(key=lambda g: (-g["count"], g["scaffold"]))
    return {
        "mode": "scaffold",
        "groups": ordered[:100],
        "total_groups": len(ordered),
        "scanned": len(profiles) - missing,
        "skipped_no_scaffold": missing,
    }


def _fetch_pubchem_one(key, cid="", chembl=""):
    """Fetch verified (cid, inchikey, smiles, formula, mw, title) from PubChem PUG REST (HTTPS, no redirects)."""
    import urllib.request, urllib.error
    if FETCH_PUBCHEM_HOOK is not None:
        return FETCH_PUBCHEM_HOOK(key, cid, chembl)

    class _NoRedir(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            raise ValueError("外部接口发生未授权重定向")

    props = "InChIKey,IsomericSMILES,MolecularFormula,MolecularWeight,Title"
    if cid and str(cid).isdigit():
        url = f"https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound/cid/{cid}/property/{props}/JSON"
    elif chembl and re.fullmatch(r"CHEMBL[0-9]+", str(chembl).upper()):
        url = f"https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound/xref/RegistryID/{chembl.upper()}/property/{props}/JSON"
    else:
        return None, "缺少可用于 PubChem 查询的 CID 或 ChEMBL 编号"

    opener = urllib.request.build_opener(_NoRedir())
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "DrugLab/0.6.16"})
    try:
        with opener.open(req, timeout=15) as r:
            raw = r.read(1024 * 1024 + 1)
            require(len(raw) <= 1024 * 1024, "响应过大")
            data = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as err:
        return None, f"PubChem 返回 HTTP {err.code}"
    except Exception:
        return None, "无法连接 PubChem，请检查台式机网络"

    rows = (data.get("PropertyTable") or {}).get("Properties") or []
    if len(rows) != 1:
        return None, "PubChem 未返回唯一记录"
    p = rows[0]
    smi = _safe_smiles(p.get("IsomericSMILES") or p.get("SMILES") or p.get("CanonicalSMILES") or "")
    ik = _safe_ik(p.get("InChIKey") or "")
    if not smi or not ik:
        return None, "PubChem 返回缺少 SMILES 或标准 InChIKey"
    return {
        "cid": str(p.get("CID") or cid),
        "ik": ik,
        "pcKey": ik,
        "smiles": smi,
        "formula": str(p.get("MolecularFormula") or ""),
        "mw": p.get("MolecularWeight"),
        "title": str(p.get("Title") or ""),
        "via": "PubChem 一键补齐（任务内）",
        "at": stamp(),
    }, ""


FETCH_PUBCHEM_HOOK = None


def _fetch_missing_smiles(db, res_conn, u, d):
    import connectors, steroid_refs616
    t = connectors.task(db, d)
    require(accounts.rights(res_conn, u, t["id"]), "共享任务只读")
    compounds = [x for x in t.get("items", []) if x.get("group") == "compound"]
    require(compounds, "任务中无化合物条目")
    fetched = {}
    skipped = []
    with closing(sqlite3.connect(db.file.as_uri() + "?mode=ro", uri=True)) as cat_conn:
        todo = []
        for item in compounds:
            k = item["key"]
            ok_item, err_item = resolve_one(cat_conn, res_conn, item, require_steroid=False)
            if ok_item:
                continue
            # Check built-in steroid library first
            _, sref = steroid_refs616.lookup(key=k, cid=item.get("cid"), chembl=item.get("chembl"))
            if sref:
                fetched[k] = {
                    "cid": sref["cid"], "ik": sref["inchikey"], "pcKey": sref["inchikey"],
                    "smiles": sref["smiles"], "formula": sref["formula"], "title": sref["zh"],
                    "via": "内置核对甾体库", "at": stamp(), "chembl": item.get("chembl") or k,
                }
            else:
                todo.append(item)

    for item in todo[:20]:
        k = item["key"]
        card, err = _fetch_pubchem_one(k, cid=item.get("cid", ""), chembl=item.get("chembl") or k)
        if err:
            skipped.append({"key": k, "reason": err})
        else:
            card["chembl"] = item.get("chembl") or k
            fetched[k] = card

    if fetched:
        with closing(db.connect()) as cat_w, cat_w:
            cat_w.execute("create table if not exists cards63(batch integer,k text,ik text,doc text,primary key(batch,k))")
            cat_w.execute("create index if not exists card63_key on cards63(k,batch)")
            cat_w.execute("create index if not exists card63_ik on cards63(ik)")
            bid = (cat_w.execute("select coalesce(max(batch),0) from cards63").fetchone()[0] or 0) + 1
            for k, doc in fetched.items():
                cat_w.execute("insert or replace into cards63 values(?,?,?,?)", (bid, k, doc["ik"], json.dumps(doc, ensure_ascii=False)))

    accounts.record(res_conn, u["login"], "chem.fetch_smiles", f"{t['id']} V{t['version']} fetched={len(fetched)}")
    return {"fetched": list(fetched.keys()), "skipped": skipped}


def api(db, res_conn, u, d):
    op = d["op"]
    res_conn.executescript(SCHEMA)

    if op == "chem.status":
        cnt = res_conn.execute("SELECT count(DISTINCT compound) FROM mol_profiles67").fetchone()[0]
        rel_cnt = res_conn.execute("SELECT count(*) FROM mol_relations611").fetchone()[0]
        return {"rdkit": probe_rdkit(db), "cached": cnt, "relations": rel_cnt, "rel_types": list(REL_TYPES)}

    if op == "chem.profile":
        key = accounts.clean(d, "key", 80)
        require(key, "缺少化合物编号")
        from projects import snapshot
        with closing(sqlite3.connect(db.file.as_uri() + "?mode=ro", uri=True)) as cat_conn:
            row = cat_conn.execute(
                "SELECT " + COLS + ", source, rev FROM items WHERE grp='compound' AND key=?", (key,)
            ).fetchone()
            require(row, "未找到该化合物")
            item = snapshot("compound", row)
            resolved, err = resolve_one(cat_conn, res_conn, item, require_steroid=False)
            card = _latest_card(cat_conn, key)
        prof = _cached_profile(res_conn, key, smiles=resolved["input_smiles"] if resolved else "")
        if prof:
            prof = dict(prof)
            if isinstance(prof.get("conformer3d"), dict):
                c3 = dict(prof["conformer3d"])
                prof["has_sdf"] = bool(c3.get("sdf"))
                c3.pop("sdf", None)
                prof["conformer3d"] = c3
            if isinstance(prof.get("morgan_fp"), dict):
                prof["fp_summary"] = {
                    "radius": prof["morgan_fp"].get("radius", 2),
                    "nbits": prof["morgan_fp"].get("nbits", 2048),
                    "on_count": len(prof["morgan_fp"].get("on_bits") or []),
                }
                prof.pop("morgan_fp", None)
        return {
            "item": item,
            "card": card or {},
            "resolved": resolved,
            "issue": err["reason"] if err else "",
            "profile": prof,
            "rdkit": probe_rdkit(db),
            "relations": _relations(db, res_conn, key),
            "rel_types": list(REL_TYPES),
            "records": linked_records(res_conn, u, key),
        }

    if op == "chem.sdf":
        key = accounts.clean(d, "key", 80)
        require(key, "缺少化合物编号")
        prof = _cached_profile(res_conn, key)
        sdf = (prof or {}).get("conformer3d", {}).get("sdf", "") if prof else ""
        require(sdf, "该分子尚未生成 3D 构象 SDF，请先点击「生成/刷新 RDKit 档案」")
        safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", key)[:60] + "_3d.sdf"
        return {"file": safe_name, "content": sdf}

    if op == "chem.search":
        return _search(db, res_conn, d)

    if op == "chem.relation.add":
        require(u["role"] != "guest", "访客只读，不能登记演化关系")
        parent_key = accounts.clean(d, "parent_key", 80).upper()
        child_key = accounts.clean(d, "child_key", 80).upper()
        rel_type = accounts.clean(d, "rel_type", 40)
        note = accounts.clean(d, "note", 240, True)
        source = accounts.clean(d, "source", 120, True)
        require(parent_key and child_key and parent_key != child_key, "请填写两个不同的化合物编号")
        require(rel_type in REL_TYPES, "关系类型无效")
        with closing(sqlite3.connect(db.file.as_uri() + "?mode=ro", uri=True)) as cat_conn:
            for k in (parent_key, child_key):
                require(cat_conn.execute("SELECT 1 FROM items WHERE grp='compound' AND key=?", (k,)).fetchone(), f"目录中未找到化合物 {k}")
        rid = "MR-" + secrets.token_hex(6)
        try:
            res_conn.execute(
                "INSERT INTO mol_relations611 VALUES(?,?,?,?,?,?,?,?)",
                (rid, parent_key, child_key, rel_type, note, source or "人工登记", u["login"], stamp()),
            )
        except sqlite3.IntegrityError:
            raise ValueError("该对分子的相同演化关系已存在")
        accounts.record(res_conn, u["login"], "chem.relation.add", f"{parent_key}->{child_key} ({rel_type})")
        return {"ok": True, "rid": rid}

    if op == "chem.relation.delete":
        require(u["role"] != "guest", "访客只读，不能删除演化关系")
        rid = accounts.clean(d, "rid", 32)
        cur = res_conn.execute("DELETE FROM mol_relations611 WHERE rid=?", (rid,))
        require(cur.rowcount == 1, "未找到该演化关系记录")
        accounts.record(res_conn, u["login"], "chem.relation.delete", rid)
        return {"ok": True}

    if op == "chem.fetch_smiles":
        require(u["role"] != "guest", "访客只读，不能联网补齐结构")
        return _fetch_missing_smiles(db, res_conn, u, d)

    if op == "chem.compute":
        require(u["role"] != "guest", "访客只读，不能触发结构档案计算")
        keys = d.get("keys")
        if d.get("id") and type(d.get("version")) == int:
            import connectors
            t = connectors.task(db, d)
            require(accounts.rights(res_conn, u, t["id"]), "共享任务只读")
            eligible, excluded, truncated = resolve_inputs(db, res_conn, t, keys if isinstance(keys, list) else None, require_steroid=False)
            require(eligible, "没有通过结构核验的化合物可计算")
            computed = compute_profiles(db, res_conn, eligible)
            accounts.record(res_conn, u["login"], "chem.compute", f"{t['id']} V{t['version']} ({len(computed)})")
            return {"profiles": computed, "excluded": excluded, "truncated": truncated}

        require(isinstance(keys, list) and 1 <= len(keys) <= 25, "请指定 1 至 25 个化合物编号")
        from projects import snapshot
        todo = []
        excluded = []
        with closing(sqlite3.connect(db.file.as_uri() + "?mode=ro", uri=True)) as cat_conn:
            for k in dict.fromkeys(str(x).strip() for x in keys):
                row = cat_conn.execute(
                    "SELECT " + COLS + ", source, rev FROM items WHERE grp='compound' AND key=?", (k,)
                ).fetchone()
                if not row:
                    excluded.append({"key": k, "name": k, "reason": "目录中未找到该化合物"})
                    continue
                item = snapshot("compound", row)
                resolved, err = resolve_one(cat_conn, res_conn, item, require_steroid=False)
                if err:
                    excluded.append(err)
                else:
                    todo.append(resolved)
        require(todo, excluded[0]["reason"] if excluded else "没有可计算的分子")
        computed = compute_profiles(db, res_conn, todo)
        accounts.record(res_conn, u["login"], "chem.compute", f"{len(computed)} compound(s)")
        return {"profiles": computed, "excluded": excluded}

    raise ValueError("未知的分子档案操作")
