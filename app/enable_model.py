"""Optional installation into the independent DrugLab models directory."""
import hashlib, sys, os, json, subprocess, shutil, urllib.request, uuid
from pathlib import Path
import admet_ref
ROOT=Path(__file__).resolve().parents[1]
MODEL=ROOT/'models'/'admet-2.0.1'
URL='https://files.pythonhosted.org/packages/44/3c/d717024885424591d5376220b5e836c2d5293ce2011523c9de23ff7bf068/pip-25.3-py3-none-any.whl'
def main():
    print('仅配置 ADMET-AI 2.0.1 的 CPU 环境。需联网下载第三方依赖，请预留至少 5 GiB 和安装时间。')
    print('目录',MODEL)
    admet_ref.require_idle()
    if not shutil.disk_usage(ROOT).free>=5*1024**3:raise ValueError('磁盘空间不足')
    MODEL.mkdir(parents=True,exist_ok=True)
    installed=MODEL/'site'
    flag=MODEL/'READY'
    if not installed.exists():
        with urllib.request.urlopen(URL,timeout=60) as resp:b=resp.read(4*1024*1024)
        if hashlib.sha256(b).hexdigest()!='9655943313a94722b7774661c21049070f6bbb0a1516bf02f7c8d5d9201514cd':raise ValueError('pip 文件校验未通过')
        whl=MODEL/'pip.whl'
        whl.write_bytes(b)
        admet_ref.require_idle()
        stage=MODEL/('env-'+uuid.uuid4().hex[:6])
        subprocess.run([sys.executable,'-B','-X','utf8','-c',"import runpy,sys;sys.path.insert(0,sys.argv.pop(1));runpy.run_module('pip',run_name='__main__')",str(whl),'--isolated','--disable-pip-version-check','--no-cache-dir','install','--only-binary=:all:','--no-deps','--no-compile','--progress-bar','off','--timeout','120','--target',str(stage),'-r',str(ROOT/'app'/'versions.txt')],check=True,cwd=MODEL)
        if not (stage/'admet_ai'/'admet_model.py').is_file():
            raise ValueError('模型不完整')
        stage.rename(installed)
    admet_ref.require_idle()
    os.environ.update(OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1',MKL_NUM_THREADS='1',NUMEXPR_NUM_THREADS='1')
    if flag.exists():flag.unlink()
    subprocess.run([sys.executable,'-B','-X','utf8',str(ROOT/'app'/'predict_cpu.py'),'--verify'],cwd=MODEL,check=True,timeout=900)
    flag.write_text('admet-ai 2.0.1\n',encoding='ascii')
    print('模型就绪。请回到工作台刷新计算记录。')
if __name__=='__main__':
    try:main()
    except Exception as e:
        print('未通过安装或自检。请确认模拟自然结束、DockingMD 已空闲且网络正常。',e);sys.exit(1)
