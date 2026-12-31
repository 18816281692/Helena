"""DrugLab local bridge. Persist intent before dispatch, never retry a non-idempotent request."""
from contextlib import closing
import hashlib,json,secrets,sqlite3,threading,time
import accounts,connectors,hub60,queue55,resources55,v9api as v
from catalog import require,stamp

SCHEMA="""
CREATE TABLE IF NOT EXISTS permissions65(k TEXT PRIMARY KEY,doc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS bridge65(
 seq INTEGER PRIMARY KEY AUTOINCREMENT,task TEXT NOT NULL,ver INTEGER NOT NULL,
 kind TEXT NOT NULL,actor TEXT NOT NULL,rid TEXT NOT NULL UNIQUE,remote TEXT UNIQUE,
 phase TEXT NOT NULL,state TEXT NOT NULL,active INTEGER NOT NULL DEFAULT 1,
 at TEXT NOT NULL,seen TEXT NOT NULL,doc TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS bridge65_active ON bridge65(active,seq);
CREATE INDEX IF NOT EXISTS bridge65_owner ON bridge65(task,ver,seq);
CREATE UNIQUE INDEX IF NOT EXISTS bridge65_one ON bridge65(task,ver) WHERE active=1;
"""
DEFAULT_CONFIG=dict(scope='research',start=True,signature='')
def dump(x):return json.dumps(x,ensure_ascii=False,sort_keys=True,allow_nan=False,separators=(',',':'))
def config(c):
    row=c.execute("select doc from permissions65 where k='config'").fetchone()
    return json.loads(row[0]) if row else dict(DEFAULT_CONFIG)
def busy(c):
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE name='bridge65'").fetchone() and
        c.execute("SELECT 1 FROM bridge65 WHERE active=1 AND phase IN ('prepare','sending','uncertain','track')").fetchone())
def change(c,row,body,phase,state,msg='',remote=None):
    body['message']=msg
    c.execute('UPDATE bridge65 SET phase=?,state=?,active=?,doc=?,seen=?,remote=coalesce(?,remote) WHERE seq=?',
       (phase,state,int(phase!='done'),dump(body),stamp(),remote,row['seq']))
    if phase!=row['phase']:accounts.record(c,row['actor'],'v9.'+phase,row['rid']+' '+state+((' '+remote) if remote else ''))
def record(c,rid):
    require(type(rid)==str and len(rid)<40,'回执编号无效。')
    row=c.execute('SELECT * FROM bridge65 WHERE rid=?',(rid,)).fetchone()
    require(row,'未找到该次提交。')
    return row
def allowed(auth,u,local):
    return (auth['scope']=='research' and u['role'] in ('admin','research')) or (auth['scope']=='local' and local and u['role']=='admin')
def gate(c,t,u,local,kind,extra=False):
    auth=config(c)
    require(allowed(auth,u,local) and accounts.rights(c,u,t['id']),'当前账号或工作区未获提交授权。')
    require(t['mode'] in (0,1,3,4) and t['version']==t['latest'] and not t['changes'],'请使用目录一致且仍在使用的最新版本。')
    require(hub60.state(c,t['id'],t['version'])[1] not in ('pending','archived'),'待核对或归档任务暂不接受新计算。')
    require(kind in t.get('tools',[]) or (kind=='md' and extra is True and 'dock' in t.get('tools',[])),'请先在清单选中所需工具并保存。')
    return auth
def view(row,u,local=False):
    body=json.loads(row['doc']);mine=u['login']==row['actor']
    answer=dict(rid=row['rid'],task=row['task'],version=row['ver'],kind=row['kind'],job=row['remote'],phase=row['phase'],
        state=row['state'],active=bool(row['active']),submitted=row['at'],seen=row['seen'],progress=body.get('progress'),message=body.get('message',''),
        canCancel=row['phase'] in ('wait','review') and (mine or local),params=body['params'],source=body.get('source'),
        ligands=body.get('ligands',[]),receptors=body.get('receptors',[]))
    if row['phase']=='review' and mine:answer['review']=body['review']
    if local:answer['actor']=row['actor']
    return answer

def md_source(c,t,d,cap):
    jid=d.get('job')
    require(type(jid)==str and v.native.JOB.fullmatch(jid),'请选择本版本已完成的直连对接记录。')
    source=c.execute("""SELECT r.doc,b.doc FROM bridge65 b JOIN run_records r ON b.task=r.task AND b.ver=r.ver AND b.remote=r.jid
        WHERE b.task=? AND b.ver=? AND b.remote=? AND b.kind='dock' AND b.state='已完成' AND b.active=0 AND r.kind='dock'""",(t['id'],t['version'],jid)).fetchone()
    require(source,'仅支持同一版本已完成的直连对接构象。')
    out=json.loads(source[0]);orig=json.loads(source[1])
    require(out.get('via65') is True and orig['signature']==cap['signature'],'来源或安装版本已变化，请重新核对。')
    v.dock_request(t,cap,orig)
    i=d.get('run');rank=d.get('rank')
    item=next((x for x in out.get('poses65',[]) if x['run']==i),None)
    require(type(i)==int and item and type(rank)==int and 1<=rank<=len(item['scores']) and item['scores'][rank-1] is not None,'请核对构象和运行行。')
    return dict(job=jid,rank=rank,**{k:item[k] for k in ('run','ligand','receptor','engine','seed')})

def api(db,c,u,d,ondesk):
    bridge=getattr(db,'v9',None)
    require(bridge,'本机直连组件尚未启动。')
    action=d['op'][3:]
    if action in ('config','resolve'):
        require(ondesk,'仅台式机本机管理员可管理直连。')
        if action=='resolve':
            row=record(c,d.get('rid'));b=json.loads(row['doc'])
            require(row['phase'] in ('uncertain','track') and d.get('confirmed') is True,'请先核实 V9 原作业。')
            target=d.get('remote','')
            if target:
                require(row['phase']=='uncertain' and type(target)==str and connectors.JOB.fullmatch(target) and target.startswith(row['kind']+'_'),'请输入正确的原工作台编号。')
                require(not c.execute('SELECT 1 FROM bridge65 WHERE remote=?',(target,)).fetchone(),'该编号已有对应提交。')
                b['candidate']=target
                change(c,row,b,'uncertain','核对回执','正在核对原始身份，未重新提交。')
            else:
                require(row['phase']=='uncertain' or b.get('unreachable',0)>=3,'请等待原服务恢复。')
                change(c,row,b,'done','已停止跟踪','管理员已登记人工核对。原作业未被取消。')
            accounts.record(c,u['login'],'v9.resolve',row['rid'])
        if action=='config':
            scope=d.get('scope');start=d.get('start',False)
            require(scope in ('local','research','off') and type(start)==bool,'授权范围无效。')
            sig=''
            if scope!='off':
                require(d.get('consent') is True,'启用前请核对 V9 公共工作区及可见范围。')
                sig=v.deployment(db)[2]
            require(not c.execute("select 1 from bridge65 where phase in ('prepare','sending')").fetchone(),'正在交接，请稍后再切换授权。')
            auth=dict(scope=scope,start=start and scope!='off',signature=sig)
            if scope=='off':auth['manual']=True
            c.execute("INSERT OR REPLACE INTO permissions65 VALUES('config',?)",(dump(auth),))
            accounts.record(c,u['login'],'v9.scope',scope+(' / start' if auth['start'] else ''))
            bridge.cap=None
            bridge.md_env=None
            for row in c.execute("select * from bridge65 where active=1 and phase in ('wait','review')").fetchall():
                who=accounts.user(c,row['actor']);body=json.loads(row['doc'])
                if not who or not allowed(auth,who,body.get('local')) or sig!=body['signature']:
                    change(c,row,body,'done','已取消','提交权限或工作区已变更。')
                    bridge.tokens.pop(row['rid'],None)
            enabled=config(c)['scope']!='off'
            bridge.health='正在核对本机环境' if enabled else 'V9 直连已暂停'
            bridge.probe=enabled
            if enabled:bridge.md_check=True
            bridge.next_auto=0.0
        bridge.wake.set()
        return dict(ok=True)
    if action=='probe':
        enabled=config(c)['scope']!='off'
        require(allowed(config(c),u,ondesk) and enabled,'当前账号或环境状态不支持检查连接。')
        now=time.monotonic()
        if now-bridge.last_probe>=4:
            bridge.last_probe=now
            bridge.health='正在核对本机环境'
            bridge.probe=True
            bridge.md_check=True
            bridge.next_auto=0.0
            bridge.wake.set()
        return dict(ok=True)
    if action=='progress':
        r=record(c,d.get('rid'))
        accounts.rights(c,u,r['task'])
        require(r['task']==d.get('id') and r['ver']==d.get('version'),'任务版本变化，请重新打开。')
        return view(r,u,ondesk)
    if action=='catalog':
        return bridge.status(c,u,ondesk)
    if action=='cancel':
        row=record(c,d.get('rid'))
        require((ondesk or row['actor']==u['login'] and accounts.rights(c,u,row['task'])) and row['phase'] in ('wait','review'),'不能取消已交接或正在执行的作业。')
        change(c,row,json.loads(row['doc']),'done','已取消','尚未提交计算。')
        bridge.tokens.pop(row['rid'],None)
        accounts.record(c,u['login'],'v9.cancel',row['rid'])
        bridge.wake.set()
        return dict(ok=True)
    require(action in ('submit','preflight','confirm'),'不支持该操作。')
    require(accounts.rights(c,u,d.get('id')),'共享任务只读。')
    t=connectors.task(db,d)
    kind='dock' if action=='submit' else 'md'
    extra=d.get('extra') is True and kind=='md'
    auth=gate(c,t,u,ondesk,kind,extra)
    cap=bridge.cap
    require(cap and auth['signature']==cap['signature'],'请先在计算队列检查 V9 连接。')
    if action=='confirm':
        r=record(c,d.get('rid'));b=json.loads(r['doc'])
        require(r['task']==t['id'] and r['ver']==t['version'] and r['actor']==u['login'] and r['phase']=='review' and
            r['kind']=='md' and d.get('reviewed') is True and b['signature']==cap['signature'],'请由原提交人在本版本核对预检。')
        require(r['rid'] in bridge.tokens and time.time()<b['expires'],'预检已过期，请重新预检。')
        b.update(reviewed=True,confirmed=stamp())
        change(c,r,b,'wait','排队中','已确认，等待资源核对。')
        bridge.wake.set()
        return dict(rid=r['rid'])
    require(not c.execute('SELECT 1 FROM bridge65 WHERE active=1 AND task=? AND ver=?',(t['id'],t['version'])).fetchone(),'该版本已有未结束的请求，请勿重复提交。')
    require(c.execute("SELECT count(*) FROM bridge65 WHERE active=1 AND actor=?",(u['login'],)).fetchone()[0]<12,'请等待现有自有请求结束后再提交。')
    require(d.get('public') is True,'请确认使用台式机的 V9 公共工作区。')
    if kind=='dock':
        b=v.dock_request(t,cap,d)
    else:
        b=dict(params=v.md_params(cap,d.get('params')),source=md_source(c,t,d,cap))
    signature=hashlib.sha256(dump(b).encode()).hexdigest()
    for prev in c.execute("select * from bridge65 where task=? and ver=? and kind=? and state in ('已完成','已停止跟踪') order by seq desc",(t['id'],t['version'],kind)):
        if json.loads(prev['doc']).get('fingerprint')==signature:
            if d.get('repeat')!=prev['rid']:return dict(duplicate=prev['rid'],state=prev['state'])
            break
    rid='DLV9-'+secrets.token_hex(10)
    b.update(fingerprint=signature,signature=auth['signature'],extra=extra,local=ondesk,message='等待台式机调度。',reviewed=False)
    c.execute("""INSERT INTO bridge65(task,ver,kind,actor,rid,phase,state,at,seen,doc) VALUES(?,?,?,?,?,'wait','排队中',?,?,?)""",
        (t['id'],t['version'],kind,u['login'],rid,stamp(),stamp(),dump(b)))
    accounts.record(c,u['login'],'v9.'+action,rid+' '+t['id'])
    bridge.wake.set()
    return dict(rid=rid)

class Bridge:
    def __init__(self,db):
        self.db=db
        self.wake=threading.Event();self.end=threading.Event()
        self.cap=None;self.tokens={};self.md_env=None;self.md_check=False;self.next_auto=0.0;self.last_probe=0.0
        self.health='正在连接 V9 本机环境';self.probe=False
        self.thread=threading.Thread(target=self.loop,name='DrugLab-V9',daemon=False)
        with closing(accounts.conn(db)) as c,c:
            c.executescript(SCHEMA)
            row=c.execute("select doc from permissions65 where k='config'").fetchone()
            cur=json.loads(row[0]) if row else None
            if cur is None or (cur.get('scope')=='off' and not cur.get('manual')):
                cur=dict(DEFAULT_CONFIG)
                c.execute("INSERT OR REPLACE INTO permissions65 VALUES('config',?)",(dump(cur),))
            self.probe=cur['scope']!='off'
            self.md_check=self.probe
            if not self.probe:self.health='V9 直连已暂停'
            for r in c.execute("SELECT * FROM bridge65 WHERE active=1").fetchall():
                b=json.loads(r['doc'])
                if r['phase']=='sending':
                    change(c,r,b,'uncertain','回执待核实','服务在交接期间重启，已停止重复投递。')
                elif r['phase'] in ('prepare','review') or r['phase']=='wait' and b.get('reviewed'):
                    change(c,r,b,'done','预检失效','服务重启后请重新预检。')
    def start(self):self.thread.start()
    def stop(self):
        self.end.set();self.wake.set()
        if self.thread.is_alive():self.thread.join()
    def status(self,c,u,local):
        import pose_qc614
        a=config(c);cap=self.cap
        result=dict(scope=a['scope'],start=a['start'],health=self.health,localAdmin=local,
                    can=allowed(a,u,local),connected=bool(cap),catalog=None,mdEnv=None,
                    localPoseBusters=pose_qc614.probe_posebusters(self.db))
        if cap and cap['signature']==a['signature'] and result['can']:
            result['catalog']={k:x for k,x in cap.items() if k not in ('signature','mdEnv')}
            result['mdEnv']=cap.get('mdEnv') or self.md_env
        return result
    def listing(self,c,u,local):
        admin=u['role']=='admin'
        sql='select * from bridge65'+('' if admin else ' where actor=?')+' order by active desc,seq desc limit 60'
        items=[view(r,u,local) for r in c.execute(sql,() if admin else (u['login'],)) if admin or accounts.rights(c,u,r['task'])]
        return dict(**self.status(c,u,local),rows=items)
    def panel(self,c,t,u,local,edit):
        x=self.status(c,u,local)
        x['rows']=[view(r,u,local) for r in c.execute('select * from bridge65 where task=? and ver=? order by seq desc limit 15',(t['id'],t['version']))]
        cap=x.pop('catalog')
        x['reason']=''
        if not edit or t['mode'] in (2,5):x['reason']='该任务仅可查阅结果。'
        elif not x['can']:x['reason']='当前账号不可提交 V9 计算，仅可查阅已授权结果。'
        elif not cap:x['reason']=x['health']
        elif t['latest']!=t['version'] or t['changes']:x['reason']='请先核对目录并使用最新任务版本。'
        elif hub60.state(c,t['id'],t['version'])[1] in ('pending','archived'):x['reason']='待核对或已归档版本暂停新计算。'
        elif 'dock' not in t.get('tools',[]) and 'md' not in t.get('tools',[]):x['reason']='该版本未选择对接或动力学，可编辑工具后保存新版本。'
        else:
            x['choices']=v.matches(cap,t)
            x['settings']={k:cap[k] for k in ('cpu','engines','dock','md','poseGate','diffdockReady','poseBustersReady')}
        return x
    def loop(self):
        while not self.end.is_set():
            self.wake.clear()
            try:delay=self.step()
            except Exception as e:
                self.health='调度检查异常，请本机管理员检查数据库和连接。'
                print('V9 直连检查',type(e).__name__,flush=True)
                delay=10
            self.wake.wait(delay)
    def resources(self,c):
        s=self.db.scheduler
        reasons=resources55.reasons(s.sample)
        if s.problem or time.monotonic()-s.last>60:reasons.append('等待资源监测')
        if queue55.running(c):reasons.append('ADMET 预测进行中')
        if queue55.pause(c):reasons.append('管理员暂停新作业')
        if self.db.unlocked():reasons.append('数据库维护中')
        return ' · '.join(reasons)
    def validate(self,c,r,b):
        actor=accounts.user(c,r['actor'])
        require(actor and actor['state']=='active','提交账号已停用。')
        t=connectors.task(self.db,dict(id=r['task'],version=r['ver']))
        a=gate(c,t,actor,b.get('local'),r['kind'],b.get('extra'))
        require(a['signature']==b['signature'],'工作区变化，请重新提交。')
        if b.get('reviewed'):require(time.time()<b['expires'] and r['rid'] in self.tokens,'预检已失效，请重新核对。')
        return t,a
    def step(self):
        with accounts.LOCK,closing(accounts.conn(self.db)) as c,c:
            a=config(c)
            for row in c.execute("select * from bridge65 where phase='review'").fetchall():
                b=json.loads(row['doc'])
                if time.time()>=b['expires']:
                    change(c,row,b,'done','预检失效','请重新进行预检。')
                    self.tokens.pop(row['rid'],None)
            r=c.execute("select * from bridge65 where phase in ('track','uncertain','prepare','sending') and active=1 order by seq limit 1").fetchone()
            probe=self.probe
            if not probe and not r and a['scope']!='off' and self.cap is None and time.monotonic()>=self.next_auto:
                probe=True
            md_check=self.md_check
            self.probe=False
            self.md_check=False
            if r and r['phase'] in ('prepare','sending'):
                change(c,r,json.loads(r['doc']),'uncertain' if r['phase']=='sending' else 'done','回执待核实' if r['phase']=='sending' else '预检失效','上一次交接未完整写入，已停止投递。')
                return 2
            if not r and not probe:
                r=c.execute("select * from bridge65 where phase='wait' order by seq limit 1").fetchone()
            if not r and not probe:return 12
        if probe and a['scope']!='off':
            wait_reason=''
            try:
                # Never auto-start an additional backend or WSL probe while a computational job may already exist.
                with closing(accounts.conn(self.db)) as c:
                    wait_reason=self.resources(c)
                    may_start=not (r or wait_reason)
                wsl_busy='WSL' in wait_reason or '模拟' in wait_reason
                allow_md=bool(md_check or self.md_env is None) and not r and not wsl_busy
                cap,_=v.connect(self.db,a,may_start,allow_md=allow_md,adopt=True)
                with accounts.LOCK,closing(accounts.conn(self.db)) as c,c:
                    cur=config(c)
                    if cur['scope']!='off':
                        if cur['signature']!=cap['signature'] and not c.execute("select 1 from bridge65 where phase in ('prepare','sending')").fetchone():
                            cur['signature']=cap['signature']
                            c.execute("INSERT OR REPLACE INTO permissions65 VALUES('config',?)",(dump(cur),))
                            for row in c.execute("select * from bridge65 where active=1 and phase in ('wait','review')").fetchall():
                                body=json.loads(row['doc'])
                                if body['signature']!=cap['signature']:
                                    change(c,row,body,'done','已取消','V9 环境或配置已更新，请重新提交。')
                                    self.tokens.pop(row['rid'],None)
                            a=cur
                        if a['signature']==cap['signature']:
                            if wsl_busy:cap['mdEnv']=dict(ready=None,state='模拟或 WSL 活跃，暂缓检测')
                            elif 'mdEnv' in cap:self.md_env=cap['mdEnv']
                            elif self.md_env is not None:cap['mdEnv']=self.md_env
                            self.cap=cap;self.health='V9 已连接';self.next_auto=0.0
            except (ValueError,v.Offline) as e:
                self.cap=None;self.health=str(e)[:180] if type(e) in (v.Offline,ValueError,v.Rejected) else '本机连接异常。'
                self.next_auto=time.monotonic()+30
                if a['start'] and isinstance(e,v.Offline) and wait_reason and not r:
                    self.health='等待资源后连接 · '+wait_reason
                    self.next_auto=time.monotonic()+12
                    return 12
            except Exception:
                self.cap=None;self.health='V9 本机服务未就绪，稍后将自动重试。'
                self.next_auto=time.monotonic()+30
            if not r:return .3
        if not r:return 10
        if r['phase'] in ('track','uncertain'):return self.observe(r)
        return self.dispatch(r)
    def dispatch(self,r):
        b=json.loads(r['doc'])
        flight=r['kind']=='md' and not b.get('reviewed')
        try:
            with accounts.LOCK,closing(accounts.conn(self.db)) as c,c:
                r=record(c,r['rid'])
                if r['phase']!='wait':return .2
                t,a=self.validate(c,r,b)
                reason=self.resources(c)
                if reason:
                    if b.get('message')!=reason:change(c,r,b,'wait','等待资源',reason)
                    return 8
            try:
                if resources55.wsl_gate():raise v.Offline('DockingMD 活跃或状态未知，暂缓新作业。')
                cap,occupied=v.connect(self.db,a,True)
                if occupied:raise v.Offline('V9 存在运行、等待或暂停作业，稍后自动复查。')
            except (OSError,v.Offline) as err:
                with accounts.LOCK,closing(accounts.conn(self.db)) as c,c:
                    cur=record(c,r['rid'])
                    if cur['phase']=='wait':change(c,cur,b,'wait','等待资源',str(err) if isinstance(err,v.Offline) else '本机 V9 服务不可用，稍后重试。')
                return 12
            with accounts.LOCK,closing(accounts.conn(self.db)) as c,c:
                r=record(c,r['rid'])
                if r['phase']!='wait' or self.end.is_set():return .2
                t,a2=self.validate(c,r,b)
                require(a==a2,'授权发生变化。')
                self.cap=cap;self.health='V9 已连接'
                reason=self.resources(c)
                if reason:
                    change(c,r,b,'wait','等待资源',reason)
                    return 10
                if r['kind']=='dock':
                    v.dock_request(t,cap,b)
                else:
                    require(md_source(c,t,b['source'],cap)==b['source'],'预检来源变化。')
                    v.md_params(cap,b['params'])
                    b['requiresGate']=cap['poseGate']
                change(c,r,b,'prepare' if flight else 'sending','结构预检中' if flight else '正在提交')
        except Exception as err:
            with accounts.LOCK,closing(accounts.conn(self.db)) as c,c:
                cur=record(c,r['rid'])
                if cur['phase']=='wait':
                    change(c,cur,b,'done','未提交',str(err)[:140] if isinstance(err,ValueError) else '检查未通过，请重新核对原环境。')
                    self.tokens.pop(r['rid'],None)
            return .5
        # Persisted "sending" is the point of no automatic retry, including across crashes.
        phase='done';state='未提交';msg='';jid=None
        try:
            if flight:
                token,review=v.preflight(b)
                b.update(review=review,expires=time.time()+1800)
                phase='review';state='待确认';msg='预检完成，等候原提交人在 30 分钟内核对。'
            else:
                wire=dict(b)
                if r['kind']=='md':wire['token']=self.tokens.pop(r['rid'])
                jid=v.send(r['kind'],r['rid'],wire)
                phase='track';state='已接收';msg='V9 已返回任务号。'
        except v.Rejected as err:msg=str(err)
        except Exception:
            if flight:msg='预检未能完成或返回内容不匹配，请核对 V9 环境和构象。'
            else:phase='uncertain';state='回执待核实';msg='未取得完整回执，系统不会重发，请台式机管理员核实。'
        with accounts.LOCK,closing(accounts.conn(self.db)) as c,c:
            row=record(c,r['rid'])
            if phase=='review':self.tokens[r['rid']]=token
            if jid and c.execute('select 1 from bridge65 where remote=?',(jid,)).fetchone():
                phase,state,msg,jid='uncertain','回执待核实','原任务号重复，已停止投递。',None
            change(c,row,b,phase,state,msg,jid)
        return .5
    def observe(self,r):
        b=json.loads(r['doc'])
        verify=r['phase']=='uncertain'
        if verify:
            if not b.get('candidate'):return 12
            r=dict(r);r['remote']=b['candidate']
        try:
            state,progress,out=v.observe(self.db,r,b)
            b.update(progress=progress,unreachable=0)
            b.pop('candidate',None)
            msg='' if not out else '已保存至本版本的计算记录。'
        except Exception:
            b['unreachable']=b.get('unreachable',0)+1
            b.pop('candidate',None)
            msg='连接中断或原记录尚未核实，保留上次进度，未重发。' if not verify else '该回执未通过来源和参数核对，未关联。'
            with accounts.LOCK,closing(accounts.conn(self.db)) as c,c:
                row=record(c,r['rid'])
                if row['phase']==r['phase']:change(c,row,b,row['phase'],'回执待核实' if verify else '等待同步',msg)
            return 12
        with accounts.LOCK,closing(accounts.conn(self.db)) as c,c:
            row=record(c,r['rid'])
            if row['phase']!=r['phase']:return .5
            if out:
                current=c.execute('select doc from run_records where task=? and ver=? and kind=? and jid=?',(r['task'],r['ver'],r['kind'],r['remote'])).fetchone()
                if current and not json.loads(current[0]).get('via65'):
                    change(c,row,b,'done','需核对','原编号已被人工关联，请核对归属。',r['remote'])
                    return .5
                c.execute("INSERT OR REPLACE INTO run_records VALUES(?,?,?,?,?)",(r['task'],r['ver'],r['kind'],r['remote'],dump(out)))
            change(c,row,b,'done' if out else 'track',state,msg,r['remote'])
        return .4 if out else 5
