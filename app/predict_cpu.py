import sys, os
from pathlib import Path
import admet_ref

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / 'models' / 'admet-2.0.1'


def guard():
    try:
        admet_ref.require_idle()
    except (RuntimeError, OSError, admet_ref.subprocess.SubprocessError):
        sys.exit(7)


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == '--probe-rdkit':
        sys.path.insert(0, str(MODEL / 'site'))
        import rdkit
        print(getattr(rdkit, '__version__', 'unknown'))
        return
    guard()
    os.environ['MPLCONFIGDIR'] = str(MODEL / 'mpl')
    os.environ['CUDA_VISIBLE_DEVICES'] = '-1'
    sys.path.insert(0, str(MODEL / 'site'))
    if sys.argv[1] == '--verify':
        from importlib import metadata
        for line in (ROOT / 'app' / 'versions.txt').read_text('ascii').splitlines():
            name, wanted = line.split('==')
            if metadata.version(name) != wanted:
                sys.exit('版本不一致 ' + name)
        import torch
        torch.set_num_threads(1)
        from admet_ai import ADMETModel
        guard()
        model = ADMETModel(include_physchem=False, drugbank_path=None, num_workers=0)
        if str(model.device) != 'cpu':
            sys.exit('未确认 CPU')
        doc = dict(
            schema=admet_ref.SCHEMA_V1,
            task='QA',
            version=admet_ref.VERSION,
            endpoints=list(admet_ref.LIMITS),
            molecules=[dict(id=k, smiles=v) for k, v in admet_ref.REFERENCES.items()],
        )
        out = admet_ref.run_predictions(doc, model, guard)
        if not all(any(v is not None for v in r['values'].values()) for r in out['rows']):
            sys.exit('没有有效结果')
        print('参考分子模型自检通过。')
        return
    if len(sys.argv) != 2:
        sys.exit(2)
    path = Path(sys.argv[1]).resolve()
    if path.parent.parent != (ROOT / 'results' / 'admet').resolve() or path.name != 'request.json':
        sys.exit(2)
    sys.argv.append('--run')
    admet_ref.main()


if __name__ == '__main__':
    main()
