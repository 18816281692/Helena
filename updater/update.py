"""DrugLab 0.6.18 catalog update."""
import os, json, sys, socket, uuid, hashlib
from pathlib import Path

HERE=Path(__file__).resolve().parent
ROOT=Path(sys.executable).resolve().parents[2]
PREVIOUS=[{'hub60.py': '92ff475a3694dbc2972f9cc5f1926d3d2616ac0fcebecd0d7d7ac06f70aa5609', 'connectors.py': '42d52a1f5fff109d8dc3e8d1e3a572dc9c05cd134ca3cdcd6605ab475527cb5a', 'accounts.py': '3c66baacf1c9e734a78d0729435320a71d134c600c53f0d4fd9797e2ceaf7b61', 'projects.py': 'e5b67d1ce24b6e6a1dbcdbb82b3d430363885da244955b26de085ecc1a9bbdcb', 'desk.html': '0a2e9346bb11161c25570ac0ea1d2d2c150420f652bd94a1e96f0de2d0a1003a', 'center.html': '5010b62f32b344aa25b67af68a29372cfc7f3d756267f3131093677a250b8eb8', 'server.py': '0a3fdd8c260fc0c318c60bcececc1d2993071a2a55732e773857bedbbf58112a', 'catalog.py': '4e4265192f78efe2447d4846497f9ddc9ee5f4cc1fe7650201b1dc401292e3e1', 'updates62.py': 'c122d102d321752ed1d4f8781c520eb338633e077c156c68dec4d5c22228deb5', 'compound63.py': '70a3fc991179affc24997fa8ede6218fbc19a6a4be470c55628183276b81e3bf', 'fill64.py': '162c9a948f21453d141d4218345886f50ba59dae796148a4d8e21c18286e8cc2', 'queue55.py': '1da50978972218e51d019aa8aacc07f6da96bfde1733c443034cafb256570478', 'v9api.py': 'f3930aab8d662ac2923019c8ae39dff3751d16abf36d29e0642533e6e0015e42', 'v9link.py': '27a2202e9b8b12f28311685e06aaecbb760c832d9d39fdb07f27966717843abf', 'chem_worker67.py': 'b8ef16097056d3b16e0344a2372df850ff133fa46673365da09200499caa83e8', 'chemcore67.py': 'fb7f8d0e509273d8326b30fd92d4f5220dcb8369e6de86d09cc9ecec9f8a0442', 'admet_ref.py': '989c7a199fb7538644a7549d4c6787e6a89d58f8d4b4b79e9080993441f454df', 'predict_cpu.py': '8aa2d37bead0c078accfa0f60e44a29598a08fc08d5cc4d5cbcece05bb6112ee', 'evidence55.py': '602c4bf51714e8fcd0c5860f5f0f3287444d51bc8fb5dd4b2f635da71b255c8c', 'report55.py': '014eeba9793f9e4ea55598fad021aa10549fc1ec159404589e8b67089b8c4a6a', 'opentargets612.py': '4f5c51dadd58b96824043b3fc93578504c8322f7423d315d2034f279ae7a007d', 'pose_qc614.py': '179d989188af70a11076f7ac9447b5c130188f133174b9bf785395c902d7f3d4', 'steroid_refs616.py': 'b964073fcc19179f5537f2a8ad20b4a81151a9c7ce79f41cba89eb50169c493e'}]
FILES=('hub60.py', 'connectors.py', 'accounts.py', 'projects.py', 'desk.html', 'center.html', 'server.py', 'catalog.py', 'updates62.py', 'compound63.py', 'fill64.py', 'queue55.py', 'v9api.py', 'v9link.py', 'chem_worker67.py', 'chemcore67.py', 'admet_ref.py', 'predict_cpu.py', 'evidence55.py', 'report55.py', 'opentargets612.py', 'pose_qc614.py', 'steroid_refs616.py')
def require(ok,msg):
    if not ok:raise ValueError(msg)
def hashes(files):
    return {k:hashlib.sha256(v).hexdigest() for k,v in files.items() if v is not None}
def readset(folder):
    out={}
    for name in FILES:
        path=folder/name
        require(path.resolve()==path and not path.is_symlink(),'更新目标存在链接')
        out[name]=path.read_bytes() if path.is_file() else None
    return out
def replace(path,data):
    if data is None:
        # Only files added by this release and verified against its manifest.
        path.unlink(missing_ok=True)
        return
    tmp=path.with_name('dl-'+uuid.uuid4().hex+'.new')
    try:
        with tmp.open('xb') as f:
            f.write(data);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:tmp.unlink(missing_ok=True)
def apply(root,revert=False):
    app=root/'app'
    print('核对安装目录',root)
    require(any((root/f'DrugLab-{ver}.txt').is_file() for ver in ('0.5.1','0.5.2')) and (root/'database/catalog.sqlite3').is_file() and (app/'demo.html').is_file(),'未找到完整安装，不能在解压目录中更新。')
    backup=root/'updates'/'before-0618'
    require(app.resolve()==app and backup.resolve()==backup,'路径异常')
    with socket.socket() as sock:
        if os.name=='nt':sock.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        try:sock.bind(('127.0.0.1',8921))
        except OSError:raise ValueError('请先在 DrugLab 服务窗口按 Ctrl+C，关闭本程序后再更新。原计算工作台无需退出。')
        wanted=json.loads((HERE/'checks.json').read_text('ascii'))
        before=readset(app)
        current=hashes(before)
        import sqlite3,contextlib
        db=root/'database'/'research054.sqlite3'
        if db.exists():
            with contextlib.closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as c:
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='bridge65'").fetchone():
                    require(not c.execute("SELECT 1 FROM bridge65 WHERE active=1").fetchone(),'请先完成或核对当前 V9 请求，再进行版本变更。')
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='pending55'").fetchone():
                    require(not c.execute("SELECT 1 FROM pending55 WHERE active=1").fetchone(),'请等待排队和运行中的任务结束')
        history=root/'database/updates062.sqlite3'
        if history.is_file() and ((revert and current==wanted) or (not revert and current in PREVIOUS)):
            with contextlib.closing(sqlite3.connect(history.as_uri()+'?mode=ro',uri=True)) as c:
                raw=c.execute('select doc from jobs order by id desc limit 1').fetchone()
                last=json.loads(raw[0]) if raw else {}
                if revert:
                    require(not last or last.get('state') in ('结束','完成','已入库'),'回退前请完成或结束当前更新任务。')
                else:
                    require(not last or last.get('state') in ('结束','完成','已入库','待审核'),'请等待下载结束或结束本批。待审核批次可以保留。')
        if revert:
            if current in PREVIOUS:
                print('已是旧版，无需还原。');return
            require(current==wanted,'发现非本次更新文件，已停止。')
            after=readset(backup)
            require(hashes(after) in PREVIOUS,'未找到有效备份，已停止。')
        else:
            if current==wanted:
                print('已安装 0.6.18，无需重复更新。');return
            require(current in PREVIOUS,'请核对是否为原版 0.6.17，当前文件不匹配或存在本地修改，已停止。')
            after=readset(HERE/'payload')
            require(set(wanted)==set(FILES) and hashes(after)==wanted,'更新包校验失败，请重新解压。')
            backup.mkdir(exist_ok=True,parents=True)
            for name,data in before.items():
                dest=backup/name
                if data is not None and not dest.exists():
                    with dest.open('xb') as f:f.write(data)
            require(hashes(readset(backup))==current,'旧版本备份不匹配，已停止。')
        for key,data in after.items():
            if key.endswith('.py') and data is not None:compile(data,key,'exec')
        done=[]
        try:
            for key in (reversed(FILES) if revert else FILES):
                if before[key]==after[key]:continue
                replace(app/key,after[key]);done.append(key)
            require(readset(app)==after,'更新校验失败')
        except BaseException:
            for key in reversed(done):replace(app/key,before[key])
            raise
    print('已恢复更新前的版本。' if revert else '已安装 DrugLab 0.6.18。')
    print('请双击',root/'Start_LAN.cmd')
if __name__=='__main__':
    try:apply(ROOT,'--rollback' in sys.argv)
    except Exception as err:
        print('操作未完成。',err);sys.exit(1)
