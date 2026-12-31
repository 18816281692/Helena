"""User-approved job summaries and a separate fixed reference prediction worker."""
import hashlib, json, math, os, re, secrets, sqlite3, subprocess, sys, threading, time
from contextlib import closing
from pathlib import Path
from catalog import BASE, require, stamp
from projects import handle
from admet_ref import REFERENCES, LIMITS, VERSION, SCHEMA_V2, RESULT_SCHEMA_V2, MAX_BATCH

JOB = re.compile(r'(dock|md)_\d{8}_\d{6}_[a-f0-9]{6}',re.ASCII)
STATE={'completed':'已完成','failed':'失败','paused':'已暂停','queued':'排队中','running':'运行中','pause_requested':'请求暂停','interrupted':'已中断','canceled':'已取消','cancelled':'已取消'}
REF={'CHEMBL25':('DL-R001','2244','50-78-2'),'CHEMBL113':('DL-R002','2519','58-08-2'),'CHEMBL112':('DL-R003','1983','103-90-2')}
def number(x):
    return x if type(x) in (float,int) and abs(x)<1e15 and math.isfinite(x) else None
def read(path,limit):
    require(not path.is_symlink() and not path.is_junction() and path.is_file(),'未找到指定的原任务文件')
    stat=path.stat()
    require(0<stat.st_size<=limit,'文件超出摘要读取范围，未载入')
    with path.open('rb') as f:b=f.read(limit+1)
    require(stat.st_mtime_ns==path.stat().st_mtime_ns and len(b)==stat.st_size,'原任务文件正在更新，请稍后刷新')
    try:doc=json.loads(b.decode('utf-8-sig'))
    except (ValueError,RecursionError):raise ValueError('原任务文件暂时无法解析')
    require(isinstance(doc,dict),'原文件格式错误')
    return doc,hashlib.sha256(b).hexdigest()
def native_root(db):
    config=db.root/'native_jobs.txt'
    if config.is_file():
        p=Path(config.read_text(encoding='utf-8-sig').strip().strip('"'))
        require(p.is_absolute() and p.name.lower()=='web_jobs' and not p.drive.startswith('\\'),'台式机连接配置无效')
        return p
    return Path('E:/docking/results/progestin_workflow/web_jobs')
def native(db,job):
    require(isinstance(job,str) and JOB.fullmatch(job),'需要原工作台完整的 dock_ 或 md_ 任务号')
    root=native_root(db)
    import hub60
    require(hub60.safe_root(root),'本机历史目录不可用，请核对路径和权限')
    folder=root/job
    require(folder.resolve().parent==root.resolve() and not folder.is_symlink() and not folder.is_junction(),'目录不匹配')
    doc,h=read(folder/'job.json',8*1024**2)
    kind=job.split('_')[0]
    require(doc.get('kind')==kind and doc.get('job_id')==job and doc.get('status') in STATE,'原任务身份或状态不匹配')
    require(not any(doc.get(x) for x in ('deleted_at','deleted','trashed','in_trash')),'原任务不可用')
    out=dict(kind=kind,job=job,created=re.sub(r'[^0-9:+.TZ -]','',str(doc.get('created_at',''))[:35]),state=STATE[doc['status']],files={'job.json':h},rows=[],seen=stamp())
    report=None
    if doc['status']=='completed':
        if kind=='dock':
            rows=doc.get('summary') or []
            cols=['seeds_run','median_top1_kcal_mol','score_sd']
            if not rows:
                rows=doc.get('results') or []
                cols=['seed','top1_score_kcal_mol']
        else:
            directory=folder/'report'
            path=directory/'report.json'
            if not path.is_file():return details61(out,doc)
            require(directory.resolve().parent==folder.resolve() and not directory.is_junction() and not directory.is_symlink(),'报告目录异常')
            report,rh=read(path,32*1024**2)
            require(report.get('job_id')==job and report.get('status')=='completed','报告与任务未同时完成或编号不匹配')
            out['files']['report/report.json']=rh
            rows=report.get('summary') or []
            cols=['seed','frames','protein_rmsd_mean_A','ligand_rmsd_mean_A','gb_mean_kcal_mol']
        require(isinstance(rows,list),'结果摘要格式不匹配')
        out['total']=len(rows)
        for i,row in enumerate(rows[:200],1):
            require(isinstance(row,dict),'结果行格式错误')
            if kind=='md' and row.get('status')!='completed':continue
            values={k:number(row.get(k)) for k in cols}
            if any(v is not None for v in values.values()):
                if kind=='dock':
                    for key in ('ligand','receptor'):
                        values[key]=label61(row.get(key+'_label')) or label61(row.get(key+'_id'))
                out['rows'].append(dict(row=i,**values))
    return details61(out,doc,report)

def task(db,d):
    require(isinstance(d.get('id'),str) and type(d.get('version'))==int,'请先保存任务')
    return handle(db,dict(op='research.get',id=d['id'],version=d['version']))
def is_ref_molecule(item):
    ref=REF.get(item.get('key'))
    return bool(ref and (item.get('cid'),item.get('cas'))==ref[1:] and item.get('chembl')==item.get('key') and item.get('source')=='ChEMBL' and item.get('rev')=='37')
def allowed(t):
    keys=[x for x in t['items'] if x['group']=='compound']
    if not keys or len(keys)>3 or t['changes']:return []
    result=[]
    for x in keys:
        if not is_ref_molecule(x):return []
        ref=REF[x['key']]
        result.append({'id':ref[0],'smiles':REFERENCES[ref[0]]})
    return result

def history(db):
    c=sqlite3.connect(db.root/'database'/'research054.sqlite3',timeout=5)
    c.execute('PRAGMA trusted_schema=OFF')
    c.execute('''CREATE TABLE IF NOT EXISTS run_records(task TEXT,ver INTEGER,kind TEXT,jid TEXT,doc TEXT,
              PRIMARY KEY(task,ver,kind,jid))''')
    return c
def load(db,t,kind='',job=''):
    sql='SELECT doc FROM run_records WHERE task=? AND ver=?'
    args=[t['id'],t['version']]
    if kind:sql+=' AND kind=? AND jid=?';args.extend([kind,job])
    with closing(history(db)) as c:
        return [snapshot61a(json.loads(x[0])) for x in c.execute(sql+' ORDER BY rowid DESC',args)]
def store(db,t,obj):
    with closing(history(db)) as c, c:
        c.execute('INSERT OR REPLACE INTO run_records VALUES(?,?,?,?,?)',(t['id'],t['version'],obj['kind'],obj['job'],json.dumps(obj,allow_nan=False)))
def fingerprint(obj):
    return hashlib.sha256(json.dumps(obj['files'],sort_keys=True).encode()).hexdigest()
def sync(db,t,d,local):
    kind=d.get('kind');job=d.get('job')
    independent_job=kind=='md' and isinstance(job,str) and PY_ID.fullmatch(job)
    require(independent_job or (kind in ('md','dock') and isinstance(job,str) and JOB.fullmatch(job) and job.startswith(kind+'_')),'任务类型与编号不一致')
    action=d['op']
    if action=='run.unlink':
        require(local,'仅台式机可取消共享')
        with closing(history(db)) as c,c:
            c.execute('DELETE FROM run_records WHERE task=? AND ver=? AND kind=? AND jid=?',(t['id'],t['version'],kind,job))
        return {'ok':True}
    linked=load(db,t,kind,job)
    require(local or action=='run.refresh' and linked,'请由台式机使用者核对并授权该编号')
    import hub60
    source=hub60.source_key(db)
    if action=='run.refresh':
        require(linked and linked[0].get('origin',source)==source,'任务来源路径变化，请本机管理员重新授权')
    if independent_job:
        folders,_=pyfolders(db)
        require(job in folders,'独立报告位置已变化，请由本机管理员核对')
        obj=independent(job,folders[job])
        if action=='run.refresh':
            require(linked[0].get('original')==obj['original'] and linked[0].get('files',{}).get('request.json')==obj['files'].get('request.json'),'来源编号或请求已变更，请重新核对')
    else:
        obj=native(db,job)
    if action=='run.refresh' and 'purpose' not in linked[0]:
        for field in ('purpose','parameters','ligand','receptor','warnings','incomplete'):obj.pop(field,None)
        for row in obj['rows']:
            for field in ('ligand','receptor'):row.pop(field,None)
    same=[]
    if action in ('run.preview','run.link'):
        same=[x for x in load(db,t) if x['job']!=job and result_key(x)==result_key(obj)]
    obj['origin']=source
    check=hashlib.sha256(json.dumps([t['id'],t['version'],kind,job,source,fingerprint(obj)]).encode()).hexdigest()
    if action=='run.preview':
        return {'preview':obj,'digest':check,'duplicate':bool(same),'exists':bool(linked)}
    if action=='run.link':
        require(not same,'此版本已关联相同文件的摘要，未重复关联')
        require(local and d.get('digest')==check and d.get('confirm') is True,'源数据变化或未确认，请重新预览')
        obj['shared']=stamp()
    else:
        require(linked and obj['created']==linked[0]['created'],'未授权或原任务身份变化')
        obj['shared']=linked[0]['shared']
    store(db,t,obj)
    return obj

SYNC=threading.Lock()
def ready(db):
    return (db.root/'models/admet-2.0.1/READY').is_file()
def execute(db,t,obj):
    jid=obj['job']
    molecules=obj.get('submitted_molecules')
    if not molecules:
        legacy=allowed(t)
        molecules=[dict(key=next(k for k,v in REF.items() if v[0]==m['id']),id=m['id'],smiles=m['smiles'],inchikey='',source='DrugLab 内置参考',rev='ref') for m in legacy]
    require(molecules and ready(db),'模型或目录不可用')
    try:
        import resources55
        try:resources55.check_processes()
        except Exception:raise ValueError('WSL 状态变化，已拦截启动')
        folder=db.root/'results'/'admet'/jid
        folder.mkdir(parents=True,exist_ok=False)
        req_mols=[{k:m[k] for k in ('id','key','smiles','inchikey','source','rev') if k in m and m[k] is not None} for m in molecules]
        req=dict(schema=SCHEMA_V2,task=t['id']+'-v'+str(t['version']),version=VERSION,endpoints=list(LIMITS),molecules=req_mols)
        path=folder/'request.json'
        path.write_text(json.dumps(req,ensure_ascii=False),encoding='utf8')
        obj['requestHash']=hashlib.sha256(path.read_bytes()).hexdigest()
        with (folder/'run.log').open('wb') as f:
            run=subprocess.run([sys.executable,'-B','-X','utf8',str(BASE/'predict_cpu.py'),str(path)],cwd=folder,stdin=subprocess.DEVNULL,stdout=f,stderr=subprocess.STDOUT,timeout=900,creationflags=getattr(subprocess,'BELOW_NORMAL_PRIORITY_CLASS',0)|getattr(subprocess,'CREATE_NEW_PROCESS_GROUP',0))
        if run.returncode==7:raise ValueError('WSL 状态未知或 DockingMD 活跃，本次未完成')
        require(run.returncode==0,'模型未成功，详见台式机任务日志')
        result,sha=read(folder/'request.result.json',8*1024*1024)
        require(result.get('schema')==RESULT_SCHEMA_V2 and result.get('task')==req['task'] and result.get('model')=='admet-ai' and result.get('version')==VERSION and result.get('endpoints')==req['endpoints'] and len(result['rows'])==len(molecules),'预测结果校验未通过')
        from audit55 import parse
        validated=[];checks={};meta={};good=0
        for source,row in zip(molecules,result['rows']):
            require(row['id']==source['id'] and row['smiles']==source['smiles'],'预测对象不匹配')
            compound=source['key']
            verified={}
            for k,limit in LIMITS.items():
                item=row['checks'][k]
                require(item['raw'] is None or type(item['raw'])==str,'预测原值格式错误')
                result_check=parse(item['raw'],limit)
                if item['raw']=='None':result_check['reason']='模型返回空值'
                if item['raw'] in ('True','False'):result_check['reason']='布尔值不能作为数值'
                require(result_check['value']==item['value']==row['values'][k],'预测数值与校验不一致')
                verified[k]=result_check
                if result_check['value'] is not None:good+=1
            checks[compound]=verified
            meta[compound]={k:source.get(k,'') for k in ('smiles','inchikey','source','rev','multi_fragment')}
            validated.append(dict(compound=compound,**{k:v['value'] for k,v in verified.items()}))
        obj.update(state='已完成' if good else '未通过校验',rows=validated,checks=checks,structure_meta67=meta,files={'request.result.json':sha})
    except Exception as e:
        obj.update(state='未完成',error=str(e)[:125] if type(e)==ValueError and str(e).startswith(('模型未','WSL 状态','预测','没有有效')) else '运行或读取失败，请检查台式机日志')

def operate(db,d,local):
    t=task(db,d)
    if d['op']=='run.list':
        import chemcore67, accounts
        records=load(db,t)
        from queue55 import reusable
        from report55 import FIELDS, FIELD_META, CATEGORIES, DRUG_FIELDS
        for x in records:
            if x['kind']=='admet' and not x.get('runner') and x['state'] in ('启动中','运行中'):
                x['state']='旧版状态未确认，请核对原日志'
        with closing(accounts.conn(db)) as c:
            eligible,excluded,truncated=chemcore67.resolve_inputs(db,c,t,require_steroid=False)
            eligible_steroid,excluded_steroid,_=chemcore67.resolve_inputs(db,c,t,require_steroid=True)
            all_keys=[i['key'] for i in t['items'] if i['group']=='compound']
            druggability=chemcore67.druggability_map(c,all_keys)
        rdkit_info=chemcore67.probe_rdkit(db)
        prior=next((x['job'] for x in records if x['kind']=='admet' and reusable(t,x,eligible)),None) if eligible else None
        return dict(
            runs=records,prior=prior,fields=FIELDS,fieldMeta=FIELD_META,categories=CATEGORIES,drugFields=DRUG_FIELDS,
            druggability=druggability,
            admet67=dict(eligible=eligible,excluded=excluded,eligibleSteroid=eligible_steroid,excludedSteroid=excluded_steroid,truncated=truncated,cap=MAX_BATCH,rdkit=rdkit_info),
            ready=ready(db),supported=bool(eligible),jobs=native_root(db).is_dir() if local else None,
            maintenance=db.unlocked(),local=local,mode=t['mode']
        )
    if d['op'] in ('run.preview','run.link','run.refresh','run.unlink'):
        with SYNC:return sync(db,t,d,local)
    raise ValueError('未知请求')

"""0.6.1 historical reports. Only the existing local administrator can discover new records."""
PY_ID=re.compile(r'py_[0-9a-f]{24}')
def asmap(v):
    return v if isinstance(v,dict) else {}

def label61(v):
    if type(v) not in (str,int):return ''
    text=str(v).strip()
    if not re.fullmatch(r'[\w .,+()\[\]·-]{1,80}',text) or '..' in text:return ''
    return text

def cause61(err):
    text=str(err or '')[:2048].lower()
    for keys,reason in [(('no space','磁盘空间','disk full'),'存储空间不足'),(('out of memory','内存不足'),'内存或显存不足'),
          (('permission denied','access is denied','拒绝访问'),'文件访问被拒绝'),(('not found','不存在','no such file'),'文件或依赖未找到'),
          (('timeout','timed out','超时'),'运行超时'),(('cancel','取消'),'任务取消')]:
        if any(k in text for k in keys):return '原错误信息提示'+reason+'，请核对原日志'
    return '未识别出具体原因，请核对原日志' if text else '原记录未提供失败原因'

def details61(obj,doc,report=None):
    src=report or doc
    params=asmap(src.get('params')) or asmap(doc.get('params'))
    source=asmap(src.get('source')) or asmap(doc.get('md_source'))
    if obj['kind']=='md':
        display=md_fields61a(params,source,report)
    else:
        display={}
        for name,tag in [('engine','计算引擎'),('length_ns','计划时长 (ns)'),('temperature_K','温度 (K)'),('num_modes','构象数量设置'),('exhaustiveness','搜索强度'),('cpu','CPU 线程数')]:
            v=params.get(name,source.get(name))
            if name=='engine':
                if label61(v):display[tag]=label61(v)
            elif number(v) is not None:display[tag]=v
    if type(params.get('mmgbsa')) is bool:display['MM/GBSA 设置']='开启' if params['mmgbsa'] else '关闭'
    mode=str(params.get('mode') or params.get('preset') or '').lower()
    use={'pilot':'测试','test':'测试','smoke':'测试','production':'正式'}.get(mode,'未标明')
    obj.update(parameters=display,purpose=use,ligand=label61(source.get('ligand')),receptor=label61(source.get('receptor')))
    warnings=[]
    if obj['state']=='失败':
        warnings.append(cause61(src.get('error') or doc.get('error')))
    if obj['state']=='已完成':
        if not obj['rows']:warnings.append('缺少可显示的完整结果行，请核对原始摘要')
        if obj.get('total',0)>200:warnings.append('仅解析原报告前 200 行')
        if len(obj['rows'])<min(200,obj.get('total',0)):warnings.append('部分行未完成或缺少有效数值')
        if obj['kind']=='md':
            if report is None:warnings.append('未找到配套报告文件')
            if any(r.get('frames') is None or r['frames']<=0 for r in obj['rows']):warnings.append('帧数未记录或无效')
            if any(0<(r.get('frames') or 0)<100 for r in obj['rows']):warnings.append('存在少于 100 帧的记录，请核对保存间隔和实际时长。此提示不判定模拟质量或用途')
            if any(any(r.get(k) is None for k in ('protein_rmsd_mean_A','ligand_rmsd_mean_A')) for r in obj['rows']):warnings.append('部分 RMSD 指标缺失')
            if params.get('mmgbsa') is True and any(r.get('gb_mean_kcal_mol') is None for r in obj['rows']):warnings.append('已启用 MM/GBSA，部分行未记录数值')
        else:
            if any(r.get('top1_score_kcal_mol',r.get('median_top1_kcal_mol')) is None for r in obj['rows']):warnings.append('部分行缺少评分')
    obj['incomplete']=obj['state']=='已完成' and any('缺' in w or '未找到' in w or '无效' in w or '未完成' in w for w in warnings)
    obj['warnings']=warnings
    return obj

def pyfolders(db):
    import hub60
    root=native_root(db)
    require(hub60.safe_root(root) and root.parent.parent.name.lower()=='results','无法从公共历史目录定位独立批次')
    base=root.parent.parent.parent
    if base.name.lower()=='docking_web_windows':base=base.parent
    group=base/'results/four_progestins_production'
    rows={};notes=[]
    for batch,folder in [('主批次',group),('nine',group/'nine'),('nine / pr_only',group/'nine/pr_only')]:
        try:
            if not hub60.safe_root(folder):continue
            with os.scandir(folder) as it:
                for i,e in enumerate(it):
                    if i>=500:
                        notes.append(batch+' 仅检查前 500 项');break
                    if e.name.lower() in ('nine','pr_only') or e.name.lower().endswith('_accounts'):continue
                    child=Path(e.path)
                    if not e.is_dir(follow_symlinks=False) or not hub60.safe_root(child):continue
                    files=(child/'report/report.json',child/'request.json')
                    if not all(hub60.safe_path(f) for f in files):continue
                    if not any(f.is_file() for f in files):continue
                    token='py_'+hashlib.sha256(str(child).casefold().encode('utf8')).hexdigest()[:24]
                    rows[token]=(batch,*files)
        except OSError:notes.append(batch+' 部分位置无法读取')
    return rows,notes

def independent(job,entry):
    import hub60
    batch,path,request=entry
    require(hub60.safe_path(path) and hub60.safe_path(request),'跳过受限路径')
    require(path.is_file(),'仅发现请求，缺少 report/report.json')
    doc,digest=read(path,32*1024**2)
    uid=label61(doc.get('job_id'))
    state=STATE.get(str(doc.get('status')))
    require(uid and state,'报告未提供可核对的编号或状态')
    require(not any(doc.get(k) for k in ('deleted','trashed','deleted_at','in_trash')),'原记录已移除')
    files={'report/report.json':digest};req={}
    if request.is_file():
        req,h=read(request,8*1024**2)
        require(label61(req.get('job_id'))==uid,'请求与报告编号不一致')
        files['request.json']=h
    obj=dict(kind='md',job=job,original=uid,batch=batch,created=uid,state=state,files=files,rows=[],seen=stamp())
    if state=='已完成':
        data=doc.get('summary') or []
        require(isinstance(data,list),'独立报告的摘要格式不兼容')
        obj['total']=len(data)
        for index,r in enumerate(data[:200],1):
            if not isinstance(r,dict) or r.get('status')!='completed':continue
            values={k:number(r.get(k)) for k in ('seed','frames','protein_rmsd_mean_A','ligand_rmsd_mean_A','gb_mean_kcal_mol')}
            if any(v is not None for v in values.values()):obj['rows'].append(dict(row=index,**values))
    details61(obj,req,doc)
    if not req:obj['warnings'].append('无配套请求，无法交叉核对编号')
    return obj

def browse_python(db,d):
    q=d.get('q','');start=d.get('offset',0)
    require(isinstance(q,str) and len(q)<=40 and type(start)==int and 0<=start<=100000,'检索选项无效')
    files,notes=pyfolders(db)
    matches=[key for key in sorted(files) if q.casefold() in (key+' '+files[key][0]).casefold()]
    rows=[]
    for job in matches[start:start+10]:
        batch=files[job][0]
        try:
            obj=independent(job,files[job])
            rows.append([job,obj['state'],batch,obj['original']])
        except (RuntimeError,TypeError,OSError,ValueError) as exc:
            rows.append([job,'待核对',batch,'',str(exc) if type(exc)==ValueError else '文件不可读或格式异常'])
    return dict(items=rows,more=len(matches)>start+10,independent=True,matched=len(matches),notes=notes)

def result_key(obj):
    f=asmap(obj.get('files'))
    return f.get('report/report.json') or f.get('job.json') or ''

def ledger(c,u,d,local):
    q=d.get('q','');kind=d.get('kind','');start=d.get('offset',0);flag=d.get('flag','')
    require(isinstance(q,str) and len(q)<=100 and kind in ('','admet','dock','md','py') and flag in ('','warn','dup','done','failed','pilot','prod','partial') and type(start)==int and 0<=start<=10000000,'筛选条件无效')
    counts=dict(dock=0,md=0,py=0,admet=0)
    items=[];nkeys={}
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='run_records'").fetchone():
        query="""SELECT r.task,r.ver,t.title,r.doc FROM run_records r
        JOIN tasks t ON t.id=r.task AND t.version=r.ver JOIN owners54 o ON o.task=t.id
        WHERE ?='admin' OR o.login=? OR EXISTS(SELECT 1 FROM grants54 g WHERE g.task=r.task AND
          ((g.kind='user' AND g.target=?) OR (g.kind='team' AND g.target=? AND g.target<>'')))
        ORDER BY r.rowid DESC"""
        for tid,v,title,raw in c.execute(query,(u['role'],u['login'],u['login'],u['team'])):
            obj=json.loads(raw)
            k='py' if obj.get('batch') and obj['job'].startswith('py_') else obj['kind']
            if k not in counts:continue
            counts[k]+=1
            key=result_key(obj)
            if key:nkeys[key]=nkeys.get(key,0)+1
            names=[]
            for row in [obj]+obj.get('rows',[]):
                for col in ('compound','ligand','receptor'):
                    s=label61(row.get(col))
                    if s and s not in names:names.append(s)
            blob=' '.join([tid,title,obj['job'],obj.get('original',''),*names]).casefold()
            if (kind and k!=kind) or q.strip().casefold() not in blob:continue
            items.append(dict(id=tid,version=v,title=title,kind=k,job=obj['job'],state=obj['state'],original=obj.get('original',''),incomplete=obj.get('incomplete',False),key=key,
                names=' · '.join(names[:3])+(' …' if len(names)>3 else ''),purpose=obj.get('purpose',''),
                warnings=len(obj.get('warnings',[])),at=obj.get('seen') or obj.get('submitted') or ''))
    result=[]
    for x in items:
        x['copies']=nkeys.get(x.pop('key'),0)
        if flag and not {'partial':x['incomplete'],'warn':x['warnings'] or x['state'] in ('失败','已中断','未通过校验'),'dup':x['copies']>1,'done':x['state']=='已完成','failed':x['state']=='失败','pilot':x['purpose']=='测试','prod':x['purpose']=='正式'}[flag]:continue
        result.append(x)
    return dict(counts=counts,rows=result[start:start+20],total=len(result),local=local)


def md_fields61a(params,source,report):
    values={}
    engine=label61(source.get('engine'))
    values['上游对接引擎']=engine or '未记录'
    raw=asmap(asmap(report).get('versions')).get('gromacs')
    version=''
    if isinstance(raw,str):
        # Never export full --version output, paths or build environment.
        token=r'([0-9][0-9A-Za-z.+_-]{0,48})'
        match=re.search(r'(?im)^[ \t]*GROMACS[ \t]+version[ \t]*:[ \t]*'+token+r'(?=\s|$)',raw[:8192])
        if not match:
            match=re.fullmatch(r'(?:GROMACS\s+)?'+token,raw.strip(),re.I)
        if match:version=match.group(1)
    if version:
        values['动力学引擎']='GROMACS'
        values['报告所列版本']=version
    else:
        values['动力学引擎']='未记录' if not raw else '版本信息未能核实'
    for key,name in [('length_ns','计划时长 (ns)'),('temperature_K','设定温度 (K)'),('cpu','CPU 线程设置')]:
        v=number(params.get(key))
        if v is not None:values[name]=v
    return values

def snapshot61a(obj):
    """Translate legacy labels only in the API response. No database edits."""
    if obj.get('kind')!='md' or not isinstance(obj.get('parameters'),dict):return obj
    values=obj['parameters']
    if '动力学引擎' in values:return obj
    old=values.pop('计算引擎',None)
    if old:values['旧版引擎字段（来源待核对）']=old
    values['动力学引擎']='旧摘要未区分，请重新预览'
    for old,new in [('温度 (K)','设定温度 (K)'),('CPU 线程数','CPU 线程设置')]:
        if old in values:values[new]=values.pop(old)
    return obj

