"""DrugLab 0.5.1 local identity index. No engines, workflow or hardware control."""
import csv, datetime as dt, hashlib, io, json, os, re, shutil, sqlite3, threading, time
from contextlib import closing
from pathlib import Path

BASE=Path(__file__).resolve().parent
SCHEMA=501
GROUPS=('compound','human','mouse')
FIELDS=('key','name','cas','cid','chembl','gene','uniprot','pdb','aliases')
COLS=','.join(FIELDS)
def stamp():
    return dt.datetime.now().astimezone().isoformat(timespec='seconds')

def require(ok,message):
    if not ok: raise ValueError(message)

def cas_ok(s):
    if not re.fullmatch(r'[0-9]{2,7}-[0-9]{2}-[0-9]',s):return False
    return sum((i+1)*int(c) for i,c in enumerate(s.replace('-','')[-2::-1]))%10==int(s[-1])

def digest(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def parse(text,group):
    require(group in GROUPS,'库类型无效')
    stream=io.StringIO(text.lstrip('\ufeff'),newline='')
    data=csv.reader(stream,delimiter='\t' if '\t' in text[:text.find('\n')] else ',',strict=True)
    cols=next(data,[])
    fields=[k.strip().lower() for k in cols]
    aliases={'entry':'uniprot','entry name':'aliases','protein names':'name','gene names (primary)':'gene','gene names':'gene','pdb':'pdb','organism (id)':'tax','organism id':'tax','pubchem cid':'cid','chembl id':'chembl','cas号':'cas','名称':'name','编号':'key','基因名':'gene','别名':'aliases'}
    headers=[aliases.get(k,k) for k in fields]
    require('name' in headers and len(set(headers))==len(headers),'缺少 name 列或表头重复，请使用模板。')
    require(set(headers)<=set(FIELDS)|{'tax'},'存在不支持的列，请按模板整理。')
    if group!='compound': require('tax' in headers and 'uniprot' in headers,'蛋白表须含 tax 和 uniprot。')
    for row in data:
        if not any(s.strip() for s in row):continue
        err=''
        try:
            require(len(row)==len(headers),'列数不匹配')
            r=dict.fromkeys(FIELDS,'')
            r.update(zip(headers,(x.strip() for x in row)))
            require(all(len(x)<=8192 and not re.search(r'[\x00-\x1f]',x) for x in r.values()),'字段过长或含控制符')
            require(r['name'],'缺少名称')
            for k in ('chembl','uniprot','pdb','key'):r[k]=r[k].upper()
            if group=='compound':
                require(not any(r.get(k) for k in ('tax','gene','uniprot','pdb')),'混有蛋白字段')
                require(not r['cas'] or cas_ok(r['cas']),'CAS 校验失败')
                require(not r['cid'] or re.fullmatch('[1-9][0-9]{0,14}',r['cid']),'CID 无效')
                require(not r['chembl'] or re.fullmatch('CHEMBL[0-9]+',r['chembl']),'ChEMBL ID 无效')
                r['key']=r['key'] or ('CID:'+r['cid'] if r['cid'] else r['chembl'] or r['cas'])
            else:
                require(not any(r[k] for k in ('cas','cid','chembl')),'混有化合物字段')
                require(r['tax']==('9606' if group=='human' else '10090'),'物种与目标库不一致')
                require(re.fullmatch(r'(?:[OPQ][0-9][A-Z0-9]{3}[0-9]|[A-NR-Z][0-9](?:[A-Z][A-Z0-9]{2}[0-9]){1,2})(?:-[1-9][0-9]*)?',r['uniprot']),'UniProt 编号格式有误')
                require(not r['key'] or r['key']==r['uniprot'],'蛋白主键须等于 UniProt 编号')
                r['key']=r['uniprot']
            require(re.fullmatch(r'[A-Z0-9][A-Z0-9_.:-]{0,63}',r['key']),'缺少有效编号')
        except ValueError as e:err=str(e)
        yield data.line_num,err,None if err else tuple(r[k] for k in FIELDS)

def inspect_batch(c,group,txt):
    total={'new':0,'updated':0,'duplicate':0,'conflict':0,'invalid':0}
    issues=[];changes=[];seen={};ids={};sample=[]
    for line,err,row in parse(txt,group):
        require(line<=100001,'每批最多 10 万行，请分批。')
        if err:category='invalid'
        else:
            key=row[0]
            foreign=[(k,v) for k,v in zip(FIELDS,row) if v and k in ('cas','cid','chembl','uniprot')]
            if key in seen:
                category='duplicate' if seen[key]==row else 'conflict'
                err='同批编号重复且内容不同' if category=='conflict' else ''
            else:
                seen[key]=row
                old=c.execute('SELECT '+COLS+' FROM items WHERE grp=? AND key=?',(group,key)).fetchone()
                category='new' if not old else 'duplicate' if old==row else 'updated'
                if old and any(old[i] and old[i]!=row[i] for i in (2,3,4,6)):
                    category='conflict';err='原有外部编号发生变化或被清空'
                for k,v in foreign:
                    if ids.get((k,v),key)!=key or c.execute('SELECT 1 FROM items WHERE '+k+" != '' AND "+k+'=? AND (key!=? OR grp!=?) LIMIT 1',(v,key,group)).fetchone():
                        category='conflict';err=k+' 已关联其他编号'
                    ids[k,v]=key
                if category in ('new','updated'):
                    changes.append(row)
                    if len(sample)<5:sample.append([key,old[1] if old else '',row[1]])
        total[category]+=1
        if err and len(issues)<15:issues.append([line,err])
    require(sum(total.values()),'空文件，未找到数据行')
    return dict(**total,issues=issues,sample=sample),changes

class Catalog:
    def __init__(self,root):
        self.root=Path(root).resolve()
        self.back=self.root/'backups'
        self.file=self.root/'database'/'catalog.sqlite3'
        self.write_lock=threading.Lock()
        self.until=0
        self.pending={}
        for name in ['database','backups','compounds','proteins/human','proteins/mouse','structures','evidence','updates','results','models','logs']:
            (self.root/name).mkdir(exist_ok=True,parents=True)
        first=not self.file.exists()
        with closing(self.connect()) as c:
            if first:
                c.executescript('''BEGIN;
                CREATE TABLE items(grp TEXT,key TEXT,name TEXT,cas TEXT,cid TEXT,chembl TEXT,gene TEXT,uniprot TEXT,pdb TEXT,aliases TEXT,source TEXT,rev TEXT,PRIMARY KEY(grp,key));
                CREATE TABLE batches(ts TEXT,grp TEXT,source TEXT,rev TEXT,added INTEGER,updated INTEGER,sha TEXT);
                CREATE TABLE versions(batch INTEGER,grp TEXT,key TEXT,prior TEXT);
                CREATE INDEX versions_index ON versions(batch);
                PRAGMA user_version=501;''')
                for col in ('cas','cid','chembl','uniprot','gene'):
                    c.execute('CREATE INDEX idx_'+col+' ON items('+col+") WHERE "+col+" != ''")
                for g in GROUPS:
                    text=(BASE/'templates'/(g+'.csv')).read_text(encoding='utf-8-sig')
                    res,rows=inspect_batch(c,g,text)
                    require(not (res['invalid']+res['conflict']),'初始数据校验失败')
                    self.apply(c,g,'PubChem' if g=='compound' else 'UniProt · PDBe','0.5.1 参考',res,rows,hashlib.sha256(text.encode()).hexdigest(),seed=True)
                c.commit()
            require(c.execute('pragma user_version').fetchone()[0]==SCHEMA,'数据库版本不一致，已停止。')
            c.execute('SELECT grp FROM items LIMIT 1')
        

    def connect(self):
        c=sqlite3.connect(self.file,timeout=8)
        c.execute('pragma trusted_schema=OFF')
        return c

    def apply(self,c,g,src,rev,res,rows,sha,seed=False):
        batch=c.execute('INSERT INTO batches VALUES(?,?,?,?,?,?,?)',(stamp(),g,src,rev,res['new'],res['updated'],sha)).lastrowid
        if not seed:
            def history():
                for row in rows:
                    old=c.execute('SELECT * FROM items WHERE grp=? AND key=?',(g,row[0])).fetchone()
                    yield batch,g,row[0],json.dumps(old,ensure_ascii=False) if old else None
            c.executemany('INSERT INTO versions VALUES(?,?,?,?)',history())
        if c.execute("select 1 from sqlite_master where name='trace62'").fetchone():
            c.execute('delete from trace62 where batch>=?',(batch,))
        if c.execute("select 1 from sqlite_master where name='cards63'").fetchone():
            c.execute('delete from cards63 where batch>=?',(batch,))
        c.executemany('INSERT OR REPLACE INTO items VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',((g,*row,src,rev) for row in rows))
    def unlocked(self):return max(0,int(self.until-time.monotonic()))
    def check(self):
        require(self.unlocked(),'维护保护已开启。请在台式机确认空闲后临时开放维护。')
        if os.name=='nt':
            import ctypes as ct
            from ctypes import wintypes as w
            class Entry(ct.Structure):
                _fields_=[('size',w.DWORD),('used',w.DWORD),('pid',w.DWORD),('heap',ct.c_size_t),('mod',w.DWORD),('threads',w.DWORD),('parent',w.DWORD),('priority',w.LONG),('flags',w.DWORD),('name',w.WCHAR*260)]
            k=ct.WinDLL('kernel32',use_last_error=True)
            k.CreateToolhelp32Snapshot.restype=w.HANDLE
            h=k.CreateToolhelp32Snapshot(2,0)
            require(h!=ct.c_void_p(-1).value,'无法确认进程状态，已延后')
            p=Entry();p.size=ct.sizeof(p)
            try:
                ok=k.Process32FirstW(w.HANDLE(h),ct.byref(p))
                require(ok,'进程状态未知，已延后')
                while ok:
                    require(p.name.lower() not in {'gmx.exe','mdrun.exe','gmx_mpi.exe','vmmemwsl','vmmemwsl.exe'},'发现模拟或 WSL 活动，维护已延后。不会停止现有进程。')
                    ok=k.Process32NextW(w.HANDLE(h),ct.byref(p))
                require(ct.get_last_error()==18,'无法确认全部进程，已延后')
            finally:k.CloseHandle(w.HANDLE(h))
    def backup(self,c):
        self.check()
        require(shutil.disk_usage(self.root).free>self.file.stat().st_size*2+100*1024**2,'剩余空间不足')
        name=dt.datetime.now().strftime('db-%Y%m%d-%H%M%S-%f.sqlite3')
        f=self.back/name
        with closing(sqlite3.connect(f)) as out:
            c.backup(out)
            require(out.execute('pragma quick_check').fetchone()==('ok',),'备份检查未通过')
        (self.back/(name+'.sha256')).write_text(digest(f),encoding='ascii')
        return name
    def backups(self):
        return sorted([x.name for x in self.back.glob('db-*.sqlite3') if x.is_file() and (self.back/(x.name+'.sha256')).is_file()],reverse=True)
    def act(self,op,d,local=True):
        require(local or op in ('list','preview','commit'),'此操作需在台式机本地完成')
        require(self.write_lock.acquire(timeout=1),'正在处理另一请求，请稍后再试')
        try:
            with closing(self.connect()) as c:
                return self.run(c,op,d,local)
        finally:self.write_lock.release()
    def run(self,c,op,d,local):
        if op=='list':
            g=d.get('group','compound');require(g in GROUPS,'类型错误')
            q=str(d.get('q','')).strip()[:140].upper()
            q=re.sub(r'^(CID|CAS|PDB|UNIPROT)\s*:\s*','',q)
            offset=max(0,min(10000000,int(d.get('offset',0))))
            pred='grp=?';args=[g];order='key';priority=[]
            if q:
                pred+=' AND ('+' OR '.join('instr(upper('+k+'),?)' for k in FIELDS)+')'
                args += [q]*len(FIELDS)
                order="CASE WHEN key=? OR cid=? OR cas=? OR chembl=? THEN 0 WHEN upper(gene)=? OR upper(name)=? OR key='P02340' AND ?='TRP53' THEN 1 ELSE 2 END, CASE WHEN pdb!='' THEN 0 ELSE 1 END, key"
                priority=[q]*7
            rows=c.execute('SELECT '+COLS+',source,rev FROM items WHERE '+pred+' ORDER BY '+order+' LIMIT 26 OFFSET ?',(*args,*priority,offset)).fetchall()
            n=c.execute('SELECT count(*) FROM items WHERE '+pred,args).fetchone()[0]
            return dict(rows=rows[:25],more=len(rows)>25,total=n,counts=dict(c.execute('SELECT grp,count(*) FROM items GROUP BY grp')),history=c.execute('SELECT rowid,* FROM batches ORDER BY rowid DESC LIMIT 25').fetchall(),backups=self.backups() if local else [],space=shutil.disk_usage(self.root).free,size=self.file.stat().st_size,root=str(self.root) if local else '目标台式机',left=self.unlocked(),local=local)
        if op=='lock':
            self.until=time.monotonic()+900 if d.get('enable') is True else 0
            self.pending.clear()
            if d.get('enable'):
                try:self.check()
                except ValueError:
                    self.until=0;raise
            return {'left':self.unlocked()}
        if op=='preview':
            g=d.get('group');src=str(d.get('source','')).strip();rev=str(d.get('rev','')).strip()
            require(0<len(src)<=100 and 0<len(rev)<=80,'请填写来源和版本')
            text=d.get('text')
            require(isinstance(text,str) and 0<len(text)<=24000000,'文件大小不合要求')
            if len(text)>100000 or text.count('\n')>101 or text.count('\r')>101:self.check()
            sha=hashlib.sha256(text.encode()).hexdigest()
            res,rows=inspect_batch(c,g,text)
            if len(rows)>100:self.check()
            self.pending.clear()
            if not res['invalid']+res['conflict'] and rows:
                import secrets
                ticket=secrets.token_urlsafe(20)
                self.pending={ticket:(time.monotonic()+600,local,(g,src,rev,res.copy(),rows,sha))}
                res.update(ticket=ticket)
            return res
        if op=='commit':
            obj=self.pending.pop(d.get('ticket'),None)
            require(obj and obj[0]>time.monotonic() and obj[1]==local,'预览已过期或被替换，请重新预览')
            g,src,rev,res,rows,sha=obj[2]
            if len(rows)>100:self.check()
            require(not res['updated'] or d.get('update') is True,'更新既有记录前请确认')
            require(shutil.disk_usage(self.root).free>256*1024**2,'可用空间不足')
            with c:self.apply(c,g,src,rev,res,rows,sha)
            return {'message':'已写入 '+str(len(rows))+' 条'}
        self.check()
        if op=='backup':return {'message':'已创建并检查 '+self.backup(c)}
        if op=='restore':
            name=d.get('name')
            require(name in self.backups(),'未找到备份')
            f=self.back/name
            require(digest(f)==(self.back/(name+'.sha256')).read_text('ascii'),'校验不匹配，拒绝恢复')
            with closing(sqlite3.connect(f.as_uri()+'?mode=ro',uri=True)) as src:
                src.execute('pragma trusted_schema=OFF')
                require(src.execute('pragma user_version').fetchone()==(SCHEMA,) and src.execute('pragma quick_check').fetchone()==('ok',),'备份损坏或版本不同')
                src.execute('SELECT '+COLS+' FROM items LIMIT 1')
                safe=self.backup(c)
                src.backup(c)
            self.pending.clear()
            return {'message':'已恢复。恢复前副本 '+safe}
        if op=='rollback':
            bid=c.execute('SELECT max(rowid) FROM batches').fetchone()[0]
            require(bid>3 and d.get('batch')==bid,'只能撤回最近一批用户导入')
            safe=self.backup(c)
            with c:
                for g,k,prior in c.execute('SELECT grp,key,prior FROM versions WHERE batch=?',(bid,)):
                    if prior:c.execute('INSERT OR REPLACE INTO items VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',json.loads(prior))
                    else:c.execute('DELETE FROM items WHERE grp=? and key=?',(g,k))
                if c.execute("select 1 from sqlite_master where name='trace62'").fetchone():
                    c.execute('delete from trace62 where batch=?',(bid,))
                if c.execute("select 1 from sqlite_master where name='cards63'").fetchone():
                    c.execute('delete from cards63 where batch=?',(bid,))
                c.execute('DELETE FROM versions WHERE batch=?',(bid,))
                c.execute('DELETE FROM batches WHERE rowid=?',(bid,))
            self.pending.clear()
            return {'message':'已撤回。操作前副本 '+safe}
        raise ValueError('未知操作')
