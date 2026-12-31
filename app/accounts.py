"""Server-side accounts, grants and sessions for the trusted LAN installation."""
import hashlib, secrets, sqlite3, threading, time, re
from contextlib import closing
from catalog import require, stamp

class SignIn(Exception):pass
LOCK=threading.RLock()
SESSIONS={}
LIMIT={}
PUBLIC=('auth.status','auth.setup','auth.apply','auth.login','auth.reset')
ROLES=('admin','research','guest')
SCHEMA="""
CREATE TABLE IF NOT EXISTS users54(
 login TEXT PRIMARY KEY, name TEXT, requested TEXT, purpose TEXT, team TEXT,
 role TEXT, state TEXT, salt BLOB, digest BLOB, reset TEXT, until REAL, created TEXT);
CREATE TABLE IF NOT EXISTS owners54(task TEXT PRIMARY KEY,login TEXT);
CREATE TABLE IF NOT EXISTS grants54(task TEXT,kind TEXT,target TEXT,PRIMARY KEY(task,kind,target));
CREATE TABLE IF NOT EXISTS audit54(at TEXT,actor TEXT,event TEXT,subject TEXT);
CREATE TABLE IF NOT EXISTS tasks(id TEXT, version INTEGER, saved TEXT, mode INTEGER, title TEXT,
                  counts TEXT, payload TEXT, PRIMARY KEY(id,version));
"""
def conn(db):
    c=sqlite3.connect(db.root/'database'/'research054.sqlite3',timeout=5)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA trusted_schema=OFF')
    return c
def initialize(db):
    data=db.root/'database'
    old=data/'research.sqlite3'
    path=data/'research054.sqlite3'
    if not path.exists():
        require(not (data/'accounts054.flag').exists(),'账号库缺失，请恢复完整备份')
        tmp=data/('stage-'+secrets.token_hex(8)+'.sqlite3')
        with closing(sqlite3.connect(tmp)) as out:
            if old.exists():
                require(old.is_file() and old.stat().st_size>0,'旧任务库异常，请先检查')
                with closing(sqlite3.connect(old.as_uri()+'?mode=ro',uri=True)) as src:
                    src.backup(out)
                require(out.execute('PRAGMA quick_check').fetchone()[0]=='ok','旧任务库校验失败')
            out.executescript(SCHEMA)
        tmp.rename(path)
    else:
        with closing(conn(db)) as c:
            require(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='users54'").fetchone(),'账号库格式无效')
    (data/'accounts054.flag').touch(exist_ok=True)
    with closing(conn(db)) as c,c:
        c.executescript(SCHEMA)
        admin=c.execute("SELECT login FROM users54 WHERE role='admin'").fetchone()
        if admin:legacy(c,admin[0])
def legacy(c,who):
    c.execute("INSERT OR IGNORE INTO owners54 SELECT DISTINCT id,? FROM tasks",(who,))
def record(c,who,action,target=''):
    c.execute("INSERT INTO audit54 VALUES(?,?,?,?)",(stamp(),who,action,target))
def clean(d,k,n=50,empty=False):
    x=d.get(k,'')
    require(type(x)==str and len(x)<=n and (empty or x.strip()) and all(s.isprintable() for s in x),'请检查必填字段、文字长度及特殊字符')
    return x.strip()
def username(d):
    x=clean(d,'login',32).lower()
    require(re.fullmatch('[a-z][a-z0-9_.-]{2,31}',x),'用户名需以英文字母开头，可使用字母、数字、点、横线和下划线，共 3–32 位')
    return x
def password(d,salt=None,key='password'):
    v=d.get(key)
    require(type(v)==str and 15<=len(v)<=128 and v.strip(),'密码长度需为 15–128 个字符')
    salt=salt or secrets.token_bytes(16)
    return salt,hashlib.pbkdf2_hmac('sha256',v.encode(),salt,600000)
def user(c,login):
    return c.execute("SELECT * FROM users54 WHERE login=?",(login,)).fetchone()
def public(u):return {k:u[k] for k in ('name','login','team','role')}
def invalidate(login):
    for sid,s in list(SESSIONS.items()):
        if s[0]==login:SESSIONS.pop(sid,None)
def throttle(key,n):
    now=time.monotonic()
    if len(LIMIT)>2000:
        for k in list(LIMIT):
            if LIMIT[k][-1]<now-300:del LIMIT[k]
    events=LIMIT[key]=[v for v in LIMIT.get(key,[]) if v>now-300]
    require(len(events)<n,'尝试较频繁，请在 5 分钟后重试')
    events.append(now)
def session(c,sid,token,local,ip):
    obj=SESSIONS.get(sid)
    now=time.monotonic()
    if not obj or obj[2:4]!=[local,ip] or not secrets.compare_digest(obj[1].encode(),token.encode()):raise SignIn
    if now>min(obj[4],obj[5]+3600):
        SESSIONS.pop(sid,None);raise SignIn
    u=user(c,obj[0])
    if not u or u['state']!='active':raise SignIn
    obj[5]=now
    return public(u)
def anonymous(c,d,local,ip):
    op=d['op']
    init=not c.execute("SELECT 1 FROM users54 LIMIT 1").fetchone()
    if op=='auth.status':return dict(setup=init,local=local)
    require(not init or local and op=='auth.setup','请先在台式机本机创建管理员')
    login=username(d)
    throttle((ip,op),10 if op=='auth.apply' else 30)
    u=user(c,login)
    if op in ('auth.setup','auth.apply'):
        first=op=='auth.setup'
        require(first==init and (not first or local),'管理员已创建')
        require(not u,'该用户名不可用，请联系管理员或换一个用户名')
        name=clean(d,'name')
        team=clean(d,'team',40,first)
        purpose=clean(d,'purpose',180,first)
        salt,h=password(d)
        c.execute('INSERT INTO users54 VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',(login,name,team,purpose,'','admin' if first else 'guest','active' if first else 'pending',salt,h,None,0,stamp()))
        if first:legacy(c,login)
        record(c,login,op)
        return dict(message='管理员已创建，请登录' if first else '已提交申请，请等待管理员审核后登录')
    throttle(('login',login),8)
    if op=='auth.reset':
        raw=clean(d,'ticket',90)
        require(u and u['state']=='active' and u['until']>time.time() and u['reset'] and secrets.compare_digest(hashlib.sha256(raw.encode()).hexdigest(),u['reset']),'重置凭据无效或已过期')
        replace_password(c,login,d)
        return dict(message='已重设密码，请重新登录')
    _,h=password(d,u['salt'] if u else None)
    require(u and secrets.compare_digest(u['digest'],h),'账号或密码不正确')
    require(u['state']=='active','申请待审核或账号已停用，请联系管理员')
    LIMIT.pop(('login',login),None)
    LIMIT.pop((ip,op),None)
    now=time.monotonic()
    for key,s in list(SESSIONS.items()):
        if now>min(s[4],s[5]+3600):SESSIONS.pop(key,None)
    require(len(SESSIONS)<512,'同时登录的会话过多，请稍后重试')
    sid,token=secrets.token_urlsafe(32),secrets.token_urlsafe(32)
    SESSIONS[sid]=[login,token,local,ip,now+8*3600,now]
    record(c,login,op,'本机' if local else '局域网')
    return dict(_cookie=sid,token=token)
def replace_password(c,login,d):
    salt,h=password(d)
    c.execute('UPDATE users54 SET salt=?,digest=?,reset=NULL,until=0 WHERE login=?',(salt,h,login))
    invalidate(login)
    LIMIT.pop(('login',login),None)
    record(c,login,'auth.password')
def accounts(c,u,d,local,sid):
    op=d['op'];who=u['login']
    if op=='auth.logout':
        SESSIONS.pop(sid,None)
        record(c,who,op)
        return dict(_cookie='')
    if op=='auth.password':
        row=user(c,who)
        throttle(('pwd',who),8)
        require(secrets.compare_digest(row['digest'],password(d,row['salt'],'old')[1]),'原密码不正确')
        replace_password(c,who,d)
        return dict(_cookie='')
    require(u['role']=='admin','仅管理员可管理账号')
    if op=='auth.users':
        return dict(users=[dict(x) for x in c.execute("SELECT login,name,team,requested,purpose,role,state,created FROM users54 ORDER BY state='pending' DESC,rowid DESC")],
                    logs=[list(x) for x in c.execute('SELECT * FROM audit54 ORDER BY rowid DESC LIMIT 80')])
    login=username(d);target=user(c,login)
    require(target and target['role']!='admin','不能更改主管理员')
    if op=='auth.ticket':
        require(local and target['state']=='active','重置凭据仅限台式机本机为已启用账号签发')
        key=secrets.token_urlsafe(18)
        c.execute('UPDATE users54 SET reset=?,until=? WHERE login=?',(hashlib.sha256(key.encode()).hexdigest(),time.time()+900,login))
        invalidate(login)
        record(c,who,op,login)
        return dict(ticket=key)
    require(op=='auth.manage','未知账号操作')
    role=d.get('role');state=d.get('state');team=clean(d,'team',40,True)
    require(role in ('research','guest') and state in ('active','disabled'),'角色或状态错误')
    c.execute('UPDATE users54 SET role=?,state=?,team=?,reset=NULL,until=0 WHERE login=?',(role,state,team,login))
    invalidate(login)
    record(c,who,op,login+' / '+role+' / '+state+' / '+team)
    return dict(ok=True)

def rights(c,u,task):
    require(type(task)==str and task==task.strip() and 0<len(task)<=30,'请指定任务')
    row=c.execute('SELECT login FROM owners54 WHERE task=?',(task,)).fetchone()
    admin=u['role']=='admin'
    own=bool(row and row[0]==u['login'])
    require(row and (admin or own or c.execute("""SELECT 1 FROM grants54 WHERE task=? AND
        ((kind='user' AND target=?) OR (kind='team' AND target=? AND target<>''))""",(task,u['login'],u['team'])).fetchone()),'无权访问该任务或任务不存在')
    return (own or admin) and u['role']!='guest'
def shares(c,u,d):
    task=d.get('id')
    require(rights(c,u,task),'只有任务所有者与管理员可以管理共享')
    if d['op']=='share.set':
        kind=d.get('kind');target=clean(d,'target',40)
        require(kind in ('team','user') and type(d.get('enable'))==bool,'请选择共享对象')
        if d['enable']:
            if kind=='user':
                target=target.lower()
                other=user(c,target)
                require(other and other['state']=='active' and other['role']!='admin' and target!=u['login'],'请输入另一位已启用的普通账号')
            else:
                require(target==u['team'] or u['role']=='admin' and c.execute("SELECT 1 FROM users54 WHERE team=? AND state='active'",(target,)).fetchone(),'请选择获准加入的课题组')
            c.execute('INSERT OR IGNORE INTO grants54 VALUES(?,?,?)',(task,kind,target))
        else:c.execute('DELETE FROM grants54 WHERE task=? AND kind=? AND target=?',(task,kind,target))
        record(c,u['login'],'share.add' if d['enable'] else 'share.remove',task+' / '+kind+' / '+target)
    teams=[x[0] for x in c.execute("SELECT DISTINCT team FROM users54 WHERE team<>'' AND state='active'")] if u['role']=='admin' else ([u['team']] if u['team'] else [])
    return dict(teams=teams,grants=[dict(x) for x in c.execute('SELECT kind,target FROM grants54 WHERE task=?',(task,))])
def dispatch(db,d,local,ip,sid,token):
    import hub60
    from projects import handle
    from connectors import operate
    import queue55,report55,evidence55
    op=d['op']
    with LOCK,closing(conn(db)) as c,c:
        if op in PUBLIC:return anonymous(c,d,local,ip)
        u=session(c,sid,token,local,ip)
        if op.startswith('auth.'):return accounts(c,u,d,local,sid)
        if op in ('share.list','share.set'):return shares(c,u,d)
        admin=u['role']=='admin'
        ondesk=local and admin
        if op.startswith('chem.'):
            import chemcore67
            return chemcore67.api(db,c,u,d)
        if op.startswith('ot.'):
            import opentargets612
            return opentargets612.api(db,c,u,d)
        if op.startswith('poseqc.'):
            import pose_qc614
            return pose_qc614.api(db,c,u,d)
        if op.startswith('v9.'):
            import v9link
            return v9link.api(db,c,u,d,ondesk)
        if op.startswith('update.'):
            result=db.updater.api(op[7:],d,u['login'],ondesk)
            if op not in ('update.status','update.trace','update.gaps','update.cards'):record(c,u['login'],op,str(d.get('id',''))[:20])
            return result
        if op=='results.index':
            from connectors import ledger
            return ledger(c,u,d,ondesk)
        if op.startswith('queue.'):return queue55.listinfo(db,c,d,u,ondesk)
        if op.startswith('research.'):
            if op=='research.save':
                require(u['role']!='guest','访客只读')
                if d.get('id','')!='':require(rights(c,u,d['id']),'共享任务只读')
            if op=='research.get':
                edit=rights(c,u,d.get('id'))
            result=handle(db,d,u)
            if op=='research.list':hub60.summarize(c,result)
            if op=='research.get':result['readOnly']=not edit or result['mode'] in (2,5)
        elif op.startswith('run.'):
            edit=rights(c,u,d.get('id'))
            if type(d.get('version'))==int:
                archived=c.execute('select mode from tasks where id=? and version=?',(d['id'],d['version'])).fetchone()
                if archived and archived[0] in (2,5):edit=False
            require(op in ('run.list','run.export') or edit,'共享任务或停用模块只读')
            if op=='run.review':return hub60.update(db,c,u,d)
            if op in ('run.diagnostic','run.browse'):
                require(ondesk,'仅限台式机本机管理员')
                report55.connectors.task(db,d)
                if op=='run.diagnostic':return hub60.sourcecheck(db)
                if d.get('kind')=='py':
                    from connectors import browse_python
                    return browse_python(db,d)
                return hub60.choices(db,d)
            if op in ('run.preview','run.link','run.unlink'):require(ondesk,'仅限本机管理员')
            if op in ('run.link','run.unlink','run.refresh') and getattr(db,'v9',None):
                require(not c.execute("SELECT 1 FROM bridge65 WHERE remote=? AND task=? AND ver=?",(d.get('job'),d['id'],d.get('version'))).fetchone(),'直连作业由系统同步并保留原始归属')
            skipped=0
            if op=='run.list' and edit and type(d.get('version'))==int:
                skipped=hub60.refresh_open(db,d)
            if op in ('run.measure','run.retract'):return evidence55.change(db,c,d,u)
            if op=='run.predict':result=queue55.submit(db,c,d,u)
            elif op=='run.export':result=report55.export(db,d,c)
            else:result=operate(db,d,ondesk)
            if op=='run.list':
                t=report55.connectors.task(db,d)
                result.update(skipped=skipped,hub=hub60.detail(c,t,admin,edit),editable=edit,isLocal=local,measurements=evidence55.entries(c,t),scope=report55.SCOPE,taskCompounds=[dict(key=i['key'],name=i.get('name',i['key'])) for i in t['items'] if i['group']=='compound'])
                for x in result['runs']:
                    if x['kind']=='admet':report55.enrich(x)
                result['hold']=db.scheduler.hold(c)
                if getattr(db,'v9',None):result['v9']=db.v9.panel(c,t,u,ondesk,edit)
        else:
            require(op=='list' or admin and (ondesk or op in ('preview','commit')),'无管理权限')
            if op=='lock' and d.get('enable'):
                import v9link
                require(not queue55.running(c) and not v9link.busy(c),'请等待当前计算自然结束再开放维护')
            result=db.act(op,d,ondesk)
            if op=='lock':db.scheduler.event.set()
            if op=='list':result.update(me=u,isLocal=local)
        if op in ('research.save','run.link','run.unlink','run.predict','run.refresh','run.export','commit','restore','rollback','backup','lock','chem.compute'):
            record(c,u['login'],op,str(result.get('id') or d.get('id') or '')[:30])
        return result
