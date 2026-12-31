"""DrugLab task coordination. Only the original native result reader touches V9 records."""
import json,re,os,hashlib
from contextlib import closing
from pathlib import Path
from catalog import require,stamp
import accounts,connectors

TOOLS=('dock','md','admet')
DEFAULT=[['dock'],['dock'],[],['admet'],['dock','md'],[]]
NAMES={'draft':'已保存','pending':'待核对','returned':'待补充','checked':'已核对','archived':'已归档'}
ACTIONS={'request':('pending','提交资料核对'),'withdraw':('draft','撤回核对'),'check':('checked','确认资料'),'return':('returned','退回补充'),'archive':('archived','归档登记'),'reopen':('draft','重新打开')}
SCHEMA="""
CREATE TABLE IF NOT EXISTS events60(
 seq INTEGER PRIMARY KEY AUTOINCREMENT,task TEXT NOT NULL,ver INTEGER NOT NULL,
 state TEXT NOT NULL,actor TEXT NOT NULL,at TEXT NOT NULL,action TEXT NOT NULL,comment TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS event60_key ON events60(task,ver,seq);
"""
def initialize(db):
    with closing(accounts.conn(db)) as c:c.executescript(SCHEMA)
def plan(mode,d):
    fields=d.get('tools',DEFAULT[mode])
    require(type(fields)==list and len(fields)<=3 and all(k in TOOLS for k in fields) and len(set(fields))==len(fields),'工具选择不正确')
    return [k for k in TOOLS if k in fields]
def state(c,key,ver):
    row=c.execute('SELECT seq,state FROM events60 WHERE task=? AND ver=? ORDER BY seq DESC LIMIT 1',(key,ver)).fetchone()
    return row if row else (0,'draft')
def actions(code,admin):
    if code=='pending':return ['check','return','withdraw'] if admin else ['withdraw']
    if code=='archived':return ['reopen']
    if code=='checked':return ['reopen','archive']
    return ['request','archive']
def detail(c,t,admin,edit):
    key=t['id'];v=t['version']
    seq,status=state(c,key,v)
    allowed=actions(status,admin) if edit and t['latest']==v else []
    recent=c.execute('SELECT at,action,comment FROM events60 WHERE task=? AND ver=? ORDER BY seq DESC LIMIT 30',(key,v))
    return dict(seq=seq,state=NAMES[status],tools=t.get('tools',[]),legacy='tools' not in t,latest=t['latest'],mode=t['mode'],
            choices={k:ACTIONS[k][1] for k in allowed},log=[list(x) for x in recent],changed=len(t.get('changes',[])))
def update(db,c,u,d):
    t=connectors.task(db,d)
    item=detail(c,t,u['role']=='admin',True)
    require(type(d.get('seq'))==int and d['seq']==item['seq'],'其他人已更新此任务，请刷新状态')
    action=d.get('action')
    require(action in item['choices'],'当前状态或权限不允许此操作')
    if action in ('request','archive') and c.execute("SELECT 1 FROM sqlite_master WHERE name='bridge65'").fetchone():
        require(not c.execute('SELECT 1 FROM bridge65 WHERE task=? AND ver=? AND active=1',(t['id'],t['version'])).fetchone(),'请先完成本版本的 V9 请求。')
    if action in ('request','check'):require(not item['changed'],'目录有变动，请核对后保存新版本')
    comment=accounts.clean(d,'comment',300,action!='return')
    status,label=ACTIONS[action]
    c.execute('INSERT INTO events60(task,ver,state,actor,at,action,comment) VALUES(?,?,?,?,?,?,?)',
        (t['id'],t['version'],status,u['login'],stamp(),label,comment))
    accounts.record(c,u['login'],label,t['id']+' V'+str(t['version']))
    return dict(ok=True)
def summarize(c,result):
    for row in result['rows']:
        k,v=row['id'],row['version']
        row['review']=NAMES[state(c,k,v)[1]]
        data=c.execute('SELECT payload FROM tasks WHERE id=? AND version=?',(k,v)).fetchone()
        row['tools']=json.loads(data[0]).get('tools',[])
        docs=c.execute('SELECT doc FROM run_records WHERE task=? AND ver=? ORDER BY rowid DESC',(k,v))
        row['records']={}
        for doc, in docs:
            o=json.loads(doc)
            row['records'].setdefault(o['kind'],o['state'])
        if c.execute("select 1 from sqlite_master where name='bridge65'").fetchone():
            for run in c.execute('select kind,state from bridge65 where task=? and ver=? and active=1 order by seq',(k,v)):
                row['records'][run[0]]=run[1]
def source_key(db):
    return hashlib.sha256(str(connectors.native_root(db).resolve()).casefold().encode('utf8')).hexdigest()
def sourcecheck(db):
    # Read deployment markers only. No port probes, personal directories or service startup.
    result=dict(mark=False,launcher=False,jobs=False,accounts=False,engine=False,stamp=stamp(),matches=None)
    locations=[Path('E:/docking')]
    try:
        base=connectors.native_root(db)
        result['jobs']=safe_root(base)
        if base.parent.parent.name.lower()=='results':locations.insert(0,base.parent.parent.parent)
    except (RuntimeError,OSError,ValueError):pass
    for root in locations:
        try:
            if (root/'Docking_V9_Windows_Full'/'Start_V93.py').is_file():result['launcher']=True
            for web in (root,root/'docking_web_windows'):
                scripts=web/'scripts'
                if (scripts/'lan_accounts.py').is_file():result['accounts']=True
                if (scripts/'progestin_web.py').is_file() and (scripts/'md_web.py').is_file():result['engine']=True
                marker=scripts/'integrated_v9.json'
                if not marker.is_file():continue
                info,_=connectors.read(marker,2*1024*1024)
                hashes=info.get('files')
                if not isinstance(hashes,dict):continue
                result['mark']=True
                selected=['progestin_web.py','md_web.py','lan_accounts.py','task_center.py']
                checked=matched=0
                for name in selected:
                    f=scripts/name
                    if name not in hashes or not f.is_file() or f.stat().st_size>4194304:continue
                    checked+=1
                    if hashlib.sha256(f.read_bytes()).hexdigest()==hashes[name]:matched+=1
                result['matches']=[matched,checked]
                break
        except (OSError,ValueError,RuntimeError):continue
    return result
def safe_path(p):
    # Check parents first. Never descend into private trees or through junctions.
    if not p.is_absolute() or p.drive.startswith('\\') or '..' in p.parts:return False
    if any(i.casefold().endswith('_accounts') for i in p.parts):return False
    for part in (*reversed(p.parents),p):
        if part.is_symlink() or part.is_junction():return False
    return True

def safe_root(p):
    return safe_path(p) and p.is_dir()

def script_files(base):
    # Only inspect fixed public layout and names. No request or result is opened.
    batch=base/'results/four_progestins_production'
    result=[]
    for label,path in [('主批次',batch),('nine',batch/'nine'),('nine / pr_only',batch/'nine/pr_only')]:
        row=dict(label=label,state='未找到',requests=0,reports=0)
        result.append(row)
        try:
            if not safe_path(path):
                row['state']='已跳过链接或受限路径'
                continue
            if not path.is_dir():continue
            row['state']='已检查'
            with os.scandir(path) as it:
                for index,item in enumerate(it):
                    if index>=500:
                        row['state']='仅检查前 500 项'
                        break
                    if item.name.casefold() in ('nine','pr_only') or item.name.casefold().endswith('_accounts'):continue
                    if not item.is_dir(follow_symlinks=False):continue
                    child=Path(item.path)
                    if child.is_junction() or child.is_symlink():continue
                    for field,rel in (('requests','request.json'),('reports','report/report.json')):
                        test=child/rel
                        if safe_path(test) and test.is_file():row[field]+=1
        except OSError:row['state']='检查不完整'
    return result

def scope(db,root):
    custom=(db.root/'native_jobs.txt').is_file()
    data=dict(source='本机指定目录' if custom else 'DrugLab 默认目录',comparison='无可核对的 V9 公共配置',other=None)
    roots=[Path('E:/docking')]
    if root.parent.parent.name.lower()=='results':
        base=root.parent.parent.parent
        if base.name.lower()=='docking_web_windows':base=base.parent
        if base not in roots:roots.insert(0,base)
    data['scripts']=script_files(roots[0])
    for base in roots:
        for web in (base/'docking_web_windows',base):
            try:
                cfg=web/'configs/progestin_workflow.json'
                marker=web/'scripts/integrated_v9.json'
                if not safe_path(cfg) or not safe_path(marker) or not cfg.is_file() or not marker.is_file():continue
                doc,_=connectors.read(cfg,1024**2)
                output=doc.get('output')
                if not isinstance(output,str) or not output.strip():continue
                target=web/output/'web_jobs'
                if target.drive.startswith('\\') or '..' in target.parts or any(part.casefold().endswith('_accounts') for part in target.parts):continue
                if target==web/'results/progestin_workflow/web_jobs':
                    data['location']='docking_web_windows 下的公共目录' if web!=base else '安装根目录下的公共目录'
                if target==root:
                    data['comparison']='与 V9 公共配置一致'
                else:
                    data['comparison']='与 V9 公共配置不同'
                    standard=web/'results/progestin_workflow/web_jobs'
                    if target==standard and safe_root(standard):
                        with os.scandir(standard) as it:
                            names=[e.name for e in it if connectors.JOB.fullmatch(e.name) and e.is_dir(follow_symlinks=False) and not Path(e.path).is_junction()]
                        data['other']={k:sum(n.startswith(k+'_') for n in names) for k in ('md','dock')}
                return data
            except (OSError,ValueError,TypeError,RuntimeError):continue
    return data

def classify(home,name,k):
    folder=home/name
    path=folder/'job.json'
    try:
        if folder.is_symlink() or folder.is_junction() or path.is_symlink() or path.is_junction():return '已跳过链接',None
        stat=path.stat()
        if stat.st_size>8*1024**2:return '记录超过 8 MiB',None
        if stat.st_size==0:return '记录文件为空',None
        doc,_=connectors.read(path,8*1024**2)
        if any(doc.get(f) for f in ('deleted_at','deleted','trashed','in_trash')):return '已移除或在回收区',None
        if doc.get('job_id')!=name:return '记录编号与目录不符',None
        if doc.get('kind')!=k:
            if doc.get('kind')=='preparation':return '仅准备记录',None
            return '任务类别不符',None
        value=doc.get('status')
        status=connectors.STATE.get(value) if isinstance(value,str) else None
        if not status:return '状态未知或缺失',None
        return None,status
    except FileNotFoundError:return '缺少 job.json',None
    except PermissionError:return '无读取权限',None
    except (ValueError,RuntimeError,TypeError,OSError):return '读取失败、格式异常或正在写入',None

def choices(db,d):
    from collections import Counter
    k=d.get('kind');q=d.get('q','')
    require(k in ('md','dock') and isinstance(q,str) and re.fullmatch('[0-9a-z_]{0,40}',q),'请选择任务类型，检索仅接受编号或日期片段')
    offset=d.get('offset',0)
    require(type(offset)==int and 0<=offset<=1000000,'页码无效')
    root=connectors.native_root(db)
    require(safe_root(root),'未找到可用的本机公共历史目录，请核对 native_jobs.txt')
    out=[];counts=dict(md=0,dock=0,wf=0)
    unusual=0;skipped=0
    with os.scandir(root) as it:
        for item in it:
            name=item.name
            prefix=name.partition('_')[0].casefold()
            if prefix not in counts:continue
            try:
                if not item.is_dir(follow_symlinks=False) or Path(item.path).is_junction():
                    if prefix==k:skipped+=1
                    continue
            except OSError:
                if prefix==k:skipped+=1
                continue
            if prefix=='wf':
                if name.startswith('wf_'):counts['wf']+=1
            elif connectors.JOB.fullmatch(name):
                counts[prefix]+=1
                if prefix==k and q in name:out.append(name)
            elif prefix==k:unusual+=1
    out.sort(reverse=True)
    seen=[];reasons=Counter()
    page=out[offset:offset+10]
    for name in page:
        why,status=classify(root,name,k)
        if why:reasons[why]+=1
        else:seen.append([name,status])
    return dict(items=seen,more=len(out)>offset+10,summary=dict(scope=scope(db,root),counts=counts,matched=len(out),
                unusual=unusual,skipped=skipped,examined=len(page),reasons=dict(reasons),kind=k))

def refresh_open(db,d):
    """Refresh only active, already approved V9 summaries. Leave the last snapshot on read failure."""
    t={'id':d['id'],'version':d['version']}
    count=skipped=0
    for doc in connectors.load(db,t):
        if doc.get('via65'):continue
        if doc['kind'] not in ('dock','md') or doc['state'] not in ('运行中','排队中','请求暂停','已暂停'):continue
        if not doc.get('origin') or count>=2:
            skipped+=1;continue
        count+=1
        try:
            args=dict(t,op='run.refresh',kind=doc['kind'],job=doc['job'])
            with connectors.SYNC:connectors.sync(db,t,args,False)
        except (OSError,RuntimeError,ValueError,TypeError):
            skipped+=1
    return skipped
