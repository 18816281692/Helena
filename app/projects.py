"""Shared, versioned task input records. No job execution."""
import json, hashlib, sqlite3, secrets
from contextlib import closing
from catalog import COLS, FIELDS, GROUPS, require, stamp

MODES=('双向筛选','双向筛选','老药新用（历史）','成药性评价','结构优化','新复方（历史）')
ACTIVE65=(0,1,3,4)
DIRECTIONS65=('靶点预测','化合物筛选')
COLUMNS=FIELDS+('source','rev')
LIMIT=1000
def snapshot(group,row):
    item=dict(zip(COLUMNS,row),group=group)
    item['signature']=hashlib.sha256(json.dumps(item,sort_keys=True).encode()).hexdigest()
    return item

def lookup(c,g,k):
    require(g in GROUPS and isinstance(k,str) and 0<len(k)<=64,'无效的目录编号')
    row=c.execute('SELECT '+COLS+',source,rev FROM items WHERE grp=? AND key=?',(g,k)).fetchone()
    return snapshot(g,row) if row else None

def check_selection(mode,rows):
    count=sum(x['group']=='compound' for x in rows)
    if mode==1:require(len(rows)>count,'化合物筛选至少选择一个蛋白条目')
    else:require(count>0,'请至少选择一个化合物')

def clean(v,limit):
    require(isinstance(v,str) and len(v)<=limit and '\0' not in v,'文字过长或格式错误')
    return v.strip()

def handle(db,d,actor=None):
    op=d['op']
    if op=='research.search':
        x=db.act('list',d,False)
        return dict(rows=[snapshot(d['group'],r) for r in x['rows']],total=x['total'],more=x['more'],counts=x['counts'])
    require(op in ('research.save','research.list','research.get','research.lookup'),'不支持此操作')
    require(db.write_lock.acquire(timeout=5),'目录正在维护，请稍后再试')
    try:
        with closing(db.connect()) as cat:
            if op=='research.lookup':
                row=lookup(cat,d['group'],d['key'])
                require(row,'原记录已移除，请重新检索')
                return row
            path=db.root/'database'/'research054.sqlite3'
            if not path.exists() and op=='research.list':return dict(rows=[],total=0)
            with closing(sqlite3.connect(path,timeout=5)) as c:
                c.execute('PRAGMA trusted_schema=OFF')
                c.execute('''CREATE TABLE IF NOT EXISTS tasks(
                  id TEXT, version INTEGER, saved TEXT, mode INTEGER, title TEXT,
                  counts TEXT, payload TEXT, PRIMARY KEY(id,version))''')
                return act(c,cat,d,actor)
    finally:db.write_lock.release()

def act(c,cat,d,actor):
    import hub60
    op=d['op']
    if op=='research.list':
        q=clean(d.get('q',''),100).upper()
        start=max(0,min(10000000,int(d.get('offset',0))))
        require(actor,'需要登录')
        args=(q,q,actor['role'],actor['login'],actor['login'],actor['team'])
        sql=""" FROM tasks t JOIN owners54 o ON t.id=o.task
            WHERE t.version=(SELECT MAX(version) FROM tasks WHERE id=t.id)
            AND (instr(upper(title),?) OR instr(t.id,?))
            AND (?='admin' OR o.login=? OR EXISTS(SELECT 1 FROM grants54 g WHERE g.task=t.id
                AND ((g.kind='user' AND g.target=?) OR (g.kind='team' AND g.target=? AND g.target<>''))))"""
        review=d.get('review','')
        require(not review or review in hub60.NAMES,'核对状态无效')
        if review:
            sql+=" AND COALESCE((SELECT h.state FROM events60 h WHERE h.task=t.id AND h.ver=t.version ORDER BY h.seq DESC LIMIT 1),'draft')=?"
            args=args+(review,)
        n=c.execute('SELECT count(*) '+sql,args).fetchone()[0]
        rows=c.execute('SELECT t.id,t.version,t.saved,t.mode,t.title,t.counts,o.login '+sql+' ORDER BY t.rowid DESC LIMIT 20 OFFSET ?',args+(start,))
        return dict(rows=[dict(id=i,version=v,saved=t,mode=m,title=s,counts=json.loads(counts),owner=who,
                    editable=m in ACTIVE65 and (actor['role']=='admin' or actor['role']=='research' and who==actor['login']))
                    for i,v,t,m,s,counts,who in rows],total=n)
    uid=clean(d.get('id',''),30)
    latest=0
    if uid:
        latest=c.execute('SELECT max(version) FROM tasks WHERE id=?',(uid,)).fetchone()[0]
        require(latest,'未找到任务，请刷新任务列表')
    version=d.get('version',latest)
    require(type(version)==int and version>=0,'版本无效')
    if op=='research.get':
        found=c.execute('SELECT payload FROM tasks WHERE id=? AND version=?',(uid,version)).fetchone()
        require(found,'未找到对应版本')
        data=json.loads(found[0])
        data['latest']=latest
        data['changes']=[]
        for old in data['items']:
            now=lookup(cat,old['group'],old['key'])
            if not now or now['signature']!=old['signature']:
                data['changes'].append(dict(key=old['key'],group=old['group'],current=now))
        return data
    require(version==latest,'另一位用户已保存新版本，请先导出当前清单，再从任务中心重新打开。')
    if latest:
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='bridge65'").fetchone():
            require(not c.execute('SELECT 1 FROM bridge65 WHERE task=? AND active=1',(uid,)).fetchone(),'当前版本的 V9 请求尚未结束，请在计算与结果中核对，或另建新任务。')
        require(c.execute('select mode from tasks where id=? and version=?',(uid,latest)).fetchone()[0] in ACTIVE65,'该历史任务已停用，仅支持查阅和导出')
        current=hub60.state(c,uid,latest)[1]
        require(current not in ('pending','archived'),'该任务正在核对或已归档。请在任务中心撤回核对或重新打开后再编辑。')
    mode=d['mode']
    require(type(mode)==int and mode in ACTIVE65,'该模块不再接受新任务')
    title=clean(d['title'],100)
    note=clean(d.get('note',''),2000)
    require(title,'请填写任务名称')
    selection=d['items']
    require(isinstance(selection,list) and 0<len(selection)<=LIMIT,'单份清单支持 1 至 1,000 条记录')
    items=[];seen=set()
    for ref in selection:
        row=lookup(cat,ref['group'],ref['key'])
        require(row and row['signature']==ref.get('signature'),'目录有变动，请重新核对条目 '+str(ref['key'])[:64])
        ident=row['group'],row['key']
        require(ident not in seen,'有重复记录，请重新选择')
        seen.add(ident);items.append(row)
    check_selection(mode,items)
    counts={k:sum(row['group']==k for row in items) for k in GROUPS}
    uid=uid or 'DL-'+secrets.token_hex(6).upper()
    obj=dict(id=uid,version=version+1,saved=stamp(),mode=mode,category=MODES[mode],title=title,
             note=note,tools=hub60.plan(mode,d),counts=counts,items=items,status='已保存输入，计算记录另行管理')
    if mode in (0,1):obj['direction']=DIRECTIONS65[mode]
    payload=json.dumps(obj,ensure_ascii=False)
    require(len(payload.encode())<=8*1024*1024,'快照内容过大，请拆分清单')
    with c:
        require(actor and actor['role'] in ('admin','research'),'只读账号')
        if not latest:c.execute('INSERT INTO owners54 VALUES(?,?)',(uid,actor['login']))
        c.execute('INSERT INTO tasks VALUES(?,?,?,?,?,?,?)',
                  (uid,version+1,obj['saved'],mode,title,json.dumps(counts),payload))
    return obj
