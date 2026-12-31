"""Contract with the local V9 application. Only the fixed reference panel is exposed."""
import hashlib,json,os,re,subprocess,time
from http.client import HTTPConnection
from pathlib import Path
import connectors as native,hub60
from catalog import require,stamp

ROOT=Path('E:/docking')
HOST='127.0.0.1'
PORT=8787
LIG={
 'progesterone':('CHEMBL103',5994,'孕酮'),
 'levonorgestrel':('CHEMBL1389',13109,'左炔诺孕酮'),
 'medroxyprogesterone_acetate':('CHEMBL717',6279,'醋酸甲羟孕酮'),
 'drospirenone':('CHEMBL1509',68873,'屈螺酮'),
 'norethisterone':('CHEMBL1162',6230,'炔诺酮')}
REC={'PR':('P06401',('1A28','3D90','1SQN','1SR7')),'AR':('P10275',('2AMA','2AM9')),'MR':('P08235',('2AA2','2A3I'))}
PROTEINS={p:(u,t) for t,(u,pdbs) in REC.items() for p in pdbs}
OPTIONS=('vina','autodock4','both','diffdock','vina+diffdock')
TERMINAL=('failed','completed','interrupted','canceled','cancelled')
class Offline(Exception):pass
class Rejected(ValueError):pass

def deployment(db):
    home=native.native_root(db)
    web=home.parents[2] if len(home.parents)>2 else None
    require(web in (ROOT,ROOT/'docking_web_windows') and home==web/'results/progestin_workflow/web_jobs'
        and hub60.safe_root(home),'请在台式机核对 V9 公共工作区和本机历史目录。')
    scripts=web/'scripts'
    cfg=web/'configs/progestin_workflow.json'
    require(hub60.safe_root(scripts) and hub60.safe_path(cfg),'工作区路径异常，未启用连接。')
    mark,mhash=native.read(scripts/'integrated_v9.json',2097152)
    hashes=mark.get('files')
    require(isinstance(hashes,dict),'V9 安装标记不完整。')
    for name in ('progestin_web.py','md_web.py','lan_accounts.py','task_center.py'):
        f=scripts/name
        require(hub60.safe_path(f) and f.is_file() and 0<f.stat().st_size<=4194304 and hashlib.sha256(f.read_bytes()).hexdigest()==hashes.get(name),'V9 脚本和安装标记不匹配，请管理员核对安装。')
    conf,ch=native.read(cfg,2097152)
    require(web/str(conf.get('output',''))/'web_jobs'==home,'V9 输出目录与历史目录不一致。')
    return web,conf,hashlib.sha256((str(web)+mhash+ch).encode()).hexdigest()

def launch(web):
    # The administrator authorizes reuse of the same local backend as V9.3, without its LAN gateway.
    py=ROOT/'envs/docking/python.exe'
    require(os.name=='nt' and web in (ROOT,ROOT/'docking_web_windows') and hub60.safe_path(py) and py.is_file(),'未找到原 V9 本机环境。')
    env=os.environ.copy()
    for k in ('PYTHONPATH','PYTHONHOME','PYTHONSTARTUP'):env.pop(k,None)
    env['PATH']=os.pathsep.join([str(py.parent/'Library/bin'),str(py.parent/'Scripts'),str(py.parent),env.get('PATH','')])
    args=[str(py),'-E','-s','-u','-X','utf8',str(web/'scripts/progestin_web.py'),'--host',HOST,'--port',str(PORT),'--config',str(web/'configs/progestin_workflow.json')]
    proc=subprocess.Popen(args,cwd=web,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
    for i in range(40):
        time.sleep(.6)
        require(proc.poll() is None,'V9 本机服务启动失败，请检查原环境与端口。')
        try:return http('/api/status')
        except ConnectionRefusedError:continue
    raise Offline('V9 启动较慢，请稍后检查连接。')

def api_error(doc,path):
    s=str(doc.get('error',''))[:1200]
    for terms,msg in [(('过期','token'),'预检已失效，请重新预检。'),(('PoseGate','试跑','静态检查','骨架','轴角'),'原工作台的构象审核未通过，请复核输入。'),
        (('键级','SDF'),'所选构象的配体键级资料不完整。'),(('残基','肽链','重原子'),'所选构象未通过结构完整性检查。'),
        (('种子','参数','超出范围'),'V9 拒绝了所选参数，请核对设置。'),(('WSL','未安装','未部署'),'V9 报告运行环境不可用，请联系台式机管理员。')]:
        if any(t in s for t in terms):return msg
    return 'V9 未通过该构象的预检，请核对所选记录。' if path.endswith('preflight') else 'V9 未接受请求，请核对原工作台状态与所选参数。'

def http(path,post=None,timeout=None):
    if post is not None:require(path in ('/api/dock','/api/md/preflight','/api/md/start'),'不支持该操作。')
    else:require(path in ('/api/status','/api/md/environment') or path.startswith('/api/jobs/') and native.JOB.fullmatch(path[10:]),'无效的本机查询。')
    wait=timeout if timeout is not None else (65 if path.endswith('preflight') else 18)
    h=HTTPConnection(HOST,PORT,timeout=wait)
    # No user-controlled URL, cookies, redirects, account-selection headers or browser credentials.
    try:
        data=None if post is None else json.dumps(post,allow_nan=False,separators=(',',':')).encode('utf8')
        headers={'Accept':'application/json','Connection':'close'}
        if data is not None:headers.update({'Content-Type':'application/json','Origin':'http://%s:%s'%(HOST,PORT)})
        h.request('GET' if data is None else 'POST',path,data,headers)
        res=h.getresponse()
        if res.status==404 and path.startswith('/api/jobs/'):raise Offline('V9 尚未返回该作业，请核对原服务及任务状态。')
        raw=res.read(8*1024*1024+1)
        if len(raw)>8*1024*1024 or res.headers.get_content_type()!='application/json':raise Offline('V9 返回格式异常，请核对 8787 端口。')
        try:doc=json.loads(raw)
        except (ValueError,RecursionError):raise Offline('V9 未返回完整记录。')
        if type(doc)!=dict:raise Offline('V9 未返回完整记录。')
        if res.status in (400,403,404,422):raise Rejected(api_error(doc,path))
        if res.status!=200:raise Offline('V9 服务未返回有效响应。')
        return doc
    finally:h.close()

def number(v,lo,hi,integer=False):
    require(type(v) in (int,float) and lo<=v<=hi and (not integer or int(v)==v),'参数超出 V9 允许范围或格式错误。')
    return int(v) if integer else float(v)
def seeds(v):
    require(type(v)==list and 1<=len(v)<=5,'请设置 1 至 5 个随机种子。')
    vals=[number(n,1,2147483646,True) for n in v]
    require(len(set(vals))==len(vals),'种子不能重复。')
    return vals
def short_ver(v):
    s=str(v or '').strip()
    m=re.search(r'\d+(?:\.\d+)+(?:[-+._][A-Za-z0-9]+)?',s)
    return m.group(0)[:28] if m else ('installed' if s=='installed' else '')

def short_text(v,limit=60):
    s=re.sub(r'[A-Za-z]:\\[^\s]+|/[^\s]+',' ',str(v or ''))
    s=' '.join(s.replace('\r',' ').replace('\n',' ').split())
    return s[:limit]

def dock_environment(env,cores):
    tools=env.get('tools') or {}
    items={}
    for name in ('vina','autodock4','autogrid4','obabel','gmx','openfe','diffdock','posebusters'):
        row=tools.get(name) if isinstance(tools.get(name),dict) else {}
        items[name]=dict(available=row.get('available') is True,version=short_ver(row.get('version')) if row.get('available') is True else '')
    py=re.match(r'^(\d+(?:\.\d+){1,3})',str(env.get('python') or '').strip())
    return dict(python=py.group(1) if py else '',cpu=cores,gpu=short_text(env.get('gpu'),64),rdkit=env.get('rdkit_available') is True,tools=items)

def md_environment(timeout=18):
    try:
        doc=http('/api/md/environment',timeout=timeout)
    except Exception:
        return dict(ready=False,state='暂未检出')
    if doc.get('ready') is not True:
        return dict(ready=False,state='未就绪')
    gmx_raw=str(doc.get('gromacs') or '')
    gm=re.search(r'GROMACS\s+version:\s*([^\r\n]{1,40})',gmx_raw,re.I)
    gmx=short_text(gm.group(1) if gm else short_ver(gmx_raw),40)
    mda=short_ver(doc.get('mdanalysis'))
    distro=short_text(doc.get('distro'),32)
    gt=doc.get('gpu_test')
    gpu_test='已通过' if gt is True or (isinstance(gt,dict) and gt.get('ok') is True) or (isinstance(gt,str) and gt.lower() in ('pass','passed','ok','true')) else ''
    return dict(ready=True,state='已就绪',gromacs=gmx,mdanalysis=mda,distro=distro,gpuTest=gpu_test)

def capability(web,config,doc,sig):
    env=doc.get('environment') or {}
    require(Path(str(env.get('workspace_root','')))==web,'8787 端口对应的工作区与授权目录不一致。')
    def rows(src,k):return {x.get('id'):x for x in src.get(k,[]) if isinstance(x,dict)}
    aa,bb=rows(config,'ligands'),rows(doc,'ligands')
    rr,ss=rows(config,'receptors'),rows(doc,'receptors')
    ligands=[];receptors=[]
    # Keep built-in verified panel AND dynamically admit any additional V9-reviewed ligand/receptor!
    import steroid_refs616
    known_lig=dict(LIG)
    for key,(ch,cid,cn) in known_lig.items():
        if not (key in aa and key in bb):continue
        if all(str(x.get('cid'))==str(cid) or (key=='norethisterone' and x.get('cid') is None) for x in (aa[key],bb[key])):
            ligands.append(dict(id=key,key=ch,cid=cid,label=cn))
    seen_lig={x['id'] for x in ligands}
    for lid,row_a in aa.items():
        if lid in seen_lig or lid not in bb:continue
        row_b=bb[lid]
        cid=str(row_a.get('cid') or '')
        s_ch,s_ref=steroid_refs616.lookup(cid=cid,chembl=str(row_a.get('chembl') or ''))
        ch_id=str(row_a.get('chembl') or s_ch or '')
        if ch_id and cid and str(row_b.get('cid') or '')==cid:
            ligands.append(dict(id=lid,key=ch_id,cid=int(cid) if cid.isdigit() else cid,label=str(row_a.get('name') or (s_ref['zh'] if s_ref else lid))))
            seen_lig.add(lid)
    seen_rec=set()
    for code,(uniprot,target) in PROTEINS.items():
        if not rr.get(code,{}).get('reviewed'):continue
        if all(x.get('target')==target and x.get('chain')=='A' for x in (rr[code],ss.get(code,{}))):
            receptors.append(dict(id=code,key=uniprot,target=target,chain='A'))
            seen_rec.add(code)
    for code,row_r in rr.items():
        if code in seen_rec or not row_r.get('reviewed') or code not in ss:continue
        row_s=ss[code]
        up=str(row_r.get('uniprot') or '').strip().upper()
        tg=str(row_r.get('target') or '').strip()
        ch=str(row_r.get('chain') or 'A').strip().upper()
        if up and tg and row_s.get('target')==tg and str(row_s.get('chain') or 'A').strip().upper()==ch:
            receptors.append(dict(id=code,key=up,target=tg,chain=ch))
            seen_rec.add(code)
    require(ligands and receptors,'未找到身份一致的内置参考组合。')
    tools=env.get('tools',{})
    valid=lambda key:tools.get(key,{}).get('available') is True
    engines=(['vina'] if valid('vina') else [])+(['autodock4'] if valid('autodock4') and valid('autogrid4') else [])
    if len(engines)==2:engines.append('both')
    if valid('diffdock'):
        engines.append('diffdock')
        if valid('vina'):engines.append('vina+diffdock')
    require(engines,'V9 未检出可用的对接引擎。')
    defaults=doc.get('defaults') or {}
    cores=number(env.get('cpu_count'),1,2048,True)
    cpu=min(cores,number(defaults.get('cpu',8),1,2048,True))
    dock=dict(engine=engines[0],preset='quick',cpu=cpu,box_size=number(defaults.get('box_size',22),10,40),num_modes=number(defaults.get('num_modes',9),1,20,True),seeds=[42],exhaustiveness=8)
    md=dict(mode='pilot',length_ns=0.1,cpu=min(8,cores),temperature_K=300,gpu='auto',mmgbsa=True,seeds=[942])
    return dict(ligands=ligands,receptors=receptors,engines=engines,cpu=cores,dock=dock,md=md,diffdockReady=valid('diffdock'),poseBustersReady=valid('posebusters'),env=dock_environment(env,cores),stamp=stamp(),signature=sig)

def connect(db,auth,allow_launch=False,allow_md=False,adopt=False):
    web,conf,sig=deployment(db)
    if not adopt:
        require(sig==auth['signature'],'V9 文件或公共目录发生变化，请检查安装完整性。')
    try:doc=http('/api/status')
    except ConnectionRefusedError:
        if not (allow_launch and auth.get('start')):raise Offline('V9 本机服务未运行，等待资源空闲后将自动启动。')
        doc=launch(web)
    cap=capability(web,conf,doc,sig)
    # Some approved V9 installations predate PoseGate. Respect the original service's own gates.
    md_script=(web/'scripts/md_web.py').read_bytes()
    cap['poseGate']=b'pose_guard' in md_script or b'pose_gate' in md_script
    occupied=any(x.get('status') in ('queued','running','pause_requested','paused') for x in doc.get('jobs',[]) if type(x)==dict)
    if allow_md and not occupied:
        cap['mdEnv']=md_environment()
    return cap,occupied

def matches(cap,t):
    items=t['items']
    pairs={'ligands':[],'receptors':[]}
    gaps=[]
    for x in items:
        k=x['key']
        if x['group']=='compound':
            group='ligands'
            found=[r for r in cap[group] if r['key']==k==x['chembl'] and x['source']=='ChEMBL' and (not x['cid'] or str(x['cid'])==str(r['cid']))]
        else:
            group='receptors'
            found=[r for r in cap[group] if x['group']=='human' and x['source']=='UniProt UP000005640' and k==x['uniprot']==r['key'] and r['id'] in x['pdb'].split(';')]
        if not found:gaps.append(k)
        else:pairs[group]+=found
    for group in pairs:
        if not pairs[group]:pairs[group]=cap[group]
    return dict(**pairs,gaps=gaps[:12],missing=len(gaps),hasL=any(x['group']=='compound' for x in items),hasR=any(x['group']!='compound' for x in items))

def dock_request(t,cap,data):
    allowed=matches(cap,t)
    require(not allowed['missing'],'清单含未匹配的条目，请核对后保存新版本。')
    def selected(group,all_required):
        v=data.get(group)
        choices={x['id']:x['key'] for x in allowed[group]}
        require(type(v)==list and 0<len(v)<=len(choices) and all(type(k)==str and k in choices for k in v) and len(set(v))==len(v),'请选择该版本允许的内置条目。')
        require(not all_required or {choices[k] for k in v}==set(choices.values()),'每个已选对象都必须参与，蛋白至少选择一个已匹配结构。')
        return sorted(v)
    l=selected('ligands',allowed['hasL'])
    r=selected('receptors',allowed['hasR'])
    p=data.get('params')
    require(type(p)==dict and set(p)<=set(cap['dock']) and p.get('engine') in cap['engines'] and p.get('preset') in ('quick','full','custom'),'请核对引擎和预设。')
    q=dict(engine=p['engine'],preset=p['preset'],cpu=number(p.get('cpu'),1,cap['cpu'],True),
       box_size=number(p.get('box_size'),10,40),num_modes=number(p.get('num_modes'),1,20,True))
    if q['preset']=='custom':q.update(seeds=seeds(p.get('seeds')),exhaustiveness=number(p.get('exhaustiveness'),1,64,True))
    elif q['preset']=='full':q.update(seeds=[42,7,2026],exhaustiveness=32)
    else:q.update(seeds=[42],exhaustiveness=8)
    return dict(ligands=l,receptors=r,params=q)
def md_params(cap,p):
    require(type(p)==dict and set(p)==set(cap['md']) and p.get('mode') in ('pilot','production') and type(p.get('mmgbsa'))==bool and p.get('gpu') in ('auto','cpu','cuda'),'请核对 V9 动力学参数。')
    return dict(mode=p['mode'],length_ns=number(p.get('length_ns'),.01,1000),cpu=number(p.get('cpu'),1,min(64,cap['cpu']),True),temperature_K=number(p.get('temperature_K'),250,350),gpu=p['gpu'],mmgbsa=p['mmgbsa'],seeds=seeds(p.get('seeds')))

def send(kind,rid,body):
    if kind=='dock':
        ans=http('/api/dock',dict(job_name=rid,builtin_ligands=body['ligands'],builtin_receptors=body['receptors'],**body['params']))
    else:
        require(kind=='md' and body.get('reviewed') is True,'请先核对预检结果。')
        ans=http('/api/md/start',dict(token=body['token'],reviewed=True))
    jid=ans.get('job_id')
    if not (type(jid)==str and native.JOB.fullmatch(jid) and jid.startswith(kind+'_')):raise Offline('V9 回执不完整。')
    return jid

def preflight(body):
    source=body['source']
    ans=http('/api/md/preflight',{k:source[k] for k in ('job','run','rank')}|dict(params=body['params']))
    token=ans.get('token')
    require(isinstance(token,str) and re.fullmatch(r'[a-f0-9]{32}',token),'V9 未返回有效的预检凭据。')
    ref=ans.get('source') or {}
    require(all(ref.get(k)==v for k,v in source.items()) and re.fullmatch('[0-9a-f]{64}',str(ref.get('complex_sha256',''))),'预检来源不一致，已阻止。')
    require(all(ans['params'].get(k)==v for k,v in body['params'].items()),'预检返回的参数与选择不一致，请重新核对。')
    prep=ans['preparation']
    hist=[native.label61(str(x['residue']).replace(':','-'))+'='+native.label61(x['state']) for x in prep['histidines']]
    review=dict(residues=len(prep['residues']),atoms=number(prep.get('heavy_atoms'),1,10000000,True),
        ligand=number(ans.get('heavy_atoms'),1,10000,True),charge=number(ans.get('ligand_charge'),-100,100,True),
        hist=hist,disulfides=len(prep['disulfides']),poseGate=bool(prep.get('pose_gate')),digest=ref['complex_sha256'])
    require(review['residues'] and (not body.get('requiresGate',True) or review['poseGate'] or body['params']['mode']=='pilot'),'未获得完整的 V9 审核结果。')
    return token,review

def identity(job,kind,rid,remote,body):
    require(job.get('kind')==kind and job.get('job_id')==remote and job.get('status') in native.STATE and not any(job.get(k) for k in ('deleted','deleted_at','in_trash','trashed')),'任务号、类型或可见性与授权记录不匹配。')
    p=job.get('params',{})
    require(all(p.get(k)==v for k,v in body['params'].items() if k!='engine'),'返回参数与提交参数不符。')
    if kind=='dock':
        choice=body['params']['engine']
        engines=['vina','autodock4'] if choice=='both' else (['vina','diffdock'] if choice=='vina+diffdock' else [choice])
        require(job.get('name')==rid and p.get('engines')==engines,'当前作业与本次提交不匹配。')
        for x in (job.get('results') or [])+(job.get('summary') or []):
            require(x.get('ligand_id') in body['ligands'] and x.get('receptor_id') in body['receptors'] and x.get('engine','vina') in engines,'结果对象与已选清单不匹配。')
    else:
        s=job.get('md_source') or {}
        require(all(s.get(k)==v for k,v in body['source'].items()) and s.get('complex_sha256')==body['review']['digest'],'动力学来源与预检记录不匹配。')

def poses(job):
    rows=[]
    for i,x in enumerate((job.get('results') or [])[:400]):
        scores=[]
        for val in str(x.get('all_mode_scores','')).split('|')[:20]:
            try:scores.append(native.number(float(val)))
            except (ValueError,OverflowError):scores.append(None)
        if not scores or not any(n is not None for n in scores):scores=[native.number(x.get('top1_score_kcal_mol'))]
        if not any(n is not None for n in scores):continue
        if x.get('seed') not in job['params']['seeds']:continue
        eng=x.get('engine','vina')
        item=dict(run=i,ligand=x['ligand_id'],receptor=x['receptor_id'],seed=x['seed'],engine=eng,scores=scores,ai_pose=(eng=='diffdock'))
        if x.get('confidence') is not None:item['confidence']=native.number(x.get('confidence'))
        if isinstance(x.get('pose_qc'),dict):item['pose_qc']=x['pose_qc']
        rows.append(item)
    return rows

def observe(db,row,body):
    jid=row['remote'];kind=row['kind']
    require(native.JOB.fullmatch(jid) and jid.startswith(kind+'_'),'任务编号无效。')
    require(deployment(db)[2]==body['signature'],'公共工作区已变化，暂缓读取。')
    path=native.native_root(db)/jid
    try:job=http('/api/jobs/'+jid)
    except (OSError,Offline):
        # A reboot may leave the backend closed after it persisted a terminal, signed-off job.
        require(hub60.safe_root(path),'等待原作业记录。')
        job,_=native.read(path/'job.json',8*1024**2)
        require(job.get('status') in TERMINAL,'V9 尚未返回最终状态。')
    identity(job,kind,row['rid'],jid,body)
    state=job['status']
    progress=job.get('md_progress') or {}
    done=native.number(job.get('completed'));total=native.number(job.get('total'))
    pct=None if done is None or not total or total<=0 else min(100,max(0,round(100*done/total,1)))
    stage=native.label61(progress.get('stage','')) if kind=='md' else ''
    stats=dict(done=done,total=total,percent=pct,ns=native.number(progress.get('current_ns')),stage=stage or native.STATE[state])
    if state not in TERMINAL:return native.STATE[state],stats,None
    require(hub60.safe_root(path),'正在等待 V9 保存原记录。')
    doc,h=native.read(path/'job.json',8*1024**2)
    identity(doc,kind,row['rid'],jid,body)
    require(doc['status']==state,'V9 正在写入最终报告。')
    out=native.native(db,jid)
    require(out['files'].get('job.json')==h,'V9 记录正在写入。')
    if kind=='md' and 'report/report.json' in out['files']:
        report,digest=native.read(path/'report/report.json',32*1024**2)
        require(digest==out['files']['report/report.json'],'报告正在更新。')
        if report.get('source'):
            require(all(report['source'].get(k)==v for k,v in body['source'].items()),'报告来源与预检不一致。')
    out.update(via65=True,receipt=row['rid'],progress=stats,submitted65=body['params'])
    if kind=='dock':
        out.update(objects65=dict(ligands=body['ligands'],receptors=body['receptors']))
        out['parameters']['引擎']=body['params']['engine']
        out['parameters']['盒边长 (Å)']=body['params']['box_size']
        out['parameters']['随机种子']=', '.join(map(str,body['params']['seeds']))
        if state=='completed':
            import pose_qc614
            poses_list=poses(doc)
            ext_qc=pose_qc614.read_external_qc_file(path)
            qc_scope='both' if pose_qc614.external_has_pose_gate(ext_qc) else 'dock'
            out['poseQC614']=pose_qc614.summarize_job_qc(poses_list,ext_qc,scope=qc_scope)
            out['poses65']=poses_list
            for r in out['rows']:
                orig=(doc.get('summary') or doc.get('results'))[r['row']-1]
                r['engine']=orig.get('engine','vina')
            if doc.get('run_errors'):
                out['warnings'].append('部分子任务失败，请核对已返回的组合。')
                out['incomplete']=True
    else:out.update(source65=body['source'],review65=body['review'])
    return native.STATE[state],stats,out
