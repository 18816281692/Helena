# -*- coding: utf-8 -*-
'''Regression tests for DrugLab 0.6.18 (repo-native): scoped PoseBusters / PoseGate / both.'''
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
V9_PATCH = ROOT / "v9_patch"
sys.path.insert(0, str(APP))

import pose_qc614


def find_node():
    exe = shutil.which("node")
    if exe:
        return exe
    cand = Path(r"C:\Program Files\nodejs\node.exe")
    return str(cand) if cand.is_file() else "node"


# 1. Docking-only scope: PoseBusters solely decides overall (never 'partial')
pb_pass = pose_qc614.normalize_pose_qc(
    {"pose_qc": {"posebusters": {"passed": True, "version": "0.3.1", "checks": {"bond_lengths": True}}}},
    scope="dock",
)
assert pb_pass["overall"] == "passed" and pb_pass["scope"] == "dock"

pb_fail = pose_qc614.normalize_pose_qc(
    {"pose_qc": {"pose_gate": {"passed": True}, "posebusters": {"passed": False, "checks": {"internal_steric_clash": False}}}},
    scope="dock",
)
assert pb_fail["overall"] == "failed"

pb_wait = pose_qc614.normalize_pose_qc(
    {"pose_qc": {"pose_gate": {"passed": True}}},
    scope="dock",
)
assert pb_wait["overall"] == "unverified"

# 2. MD-only scope: PoseGate solely decides overall
pg_pass = pose_qc614.normalize_pose_qc({"pose_qc": {"pose_gate": {"passed": True}}}, scope="md")
assert pg_pass["overall"] == "passed" and pg_pass["scope"] == "md"
pg_fail = pose_qc614.normalize_pose_qc({"pose_qc": {"pose_gate": {"passed": False, "reasons": ["clash"]}}}, scope="md")
assert pg_fail["overall"] == "failed"
pg_wait = pose_qc614.normalize_pose_qc({"pose_qc": {"posebusters": {"passed": True}}}, scope="md")
assert pg_wait["overall"] == "unverified"

# 3. Both scope: combined logic preserved
both_part = pose_qc614.normalize_pose_qc({"pose_qc": {"posebusters": {"passed": True}}}, scope="both")
assert both_part["overall"] == "partial"
both_ok = pose_qc614.normalize_pose_qc(
    {"pose_qc": {"pose_gate": {"passed": True}, "posebusters": {"passed": True}}},
    scope="both",
)
assert both_ok["overall"] == "passed"

# 4. external_has_pose_gate detects real PoseGate vs None/empty
assert pose_qc614.external_has_pose_gate({"poses": [{"pose_qc": {"pose_gate": {"passed": None}}}]}) is False
assert pose_qc614.external_has_pose_gate({"poses": [{"pose_qc": {"pose_gate": {"passed": True}}}]}) is True

# 5. summarize_job_qc records scope and computes dock-only counts without partial
s_dock = pose_qc614.summarize_job_qc(
    [
        {"run": 0, "ligand": "progesterone", "receptor": "3D90", "engine": "vina", "seed": 42},
        {"run": 1, "ligand": "levonorgestrel", "receptor": "3D90", "engine": "vina", "seed": 42},
    ],
    {"poses": [{"run": 0, "pose_qc": {"pose_gate": {"passed": None}, "posebusters": {"passed": True, "checks": {"bond_lengths": True}}}}]},
    scope="dock",
)
assert s_dock["scope"] == "dock"
assert s_dock["counts"]["passed"] == 1 and s_dock["counts"]["partial"] == 0 and s_dock["counts"]["unverified"] == 1

# 6. UI VM check for all 3 rendering modes (dock-only, md-only, both with live MD PoseGate merge)
js_src = r'''
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const html = fs.readFileSync(process.argv[2], 'utf8');
const start = html.indexOf('function qcBadge614');
const mdEnd = html.indexOf('function openPoseQcGuide614');
const code = html.slice(start, mdEnd);

const ctx = {
  esc: s => String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'),
  num: n => String(n),
  eng65: { vina: 'AutoDock Vina' },
  table: (h, rows) => '<table><thead>' + h.map(x => '<th>' + x + '</th>').join('') + '</thead><tbody>' + rows.map(r => '<tr>' + r.map(c => '<td>' + c + '</td>').join('') + '</tr>').join('') + '</tbody></table>',
  info: { hub: { tools: ['dock'] }, runs: [] },
};
vm.createContext(ctx);
vm.runInContext(code, ctx);

const dockRecord = {
  kind: 'dock',
  job: 'dock_20261231_084941_550e8f',
  poseQC614: {
    scope: 'dock',
    counts: { total: 1, passed: 1, partial: 0, failed: 0, unverified: 0, ai_poses: 0 },
    items: [{ run: 0, ligand: 'progesterone', receptor: '3D90', engine: 'vina', qc: { poseGate: { checked: false, passed: null, reasons: [] }, poseBusters: { checked: true, passed: true, version: '0.3.1', failed_items: [] }, overall: 'passed' } }],
  },
};

const outDock = ctx.poseQcTable614(dockRecord);
assert(outDock.includes('PoseBusters 构象质检（仅对接）'));
assert(!outDock.includes('<th>PoseGate</th>'));
assert(!outDock.includes('部分通过'));
assert(outDock.includes('<th>结论</th>'));

const outMd = ctx.mdQcCard618({
  kind: 'md', job: 'md_20261231_090000_aaaaaa',
  source65: { job: 'dock_20261231_084941_550e8f', run: 0, receptor: '3D90', ligand: 'progesterone', rank: 1, seed: 42 },
  review65: { poseGate: true, residues: 245, atoms: 1980, ligand: 23, charge: 0, disulfides: 1 },
  submitted65: { mode: 'production' },
});
assert(outMd.includes('PoseGate 构象审核（仅动力学）'));
assert(outMd.includes('通过'));
assert(!outMd.includes('<th>PoseBusters</th>'));

ctx.info = {
  hub: { tools: ['dock', 'md'] },
  runs: [{
    kind: 'md', job: 'md_20261231_090000_aaaaaa',
    source65: { job: 'dock_20261231_084941_550e8f', run: 0 },
    review65: { poseGate: true },
  }],
};
const outBoth = ctx.poseQcTable614(dockRecord);
assert(outBoth.includes('PoseGate + PoseBusters 统一构象质检'));
assert(outBoth.includes('<th>PoseGate</th>') && outBoth.includes('<th>PoseBusters</th>'));
assert(outBoth.includes('部分通过 0'));
assert(outBoth.includes('通过 1'));
assert(outBoth.includes('md_20261231_090000_aaaaaa'));

ctx.info = { hub: { tools: ['dock', 'md'] }, runs: [] };
const outWaitMd = ctx.poseQcTable614(dockRecord);
assert(outWaitMd.includes('待预检'));
assert(outWaitMd.includes('部分通过 1'));

console.log('PASS ui_qc618: dock-only, md-only, both-merged, both-awaiting-preflight');
'''

with tempfile.TemporaryDirectory(prefix="druglab_test618_") as tmp:
    js_check = Path(tmp) / "ui_qc618.cjs"
    js_check.write_text(js_src, encoding="utf-8")
    subprocess.run([find_node(), str(js_check), str(APP / "desk.html")], check=True)

# 7. v9_patch scripts compile cleanly
for name in ("apply_v9_poseqc_patch.py", "pose_qc_runner.py"):
    compile((V9_PATCH / name).read_bytes(), name, "exec")

print("PASS test618: scoped PoseBusters/PoseGate backend + frontend + v9_patch compile")
