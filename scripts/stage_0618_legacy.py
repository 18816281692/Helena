"""Validate 0.6.17 -> 0.6.18 upgrade, rollback, reinstall, repeat install and JS syntax."""
from pathlib import Path
import shutil, zipfile, re, subprocess, json

p = Path(__file__).resolve().parent
pack = p.parents[2] / 'DrugLab_0618_Update.zip'
source = p.parent / 'v0617/trial/DrugLab_051'
root = p / 'trial/DrugLab_051'

if root.exists():
    shutil.rmtree(root)
shutil.copytree(source, root, ignore=shutil.ignore_patterns('results', 'updates', 'DrugLab_0*', 'models', '*.log'))
for x in ('models', 'results'):
    (root / x).mkdir(exist_ok=True)

def run(cmd):
    subprocess.run([str(root / 'DrugLab_0618' / cmd)], input=b'x\n', cwd=root, check=True, stdout=subprocess.DEVNULL)

def match(appdir):
    for name in json.loads((root / 'DrugLab_0618/checks.json').read_text('ascii')):
        x = root / 'app' / name
        y = appdir / name
        assert (x.read_bytes() == y.read_bytes() if y.is_file() else not x.exists()), name

with zipfile.ZipFile(pack) as z:
    assert z.testzip() is None
    assert 'DrugLab_0618/v9_patch/apply_v9_poseqc_patch.py' in z.namelist()
    assert 'DrugLab_0618/v9_patch/pose_qc_runner.py' in z.namelist()
    z.extractall(root)

run('Update_0618.cmd')
match(root / 'DrugLab_0618/payload')

html = (root / 'app/center.html').read_text('utf8').replace('<!--RESEARCH-->', (root / 'app/desk.html').read_text('utf8'))
jsfile = p / 'trial/scripts.js'
jsfile.write_text('\n'.join(re.findall('<script>(.*?)</script>', html, flags=re.S)), 'utf8')
subprocess.run(['node', '--check', str(jsfile)], check=True)

run('Rollback.cmd')
match(source / 'app')

run('Update_0618.cmd')
run('Update_0618.cmd')
match(root / 'DrugLab_0618/payload')

print('PASS stage 0.6.17 -> 0.6.18 install, rollback, reinstall, repeat, v9_patch tools, node --check')
