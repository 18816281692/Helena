"""Build a digest-checked cumulative update (0.6.17 -> 0.6.18).

Implements scoped conformer QC:
- Docking-only: runs and displays PoseBusters only (overall verdict strictly from PoseBusters, no 'partial').
- MD-only: displays MD's corresponding PoseGate check card only (no PoseBusters).
- Dock + MD: displays both PoseGate (live-merged from linked MD review65 when present) and PoseBusters.
Also bundles hardened apply_v9_poseqc_patch.py & pose_qc_runner.py inside v9_patch/.
"""
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
import hashlib, json

p = Path(__file__).resolve().parent
base = p.parents[2]


def sha(b):
    return hashlib.sha256(b).hexdigest()


v617_zip = base / 'DrugLab_0617_Update.zip'
v617_sha = v617_zip.with_suffix('.zip.sha256').read_text('ascii').split()[0]
assert sha(v617_zip.read_bytes()) == v617_sha

with ZipFile(v617_zip) as z:
    files = {k.split('/', 1)[1]: z.read(k) for k in z.namelist()}

v617_checks = json.loads(files['checks.json'])
assert all(sha(files['payload/' + k]) == h for k, h in v617_checks.items())

previous = [dict(v617_checks)]
updated_files = (
    'pose_qc614.py',
    'v9api.py',
    'desk.html',
    'center.html',
    'server.py',
)
keys = tuple(dict.fromkeys(list(v617_checks.keys())))

for k in updated_files:
    files['payload/' + k] = (p / k).read_bytes()
for pf in ('Install_PoseQC_Desktop.cmd', 'install_poseqc.py', 'patch_v9_poseqc.py', 'apply_v9_poseqc_patch.py', 'fix_v9_poseqc_hook.py', 'pose_qc_runner.py'):
    src = p / 'v9_patch' / pf
    if src.is_file():
        files['v9_patch/' + pf] = src.read_bytes()

s = files['update.py'].decode('utf8')
s = s[:s.index('PREVIOUS=')] + 'PREVIOUS=' + repr(previous) + '\nFILES=' + repr(keys) + '\n' + s[s.index('def require('):]
s = (
    s.replace('DrugLab 0.6.17', 'DrugLab 0.6.18')
    .replace('before-0617', 'before-0618')
    .replace('0.6.17', '0.6.18')
    .replace('请核对是否为原版 0.6.16', '请核对是否为原版 0.6.17')
)
files['update.py'] = s.encode('utf8')
cmd_key = [k for k in list(files) if k.startswith('Update_') and k.endswith('.cmd')][0]
files['Update_0618.cmd'] = files.pop(cmd_key)
files['checks.json'] = json.dumps({k: sha(files['payload/' + k]) for k in keys}).encode('ascii')
files['Readme.txt'] = (p / 'Guide.txt').read_text('utf8').encode('utf-8-sig')

out = base / 'DrugLab_0618_Update.zip'
with ZipFile(out, 'w', ZIP_DEFLATED) as z:
    for k, v in files.items():
        if k.endswith('.py'):
            compile(v, k, 'exec')
        z.writestr('DrugLab_0618/' + k, v)
with ZipFile(out) as z:
    assert z.testzip() is None

out.with_suffix('.zip.sha256').write_text(sha(out.read_bytes()) + '  ' + out.name + '\n', 'ascii')
print(out.name, out.stat().st_size, sha(out.read_bytes()), len(keys), 'payload files')
