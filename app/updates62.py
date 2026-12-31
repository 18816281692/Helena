"""DrugLab 0.6.10. Pooled HTTPS with resilient decoding, gzip/deflate fallback, and timeout-isolated enrichment."""
import collections,copy,csv,datetime,hashlib,http.client as hc,io,json,os,re,sqlite3,ssl,threading,time,urllib.parse as url,urllib.request as http,urllib.error as errors,zlib
from contextlib import closing
from catalog import GROUPS,FIELDS,cas_ok,require,stamp
import resources55,accounts,queue55
import compound63 as comp
import fill64 as f64
import sys
selfmod=sys.modules[__name__]
CHEM='https://www.ebi.ac.uk/chembl/api/data/'
UNI='https://rest.uniprot.org/uniprotkb/search?'
WD_API='https://www.wikidata.org/w/api.php'
WD_SPARQL='https://query.wikidata.org/sparql'
SOURCES={'compound':('ChEMBL','4'),'human':('UniProt UP000005640','9606'),'mouse':('UniProt UP000000589','10090')}
MODES={'check':'检查版本','audit':'全库质检','fill':'补充缺失','sync':'同步新增与变更'}
DEFAULT=dict(groups=list(GROUPS),auto=True,web64=True,autoFillCommit=True,every=dict(check=1,fill=1,sync=7,audit=30),commit=False)
def _norm_cfg(conf):
    merged=dict(DEFAULT)
    if isinstance(conf,dict):merged.update(conf)
    merged.setdefault('web64',True)
    merged.setdefault('autoFillCommit',True)
    return merged
ACC=re.compile(r'(?:[OPQ][0-9][A-Z0-9]{3}[0-9]|[A-NR-Z][0-9](?:[A-Z][A-Z0-9]{2}[0-9]){1,2})(?:-[1-9][0-9]*)?')
USER_AGENT='DrugLab/0.6.10 (public metadata catalog; desktop client)'
ALLOWED_HOSTS=('www.ebi.ac.uk','rest.uniprot.org','pubchem.ncbi.nlm.nih.gov',
               'storage.googleapis.com','www.informatics.jax.org','www.wikidata.org','query.wikidata.org')
HOST_INTERVALS={
    'pubchem.ncbi.nlm.nih.gov':0.24,
    'www.ebi.ac.uk':0.22,
    'rest.uniprot.org':0.25,
    'www.wikidata.org':0.30,
    'query.wikidata.org':0.50,
}
SCHEMA="""
CREATE TABLE IF NOT EXISTS config(k TEXT PRIMARY KEY,v TEXT);
CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY,doc TEXT);
CREATE TABLE IF NOT EXISTS changes(id INTEGER PRIMARY KEY,j INTEGER,g TEXT,k TEXT,level TEXT,reason TEXT,prior TEXT,proposal TEXT,decision TEXT,actor TEXT,at TEXT);
CREATE INDEX IF NOT EXISTS ch_ix ON changes(j,level,id);
CREATE TABLE IF NOT EXISTS seen(g TEXT,k TEXT,review TEXT,rev TEXT,j INTEGER, PRIMARY KEY(g,k));
"""
def dump(o):return json.dumps(o,ensure_ascii=False,separators=(',',':'))
def get(c,key,default):
    r=c.execute('select v from config where k=?',(key,)).fetchone()
    return json.loads(r[0]) if r else default
def setval(c,key,x):c.execute('insert or replace into config values(?,?)',(key,dump(x)))
def last(c,n=0):
    r=c.execute('select doc from jobs where id=?',(n,)).fetchone() if n else c.execute('select doc from jobs order by id desc limit 1').fetchone()
    return json.loads(r[0]) if r else {}
def save(c,j):c.execute('update jobs set doc=? where id=?',(dump(j),j['id']))
def fingerprint(c):
    return hashlib.sha256(dump(c.execute('select rowid,* from batches order by rowid').fetchall()).encode()).hexdigest()
def version(rev):
    m=re.fullmatch(r'(?:ChEMBL_)?([0-9]{1,4})(?:_([0-9]{2}))?',rev,re.I)
    return (int(m[1]),int(m[2] or 0)) if m else (0,0)

def allowed_endpoint(endpoint):
    return bool(
        isinstance(endpoint,str) and (
            endpoint.startswith((CHEM,UNI,comp.PUB))
            or endpoint in (f64.HGNC,f64.MGI,WD_SPARQL)
            or endpoint.startswith((WD_API+'?',WD_SPARQL+'?'))
            or f64.WIKI_URL.fullmatch(endpoint)
        )
    )

def _decompress_capped(raw,enc_list,cap):
    """Decompress chained gzip/deflate encodings (and stripped-header gzip magic) with strict size cap."""
    data=raw
    chain=[e.strip().lower() for part in enc_list for e in part.split(',') if e.strip() and e.strip().lower()!='identity']
    if not chain and len(data)>=2 and data[:2]==b'\x1f\x8b':
        chain=['gzip']
    for enc in reversed(chain):
        if enc in ('gzip','x-gzip'):
            dobj=zlib.decompressobj(16+zlib.MAX_WBITS)
            out=dobj.decompress(data,cap+1)
            if not dobj.eof:
                out+=dobj.flush(max(0,cap+1-len(out)))
            require(len(out)<=cap and not dobj.unconsumed_tail,'响应解压后超过下载限制')
            data=out
        elif enc=='deflate':
            try:
                dobj=zlib.decompressobj()
                out=dobj.decompress(data,cap+1)
                if not dobj.eof:
                    out+=dobj.flush(max(0,cap+1-len(out)))
            except zlib.error:
                dobj=zlib.decompressobj(-zlib.MAX_WBITS)
                out=dobj.decompress(data,cap+1)
                if not dobj.eof:
                    out+=dobj.flush(max(0,cap+1-len(out)))
            require(len(out)<=cap and not dobj.unconsumed_tail,'响应解压后超过下载限制')
            data=out
        else:
            raise ValueError('不支持的响应压缩格式 · '+enc[:24])
    return data

class _HostLimiter:
    """Thread-safe per-host spacing with dynamic PubChem throttling and Retry-After cooldown."""
    def __init__(self):
        self._lock=threading.Lock()
        self._next={}
        self._scale={}
    def acquire(self,host,stop=None):
        base=HOST_INTERVALS.get(host,0.20)
        while True:
            with self._lock:
                now=time.monotonic()
                interval=base*self._scale.get(host,1.0)
                target=self._next.get(host,0.0)
                if now>=target:
                    self._next[host]=now+interval
                    return
                wait=target-now
            if stop is not None:
                if stop.wait(wait):raise InterruptedError('任务已中止')
            else:
                time.sleep(wait)
    def feedback(self,host,headers,status=200):
        with self._lock:
            if status in (429,503):
                ra=headers.get('Retry-After','') if headers else ''
                pause=min(120,int(ra)) if str(ra).isdigit() else 10
                self._next[host]=max(self._next.get(host,0.0),time.monotonic()+pause)
                self._scale[host]=min(8.0,max(2.0,self._scale.get(host,1.0)*1.5))
                return
            if host=='pubchem.ncbi.nlm.nih.gov' and headers:
                tc=headers.get('X-Throttling-Control','') or ''
                if 'Black' in tc:
                    self._scale[host]=12.0
                    self._next[host]=max(self._next.get(host,0.0),time.monotonic()+5.0)
                elif 'Red' in tc:
                    self._scale[host]=5.0
                    self._next[host]=max(self._next.get(host,0.0),time.monotonic()+1.2)
                elif 'Yellow' in tc:
                    self._scale[host]=2.0
                elif 'Green' in tc:
                    self._scale[host]=max(1.0,self._scale.get(host,1.0)*0.85)
            elif status==200 and self._scale.get(host,1.0)>1.0:
                self._scale[host]=max(1.0,self._scale[host]*0.9)

class _HttpPool:
    """Thread-safe HTTPS Keep-Alive pool with resilient gzip/deflate decoding and identity fallback."""
    IDLE_TTL=45.0
    MAX_PER_HOST=6
    def __init__(self):
        self._lock=threading.Lock()
        self._idle=collections.defaultdict(collections.deque)
        self._ctx=ssl.create_default_context()
        self._limiter=_HostLimiter()
    def _pop(self,host):
        now=time.monotonic()
        with self._lock:
            q=self._idle.get(host)
            while q:
                conn,ts=q.pop()
                if now-ts<=self.IDLE_TTL:
                    return conn
                try:conn.close()
                except Exception:pass
        return hc.HTTPSConnection(host,443,timeout=25,context=self._ctx)
    def _push(self,host,conn):
        with self._lock:
            q=self._idle[host]
            if len(q)<self.MAX_PER_HOST:
                q.append((conn,time.monotonic()))
                return
        try:conn.close()
        except Exception:pass
    def close(self):
        with self._lock:
            items=list(self._idle.values())
            self._idle.clear()
        for q in items:
            while q:
                conn,_=q.pop()
                try:conn.close()
                except Exception:pass
    def request(self,endpoint,data=None,headers=None,allow_304=False,stop=None,timeout=25):
        require(allowed_endpoint(endpoint),'非允许的数据源')
        parsed=url.urlsplit(endpoint)
        host=parsed.hostname or ''
        require(parsed.scheme=='https' and host in ALLOWED_HOSTS and parsed.port in (None,443),'非允许的数据源地址')
        target=parsed.path+(('?'+parsed.query) if parsed.query else '')
        is_bulk=endpoint in (f64.HGNC,f64.MGI)
        cap=33554432 if is_bulk else 8388608
        method='POST' if data is not None else 'GET'
        body=data.encode('utf-8') if isinstance(data,str) else data
        # Use identity by default for large static tables (HGNC/MGI) to avoid proxy encoding mangling;
        # cached via ETag/If-Modified-Since so repeat runs transfer 0 bytes anyway.
        force_identity=is_bulk
        if headers and any(k.lower()=='accept-encoding' and v.lower()=='identity' for k,v in headers.items()):
            force_identity=True
        for attempt in range(2):
            req_headers={
                'User-Agent':USER_AGENT,
                'Accept-Encoding':'identity' if force_identity else 'gzip, deflate',
                'Connection':'keep-alive',
            }
            if body is not None:
                req_headers['Content-Length']=str(len(body))
            if headers:
                for k,v in headers.items():
                    if k.lower()=='accept-encoding' and force_identity:
                        req_headers['Accept-Encoding']='identity'
                    else:
                        req_headers[k]=v
            self._limiter.acquire(host,stop=stop)
            conn=self._pop(host)
            conn.timeout=timeout
            reused=conn.sock is not None
            try:
                conn.request(method,target,body=body,headers=req_headers)
                r=conn.getresponse()
                status=r.status
                rh=r.headers
                if 300<=status<400 and not (allow_304 and status==304):
                    try:r.read()
                    except Exception:pass
                    try:conn.close()
                    except Exception:pass
                    raise ValueError('官方地址重定向，已停止')
                if allow_304 and status==304:
                    try:r.read()
                    except Exception:pass
                    self._limiter.feedback(host,rh,status)
                    if (rh.get('Connection') or '').lower()=='close':
                        try:conn.close()
                        except Exception:pass
                    else:
                        self._push(host,conn)
                    return '',rh,0,304
                if status!=200:
                    try:r.read(65536)
                    except Exception:pass
                    self._limiter.feedback(host,rh,status)
                    try:conn.close()
                    except Exception:pass
                    raise errors.HTTPError(endpoint,status,r.reason,rh,None)
                raw=r.read(cap+1)
                size=rh.get('Content-Length')
                require(len(raw)<=cap and (not size or int(size)==len(raw)),'响应不完整或超过下载限制')
                self._limiter.feedback(host,rh,status)
                if (rh.get('Connection') or '').lower()=='close':
                    try:conn.close()
                    except Exception:pass
                else:
                    self._push(host,conn)
                enc_list=rh.get_all('Content-Encoding') or []
                try:
                    decoded=_decompress_capped(raw,enc_list,cap)
                    text=decoded.decode('utf-8-sig')
                except (UnicodeDecodeError,zlib.error,ValueError) as dec_err:
                    # If a proxy/CDN mangled compressed bytes or returned unsupported encoding, retry once uncompressed.
                    if not force_identity and attempt==0:
                        force_identity=True
                        continue
                    if isinstance(dec_err,UnicodeDecodeError):
                        raise ValueError('响应编码异常（'+host+'），已尝试关闭压缩重试')
                    if isinstance(dec_err,zlib.error):
                        raise ValueError('响应解压失败（'+host+'），已尝试关闭压缩重试')
                    raise
                if allow_304:
                    return text,rh,len(raw),200
                return text,rh,len(raw)
            except (hc.RemoteDisconnected,hc.BadStatusLine,BrokenPipeError,ConnectionResetError,ConnectionAbortedError):
                try:conn.close()
                except Exception:pass
                if reused and attempt==0:
                    continue
                raise
            except (errors.HTTPError,ValueError,InterruptedError):
                raise
            except Exception:
                try:conn.close()
                except Exception:pass
                raise

_pool=_HttpPool()

class Fixed(http.HTTPRedirectHandler):
    def redirect_request(self,*args):raise ValueError('官方地址重定向，已停止')

def fetch(endpoint,data=None,headers=None,allow_304=False,stop=None,timeout=25):
    return _pool.request(endpoint,data=data,headers=headers,allow_304=allow_304,stop=stop,timeout=timeout)

def page(g,pos,probe=False):
    name,tax=SOURCES[g]
    if g=='compound':
        status,_,n=fetch(CHEM+'status.json')
        status=json.loads(status)
        rev=str(status['chembl_db_version']).split('_')[-1]
        require(status['status']=='UP' and re.fullmatch('[0-9]{1,4}',rev),'ChEMBL 版本未确认')
        if probe:return rev,[],None,0,n
        pos=int(pos or 0)
        raw,_,m=fetch(CHEM+'molecule.json?max_phase=4&limit=500&offset='+str(pos)+'&only=molecule_chembl_id,pref_name')
        doc=json.loads(raw);meta=doc['page_meta']
        require(int(meta['offset'])==pos and doc['molecules'],'ChEMBL 分页不一致')
        rows=[]
        for item in doc['molecules']:
            k=item.get('molecule_chembl_id') or ''
            rows.append((dict(key=k,chembl=k,name=item.get('pref_name') or ''),'',''))
        return rev,rows,pos+len(rows) if meta['next'] else None,int(meta['total_count']),n+m
    endpoint=UNI+'query=proteome%3A'+name.split()[-1]+'&format=tsv&fields=accession,id,reviewed,protein_name,gene_primary,organism_id,xref_pdb&size='+('1' if probe else '500')
    if pos:endpoint+='&cursor='+url.quote(pos,safe='')
    raw,h,n=fetch(endpoint)
    rev=h.get('X-UniProt-Release','')
    require(re.fullmatch('[0-9]{4}_[0-9]{2}',rev),'UniProt 未返回有效发布版本')
    total=int(h.get('X-Total-Results','0'))
    rd=csv.reader(io.StringIO(raw),delimiter='\t',quoting=csv.QUOTE_NONE)
    require(next(rd,[])==['Entry','Entry Name','Reviewed','Protein names','Gene Names (primary)','Organism (ID)','PDB'],'UniProt 表头变化，暂停导入')
    data=[]
    for line in rd:
        require(len(line)==7,'UniProt 行格式异常')
        k,alias,status,protein,gene,species,pdb=line
        data.append((dict(key=k,uniprot=k,aliases=alias,name=protein,gene=gene,pdb=pdb),species,status))
    require(data and total>0,'UniProt 未提供记录或总数')
    if probe:return rev,[],None,total,n
    m=re.search(r'<([^>]+)>;\s*rel="next"',h.get('Link',''))
    nxt=url.parse_qs(url.urlsplit(m[1]).query).get('cursor',[None])[0] if m else None
    require(not nxt or (len(nxt)<4000 and nxt!=pos),'游标无效')
    return rev,data,nxt,total,n

def grade(g,d,tax='',status='',remote=False):
    k=d['key']
    if not all(isinstance(v,str) and len(v)<=8192 and not re.search(r'[\x00-\x1f]',v) for v in d.values()):return 'D','字段类型、长度或控制符异常'
    if not re.fullmatch('[A-Z0-9][A-Z0-9_.:-]{0,63}',k):return 'D','编号格式错误'
    if g=='compound':
        if d.get('cas') and not cas_ok(d['cas']):return 'D','CAS 校验位或格式错误'
        if d.get('cid') and not re.fullmatch('[1-9][0-9]{0,14}',d['cid']):return 'D','CID 格式错误'
        if d.get('chembl') and not re.fullmatch('CHEMBL[0-9]+',d['chembl']):return 'D','ChEMBL 编号格式错误'
        if k.startswith('CHEMBL') and k!=d.get('chembl'):return 'C','主键与 ChEMBL 编号不符'
        if not any(d.get(f) for f in ('chembl','cid','cas')):return 'C','缺少外部标识'
        missing=[f for f in ('cas','cid') if not d.get(f)]
    else:
        if remote and tax!=SOURCES[g][1]:return 'D','物种不一致'
        if not ACC.fullmatch(k) or k!=d.get('uniprot'):return 'D','UniProt 编号无效或不匹配'
        if remote and status not in ('reviewed','unreviewed'):return 'C','审阅状态未知'
        if any(not re.fullmatch(r'(?:[0-9][A-Z0-9]{3}|PDB_[A-Z0-9]{8})',v) for v in d.get('pdb','').strip(';').split(';') if v):return 'C','PDB 交叉引用格式待核对'
        missing=[] if d.get('gene') else ['gene']
    if not d.get('name','').strip():return 'C','名称缺失'
    return ('B','待补充 '+', '.join(missing)) if missing else ('A','基础字段通过')
def stats():
    return dict(done=0,total=0,A=0,B=0,C=0,D=0,new=0,changed=0,reviewed=0,unreviewed=0,cas=0,cid=0,gene=0,pdb=0,rev='',unique=None)
def change(c,j,g,k,rank,why,old,new,decision=''):
    c.execute('insert into changes(j,g,k,level,reason,prior,proposal,decision,actor,at) values(?,?,?,?,?,?,?,?,?,?)',
              (j['id'],g,k,rank,why,dump(old),dump(new),decision,'',stamp()))
def process(c,cat,j,g,rows):
    s=j['stats'][g];local=j['mode']=='audit'
    for data,tax,review in rows:
        k=data['key']
        if local:
            old=data;candidate=data
            rank,why=grade(g,data)
            if rank!='D' and (not data.get('source') or not data.get('rev')):rank,why='C','缺少来源或版本'
            if rank!='D' and g=='compound':
                for col in ('chembl','cas','cid'):
                    if data[col] and cat.execute("select 1 from items where "+col+"!='' and "+col+"=? and key!=? limit 1",(data[col],k)).fetchone():
                        rank,why='C','外部编号重复 '+col;break
            if rank in ('C','D'):change(c,j,g,k,rank,why,old,None,'仅检查')
        else:
            rank,why=grade(g,data,tax,review,True)
            prior=cat.execute('select * from items where grp=? and key=?',(g,k)).fetchone()
            old=dict(zip(('grp',*FIELDS,'source','rev'),prior)) if prior else {}
            candidate={i:old.get(i,'') for i in FIELDS}
            diff=[]
            for field,value in data.items():
                if not value:continue
                if candidate[field] and candidate[field]!=value:
                    if field=='pdb' and set(candidate[field].strip(';').split(';'))==set(value.strip(';').split(';')):continue
                    diff.append(field)
                candidate[field]=value
            decision=''
            if rank not in ('C','D'):
                if c.execute('select 1 from seen where g=? and k=? and j=?',(g,k,j['id'])).fetchone():
                    raise ValueError('同批出现重复编号，请重新检查官方分页')
                if g!='compound' and c.execute("select 1 from seen where g=? and k=? and j=?",('mouse' if g=='human' else 'human',k,j['id'])).fetchone():
                    raise ValueError('两个物种出现相同主编号，已阻止本批入库')
                if review:s[review]+=1
                c.execute('insert or replace into seen values(?,?,?,?,?)',(g,k,review,s['rev'],j['id']))
                merged=f64.merge(g,old,data,candidate,diff)
                if merged:s['merged']=s.get('merged',0)+1
                rank,why=grade(g,candidate,tax,review,True)
                if merged and not diff and rank in ('A','B'):why='同一编号，名称合并为别名，保留本地主名称'
                if not old and j['mode']=='fill':decision='未收录'
                if old and old['source']!=SOURCES[g][0] and any(candidate[f]!=old[f] for f in FIELDS):
                    rank,why,decision='C','来源不同，请核对本地数据','仅检查'
                elif diff:rank,why='C','已有值不同 '+', '.join(diff)
                col='chembl' if g=='compound' else 'uniprot'
                if cat.execute("select 1 from items where "+col+"!='' and "+col+"=? and (grp!=? or key!=?) limit 1",(k,g,k)).fetchone():
                    rank,why,decision='C','编号已绑定到另一条目','仅检查'
            else:decision='仅检查'
            if rank in ('C','D') or (decision!='未收录' and (not old or any(candidate[f]!=old[f] for f in FIELDS))):
                if rank in ('A','B'):s['changed' if old else 'new']+=1
                change(c,j,g,k,rank,why,old,candidate,decision)
        s[rank]+=1;s['done']+=1
        for f in ('cas','cid','gene','pdb'):
            if candidate.get(f):s[f]+=1

def begin(c,mode,groups,actor,scheduled=False):
    require(mode in MODES and groups,'请选择来源')
    prev=last(c)
    require(not prev or prev['state'] in ('完成','结束','已入库'),'请先处理或结束当前任务')
    uid=c.execute("insert into jobs(doc) values('{}')").lastrowid
    j=dict(id=uid,mode=mode,groups=groups,actor=actor,scheduled=scheduled,started=stamp(),index=0,pos=None,
        elapsed=0,bytes=0,stats={g:stats() for g in groups},state='排队中',message='',retry=0,backup='',applied=0)
    save(c,j)
    return j

class Center:
    def __init__(self,db):
        self.db=db
        self.path=db.root/'database/updates062.sqlite3'
        self.stopflag=threading.Event();self.event=threading.Event()
        self.thread=threading.Thread(target=self.loop,name='DrugLab updates',daemon=True)
        with closing(self.connect()) as c:
            c.execute('pragma journal_mode=WAL')
            c.executescript(SCHEMA)
            j=last(c)
            if j.get('state')=='入库中':
                j.update(state='结束',message='上次写入被中断，请核对批次和备份后重新检查');save(c,j);c.commit()
    def connect(self):
        c=sqlite3.connect(self.path,timeout=5)
        c.execute('pragma trusted_schema=OFF')
        return c
    def stop(self):
        self.stopflag.set();self.event.set();self.thread.join()
        _pool.close()
    def gate(self,writing=True):
        db=self.db
        sched=db.scheduler
        sample=sched.sample
        if not writing:
            # Lightweight network downloads only need disk, free RAM and non-saturated CPU.
            # Keep WSL, GPU, prediction and V9 checks strict for database writes and compute jobs.
            reasons=[]
            if not sample:
                reasons.append('等待首次采样')
            else:
                for key,name,limit in (('free','可用内存',4),('disk','数据盘可用空间',5)):
                    val=sample.get(key)
                    if val is None or not isinstance(val,(int,float)) or val!=val:
                        reasons.append(name+' 读数不可用')
                    elif val<limit:
                        reasons.append(name+'不足 '+str(limit)+' GiB')
                cpu=sample.get('cpu')
                if isinstance(cpu,(int,float)) and cpu==cpu and cpu>=90:
                    reasons.append('CPU 占用达到 90%')
            if sched.problem or time.monotonic()-sched.last>60:reasons.append('等待资源监测')
            return ' · '.join(reasons)
        reasons=resources55.reasons(sample)
        if sched.problem or time.monotonic()-sched.last>60:reasons.append('等待资源监测')
        with closing(accounts.conn(db)) as c:
            if queue55.running(c):reasons.append('预测正在运行')
            import v9link
            if v9link.busy(c):reasons.append('V9 正在计算、交接或核对回执')
        return ' · '.join(reasons)
    def loop(self):
        while not self.stopflag.is_set():
            self.event.clear()
            try:delay=self.tick()
            except Exception as exc:
                print('数据更新调度出现异常，30 秒后重试',type(exc).__name__)
                delay=30
            self.event.wait(delay)
    def tick(self):
        with closing(self.connect()) as c:
            j=last(c);raw_conf=get(c,'cfg',DEFAULT)
            conf=_norm_cfg(raw_conf)
            if 'autoFillCommit' not in (raw_conf if isinstance(raw_conf,dict) else {}):
                with c:setval(c,'cfg',conf)
            if not j or j['state'] in ('完成','已入库','结束'):
                if not conf['auto']:return 30
                due=get(c,'due',{})
                for mode in ('check','audit','sync','fill'):
                    if due.get(mode,0)<=time.time():
                        with c:
                            c.execute('begin immediate')
                            if mode=='fill' and conf.get('web64',True):
                                f64.begin_gaps(selfmod,c,self.db,conf['groups'],'自动补齐',True)
                            else:begin(c,mode,conf['groups'],'计划任务',True)
                        return 0
                return 30
            if j['state'] not in ('排队中','进行中','等待资源','等待入库','等待重试'):return 15
            if j['state']=='等待重试' and time.time()<j.get('after',0):return 5
            t=time.monotonic()
            try:
                writing=j['state']=='等待入库'
                light_dl=(not writing) and j['mode'] in ('fill','sync')
                hold=self.gate(writing=not light_dl) if j['mode']!='check' else ''
                if hold:
                    with c:
                        c.execute('begin immediate')
                        if last(c)==j and j.get('message')!=hold:
                            j.update(state='等待入库' if writing else '等待资源',message=hold);save(c,j)
                    return 20
                if writing:
                    with c:
                        c.execute('begin immediate')
                        if last(c)!=j:return 0
                        j['state']='入库中';save(c,j)
                    self.apply(c,j)
                    return 0
                g=j['groups'][j['index']];s=j['stats'][g];mode=j['mode']
                is_chem=f64.chem_job(j,g)
                is_prot=bool(j.get('gap64')) and not is_chem
                with closing(self.db.connect()) as cat:
                    mark=fingerprint(cat)
                    require(mark==j.get('mark',mark),'目录已更新，请结束此任务后重新检查')
                    j['mark']=mark
                    if is_chem:
                        self.index64=None
                        packets,nxt,used_bytes,chem_state=comp.download_batch(cat,j,stop=self.stopflag)
                        if self.stopflag.is_set():return 0
                        j['bytes']+=used_bytes
                    elif is_prot:
                        rows,nxt=f64.protein_download(selfmod,self,cat,j,g)
                    elif mode=='audit':
                        if not s['total']:s['total']=cat.execute('select count(*) from items where grp=?',(g,)).fetchone()[0]
                        data=cat.execute('select * from items where grp=? and key>? order by key limit 4000',(g,j['pos'] or '')).fetchall()
                        rows=[(dict(zip(('grp',*FIELDS,'source','rev'),r)),'','') for r in data]
                        nxt=data[-1][1] if len(data)==4000 else None
                    else:
                        rev,rows,nxt,total,n=page(g,j['pos'],mode=='check')
                        require(not s['rev'] or rev==s['rev'],'官方版本在下载期间变化，请重新开始')
                        if mode!='check':
                            require(not s['total'] or s['total']==total,'官方分页总数变化，请重新开始')
                            require(s['done']+len(rows)<=total and (nxt is not None or s['done']+len(rows)==total),'分页总数未核齐，拒绝入库')
                        s.update(rev=rev,total=total)
                        j['bytes']+=n
                    with c:
                        c.execute('begin immediate')
                        current=last(c)
                        if current['id']!=j['id'] or current['state'] not in ('排队中','进行中','等待资源','等待重试'):return 0
                        if is_chem:
                            comp.stage_batch(c,cat,j,packets)
                            j['main69']=chem_state['main69']
                            j['retry69']=chem_state['retry69']
                            j['fallback_mode611']=bool(chem_state.get('fallback_mode611'))
                            j['fallback_via611']=bool(chem_state.get('fallback_via611'))
                            j['chembl_down_until']=float(chem_state.get('chembl_down_until',0) or 0)
                            s['deferred69']=len(chem_state['retry69'])
                            s['fallback611']=j['fallback_mode611']
                        elif is_prot:f64.protein_stage(selfmod,c,cat,j,g,rows)
                        else:process(c,cat,j,g,rows)
                        dt=time.monotonic()-t
                        j['elapsed']=j['elapsed']+dt
                        done_all=sum(x['done'] for x in j['stats'].values())
                        if j['elapsed']>0 and done_all:
                            j['rate68']=round(done_all/j['elapsed'],2)
                        j.update(pos=nxt,retry=0,state='进行中',message='')
                        if nxt is None:
                            if mode=='audit' and g!='compound':
                                s['unique']=cat.execute("select count(distinct gene) from items where grp=? and gene!=''",(g,)).fetchone()[0]
                                s['multi']=cat.execute("select count(*) from (select gene from items where grp=? and gene!='' group by gene having count(*)>1)",(g,)).fetchone()[0]
                            if mode=='audit' and g=='compound':
                                s['sameName']=cat.execute("select count(*) from (select upper(name) from items where grp=? group by upper(name) having count(*)>1)",(g,)).fetchone()[0]
                            if mode!='audit':
                                known=sorted({r[0] for r in cat.execute("select distinct rev from items where grp=? and source=?",(g,SOURCES[g][0]))},key=version)
                                s['local']=known[-1] if known else ''
                                s['older']=bool(known and version(s['rev'])<version(known[-1]))
                                if mode!='check':require(not s['older'],'官方接口版本早于本地版本，已阻止降级')
                            j['index']+=1
                        if j['index']==len(j['groups']):
                            j.update(state='完成',ended=stamp())
                            self.index64=None
                            due=get(c,'due',{})
                            if not j.get('chem63'):due[mode]=time.time()+conf['every'][mode]*86400
                            if mode=='sync' and not conf.get('web64'):due['fill']=time.time()+conf['every']['fill']*86400
                            setval(c,'due',due)
                            if mode in ('sync','fill'):
                                has_ab=bool(c.execute("select 1 from changes where j=? and level in ('A','B') and decision='' limit 1",(j['id'],)).fetchone())
                                has_cd=bool(c.execute("select 1 from changes where j=? and (level in ('C','D') or decision='待补查') limit 1",(j['id'],)).fetchone())
                                if (j.get('chem63') and s['C']) or c.execute("select 1 from changes where j=? and decision='' limit 1",(j['id'],)).fetchone():
                                    j['state']='待审核'
                                    if mode=='fill' and conf.get('autoFillCommit',True) and has_ab and not f64.legacy(c,j):
                                        j.update(state='等待入库',approver='自动补齐（仅 A/B）',autoFillCommit613=True,
                                                 message='正在自动备份并入库 A/B 待补充项（待复核与有争议项将跳过）')
                                    elif not f64.specially(j) and conf['commit'] and any(x['changed']+x['new'] for x in j['stats'].values()):
                                        j.update(state='等待入库',approver='自动审核')
                                elif has_cd:
                                    j.update(state='待审核',message='存在待复核/有争议或待补查项，请人工核对')
                        save(c,j)
                return .05 if (mode=='audit' or is_chem or is_prot) else .25
            except InterruptedError:
                return 0
            except Exception as ex:
                with c:
                    c.execute('begin immediate')
                    item=last(c)
                    if item.get('id')!=j.get('id') or item['state'] not in ('排队中','进行中','等待资源','等待入库','入库中','等待重试'):return 0
                    net=isinstance(ex,(errors.URLError,TimeoutError,ConnectionError,hc.HTTPException))
                    why=('官方服务 HTTP '+str(ex.code)) if isinstance(ex,errors.HTTPError) else ('网络或证书错误（'+type(ex).__name__+' · '+str(ex)[:60]+'），请检查台式机网络') if net else str(ex)[:125] if type(ex)==ValueError else '来源格式、文件或数据库异常 · '+type(ex).__name__
                    if isinstance(ex,TimeoutError) or isinstance(getattr(ex,'reason',None),TimeoutError):
                        why='官方请求超时，保留上一个已完成批次'
                    cur_g=j['groups'][min(j['index'],len(j['groups'])-1)]
                    if f64.chem_job(j,cur_g) and 'keys63' in j:
                        pos=j.get('main69',j['stats']['compound']['done'])
                        if pos<len(j['keys63']):
                            why='核对 '+j['keys63'][pos]+' 所在批次时发生错误 · '+why
                    elif j.get('gap64') and cur_g in ('human','mouse'):
                        why=('HGNC/' if cur_g=='human' else 'MGI/')+'UniProt · '+why
                    if item['state']=='入库中':item.update(state='待审核',message=why)
                    elif net and item['retry']<3:
                        item['retry']+=1
                        ra=int(ex.headers.get('Retry-After',0)) if isinstance(ex,errors.HTTPError) and ex.headers and str(ex.headers.get('Retry-After','')).isdigit() else 0
                        item.update(state='等待重试',after=time.time()+min(900,max(15*item['retry'],ra)),message=why)
                    elif item.get('gap64') and item['index']+1<len(item['groups']):
                        # Isolate single-library network failure so remaining libraries (e.g. compounds) still complete!
                        skipped_g=item['groups'][item['index']]
                        item['stats'][skipped_g]['skipped617']=why
                        item['index']+=1;item['pos']=None;item['retry']=0
                        item.update(state='进行中',message='已跳过 '+skipped_g+'（'+why+'），继续处理后续库')
                    else:item.update(state='失败',message=why)
                    save(c,item)
                return 5
    def apply(self,c,j):
        db=self.db
        require(db.write_lock.acquire(timeout=3),'目录忙，请稍后再试')
        try:
            with closing(db.connect()) as cat:
                require(fingerprint(cat)==j['mark'],'目录已改变，请重新检查')
                require(not self.gate(),'资源变化，请稍后重试')
                # Scope the local admin's update authorization to this backup only.
                private=copy.copy(db);private.until=time.monotonic()+180
                for g in j['groups']:
                    if j['stats'][g]['rev'] and not (g=='compound' and j.get('fallback_via611')) and (not j.get('gap64') or c.execute("select 1 from changes where j=? and g=? and level in ('A','B') and decision='' limit 1",(j['id'],g)).fetchone()):
                        require(page(g,None,True)[0]==j['stats'][g]['rev'],'官方版本已变更，请重新同步')
                require(not self.gate(),'资源状态变化，请稍后再试')
                j['backup']=private.backup(cat)
                j.setdefault('backups',[]).append(j['backup'])
                with c:save(c,j)
                with cat:
                    cat.execute('BEGIN IMMEDIATE')
                    require(fingerprint(cat)==j['mark'],'目录已改变，请重新检查')
                    cat.execute('create table if not exists trace62(batch integer,g text,k text,st text,fields text,primary key(batch,g,k))')
                    for g in j['groups']:
                        cards={}
                        private.check()
                        rows=[];traces=[];added=0
                        for k,prior,proposal,decision,at in c.execute("""select k,prior,proposal,decision,at from changes
                          where j=? and g=? and ((level in ('A','B') and decision='') or decision='采用')""",(j['id'],g)):
                            old=json.loads(prior);new=json.loads(proposal)
                            if f64.chem_job(j,g):cards[k]=comp.verify(cat,old,new,k)
                            evidence=f64.verify_protein(cat,g,k,old,new,j) if j.get('gap64') and g!='compound' else None
                            require(grade(g,{f:new[f] for f in FIELDS})[0] in ('A','B') and new['key']==k,'候选复检未通过')
                            require(f64.chem_job(j,g) or not old or all(new[f]==old[f] for f in ('chembl','uniprot','cid','cas')),'保护现有外部编号')
                            rows.append(tuple(new[f] for f in FIELDS))
                            if not old:added+=1
                            traces.append((k,at,dump(evidence or [f for f in FIELDS if new[f] and new[f]!=old.get(f)])))
                        if not rows:continue
                        meta=dict(new=added,updated=len(rows)-added)
                        source=SOURCES[g][0];rev=j['stats'][g]['rev']
                        db.apply(cat,g,source,rev,meta,rows,hashlib.sha256(dump(rows).encode()).hexdigest())
                        bid=cat.execute('select max(rowid) from batches').fetchone()[0]
                        cat.execute('delete from trace62 where batch>=?',(bid,))
                        cat.executemany('insert into trace62 values(?,?,?,?,?)',((bid,g,k,at,fields) for k,at,fields in traces))
                        if cards:comp.store(cat,bid,cards)
                        j['applied']+=len(rows)
                    private.check()
                    require(j['applied']>0,'没有可入库的审核记录')
                    require(cat.execute('pragma quick_check').fetchone()==('ok',),'目录完整性检查失败')
                db.pending.clear()
                with c:
                    c.execute("""update changes set decision=case when decision='采用' or actor!='' then '人工通过' else '自动通过' end
                                where j=? and ((level in ('A','B') and decision='') or decision='采用')""",(j['id'],))
                    needs=c.execute("select 1 from changes where j=? and level='C' and decision='' limit 1",(j['id'],)).fetchone()
                    skipped_cd=c.execute("select count(*) from changes where j=? and (level in ('C','D') or decision='待补查')",(j['id'],)).fetchone()[0]
                    if j.get('autoFillCommit613'):
                        msg613=('已自动补齐 '+str(j['applied'])+' 条 A/B 待补充数据'+(('；另有 '+str(skipped_cd)+' 条待复核/有争议或待补查项已跳过，可在报告中人工处理') if skipped_cd else ''))
                        j.update(state='已入库',ended=stamp(),mark=fingerprint(cat),message=msg613)
                    else:
                        needs=needs and not j.get('gap64')
                        j.update(state='待审核' if needs else '已入库',ended=stamp(),mark=fingerprint(cat),message='其余冲突请核对，或结束本批保留原值' if needs else '已保存审核记录与备份')
                    save(c,j)
        finally:db.write_lock.release()

    def _manual_add(self,d,user):
        import io, csv
        from catalog import inspect_batch
        g=d.get('group')
        require(g in GROUPS,'目标库无效')
        name=str(d.get('name') or '').strip()
        require(name and len(name)<=180,'请填写有效名称（≤ 180 字符）')
        key=str(d.get('key') or '').strip().upper()
        cas=str(d.get('cas') or '').strip()
        cid=str(d.get('cid') or '').strip()
        chembl=str(d.get('chembl') or '').strip().upper()
        gene=str(d.get('gene') or '').strip()
        pdb=str(d.get('pdb') or '').strip().upper()
        aliases=str(d.get('aliases') or '').strip().replace('；','|').replace(';','|')
        source=str(d.get('source') or '人工手动添加').strip()[:100] or '人工手动添加'
        rev='manual-'+stamp()[:10]
        buf=io.StringIO()
        w=csv.writer(buf)
        if g=='compound':
            w.writerow(['key','name','cas','cid','chembl','aliases'])
            w.writerow([key,name,cas,cid,chembl,aliases])
        else:
            tax='9606' if g=='human' else '10090'
            uniprot=key
            require(uniprot,'蛋白条目请填写 UniProt 编号')
            w.writerow(['key','name','gene','uniprot','pdb','aliases','tax'])
            w.writerow([uniprot,name,gene,uniprot,pdb,aliases,tax])
        csv_text=buf.getvalue()
        db=self.db
        require(db.write_lock.acquire(timeout=3),'目录忙，请稍后再试')
        try:
            with closing(db.connect()) as cat:
                res,changes=inspect_batch(cat,g,csv_text)
                if res['invalid'] or res['conflict']:
                    err=res['issues'][0][1] if res['issues'] else '格式或编号冲突'
                    raise ValueError('校验未通过：'+err)
                require(changes,'该条目与库中记录完全一致，无需重复写入')
                private=copy.copy(db);private.until=time.monotonic()+60
                backup_id=private.backup(cat)
                with cat:
                    cat.execute('BEGIN IMMEDIATE')
                    cat.execute('create table if not exists trace62(batch integer,g text,k text,st text,fields text,primary key(batch,g,k))')
                    db.apply(cat,g,source,rev,dict(new=res['new'],updated=res['updated']),changes,hashlib.sha256(csv_text.encode('utf-8')).hexdigest())
                    bid=cat.execute('select max(rowid) from batches').fetchone()[0]
                    now=stamp()
                    for row in changes:
                        cat.execute('insert or replace into trace62 values(?,?,?,?,?)',(bid,g,row[0],now,dump([f for f in FIELDS if row[FIELDS.index(f)]])))
                    require(cat.execute('pragma quick_check').fetchone()==('ok',),'目录完整性检查失败')
                db.pending.clear()
                return dict(ok=True,key=changes[0][0],added=res['new'],updated=res['updated'],backup=backup_id)
        finally:
            db.write_lock.release()

    def api(self,op,d,user,admin):
        with closing(self.connect()) as c,c:
            if op=='cards':return comp.search(self.db,d)
            if op=='gaps':return f64.summary(self.db)
            if op not in ('status','trace'):
                require(admin,'仅限台式机本机管理员操作')
                c.execute('begin immediate')
            j=last(c);cfg=get(c,'cfg',DEFAULT)
            if op=='status':
                cfg=_norm_cfg(cfg)
                n=d.get('id',0);offset=d.get('offset',0);level=d.get('level','')
                require(type(n)==int and n>=0 and type(offset)==int and 0<=offset<=10000000 and level in ('','A','B','C','D','ready'),'筛选无效')
                group=d.get('group','');key=d.get('query','')
                require(group in ('',*GROUPS) and type(key)==str and len(key)<=64,'库或编号筛选无效')
                key=key.strip().upper()
                item=last(c,n)
                history=[json.loads(r[0]) for r in c.execute('select doc from jobs order by id desc limit 30')]
                rows=[];more=False;matches=0
                if item:
                    filt="""j=? and (?='' or level=? or (?='ready' and ((level in ('A','B') and decision='') or decision='采用')))
                      and (?='' or g=?) and (?='' or instr(k,?)>0)"""
                    params=(item['id'],level,level,level,group,group,key,key)
                    matches=c.execute('select count(*) from changes where '+filt,params).fetchone()[0]
                    if f64.specially(item) and item['state'] in ('完成','已入库','待审核','结束','失败','已暂停'):
                        item['reasons64']=c.execute("""select g,level,reason,count(*) from changes where j=? and level in ('B','C','D')
                             group by g,level,reason order by count(*) desc,g,reason limit 20""",(item['id'],)).fetchall()
                    for rid,g,k,rank,why,prior,proposal,decision,who,when in c.execute(
                        'select id,g,k,level,reason,prior,proposal,decision,actor,at from changes where '+filt+
                        ' order by id limit 21 offset ?',(*params,offset)):
                        old=json.loads(prior);new=json.loads(proposal) or {}
                        diff=[[f,old.get(f,''),new[f]] for f in FIELDS if f in new and new[f]!=old.get(f)]
                        rows.append(dict(id=rid,group=g,key=k,level=rank,reason=why,decision=decision,actor=who,at=when,diff=diff,meta=new.get('_meta'),protein=new.get('_protein64'),merge64=f64.may_merge(g,old,new,why,decision)))
                    more=len(rows)>20
                for record in [j,item,*history]:
                    record.pop('keys63',None);record.pop('protein64',None);record.pop('retry69',None)
                if item and item.get('state')=='待审核':
                    item['legacy64']=f64.legacy(c,item)
                    item['pending64']=f64.pending(c,item)
                return dict(admin=admin,config=cfg,current=j,report=item,history=history,rows=rows[:20],more=more,matches64=matches)
            if op=='trace':
                g=d.get('group');k=d.get('key')
                require(g in GROUPS and type(k)==str and len(k)<=64,'编号格式错误')
                k=k.strip().upper()
                with closing(self.db.connect()) as cat:
                    row=cat.execute('select * from items where grp=? and key=?',(g,k)).fetchone()
                    require(row,'本库未找到编号')
                    review=c.execute('select review,rev,j from seen where g=? and k=?',(g,k)).fetchone()
                    if review and not review[0]:review=None
                    origin={};detail={}
                    if cat.execute("select name from sqlite_master where name='trace62'").fetchone():
                        for bid,at,fields,src,rev in cat.execute('select b.rowid,t.st,t.fields,b.source,b.rev from versions v join batches b on b.rowid=v.batch left join trace62 t on t.batch=v.batch and t.g=v.grp and t.k=v.key where v.key=? and v.grp=? order by v.batch desc',(k,g)):
                            if not fields:
                                for field in FIELDS:origin.setdefault(field,[src,rev,'手动批次，仅行级来源'])
                                break
                            has63=g=='compound' and comp.has(cat) and cat.execute('select 1 from cards63 where batch=? and k=?',(bid,k)).fetchone()
                            desc=json.loads(fields)
                            if has63 and 'aliases' in desc and 'aliases' not in origin:
                                entry=json.loads(cat.execute('select doc from cards63 where batch=? and k=?',(bid,k)).fetchone()[0])
                                detail['compound']={field:entry[field] for field in ('zhId','zh','zhSource','zhRevision','zhAt','zhNote') if field in entry}
                            if isinstance(desc,dict) and 'gene' in desc and 'gene' not in origin:
                                m=desc['gene'];detail['gene']=m
                                origin['gene']=[m['source']+' '+m.get('registryId',''),rev,m['when']]
                            for field in desc:
                                origin.setdefault(field,(['PubChem · CAS 专项' if field=='cas' else 'PubChem · CID' if field=='cid' else '本地及公开来源别名','按获取时间',at] if has63 else [src,rev,at]))
                        initial=cat.execute('select prior from versions where grp=? and key=? order by batch limit 1',(g,k)).fetchone()
                        if initial and initial[0]:
                            original=json.loads(initial[0])
                            for field in FIELDS:origin.setdefault(field,[original[-2],original[-1],'初始记录，仅行级来源'])
                    # Manual imports supersede earlier field traces.
                    latest=cat.execute('select max(batch) from versions where grp=? and key=?',(g,k)).fetchone()[0]
                    if latest and origin and not cat.execute('select 1 from trace62 where batch=? and g=? and k=?',(latest,g,k)).fetchone():origin={}
                    return dict(key=k,review=review,detail=detail if origin else {},fields=[[f,v,*origin.get(f,[row[-2],row[-1],'仅行级来源，旧字段未单独追溯'])] for f,v in zip(FIELDS,row[1:]) if v])
            if op=='gapstart':
                scope=d.get('scope')
                require(d.get('confirm') is True and scope in ('all','compound','protein','human','mouse'),'请选择补缺范围并确认')
                groups=[g for g in cfg['groups'] if scope=='all' or g==scope or (scope=='protein' and g!='compound')]
                f64.begin_gaps(selfmod,c,self.db,groups,user)
            elif op=='reconcile':
                require(d.get('confirm') is True and j.get('id')==d.get('id'),'请核对当前任务')
                f64.reconcile(selfmod,c,self.db,j,user)
            elif op=='enrich':
                comp.start(c,self.db,user,d)
            elif op=='retain':
                require(f64.specially(j) and j['id']==d.get('id') and j['state']=='待审核','请核对当前批次')
                require(c.execute("update changes set decision='已核对保留',actor=? where j=? and id=? and level='C' and decision='仅检查'",(user,j['id'],d.get('row'))).rowcount,'当前记录无法操作')
            elif op=='annotate':
                comp.prepare(c,j,d,user)
            elif op=='manual_add':
                return self._manual_add(d,user)
            elif op=='config':
                x=d.get('config')
                require(isinstance(x,dict) and type(x.get('auto'))==type(x.get('commit'))==bool,'设置错误')
                groups=x.get('groups');days=x.get('every')
                require(type(groups)==list and groups and all(g in GROUPS for g in groups) and len(groups)==len(set(groups)),'请选择有效来源')
                require(type(days)==dict and set(days)==set(MODES) and all(type(n)==int and 1<=n<=365 for n in days.values()),'频率范围为 1 至 365 天')
                require(not x['commit'] or d.get('confirm') is True,'请确认自动入库授权')
                require(not j or j['state'] in ('完成','已入库','结束'),'请先结束当前任务再修改设置')
                web=x.get('web64',True)
                auto_fill=x.get('autoFillCommit',True)
                require(type(web)==bool and type(auto_fill)==bool,'设置参数类型错误')
                setval(c,'cfg',dict(auto=x['auto'],groups=groups,commit=x['commit'],every=days,web64=web,autoFillCommit=auto_fill))
                setval(c,'due',{k:time.time()+86400*n for k,n in days.items()})
            elif op=='start':
                mode=d.get('mode')
                require(mode in MODES,'任务无效')
                begin(c,mode,list(GROUPS) if mode=='audit' else cfg['groups'],user)
            else:
                require(j and j['id']==d.get('id'),'任务已切换，请刷新')
                state=j['state']
                if op=='end':
                    require(state not in ('入库中','完成','已入库','结束'),'当前不支持结束')
                    j.update(state='结束',ended=stamp(),message='保留报告，停止处理剩余候选')
                    if not j.get('chem63'):
                        due=get(c,'due',{});due[j['mode']]=time.time()+86400*cfg['every'][j['mode']];setval(c,'due',due)
                elif op=='partial':
                    used=sum(s['done'] for s in j['stats'].values())
                    total=sum(s['total'] for s in j['stats'].values())
                    require(f64.specially(j) and state in ('失败','已暂停') and d.get('confirm') is True and 0<used<total,'只能收取已暂停或失败的未完成补全任务')
                    j.update(state='待审核' if f64.pending(c,j) else '完成',partial64=True,ended=stamp(),
                             message='本批仅审核已查询的 '+str(used)+' 条，剩余缺项下次可重新发起联网补全。')
                    if j.get('gap64'):
                        due=get(c,'due',{});due['fill']=time.time()+86400*cfg['every']['fill'];setval(c,'due',due)
                elif op=='pause':
                    require(state in ('排队中','进行中','等待资源','等待重试','等待入库'),'当前不支持暂停')
                    j.update(state='已暂停',paused=state)
                elif op=='resume':
                    require(state in ('已暂停','失败'),'当前不支持继续')
                    j.update(state='等待入库' if j.pop('paused','')=='等待入库' else '排队中',retry=0,message='')
                elif op=='review':
                    require(not f64.specially(j) and state=='待审核' and d.get('choice') in ('保留','采用'),'审核状态无效')
                    r=c.execute("select g,proposal from changes where j=? and id=? and level='C' and decision!='仅检查'",(j['id'],d.get('row'))).fetchone()
                    require(r,'此记录须修正来源后重新检查')
                    if d['choice']=='采用':
                        old=c.execute('select prior,reason from changes where id=?',(d['row'],)).fetchone()
                        a=json.loads(old[0]);b=json.loads(r[1]);fields=[f for f in FIELDS if a.get(f)!=b.get(f)]
                        if old[1] in ('已有值不同 name','已有值不同 aliases'):
                            require(not f64.merge(r[0],a,b.copy(),b,fields),'该名称已可合并，请先复核旧版名称')
                    require(d['choice']=='保留' or grade(r[0],json.loads(r[1]))[0] in ('A','B'),'复检未通过')
                    c.execute('update changes set decision=?,actor=? where id=?',(d['choice'],user,d['row']))
                elif op=='apply':
                    require(state=='待审核' and d.get('confirm') is True,'请确认入库')
                    require(c.execute("select 1 from changes where j=? and ((level in ('A','B') and decision='') or decision='采用') limit 1",(j['id'],)).fetchone(),'暂无通过项')
                    require(not f64.legacy(c,j),'请先复核旧版名称，核对全批可写入条数后再入库')
                    j.update(state='等待入库',approver=user,message='')
                else:raise ValueError('未知更新操作')
                save(c,j)
            c.commit();self.event.set()
            return dict(ok=True)
