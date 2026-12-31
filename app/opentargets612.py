"""Open Targets Platform v4 disease-target association evidence module (DrugLab 0.6.12).

Privacy & safety rules:
- Sends ONLY public disease search strings or EFO/MONDO/ORPHA IDs to
  https://api.platform.opentargets.org/api/v4/graphql.
- Never sends account names, task titles, notes, or private molecular structures.
- HTTPS only, no redirects, strict host check, 4 MiB response cap, 20s timeout.
- All fetched evidence is cached locally in research054.sqlite3 with API version & timestamp.
"""
import gzip
import json
import re
import sqlite3
import urllib.error
import urllib.request
from contextlib import closing

import accounts
from catalog import require, stamp

API_URL = "https://api.platform.opentargets.org/api/v4/graphql"
API_HOST = "api.platform.opentargets.org"
MAX_BYTES = 4 * 1024 * 1024
TIMEOUT = 20
MAX_TARGETS = 50
EFO_RE = re.compile(r"^[A-Z][A-Z0-9]*_[0-9]{4,12}$")

FETCH_HOOK = None  # Optional test hook: callable(query, variables) -> parsed JSON dict

SCHEMA = """
CREATE TABLE IF NOT EXISTS ot_diseases612(
  efo_id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  description TEXT NOT NULL,
  synonyms TEXT NOT NULL,
  total_targets INTEGER NOT NULL DEFAULT 0,
  api_version TEXT NOT NULL,
  fetched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ot_assoc612(
  efo_id TEXT NOT NULL,
  ensembl_id TEXT NOT NULL,
  symbol TEXT NOT NULL,
  target_name TEXT NOT NULL,
  score REAL NOT NULL,
  datatype_scores TEXT NOT NULL,
  uniprot_id TEXT NOT NULL,
  local_key TEXT NOT NULL,
  match_kind TEXT NOT NULL,
  api_version TEXT NOT NULL,
  fetched_at TEXT NOT NULL,
  PRIMARY KEY(efo_id, ensembl_id)
);
CREATE INDEX IF NOT EXISTS ot_assoc612_score ON ot_assoc612(efo_id, score DESC);
"""

DATATYPE_LABELS = {
    "genetic_association": "遗传关联",
    "somatic_mutation": "体细胞突变",
    "known_drug": "已知药物",
    "affected_pathway": "信号通路",
    "literature": "文献证据",
    "rna_expression": "RNA 表达",
    "animal_model": "动物模型",
}

SEARCH_QUERY = """
query SearchDiseases($q: String!) {
  meta { apiVersion { x y z } }
  search(queryString: $q, entityNames: ["disease"], page: { index: 0, size: 15 }) {
    total
    hits { id name description entity }
  }
}
"""

DISEASE_QUERY = """
query DiseaseTargets($efoId: String!, $size: Int!) {
  meta { apiVersion { x y z } }
  disease(efoId: $efoId) {
    id
    name
    description
    synonyms { terms }
    associatedTargets(page: { index: 0, size: $size }) {
      count
      rows {
        score
        datatypeScores { id score }
        target {
          id
          approvedSymbol
          approvedName
          proteinIds { id source }
        }
      }
    }
  }
}
"""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("外部接口发生未授权重定向，已拦截")


def initialize(db):
    with closing(accounts.conn(db)) as c, c:
        c.executescript(SCHEMA)


def _table_exists(conn, name):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def _post_graphql(query, variables):
    if FETCH_HOOK is not None:
        data = FETCH_HOOK(query, variables)
        require(isinstance(data, dict), "Open Targets 返回格式无效")
        return data
    body = json.dumps({"query": query, "variables": variables}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        API_URL,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "User-Agent": "DrugLab/0.6.12 (OpenTargets-Reader)",
        },
    )
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(req, timeout=TIMEOUT) as resp:
            final_url = resp.geturl() or ""
            require(final_url.startswith(f"https://{API_HOST}/"), "目标主机校验失败")
            raw = resp.read(MAX_BYTES + 1)
            require(len(raw) <= MAX_BYTES, "响应体积超出 4 MiB 上限")
            enc = (resp.headers.get("Content-Encoding") or "").lower()
            if "gzip" in enc or raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
                require(len(raw) <= MAX_BYTES * 2, "解压后响应过大")
            parsed = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as err:
        raise ValueError(f"Open Targets 接口返回 HTTP {err.code}")
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ValueError("无法连接 Open Targets（api.platform.opentargets.org），请检查台式机网络")
    except (ValueError, UnicodeDecodeError) as err:
        raise ValueError(f"Open Targets 响应解析失败：{str(err)[:90]}")
    if parsed.get("errors"):
        msg = str((parsed["errors"][0] or {}).get("message") or "查询失败")[:100]
        raise ValueError(f"Open Targets 查询报错：{msg}")
    return parsed.get("data") or {}


def _api_ver(data):
    v = ((data.get("meta") or {}).get("apiVersion")) or {}
    parts = [str(v.get(k)) for k in ("x", "y", "z") if v.get(k) is not None]
    return ".".join(parts) if parts else "unknown"


def _local_human_maps(db):
    by_uniprot = {}
    by_gene = {}
    with closing(sqlite3.connect(db.file.as_uri() + "?mode=ro", uri=True)) as cat_conn:
        for key, uniprot, gene in cat_conn.execute("SELECT key, uniprot, gene FROM items WHERE grp='human'"):
            up = str(uniprot or "").strip().upper()
            if up:
                by_uniprot[up] = key
            for g in re.split(r"[\s;,/]+", str(gene or "").upper()):
                if g and g not in by_gene:
                    by_gene[g] = (key, up)
    return by_uniprot, by_gene


def _cached_list(res_conn):
    if not _table_exists(res_conn, "ot_diseases612"):
        return []
    return [
        {
            "efo_id": r[0],
            "name": r[1],
            "description": r[2],
            "synonyms": json.loads(r[3] or "[]"),
            "total_targets": r[4],
            "api_version": r[5],
            "fetched_at": r[6],
        }
        for r in res_conn.execute(
            "SELECT efo_id, name, description, synonyms, total_targets, api_version, fetched_at "
            "FROM ot_diseases612 ORDER BY fetched_at DESC LIMIT 100"
        )
    ]


def _disease_detail(res_conn, efo_id):
    if not _table_exists(res_conn, "ot_diseases612"):
        return None
    row = res_conn.execute(
        "SELECT efo_id, name, description, synonyms, total_targets, api_version, fetched_at "
        "FROM ot_diseases612 WHERE efo_id=?",
        (efo_id,),
    ).fetchone()
    if not row:
        return None
    targets = [
        {
            "ensembl_id": r[0],
            "symbol": r[1],
            "target_name": r[2],
            "score": r[3],
            "datatype_scores": json.loads(r[4] or "{}"),
            "uniprot_id": r[5],
            "local_key": r[6],
            "match_kind": r[7],
            "api_version": r[8],
            "fetched_at": r[9],
        }
        for r in res_conn.execute(
            "SELECT ensembl_id, symbol, target_name, score, datatype_scores, uniprot_id, local_key, match_kind, api_version, fetched_at "
            "FROM ot_assoc612 WHERE efo_id=? ORDER BY score DESC",
            (efo_id,),
        )
    ]
    return {
        "efo_id": row[0],
        "name": row[1],
        "description": row[2],
        "synonyms": json.loads(row[3] or "[]"),
        "total_targets": row[4],
        "api_version": row[5],
        "fetched_at": row[6],
        "targets": targets,
        "datatype_labels": DATATYPE_LABELS,
    }


def _clean_score(val):
    try:
        f = float(val)
    except (TypeError, ValueError):
        return 0.0
    if not (0.0 <= f <= 1.0):
        return 0.0
    return round(f, 4)


def api(db, res_conn, u, d):
    op = d["op"]
    res_conn.executescript(SCHEMA)

    if op == "ot.list":
        return {"diseases": _cached_list(res_conn), "datatype_labels": DATATYPE_LABELS}

    if op == "ot.targets":
        efo_id = accounts.clean(d, "efo_id", 40).upper()
        require(EFO_RE.fullmatch(efo_id), "疾病编号格式无效（如 EFO_0001065）")
        detail = _disease_detail(res_conn, efo_id)
        require(detail, "本地尚未缓存该疾病，请先在线获取")
        return detail

    if op == "ot.search":
        q = accounts.clean(d, "q", 120)
        require(len(q) >= 2, "请输入至少 2 个字符的疾病英文名或 EFO/MONDO 编号")
        online = d.get("online", True) is not False
        cached_ids = {x["efo_id"] for x in _cached_list(res_conn)}
        local_hits = [
            {**x, "cached": True}
            for x in _cached_list(res_conn)
            if q.lower() in x["efo_id"].lower() or q.lower() in x["name"].lower() or q.lower() in (x["description"] or "").lower()
        ]
        if not online:
            return {"hits": local_hits, "api_version": "", "source": "cache"}
        data = _post_graphql(SEARCH_QUERY, {"q": q})
        ver = _api_ver(data)
        raw_hits = ((data.get("search") or {}).get("hits")) or []
        hits = []
        for h in raw_hits:
            eid = str(h.get("id") or "").upper()
            if not EFO_RE.fullmatch(eid):
                continue
            hits.append({
                "efo_id": eid,
                "name": str(h.get("name") or eid)[:200],
                "description": str(h.get("description") or "")[:400],
                "cached": eid in cached_ids,
            })
        return {"hits": hits, "total": (data.get("search") or {}).get("total", len(hits)), "api_version": ver, "source": "opentargets"}

    if op == "ot.fetch":
        require(u["role"] != "guest", "访客只读，不能发起在线拉取")
        efo_id = accounts.clean(d, "efo_id", 40).upper()
        require(EFO_RE.fullmatch(efo_id), "疾病编号格式无效（如 EFO_0001065）")
        size = d.get("size", MAX_TARGETS)
        require(type(size) == int and 1 <= size <= MAX_TARGETS, f"靶点拉取数量须在 1 至 {MAX_TARGETS} 之间")
        data = _post_graphql(DISEASE_QUERY, {"efoId": efo_id, "size": size})
        ver = _api_ver(data)
        dis = data.get("disease")
        require(isinstance(dis, dict) and dis.get("id"), f"Open Targets 未找到疾病 {efo_id}")
        now = stamp()
        syn_terms = []
        for sgroup in (dis.get("synonyms") or []):
            if isinstance(sgroup, dict):
                syn_terms.extend(str(t)[:120] for t in (sgroup.get("terms") or []) if t)
        syn_terms = list(dict.fromkeys(syn_terms))[:20]
        assoc = dis.get("associatedTargets") or {}
        total_targets = int(assoc.get("count") or 0)
        rows = assoc.get("rows") or []

        by_uniprot, by_gene = _local_human_maps(db)
        res_conn.execute(
            "INSERT OR REPLACE INTO ot_diseases612 VALUES(?,?,?,?,?,?,?)",
            (
                efo_id,
                str(dis.get("name") or efo_id)[:200],
                str(dis.get("description") or "")[:1000],
                json.dumps(syn_terms, ensure_ascii=False),
                total_targets,
                ver,
                now,
            ),
        )
        res_conn.execute("DELETE FROM ot_assoc612 WHERE efo_id=?", (efo_id,))
        for r in rows:
            tgt = r.get("target") or {}
            ens = str(tgt.get("id") or "").upper()
            if not ens:
                continue
            sym = str(tgt.get("approvedSymbol") or ens).upper()
            tname = str(tgt.get("approvedName") or "")[:240]
            score = _clean_score(r.get("score"))
            dt_scores = {
                str(ds.get("id")): _clean_score(ds.get("score"))
                for ds in (r.get("datatypeScores") or [])
                if isinstance(ds, dict) and ds.get("id")
            }
            # Map to local human protein catalog (UniProt SwissProt exact match preferred)
            uniprot_ids = [
                str(pid.get("id") or "").upper()
                for pid in (tgt.get("proteinIds") or [])
                if isinstance(pid, dict) and pid.get("source") == "uniprot_swissprot" and pid.get("id")
            ]
            local_key = ""
            matched_up = ""
            match_kind = "none"
            for up in uniprot_ids:
                if up in by_uniprot:
                    local_key = by_uniprot[up]
                    matched_up = up
                    match_kind = "uniprot"
                    break
            if not local_key and sym in by_gene:
                local_key, matched_up = by_gene[sym]
                match_kind = "gene"
            if not matched_up and uniprot_ids:
                matched_up = uniprot_ids[0]
            res_conn.execute(
                "INSERT OR REPLACE INTO ot_assoc612 VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (efo_id, ens, sym, tname, score, json.dumps(dt_scores, ensure_ascii=False), matched_up, local_key, match_kind, ver, now),
            )
        accounts.record(res_conn, u["login"], "ot.fetch", f"{efo_id} ({len(rows)} targets, OT {ver})")
        return _disease_detail(res_conn, efo_id)

    if op == "ot.delete":
        require(u["role"] != "guest", "访客只读，不能删除缓存")
        efo_id = accounts.clean(d, "efo_id", 40).upper()
        res_conn.execute("DELETE FROM ot_assoc612 WHERE efo_id=?", (efo_id,))
        cur = res_conn.execute("DELETE FROM ot_diseases612 WHERE efo_id=?", (efo_id,))
        require(cur.rowcount == 1, "未找到该疾病缓存")
        accounts.record(res_conn, u["login"], "ot.delete", efo_id)
        return {"ok": True}

    raise ValueError("未知的 Open Targets 操作")
