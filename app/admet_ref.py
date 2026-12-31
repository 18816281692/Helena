"""DrugLab desktop ADMET file adapter (v1 legacy references + v2 verified project molecules)."""
import argparse
import datetime
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys

VERSION = "2.0.1"
MAX_BATCH = 20
SCHEMA_V1 = "druglab.admet.request.v1"
RESULT_SCHEMA_V1 = "druglab.admet.result.v1"
SCHEMA_V2 = "druglab.admet.request.v2"
RESULT_SCHEMA_V2 = "druglab.admet.result.v2"

REFERENCES = {
    "DL-R001": "CC(=O)OC1=CC=CC=C1C(=O)O",
    "DL-R002": "CN1C=NC2=C1C(=O)N(C(=O)N2C)C",
    "DL-R003": "CC(=O)NC1=CC=C(C=C1)O",
}
LIMITS = dict(
    HIA_Hou=1,
    PPBR_AZ=100,
    BBB_Martins=1,
    CYP3A4_Veith=1,
    Clearance_Microsome_AZ=math.inf,
    Half_Life_Obach=math.inf,
    hERG=1,
    DILI=1,
    AMES=1,
)

ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
IK_RE = re.compile(r"^[A-Z]{14}-[A-Z]{10}-[A-Z]$")
SMILES_BAD = re.compile(r"[\s\x00-\x1f]")


def validate(doc):
    if not isinstance(doc, dict):
        raise ValueError("请求格式不符")
    schema = doc.get("schema")
    if schema not in (SCHEMA_V1, SCHEMA_V2):
        raise ValueError("请求格式不符")
    if doc.get("version") != VERSION or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", doc.get("task", "")):
        raise ValueError("版本或任务号不符")
    keys, records = doc.get("endpoints"), doc.get("molecules")
    if not isinstance(keys, list) or not keys or any(k not in LIMITS for k in keys) or len(set(keys)) != len(keys):
        raise ValueError("预测指标为空、重复或未知")
    if not isinstance(records, list) or not records:
        raise ValueError("待预测分子列表为空")

    if schema == SCHEMA_V1:
        if len(records) > len(REFERENCES):
            raise ValueError("v1 请求只接受 1 至 3 个公开参考分子")
        seen = set()
        for row in records:
            if not isinstance(row, dict):
                raise ValueError("分子记录格式错误")
            mid = row.get("id")
            if mid not in REFERENCES or REFERENCES[mid] != row.get("smiles") or mid in seen:
                raise ValueError("记录重复或结构不匹配")
            seen.add(mid)
        return

    # v2: verified project molecules up to MAX_BATCH
    if len(records) > MAX_BATCH:
        raise ValueError(f"单批最多提交 {MAX_BATCH} 个经核验的项目分子")
    seen = set()
    for row in records:
        if not isinstance(row, dict):
            raise ValueError("分子记录格式错误")
        mid = row.get("id")
        smiles = row.get("smiles")
        if not isinstance(mid, str) or not ID_RE.fullmatch(mid) or mid in seen:
            raise ValueError("分子编号无效或重复")
        if not isinstance(smiles, str) or not (1 <= len(smiles) <= 1000) or SMILES_BAD.search(smiles):
            raise ValueError("分子 SMILES 缺失、过长或含非法空白字符")
        ik = row.get("inchikey", "")
        if ik and (not isinstance(ik, str) or not IK_RE.fullmatch(ik)):
            raise ValueError("标准 InChIKey 格式错误")
        seen.add(mid)


def wsl_names(running=False):
    exe = Path(os.environ["SystemRoot"]) / "System32" / "wsl.exe"
    args = [str(exe), "--list"] + (["--running"] if running else []) + ["--quiet"]
    out = subprocess.run(args, check=True, timeout=8, stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout
    value = out.decode("utf-16-le" if b"\0" in out else "utf-8-sig")
    return {line.strip("\ufeff \r\n*").casefold() for line in value.splitlines()}


def require_idle():
    if sys.platform != "win32" or "dockingmd" not in wsl_names():
        raise RuntimeError("未确认 Windows 原生环境与已注册的 DockingMD，未运行模型")
    if "dockingmd" in wsl_names(True):
        raise RuntimeError("DockingMD 正在运行，本次不启动或继续推理，请等自然空闲")


def run_predictions(doc, model, guard):
    validate(doc)
    is_v2 = doc["schema"] == SCHEMA_V2
    output = []
    from audit55 import readout
    for mol in doc["molecules"]:
        guard()
        raw = model.predict(smiles=mol["smiles"])
        checks = {k: readout(raw, k, LIMITS[k]) for k in doc["endpoints"]}
        item = {
            "id": mol["id"],
            "smiles": mol["smiles"],
            "values": {k: v["value"] for k, v in checks.items()},
            "checks": checks,
        }
        if is_v2:
            for meta_key in ("key", "inchikey", "source", "rev"):
                if meta_key in mol:
                    item[meta_key] = mol[meta_key]
        output.append(item)
    guard()
    return {
        "schema": RESULT_SCHEMA_V2 if is_v2 else RESULT_SCHEMA_V1,
        "model": "admet-ai",
        "version": VERSION,
        "task": doc["task"],
        "endpoints": doc["endpoints"],
        "rows": output,
        "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path)
    parser.add_argument("--run", action="store_true", help="确认台式机空闲后显式运行")
    args = parser.parse_args()
    if args.request.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("请求文件过大")
    doc = json.loads(args.request.read_text(encoding="utf-8-sig"))
    validate(doc)
    print("请求检查通过", doc["task"], len(doc["molecules"]), "个分子", len(doc["endpoints"]), "项指标")
    if not args.run:
        print("仅检查文件。未读取 WSL 状态，未加载模型。")
        return
    target = args.request.with_suffix(".result.json")
    if target.exists():
        raise FileExistsError("已存在结果文件，请另存请求后再运行")
    if sys.version_info < (3, 11):
        raise RuntimeError("模型需要单独的 Python 3.11 或更新环境")
    from importlib.metadata import version
    if version("admet-ai") != VERSION:
        raise RuntimeError("需要 admet-ai==" + VERSION)
    require_idle()
    os.environ.update(
        CUDA_VISIBLE_DEVICES="-1",
        OMP_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
        OPENBLAS_NUM_THREADS="1",
        NUMEXPR_NUM_THREADS="1",
    )
    import torch
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    if torch.cuda.is_available():
        raise RuntimeError("未能隔离 GPU，停止运行")
    from admet_ai import ADMETModel
    require_idle()
    model = ADMETModel(include_physchem=False, drugbank_path=None, num_workers=0)
    if str(model.device) != "cpu":
        raise RuntimeError("模型设备不是 CPU")
    data = run_predictions(doc, model, require_idle)
    text = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)
    with target.open("x", encoding="utf-8") as stream:
        stream.write(text)
    print("结果已保存", target)


if __name__ == "__main__":
    try:
        main()
    except Exception as err:
        sys.exit("未完成。请检查请求、环境或 WSL 状态。 " + str(err))
