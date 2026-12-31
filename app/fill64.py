"""DrugLab 0.6.9 – byte-exact HGNC/MGI cache, identity fetch for bulk tables, batched Wikidata labels."""
import csv, io, json, os, re, hashlib, time, unicodedata
import urllib.parse as urlparse
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError, URLError
from catalog import FIELDS, require, stamp

HGNC='https://storage.googleapis.com/public-download-files/hgnc/tsv/tsv/hgnc_complete_set.txt'
MGI='https://www.informatics.jax.org/downloads/reports/MRK_SwissProt_TrEMBL.rpt'
WIKI='https://www.wikidata.org/wiki/Special:EntityData/'
WIKI_API='https://www.wikidata.org/w/api.php'
WIKI_SPARQL='https://query.wikidata.org/sparql'
WIKI_URL=re.compile(re.escape(WIKI)+r'Q[1-9][0-9]{0,12}\.json')
WIKI_ENTITY=re.compile(r'https?://www\.wikidata\.org/entity/(Q[1-9][0-9]{0,12})')
HAN=re.compile(r'[\u3400-\u9fff]')
GROUP_NAMES={'human':'HGNC','mouse':'MGI','compound':'ChEMBL'}
OFFICIAL={'human':'UniProt UP000005640','mouse':'UniProt UP000000589','compound':'ChEMBL'}
TAX={'human':9606,'mouse':10090}
QID=re.compile(r'Q[1-9][0-9]{0,12}')
CID_RE=re.compile(r'[1-9][0-9]{0,14}')
PEP=re.compile(r'(?:[OPQ][0-9][A-Z0-9]{3}[0-9]|[A-NR-Z][0-9](?:[A-Z][A-Z0-9]{2}[0-9]){1,2})')
DRUG=re.compile(r'CHEMBL[1-9][0-9]{0,12}')
WD_LANGS=('zh-hans','zh-cn','zh','zh-hant','zh-tw')
PROT_BATCH=100

def norm(value):
    return ' '.join(unicodedata.normalize('NFC',value).split()).casefold()
def combine(aliases,extra):
    vals=aliases.split('|') if aliases else []
    known={norm(a) for a in vals}
    for token in extra:
        if token and norm(token) not in known:
            vals.append(token.strip())
            known.add(norm(token))
    result='|'.join(vals)
    require(len(result)<=8192,'别名合并后超过长度限制')
    return result
def merge(g,old,data,candidate,diff):
    """Only merge labels within one official identity. Never use them as keys."""
    if not old or old.get('source')!=OFFICIAL[g] or not diff:return False
    k=old['key'];col='chembl' if g=='compound' else 'uniprot'
    if old.get(col)!=k or data.get(col)!=k or data.get('key')!=k:return False
    if any(data.get(f) and old.get(f) and data[f]!=old[f] for f in ('cas','cid','uniprot','chembl')):return False
    aliases=old.get('aliases','');name=old['name'];done=False
    if 'aliases' in diff:
        incoming=data['aliases'].split('|')
        existing={norm(x) for x in [name,*aliases.split('|')]}
        if all(norm(x) in existing for x in incoming):
            candidate['aliases']=aliases;diff.remove('aliases');done=True
    if g=='compound' and 'name' in diff and 'aliases' not in diff:
        other=data['name'].strip()
        if not DRUG.fullmatch(k) or '|' in other or not other or len(other)>500:return done
        in_aliases=norm(other) in {norm(x) for x in aliases.split('|')}
        cross=(bool(HAN.search(name))!=bool(HAN.search(other)) and
               re.search('[A-Za-z]',other if HAN.search(name) else name))
        if norm(name)==norm(other) or in_aliases or cross:
            if norm(name)!=norm(other):
                try:candidate['aliases']=combine(aliases,[other])
                except ValueError:return done
            candidate['name']=name
            diff.remove('name');done=True
    return done
def legacy(c,j):
    if specially(j) or j.get('state')!='待审核' or j.get('rechecked64'):return 0
    return c.execute("""select count(*) from changes where j=? and level='C' and decision=''
                      and reason in ('已有值不同 name','已有值不同 aliases')""",(j['id'],)).fetchone()[0]
def reconcile(u,c,db,j,user):
    require(legacy(c,j),'本批没有可复核的旧版名称')
    changes=0
    with closing(db.connect()) as cat:
        require(j['mark']==u.fingerprint(cat),'正式目录有变化，请结束本批后重新检查')
        for rid,g,k,before,after in c.execute("""select id,g,k,prior,proposal from changes where j=?
            and level='C' and decision='' and reason in ('已有值不同 name','已有值不同 aliases')""",(j['id'],)).fetchall():
            old=json.loads(before);new=json.loads(after)
            actual=cat.execute('select * from items where grp=? and key=?',(g,k)).fetchone()
            if not old or not new or actual!=tuple(old.get(f) for f in ('grp',*FIELDS,'source','rev')):continue
            diff=[f for f in FIELDS if old[f]!=new.get(f)]
            if len(diff)!=1 or diff[0] not in ('name','aliases'):continue
            other=new[diff[0]]
            if not merge(g,old,new.copy(),new,diff) or diff:continue
            rank,_=u.grade(g,new)
            if rank not in ('A','B'):continue
            different=any(new[f]!=old[f] for f in FIELDS)
            reason=('追加名称，不改主名称' if different else '本地已收录来源名称，保留原值')+' · '+other[:130]
            new['_label64']=other
            c.execute('update changes set level=?,reason=?,proposal=?,decision=?,actor=? where id=?',
                      (rank,reason,u.dump(new),'' if different else '已收录',user,rid))
            s=j['stats'][g];s['C']-=1;s[rank]+=1;s['changed']+=int(different);s['merged']=s.get('merged',0)+1
            changes+=1
    j['rechecked64']=True
    j['message']='已复核 '+str(changes)+' 条名称，其他差异保留待核对。'
    if changes and not c.execute("""select 1 from changes where j=? and (decision='' or decision='采用') limit 1""",(j['id'],)).fetchone():
        j.update(state='已入库' if j.get('applied') else '完成',ended=stamp(),message='双语名称和别名已在本库收录，无需重复写入。')
    u.save(c,j)
def _wiki_ids(doc,cid):
    rec=doc.get('Record') or {}
    if rec.get('RecordType')!='CID' or str(rec.get('RecordNumber'))!=cid:return set()
    refs={ref.get('ReferenceNumber'):ref for ref in rec.get('Reference',[]) if ref.get('SourceName')=='Wikidata'}
    found=set()
    def walk(section):
        if section.get('TOCHeading')=='Wikidata':
            for part in section.get('Information',[]):
                ref=refs.get(part.get('ReferenceNumber'))
                if not ref:continue
                for item in part.get('Value',{}).get('StringWithMarkup',[]):
                    q=item.get('String') or ''
                    if QID.fullmatch(q) and ref.get('SourceID')=='Compound::'+q:found.add(q)
        for child in section.get('Section',[]):walk(child)
    walk(rec)
    return found
def _claim(ent,prop):
    return {str(x.get('mainsnak',{}).get('datavalue',{}).get('value','')) for x in ent.get('claims',{}).get(prop,[]) if x.get('rank')!='deprecated'}

def _apply_wikidata_entity(comp,m,q,ent,note):
    if ent.get('id')!=q or _claim(ent,'P662')!={m['cid']} or _claim(ent,'P235')!={m['ik']}:
        return '中文标签的 CID 或 InChIKey 未核齐'
    chem=_claim(ent,'P592')
    if chem and chem!={m['chembl']}:
        return '中文标签的 ChEMBL 编号不同或不唯一'
    for lang in WD_LANGS:
        v=ent.get('labels',{}).get(lang,{})
        z=comp.clean(v.get('value'),100)
        if z and v.get('language')==lang and HAN.search(z) and not re.search('[<>；;]',z):
            m.update(zh=z,zhSource='Wikidata 中文标签',zhRevision=str(ent.get('lastrevid',''))[:32],zhLang=lang,zhAt=stamp())
            return note
    return '未找到可用的中文标签'

def zh_label(comp,j,m):
    cid=m['cid']
    qs=_wiki_ids(comp.get_json(j,comp.PUB+'pug_view/data/compound/'+cid+'/JSON?heading=Wikidata'),cid)
    if len(qs)!=1:return 'PubChem 没有唯一的 Wikidata 对应项'
    q=next(iter(qs));m['zhId']=q
    ent=comp.get_json(j,WIKI+q+'.json').get('entities',{}).get(q,{})
    return _apply_wikidata_entity(comp,m,q,ent,'据 PubChem 交叉引用核对完整 InChIKey 与 CID，仅作中文别名')

def _wikidata_batch_lookup(comp,cids,stop=None):
    """Map PubChem CID -> set(QIDs) via SPARQL POST, then fetch entities in batches of 50."""
    import updates62 as u
    valid_cids=sorted({c for c in cids if CID_RE.fullmatch(c)})
    if not valid_cids:return {},{},0
    total_n=0
    sparql='SELECT ?item ?cid WHERE { VALUES ?cid { '+' '.join('"'+c+'"' for c in valid_cids)+' } ?item wdt:P662 ?cid . }'
    body=urlparse.urlencode({'query':sparql})
    text,_,n=u.fetch(WIKI_SPARQL+'?format=json',data=body,headers={'Content-Type':'application/x-www-form-urlencoded'},stop=stop)
    total_n+=n
    doc=json.loads(text)
    cid_to_q={c:set() for c in valid_cids}
    for row in doc.get('results',{}).get('bindings',[]):
        cv=row.get('cid',{}).get('value','')
        iv=row.get('item',{}).get('value','')
        mt=WIKI_ENTITY.fullmatch(iv)
        if cv in cid_to_q and mt:
            cid_to_q[cv].add(mt.group(1))
    unique_qids=sorted({next(iter(qs)) for qs in cid_to_q.values() if len(qs)==1})
    entities={}
    for i in range(0,len(unique_qids),50):
        chunk=unique_qids[i:i+50]
        ep=(WIKI_API+'?action=wbgetentities&ids='+'|'.join(chunk)
            +'&props=info|labels|claims&languages='+'|'.join(WD_LANGS)+'&format=json')
        etext,_,en=u.fetch(ep,stop=stop)
        total_n+=en
        edoc=json.loads(etext)
        entities.update(edoc.get('entities',{}))
    return cid_to_q,entities,total_n

def bilingual_batch(comp,j,items,stop=None):
    """Apply local/prior Chinese names, and batch-fetch missing ones via Wikidata SPARQL + wbgetentities."""
    need_web=[]
    total_n=0
    for old,row,m,prior in items:
        if prior.get('manual'):
            m.update({f:prior[f] for f in ('manual','zh','category','custom') if f in prior})
            m.update({f:val for f,val in prior.items() if f.startswith('zh')})
            m.setdefault('zhSource','保留人工标注')
            m.setdefault('zhNote','按上次人工确认保留')
        elif prior.get('zh') and prior.get('ik')==m['ik'] and prior.get('cid')==m['cid']:
            m.update({f:val for f,val in prior.items() if f.startswith('zh')})
        elif HAN.search(old['name']):
            m.update(zh=old['name'],zhSource='本地主名称')
        else:
            local=next((x for x in old['aliases'].split('|') if HAN.search(x) and len(x)<=100),'')
            if local:
                m.update(zh=local,zhSource='本地别名')
            else:
                need_web.append((old,row,m))
    if need_web:
        try:
            cid_to_q,entities,wn=_wikidata_batch_lookup(comp,[m['cid'] for _,_,m in need_web],stop=stop)
            total_n+=wn
            for old,row,m in need_web:
                qs=cid_to_q.get(m['cid'],set())
                if len(qs)!=1:
                    m['zhNote']='Wikidata 没有唯一的对应项'
                else:
                    q=next(iter(qs));m['zhId']=q
                    ent=entities.get(q,{})
                    m['zhNote']=_apply_wikidata_entity(comp,m,q,ent,'据 Wikidata 核对 CID、完整 InChIKey 与 ChEMBL 编号，仅作中文别名')
        except HTTPError as err:
            if err.code in (429,503):raise
            for _,_,m in need_web:
                m['zhNote']='中文来源暂不可用 · HTTP '+str(err.code)
        except InterruptedError:
            raise
        except (URLError,TimeoutError,ConnectionError,ValueError,TypeError,KeyError,AttributeError):
            for _,_,m in need_web:
                m['zhNote']='中文来源暂不可用或格式变化，本次未补中文'
    for old,row,m,_ in items:
        row['aliases']=combine(old['aliases'],[x for x in [m.get('zh'),m['english'],m['title'],*m.get('synonyms',[])] if x and norm(x)!=norm(old['name'])])
    return total_n

def bilingual(comp,j,old,row,m,prior):
    if prior.get('manual'):
        m.update({f:prior[f] for f in ('manual','zh','category','custom') if f in prior})
        m.update({f:val for f,val in prior.items() if f.startswith('zh')})
        m.setdefault('zhSource','保留人工标注')
        m.setdefault('zhNote','按上次人工确认保留')
    elif prior.get('zh') and prior.get('ik')==m['ik'] and prior.get('cid')==m['cid']:
        m.update({f:val for f,val in prior.items() if f.startswith('zh')})
    elif HAN.search(old['name']):
        m.update(zh=old['name'],zhSource='本地主名称')
    else:
        local=next((x for x in old['aliases'].split('|') if HAN.search(x) and len(x)<=100),'')
        if local:m.update(zh=local,zhSource='本地别名')
        else:
            try:
                m['zhNote']=zh_label(comp,j,m)
            except HTTPError as err:
                if err.code in (429,503):raise
                m['zhNote']='中文来源暂不可用 · HTTP '+str(err.code)
            except (URLError,TimeoutError,ConnectionError,ValueError,TypeError,KeyError,AttributeError):
                m['zhNote']='中文来源暂不可用或格式变化，本次未补中文'
    row['aliases']=combine(old['aliases'],[x for x in [m.get('zh'),m['english'],m['title'],*m.get('synonyms',[])] if x and norm(x)!=norm(old['name'])])

def chem_job(j,g='compound'):
    return g=='compound' and bool(j.get('chem63') or j.get('gap64'))
def specially(j):return bool(j.get('chem63') or j.get('gap64'))
def gap_keys(cat,g):
    if g=='compound':
        rows=cat.execute("""select key,name,aliases,cas,cid from items where grp='compound' and source='ChEMBL'
            and key=chembl and key glob 'CHEMBL[0-9]*' order by key""")
        return [k for k,n,a,cas,cid in rows if DRUG.fullmatch(k) and
                (not cas or not cid or not HAN.search(n+'|'+a) or not re.search('[a-zA-Z]',n+'|'+a))]
    rows=cat.execute("select key from items where grp=? and source=? and key=uniprot and gene='' order by key",(g,OFFICIAL[g]))
    return [r[0] for r in rows if PEP.fullmatch(r[0])]
def begin_gaps(u,c,db,groups,user,scheduled=False):
    require(groups and all(g in OFFICIAL for g in groups),'请选择有效的库')
    with closing(db.connect()) as cat:
        cat.execute('begin')
        mark=u.fingerprint(cat)
        selected={g:gap_keys(cat,g) for g in OFFICIAL if g in groups}
    counts={g:len(keys) for g,keys in selected.items()}
    parts=[g for g in selected if counts[g]]
    j=u.begin(c,'fill',parts or list(selected),user,scheduled)
    j.update(gap64=True,mark=mark,keys63=selected.get('compound',[]),protein64={g:arr for g,arr in selected.items() if g!='compound'},
             counts64=counts,files64={},message='按公共编号读取缺失资料')
    for g,s in j['stats'].items():s['total']=counts[g]
    if not parts:
        j.update(state='完成',ended=stamp(),message='所选公开条目没有可补充的缺项')
        if scheduled:
            due=u.get(c,'due',{});due['fill']=time.time()+86400*u.get(c,'cfg',u.DEFAULT)['every']['fill'];u.setval(c,'due',due)
    u.save(c,j)
def may_merge(g,old,new,why,decision):
    if not old or not new or decision or why not in ('已有值不同 name','已有值不同 aliases'):return False
    diff=[f for f in FIELDS if old.get(f)!=new.get(f)]
    return len(diff)==1 and merge(g,old,new,new.copy(),diff) and not diff
def summary(db):
    with closing(db.connect()) as cat:return {g:len(gap_keys(cat,g)) for g in OFFICIAL}
def pending(c,j):
    return c.execute("""select count(*) from changes where j=? and ((level in ('A','B') and decision='') or decision='采用')""",(j.get('id',0),)).fetchone()[0]

def _mapping(g,txt):
    index={}
    def add(key,pair):
        if not key:return
        if key not in index:index[key]=pair
        elif index[key]!=pair:index[key]=None
    if g=='human':
        reader=csv.DictReader(io.StringIO(txt),delimiter='\t')
        require({'hgnc_id','symbol','status','uniprot_ids','ensembl_gene_id'}<=set(reader.fieldnames or []),'HGNC 表头不符')
        for r in reader:
            if r['status']!='Approved':continue
            id=r['hgnc_id'];symbol=r['symbol']
            if not re.fullmatch('HGNC:[1-9][0-9]*',id) or not good_symbol(symbol):continue
            pair=(id,symbol)
            add(id,pair)
            for x in r['uniprot_ids'].split('|'):
                if PEP.fullmatch(x):add(x,pair)
            for x in r['ensembl_gene_id'].split('|'):
                if re.fullmatch(r'ENSG[0-9]{11}',x):add(x,pair)
    else:
        for line in io.StringIO(txt):
            cols=line.rstrip('\r\n').split('\t')
            if len(cols)!=7 or cols[2]!='O':continue
            id,symbol=cols[0],cols[1]
            if not re.fullmatch('MGI:[1-9][0-9]*',id) or not good_symbol(symbol):continue
            pair=(id,symbol)
            add(id,pair)
            for x in cols[6].split():
                if PEP.fullmatch(x):add(x,pair)
    return index
def good_symbol(x):
    return isinstance(x,str) and bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}',x))

def _cache_dir(svc):
    root=getattr(getattr(svc,'db',None),'root',None)
    if not root:return None
    return Path(root)/'database'/'cache64'

def _load_cached_table(cdir,g):
    if not cdir:return None,None
    fname='hgnc_complete_set.txt' if g=='human' else 'MRK_SwissProt_TrEMBL.rpt'
    fp=cdir/fname
    mp=cdir/(fname+'.meta.json')
    if not (fp.is_file() and mp.is_file()):return None,None
    try:
        meta=json.loads(mp.read_bytes().decode('utf-8'))
        data=fp.read_bytes()
        raw=data.decode('utf-8-sig')
        if hashlib.sha256(raw.encode('utf-8')).hexdigest()!=meta.get('sha256'):
            return None,None
        return raw,meta
    except Exception:
        return None,None

def _save_cached_table(cdir,g,raw,meta):
    if not cdir:return
    try:
        cdir.mkdir(parents=True,exist_ok=True)
        fname='hgnc_complete_set.txt' if g=='human' else 'MRK_SwissProt_TrEMBL.rpt'
        fp=cdir/fname
        mp=cdir/(fname+'.meta.json')
        tmp=cdir/(fname+'.tmp')
        tmp.write_bytes(raw.encode('utf-8'))
        os.replace(tmp,fp)
        mtmp=cdir/(fname+'.meta.tmp')
        mtmp.write_bytes(json.dumps(meta,ensure_ascii=False).encode('utf-8'))
        os.replace(mtmp,mp)
    except Exception:
        pass

def index64(u,svc,j,g):
    cache=getattr(svc,'index64',None)
    if cache and cache[:2]==(j['id'],g):
        j['files64'][g]=cache[3]
        return cache[2]
    prev=j['files64'].get(g)
    cdir=_cache_dir(svc)
    cached_raw,cached_meta=_load_cached_table(cdir,g)
    if prev and cached_raw and cached_meta and cached_meta.get('sha256')==prev.get('sha256'):
        index=_mapping(g,cached_raw)
        require(len(index)>=10000,'官方映射内容不足或格式改变，请重新检查')
        svc.index64=(j['id'],g,index,prev)
        return index
    endpoint=HGNC if g=='human' else MGI
    cond={'Accept-Encoding':'identity'}
    if cached_raw and cached_meta:
        if cached_meta.get('etag'):cond['If-None-Match']=cached_meta['etag']
        if cached_meta.get('date'):cond['If-Modified-Since']=cached_meta['date']
    raw=None;h={};n=0;status=200
    try:
        try:
            res=u.fetch(endpoint,headers=cond,allow_304=True,timeout=15)
            if len(res)==4:
                raw,h,n,status=res
            else:
                raw,h,n=res
        except TypeError:
            raw,h,n=u.fetch(endpoint)
    except Exception as exc:
        # If HGNC (storage.googleapis.com) or MGI is unreachable and no local cache exists,
        # gracefully fall back to UniProt-only primary gene names so proteins & compounds proceed!
        if cached_raw and cached_meta:
            raw=cached_raw
            info=dict(label=GROUP_NAMES[g],at=stamp(),date=cached_meta.get('date','')[:90],sha256=cached_meta['sha256'],stale=True)
            index=_mapping(g,raw)
            require(len(index)>=10000,'本地缓存映射内容不足或格式改变')
            svc.index64=(j['id'],g,index,prev or info)
            j['files64'][g]=prev or info
            return index
        info=dict(label=GROUP_NAMES[g],at=stamp(),date='',sha256='skipped-uniprot-only',skipped=True,
                  reason=('映射表暂不可达（'+type(exc).__name__+'），本次仅使用 UniProt 主基因名'))
        svc.index64=(j['id'],g,{},prev or info)
        j['files64'][g]=prev or info
        return {}
    if status==304 and cached_raw and cached_meta:
        raw=cached_raw
        info=dict(label=GROUP_NAMES[g],at=stamp(),date=cached_meta.get('date','')[:90],sha256=cached_meta['sha256'])
    else:
        sha=hashlib.sha256(raw.encode('utf-8')).hexdigest()
        date=(h.get('Last-Modified','') if h else '')[:90]
        etag=(h.get('ETag','') if h else '')[:160]
        info=dict(label=GROUP_NAMES[g],at=stamp(),date=date,sha256=sha)
        _save_cached_table(cdir,g,raw,dict(sha256=sha,date=date,etag=etag,at=info['at']))
    require(not prev or prev['sha256']==info['sha256'],'参考文件在批次中发生变化，请重新开始')
    index=_mapping(g,raw)
    require(len(index)>=10000,'官方映射内容不足或格式改变，请重新检查')
    svc.index64=(j['id'],g,index,prev or info)
    j['files64'][g]=prev or info;j['bytes']+=n
    return index

def links(g,rec,k,index,ref):
    m=dict(key=k,registry=GROUP_NAMES[g],file=ref,tax=TAX[g],when=stamp())
    def out(code,reason,gene=''):return code,reason,gene,m
    if not rec:return out('B','当前 UniProt 未返回精确主编号，不猜测基因名')
    if rec.get('primaryAccession')!=k or rec.get('organism',{}).get('taxonId')!=TAX[g]:return out('D','UniProt 编号或物种不一致')
    review={'UniProtKB reviewed (Swiss-Prot)':'reviewed','UniProtKB unreviewed (TrEMBL)':'unreviewed'}.get(rec.get('entryType'))
    if not review:return out('C','UniProt 审阅状态未知')
    m['review']=review
    primary={a.get('geneName',{}).get('value') for a in rec.get('genes',[]) if a.get('geneName',{}).get('value')}
    if len(primary)>1:return out('C','UniProt 对应多个主基因名')
    if primary and not good_symbol(next(iter(primary))):return out('C','主基因名格式待核对')
    refs=set();genes=set()
    for item in rec.get('uniProtKBCrossReferences',[]):
        code=item.get('database','');id=item.get('id','')
        if code==GROUP_NAMES[g]:
            if not re.fullmatch(code+r':[1-9][0-9]*',id):return out('C','基因登记号格式待核对')
            refs.add(id)
        if code=='Ensembl' and g=='human':
            for prop in item.get('properties',[]):
                if prop.get('key')=='GeneId':
                    code=prop.get('value','').split('.')[0]
                    if re.fullmatch('ENSG[0-9]{11}',code):genes.add(code)
    if len(refs)>1 or len(genes)>1:return out('C','UniProt 对应多个基因编号，保留原值')
    paths=sorted({k,*refs,*genes})
    selected={index[v] for v in paths if v in index}
    m['paths']=[v for v in paths if v in index]
    if None in selected or len(selected)>1:return out('C','基因交叉引用不唯一或不同来源不一致')
    if refs and not refs.issubset(index.keys()):return out('C','官方登记号未找到生效的对应项')
    if not selected and not primary:return out('B','官方来源尚无唯一基因名，保留为空')
    if selected:
        id,symbol=next(iter(selected))
        m.update(registryId=id,official=symbol)
        if primary and primary!={symbol}:return out('C','UniProt 基因名与官方登记不同')
    else:
        symbol=next(iter(primary))
    m['source']='UniProt + '+GROUP_NAMES[g] if selected else 'UniProt'
    m['gene']=symbol
    return out('A',m['source']+' · 物种和编号一致，补入基因名',symbol)
def protein_download(u,svc,cat,j,g):
    s=j['stats'][g]
    keys=j['protein64'][g][s['done']:s['done']+PROT_BATCH]
    require(keys and all(PEP.fullmatch(k) for k in keys),'蛋白编号格式异常')
    index=index64(u,svc,j,g)
    query='proteome:'+OFFICIAL[g].split()[-1]+' AND ('+' OR '.join('accession:'+k for k in keys)+')'
    ep=u.UNI+u.url.urlencode(dict(query=query,format='json',fields='accession,reviewed,gene_primary,organism_id,xref_hgnc,xref_mgi,xref_ensembl',size=200))
    text,headers,n=u.fetch(ep)
    rev=headers.get('X-UniProt-Release','')
    require(re.fullmatch('[0-9]{4}_[0-9]{2}',rev) and (not s['rev'] or rev==s['rev']),'UniProt 版本变化或无效，需重新开始')
    s['rev']=rev;j['bytes']+=n
    results=json.loads(text)['results']
    require(len(results)==int(headers.get('X-Total-Results','-1')) and 'rel="next"' not in headers.get('Link',''),'UniProt 分页未读完')
    entries={}
    for rec in results:
        key=rec['primaryAccession']
        if key in keys:
            require(key not in entries,'UniProt 主编号重复')
            entries[key]=rec
    ph=','.join('?'*len(keys))
    old_map={r[1]:dict(zip(('grp',*FIELDS,'source','rev'),r))
             for r in cat.execute(f"select * from items where grp=? and key in ({ph})",(g,*keys))}
    output=[]
    for k in keys:
        old=old_map.get(k)
        require(old,'原条目缺失')
        require(old['source']==OFFICIAL[g] and old['uniprot']==k and not old['gene'] and u.version(rev)>=u.version(old['rev']),'蛋白记录不符或官方版本较低')
        rank,reason,symbol,detail=links(g,entries.get(k),k,index,j['files64'][g])
        detail['release']=rev
        output.append((old,rank,reason,symbol,detail))
    return output,keys[-1] if s['done']+len(keys)<s['total'] else None
def protein_stage(u,c,cat,j,g,rows):
    s=j['stats'][g]
    for old,rank,why,symbol,m in rows:
        k=old['key']
        new={f:old[f] for f in FIELDS}
        if rank=='A':
            new['gene']=symbol
            if u.grade(g,new)[0]!='A' or cat.execute("select 1 from items where uniprot!='' and uniprot=? and (grp!=? or key!=?) limit 1",(k,g,k)).fetchone():
                rank,why='C','目录基础校验未通过或编号重复';new['gene']=''
        if m.get('review'):
            s[m['review']]+=1
            c.execute('insert or replace into seen values(?,?,?,?,?)',(g,k,m['review'],s['rev'],j['id']))
        new['_protein64']=m
        s['changed']+=int(rank=='A');s[rank]+=1;s['done']+=1;s['gene']+=int(bool(new['gene']))
        s['pdb']+=int(bool(old['pdb']));j['lastKey']=k
        u.change(c,j,g,k,rank,why,old,new,'' if rank=='A' else '待补充' if rank=='B' else '仅检查')
def verify_protein(cat,g,k,old,new,j):
    prior=cat.execute('select * from items where grp=? and key=?',(g,k)).fetchone()
    require(prior and tuple(old.get(f) for f in ('grp',*FIELDS,'source','rev'))==prior,'原蛋白记录已变化')
    m=new['_protein64']
    require(g in TAX and m['tax']==TAX[g] and old['source']==OFFICIAL[g] and m['key']==k==old['uniprot'] and not old['gene'],'蛋白来源不一致')
    require(m['gene']==new['gene'] and good_symbol(m['gene']) and m['registry']==GROUP_NAMES[g] and
            m['release']==j['stats'][g]['rev'] and m['file']==j['files64'][g],'基因名或来源复检失败')
    require(all(new[f]==old[f] for f in FIELDS if f!='gene'),'只允许补空的基因名')
    return {'gene':m}
