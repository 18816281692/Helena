"""Public compound identity catalog with batched lookup, timeout isolation, auto-retry & PubChem+Wikidata fallback."""
import http.client as hc
import json, re, time, math, hashlib, sqlite3
import urllib.parse as urlparse
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError, URLError
from contextlib import closing
from catalog import FIELDS,require,cas_ok,stamp
import updates62 as u
import fill64
import sys

PUB='https://pubchem.ncbi.nlm.nih.gov/rest/'
KEY=re.compile('[A-Z]{14}-[A-Z]{10}-[A-Z]')
CHEMBL=re.compile('CHEMBL[1-9][0-9]{0,12}')
GROUPS=['上市药物（需核实地区）','临床研究化合物','天然产物','其他公开化合物','自建化合物']
SCOPE="grp='compound' and key=chembl and source='ChEMBL' and key glob 'CHEMBL[0-9]*'"
BATCH_SIZE=25
RETRY_BATCH_SIZE=5
WORKERS=4
RETRY_WORKERS=2
MAX_DEFER_ATTEMPTS=2
MAIN_TIMEOUT=18
RETRY_TIMEOUT=35
CHEMBL_PROBE_TIMEOUT=5
CHEMBL_COOLDOWN=300

def clean(x,size=180):
    return x.strip() if isinstance(x,str) and len(x)<=size and not re.search(r'[\x00-\x1f|]',x) else ''
def unique(xs):
    out={}
    for x in xs:
        if x:out.setdefault(x.casefold(),x)
    return list(out.values())
def has(cat):
    return bool(cat.execute("select 1 from sqlite_master where name='cards63'").fetchone())
def card(cat,k):
    if not has(cat):return {}
    r=cat.execute("select doc from cards63 where k=? order by batch desc limit 1",(k,)).fetchone()
    return json.loads(r[0]) if r else {}
def fmt_formula(s):
    if not isinstance(s,str) or len(s)>250 or not re.fullmatch(r'(?:[A-Z][a-z]?[0-9]*)+',s):return {}
    result={}
    for name,num in re.findall(r'([A-Z][a-z]?)([0-9]*)',s):
        result[name]=result.get(name,0)+int(num or 1)
    return result
def mass(n):
    try:v=float(n)
    except (ValueError,TypeError,OverflowError):return None
    return v if math.isfinite(v) and 0<v<1e7 else None
def cas_sources(doc,cid):
    if not doc:return {}
    record=doc.get('Record') or {}
    require(record.get('RecordType')=='CID' and str(record.get('RecordNumber'))==cid,'CAS 记录编号不一致')
    refs={r.get('ReferenceNumber'):clean(r.get('SourceName')) for r in record.get('Reference',[])}
    result={}
    def walk(section):
        if section.get('TOCHeading')=='CAS':
            for row in section.get('Information',[]):
                ref=refs.get(row.get('ReferenceNumber'))
                if not ref:continue
                for item in row.get('Value',{}).get('StringWithMarkup',[]):
                    value=clean(item.get('String'))
                    if re.fullmatch(r'\d{2,7}-\d{2}-\d',value):
                        result.setdefault(value,set()).add(ref)
        for child in section.get('Section',[]):walk(child)
    walk(record)
    return {key:sorted(refs)[:25] for key,refs in result.items()}

def _is_isolatable_err(ex):
    if isinstance(ex,HTTPError):
        return ex.code in (500,502,504)
    return isinstance(ex,(TimeoutError,ConnectionError,URLError,hc.HTTPException))

def _short_err(ex):
    if isinstance(ex,HTTPError):
        return 'HTTP '+str(ex.code)
    if isinstance(ex,TimeoutError) or isinstance(getattr(ex,'reason',None),TimeoutError):
        return '请求超时'
    return '连接异常'

def _fetch_json_raw(endpoint,data=None,headers=None,timeout=None):
    try:
        kw={}
        if data is not None:kw['data']=data
        if headers is not None:kw['headers']=headers
        if timeout is not None:kw['timeout']=timeout
        try:
            text,h,n=u.fetch(endpoint,**kw)
        except TypeError:
            if data is not None:raise
            text,h,n=u.fetch(endpoint)
    except HTTPError as err:
        if err.code==404:return {},0
        raise
    obj=json.loads(text)
    require(isinstance(obj,dict) and 'Fault' not in obj,'官方接口响应格式异常')
    return obj,n

def get_json(j,endpoint):
    obj,n=_fetch_json_raw(endpoint)
    j['bytes']+=n
    return obj

def _parse_chembl(old,mol,rev):
    k=old['key']
    meta={'at':stamp(),'revision':rev,'chembl':k}
    row={f:old[f] for f in FIELDS}
    def stop(reason,level='C'):return level,reason,row,meta,None
    if mol.get('molecule_chembl_id')!=k:return stop('ChEMBL 记录缺失或返回编号不符','D')
    struct=mol.get('molecule_structures') or {}
    props=mol.get('molecule_properties') or {}
    ik=clean(struct.get('standard_inchi_key'))
    formula=clean(props.get('full_molformula'),250)
    mw=mass(props.get('full_mwt'))
    phase=mass(mol.get('max_phase'))
    natural=mol.get('natural_product')==1
    cls='最高阶段 4' if phase==4 else '临床研究化合物' if phase and 1<=phase<4 else '天然产物' if natural else '其他公开化合物'
    meta.update(english=clean(mol.get('pref_name')),category=cls,natural=natural,kind=clean(mol.get('molecule_type')),ik=ik,formula=formula,mw=mw,
                smiles=clean(struct.get('canonical_smiles'),1800))
    if not KEY.fullmatch(ik):return stop('缺少完整标准 InChIKey，未按名称猜测')
    if not fmt_formula(formula) or not mw:return stop('缺少可核对的分子式或分子量')
    syns=unique([clean(i.get('molecule_synonym')) for i in (mol.get('molecule_synonyms') or []) if i.get('syn_type') in ('INN','TRADE_NAME','USAN','BAN','JAN','RESEARCH_CODE')])[:16]
    return None,None,row,meta,syns

def _apply_pubchem_hits(old,row,meta,hits):
    def stop(reason,level='C'):return level,reason,row,meta
    if len(hits)!=1:return stop('PubChem 无精确记录' if not hits else '对应多个 CID，保留原值')
    hit=hits[0];cid=str(hit.get('CID',''));pmw=mass(hit.get('MolecularWeight'))
    if not re.fullmatch('[1-9][0-9]{0,14}',cid):return stop('CID 格式异常','D')
    meta.update(cid=cid,title=clean(hit.get('Title')),pcFormula=clean(hit.get('MolecularFormula'),250),pcMW=pmw,pcKey=clean(hit.get('InChIKey')))
    if meta['pcKey']!=meta['ik']:return stop('完整 InChIKey 不同，需核对盐型与立体标识')
    if fmt_formula(meta['formula'])!=fmt_formula(meta['pcFormula']):return stop('分子式不一致，未合并')
    if not pmw or abs(pmw-meta['mw'])>max(.10,meta['mw']*.001):return stop('分子量缺失或差异超过核对阈值')
    if old['cid'] and old['cid']!=cid:return stop('已有 CID 与候选不同')
    return None

def _apply_cas_doc(old,row,meta,syns,cas_doc,via_fallback=False):
    def stop(reason,level='C'):return level,reason,row,meta
    cid=meta['cid']
    try:refs=cas_sources(cas_doc,cid)
    except ValueError as ex:
        if str(ex)=='CAS 记录编号不一致':return stop(str(ex),'D')
        raise
    meta['evidence']=refs
    if any(not cas_ok(v) for v in refs):return stop('CAS 格式或校验位错误','D')
    if len(refs)>1:return stop('多个 CAS 候选，保留原值')
    cas=next(iter(refs),'')
    if cas and old['cas'] and old['cas']!=cas:return stop('已有 CAS 与候选不同')
    supported=bool(cas and ('CAS Common Chemistry' in refs[cas] or len(refs[cas])>=2))
    if old['cas'] and not cas_ok(old['cas']):return stop('原 CAS 校验失败','D')
    row['cid']=cid
    if supported:row['cas']=cas
    meta['verifiedCAS']=cas if supported else ''
    meta['synonyms']=syns
    names=unique([*old['aliases'].split('|'),meta['english'],meta['title'],*syns])
    aliases='|'.join(names)
    if len(aliases)<=7500:row['aliases']=aliases
    meta['zh']=old['name'] if re.search('[\u3400-\u9fff]',old['name']) else ''
    if supported:
        why='PubChem 双向交叉编号、分子式和 CAS 证据通过' if via_fallback else '结构标识、分子式和 CAS 证据通过'
        return ('A',why,row,meta)
    return ('B','CID 已核对，CAS 证据不足，未补写 CAS',row,meta)

def identify(j,old):
    k=old['key']
    require(CHEMBL.fullmatch(k) and k==old['chembl'] and old['source']=='ChEMBL','仅支持原库公开 ChEMBL 主编号')
    mol=get_json(j,u.CHEM+'molecule/'+k+'.json')
    lvl,why,row,meta,syns=_parse_chembl(old,mol,j['stats']['compound']['rev'])
    if lvl:return lvl,why,row,meta
    res=get_json(j,PUB+'pug/compound/inchikey/'+meta['ik']+'/property/InChIKey,MolecularFormula,MolecularWeight,Title/JSON')
    hits=res.get('PropertyTable',{}).get('Properties',[])
    bad=_apply_pubchem_hits(old,row,meta,hits)
    if bad:return bad
    cas_doc=get_json(j,PUB+'pug_view/data/compound/'+meta['cid']+'/JSON?heading=CAS')
    return _apply_cas_doc(old,row,meta,syns,cas_doc)

def _pubchem_batch_props(iks,stop=None,timeout=MAIN_TIMEOUT,workers=WORKERS):
    body=urlparse.urlencode({'inchikey':','.join(iks)})
    ep=PUB+'pug/compound/inchikey/property/InChIKey,MolecularFormula,MolecularWeight,Title/JSON'
    try:
        obj,n=_fetch_json_raw(ep,data=body,headers={'Content-Type':'application/x-www-form-urlencoded'},timeout=timeout)
        props=obj.get('PropertyTable',{}).get('Properties',[]) if obj else []
        by_ik={ik:[] for ik in iks}
        unmatched=0
        for p in props:
            pk=clean(p.get('InChIKey'))
            if pk in by_ik:by_ik[pk].append(p)
            else:unmatched+=1
        if unmatched:
            missing=[ik for ik in iks if not by_ik[ik]]
            if missing:
                extra,en,errs=_pubchem_single_props(missing,stop=stop,timeout=timeout,workers=workers)
                by_ik.update(extra);n+=en
                return by_ik,n,errs
        return by_ik,n,{}
    except HTTPError as err:
        if err.code in (429,503):raise
        if err.code==404:return {ik:[] for ik in iks},0,{}
        return _pubchem_single_props(iks,stop=stop,timeout=timeout,workers=workers)
    except (TimeoutError,ConnectionError,URLError,hc.HTTPException,TypeError):
        return _pubchem_single_props(iks,stop=stop,timeout=timeout,workers=workers)

def _pubchem_single_props(iks,stop=None,timeout=MAIN_TIMEOUT,workers=WORKERS):
    out={};errs={};total_n=0
    def fetch_one(ik):
        if stop and stop.is_set():raise InterruptedError('任务已中止')
        try:
            obj,n=_fetch_json_raw(PUB+'pug/compound/inchikey/'+ik+'/property/InChIKey,MolecularFormula,MolecularWeight,Title/JSON',timeout=timeout)
            return ik,obj.get('PropertyTable',{}).get('Properties',[]) if obj else [],n,None
        except InterruptedError:raise
        except HTTPError as err:
            if err.code in (429,503):raise
            if _is_isolatable_err(err):return ik,[],0,err
            raise
        except Exception as err:
            if _is_isolatable_err(err):return ik,[],0,err
            raise
    with ThreadPoolExecutor(max_workers=min(workers,max(1,len(iks)))) as ex:
        for ik,hits,n,err in ex.map(fetch_one,iks):
            if err is not None:errs[ik]=err
            else:out[ik]=hits;total_n+=n
    return out,total_n,errs

def _pubchem_xref_reverse(cids,stop=None,timeout=MAIN_TIMEOUT):
    """Batch-verify PubChem CID -> RegistryID list contains the exact ChEMBL ID."""
    if not cids:return {},0
    ep=PUB+'pug/compound/cid/'+','.join(cids)+'/xrefs/RegistryID/JSON'
    try:
        obj,n=_fetch_json_raw(ep,timeout=timeout)
        info=obj.get('InformationList',{}).get('Information',[]) if obj else []
        out={}
        for item in info:
            cid=str(item.get('CID',''))
            out[cid]={str(x).strip().upper() for x in item.get('RegistryID',[]) if isinstance(x,str)}
        return out,n
    except HTTPError as err:
        if err.code in (429,503):raise
        if err.code==404:return {},0
        raise

def start(c,db,user,d):
    scope=d.get('scope')
    require(scope in ('sample','next','all','one') and d.get('confirm') is True,'请选择补全范围并确认')
    k=str(d.get('key','')).strip().upper()
    with closing(db.connect()) as cat:
        q="select key from items where "+SCOPE;args=[]
        if scope=='one':
            require(CHEMBL.fullmatch(k),'请填写有效的 ChEMBL 编号')
            q+=' and key=?';args=[k]
        if scope=='sample':q+=" and key in ('CHEMBL25','CHEMBL112','CHEMBL113')"
        if scope=='next' and has(cat):q+=' and key not in (select k from cards63)'
        q+=' order by key'
        keys=[r[0] for r in cat.execute(q,args) if CHEMBL.fullmatch(r[0])]
        if scope=='next':
            after=str(d.get('after','')).strip().upper()
            require(not after or CHEMBL.fullmatch(after),'续查编号格式错误')
            keys=[a for a in keys if a>after][:20]
        require(keys,'没有符合范围的 ChEMBL 公共条目')
        j=u.begin(c,'fill',['compound'],user)
        j.update(chem63=scope,keys63=keys,mark=u.fingerprint(cat),message='正在等待资源检查')
        j['stats']['compound']['total']=len(keys)
        u.save(c,j)

def _probe_chembl_or_fallback(cat,j,cursor,is_retry_pass):
    """Short 5s probe to ChEMBL; switches smoothly to PubChem+Wikidata fallback when ChEMBL is down."""
    s=j['stats']['compound']
    now=time.time()
    in_cooldown=now<float(j.get('chembl_down_until',0))
    need_probe=(not is_retry_pass) and (not in_cooldown) and (
        not s['rev'] or bool(j.get('fallback_mode611')) or (cursor>0 and cursor%250<BATCH_SIZE and cursor<len(j['keys63']))
    )
    if not need_probe:
        return 0,bool(j.get('fallback_mode611')) and in_cooldown
    try:
        text,_,n=u.fetch(u.CHEM+'status.json',timeout=CHEMBL_PROBE_TIMEOUT)
        doc=json.loads(text)
        rev=str(doc['chembl_db_version']).split('_')[-1]
        require(doc['status']=='UP' and re.fullmatch('[0-9]{1,4}',rev),'ChEMBL 版本未确认')
        if s['rev'] and not j.get('fallback_via611') and s['rev']!=rev:
            raise ValueError('ChEMBL 已发布新版本，请重新启动批次')
        s['rev']=rev
        j['fallback_mode611']=False
        j['chembl_down_until']=0
        return n,False
    except HTTPError as err:
        if err.code in (429,503):raise
        return _enter_fallback(cat,j),True
    except (TimeoutError,ConnectionError,URLError,hc.HTTPException,ValueError,KeyError):
        return _enter_fallback(cat,j),True

def _enter_fallback(cat,j):
    s=j['stats']['compound']
    if not s['rev']:
        known=sorted({r[0] for r in cat.execute("select distinct rev from items where grp='compound' and source='ChEMBL'") if r[0]},key=u.version)
        s['rev']=known[-1] if known else '0'
    j['fallback_mode611']=True
    j['fallback_via611']=True
    j['chembl_down_until']=time.time()+CHEMBL_COOLDOWN
    return 0

def _deferred_packet(old,err_text,attempts):
    row={f:old[f] for f in FIELDS}
    meta={'at':stamp(),'chembl':old['key'],'deferred69':True,'attempts':attempts,'error':err_text}
    why='ChEMBL/PubChem '+err_text+'（已自动续查 '+str(attempts)+' 次），本次跳过待下次补查'
    return (old,'B',why,row,meta)

def _check_outage(n_total,n_fail,last_err,stage_label):
    if n_fail and n_total>=4 and n_fail*5>=n_total*4:
        raise last_err if last_err else TimeoutError(stage_label+' 批量请求失败')

def _finalize_and_bilingual(cat,j,olds,prior_map,results,stop):
    final_packets=[]
    need_bi=[]
    for item in results:
        if item is None:continue
        old,rank,why,row,meta=item
        if meta.get('deferred69'):
            final_packets.append(item)
            continue
        prior=prior_map.get(old['key'],{})
        if prior.get('ik') and prior['ik']!=meta.get('ik') and rank in ('A','B'):
            final_packets.append((old,'C','已保存的结构标识发生变化',row,meta))
            continue
        idx_out=len(final_packets)
        final_packets.append(item)
        if rank in ('A','B'):
            need_bi.append((idx_out,old,row,meta,prior))
    bn=0
    if need_bi:
        bn=fill64.bilingual_batch(sys.modules[__name__],j,[(old,row,meta,prior) for _,old,row,meta,prior in need_bi],stop=stop)
        for idx_out,old,row,meta,prior in need_bi:
            if j.get('gap64') and prior and all(row[f]==old[f] for f in FIELDS):
                keep=('cid','verifiedCAS','ik','zh','english','formula','mw','category','smiles','synonyms','revision','evidence')
                if all(meta.get(f)==prior.get(f) for f in keep):meta['unchanged64']=True
    return final_packets,bn

def _run_pubchem_fallback(cat,j,olds,prior_map,keys,attempts_map,is_retry_pass,timeout,workers,stop):
    """Bypass ChEMBL API using bidirectional PubChem xref/RegistryID + CAS + Wikidata triple-check."""
    total_n=0
    new_defer=[]
    results=[None]*len(keys)
    rev=j['stats']['compound']['rev']

    def defer_or_finalize(idx,old,stage_label,err):
        k=old['key']
        msg=stage_label+_short_err(err)
        tried=attempts_map[k]
        if is_retry_pass and tried>=MAX_DEFER_ATTEMPTS:
            results[idx]=_deferred_packet(old,msg,tried)
        else:
            new_defer.append([k,msg,tried+1])

    # Stage A: PubChem xref/RegistryID/{chembl} -> properties
    def fetch_xref(k):
        if stop and stop.is_set():raise InterruptedError('任务已中止')
        ep=PUB+'pug/compound/xref/RegistryID/'+k+'/property/InChIKey,MolecularFormula,MolecularWeight,Title,IsomericSMILES/JSON'
        try:
            obj,n=_fetch_json_raw(ep,timeout=timeout)
            return obj.get('PropertyTable',{}).get('Properties',[]) if obj else [],n,None
        except InterruptedError:raise
        except HTTPError as err:
            if err.code in (429,503):raise
            if _is_isolatable_err(err):return None,0,err
            raise
        except Exception as err:
            if _is_isolatable_err(err):return None,0,err
            raise

    xref_res=[]
    s1_errs=0;last_err=None
    with ThreadPoolExecutor(max_workers=min(workers,len(keys))) as ex:
        for props,n,err in ex.map(fetch_xref,keys):
            xref_res.append((props,err));total_n+=n
            if err is not None:s1_errs+=1;last_err=err
    if stop and stop.is_set():raise InterruptedError('任务已中止')
    if not is_retry_pass:
        _check_outage(len(keys),s1_errs,last_err,'PubChem xref')

    stage_b=[]
    for idx,(old,(props,err)) in enumerate(zip(olds,xref_res)):
        k=old['key']
        row={f:old[f] for f in FIELDS}
        prior=prior_map.get(k,{})
        if err is not None:
            defer_or_finalize(idx,old,'PubChem ',err)
            continue
        meta={'at':stamp(),'revision':rev,'chembl':k,'via':'PubChem + Wikidata（ChEMBL 接口不可用自动切换）'}
        if len(props)!=1:
            why='PubChem 无精确 ChEMBL 交叉记录' if not props else '对应多个 CID，保留原值'
            results[idx]=(old,'C',why,row,meta)
            continue
        hit=props[0]
        cid=str(hit.get('CID',''))
        ik=clean(hit.get('InChIKey'))
        formula=clean(hit.get('MolecularFormula'),250)
        pmw=mass(hit.get('MolecularWeight'))
        smiles=clean(hit.get('SMILES') or hit.get('IsomericSMILES') or hit.get('CanonicalSMILES'),1800)
        title=clean(hit.get('Title'))
        if not re.fullmatch('[1-9][0-9]{0,14}',cid):
            results[idx]=(old,'D','CID 格式异常',row,meta);continue
        if not KEY.fullmatch(ik):
            results[idx]=(old,'C','缺少完整标准 InChIKey，未按名称猜测',row,meta);continue
        if not fmt_formula(formula) or not pmw:
            results[idx]=(old,'C','缺少可核对的分子式或分子量',row,meta);continue
        if old['cid'] and old['cid']!=cid:
            results[idx]=(old,'C','已有 CID 与候选不同',row,meta);continue
        english=clean(old['name']) if (old['name'] and not fill64.HAN.search(old['name'])) else title
        meta.update(cid=cid,pcKey=ik,ik=ik,formula=formula,pcFormula=formula,mw=pmw,pcMW=pmw,
                    title=title,english=english,smiles=smiles,
                    category=prior.get('category') or '其他公开化合物',
                    natural=bool(prior.get('natural')),kind=prior.get('kind',''))
        stage_b.append((idx,old,row,meta))

    # Stage B: Reverse cross-check CID -> xrefs/RegistryID contains exact ChEMBL ID
    stage_c=[]
    if stage_b:
        unique_cids=list(dict.fromkeys(x[3]['cid'] for x in stage_b))
        rev_map,rn=_pubchem_xref_reverse(unique_cids,stop=stop,timeout=timeout)
        total_n+=rn
        if stop and stop.is_set():raise InterruptedError('任务已中止')
        for idx,old,row,meta in stage_b:
            regs=rev_map.get(meta['cid'],set())
            if old['key'] not in regs:
                results[idx]=(old,'C','PubChem 反向编号未包含原 ChEMBL 编号，保留原值',row,meta)
            else:
                stage_c.append((idx,old,row,meta))

    # Stage C: Concurrent PubChem pug_view?heading=CAS verification
    if stage_c:
        def fetch_cas(cid):
            if stop and stop.is_set():raise InterruptedError('任务已中止')
            try:
                doc,n=_fetch_json_raw(PUB+'pug_view/data/compound/'+cid+'/JSON?heading=CAS',timeout=timeout)
                return doc,n,None
            except InterruptedError:raise
            except HTTPError as err:
                if err.code in (429,503):raise
                if _is_isolatable_err(err):return None,0,err
                raise
            except Exception as err:
                if _is_isolatable_err(err):return None,0,err
                raise

        unique_cids=list(dict.fromkeys(x[3]['cid'] for x in stage_c))
        cas_docs={};cas_errs={}
        with ThreadPoolExecutor(max_workers=min(workers,len(unique_cids))) as ex:
            for cid,(doc,n,err) in zip(unique_cids,ex.map(fetch_cas,unique_cids)):
                if err is not None:cas_errs[cid]=err
                else:cas_docs[cid]=doc;total_n+=n
        if stop and stop.is_set():raise InterruptedError('任务已中止')
        if not is_retry_pass and cas_errs:
            _check_outage(len(unique_cids),len(cas_errs),next(iter(cas_errs.values())),'PubChem CAS')
        for idx,old,row,meta in stage_c:
            if meta['cid'] in cas_errs:
                defer_or_finalize(idx,old,'PubChem CAS ',cas_errs[meta['cid']])
                continue
            rank,why,row,meta=_apply_cas_doc(old,row,meta,[],cas_docs[meta['cid']],via_fallback=True)
            results[idx]=(old,rank,why,row,meta)

    final_packets,bn=_finalize_and_bilingual(cat,j,olds,prior_map,results,stop)
    return final_packets,new_defer,total_n+bn

def download_batch(cat,j,stop=None,batch_size=BATCH_SIZE,isolate=True):
    s=j['stats']['compound']
    total_keys=len(j['keys63'])
    cursor=int(j.get('main69',s['done']))
    retry_q=[list(x) for x in j.get('retry69',[])]
    is_retry_pass=(cursor>=total_keys)

    if is_retry_pass:
        require(retry_q,'批次为空')
        take=retry_q[:min(RETRY_BATCH_SIZE,batch_size)]
        rest_q=retry_q[len(take):]
        keys=[x[0] for x in take]
        attempts_map={x[0]:int(x[2]) for x in take}
        timeout=RETRY_TIMEOUT
        workers=RETRY_WORKERS
    else:
        keys=j['keys63'][cursor:cursor+batch_size]
        require(keys,'批次为空')
        rest_q=retry_q
        attempts_map={k:0 for k in keys}
        timeout=MAIN_TIMEOUT
        workers=WORKERS

    ph=','.join('?'*len(keys))
    old_map={r[1]:dict(zip(('grp',*FIELDS,'source','rev'),r))
             for r in cat.execute(f"select * from items where grp='compound' and key in ({ph})",keys)}
    prior_map={}
    if has(cat):
        for k,raw in cat.execute(f"""select k,doc from cards63 c where k in ({ph})
            and batch=(select max(batch) from cards63 b where b.k=c.k)""",keys):
            prior_map[k]=json.loads(raw)
    olds=[]
    for k in keys:
        old=old_map.get(k)
        require(old,'条目已变化，重新开始')
        require(CHEMBL.fullmatch(k) and k==old['chembl'] and old['source']=='ChEMBL','仅支持原库公开 ChEMBL 主编号')
        olds.append(old)

    probe_n,use_fallback=_probe_chembl_or_fallback(cat,j,cursor,is_retry_pass)
    total_n=probe_n
    for old in olds:
        require(u.version(s['rev'])>=u.version(old['rev']),'ChEMBL 版本早于本地记录')

    if use_fallback:
        final_packets,new_defer,fn=_run_pubchem_fallback(cat,j,olds,prior_map,keys,attempts_map,is_retry_pass,timeout,workers,stop)
        total_n+=fn
        new_cursor=cursor if is_retry_pass else cursor+len(keys)
        new_retry_q=rest_q+new_defer
        nxt=None if (new_cursor>=total_keys and not new_retry_q) else (new_retry_q[0][0] if new_cursor>=total_keys else keys[-1])
        chem_state={'main69':new_cursor,'retry69':new_retry_q,'fallback_mode611':True,'fallback_via611':True,'chembl_down_until':j.get('chembl_down_until',0)}
        return final_packets,nxt,total_n,chem_state

    new_defer=[]
    results=[None]*len(keys)

    def defer_or_finalize(idx,old,stage_label,err):
        k=old['key']
        msg=stage_label+_short_err(err)
        tried=attempts_map[k]
        if is_retry_pass and tried>=MAX_DEFER_ATTEMPTS:
            results[idx]=_deferred_packet(old,msg,tried)
        else:
            new_defer.append([k,msg,tried+1])

    # Stage 1: concurrent Keep-Alive ChEMBL molecule fetches with per-record timeout isolation.
    def fetch_chembl(k):
        if stop and stop.is_set():raise InterruptedError('任务已中止')
        try:
            mol,n=_fetch_json_raw(u.CHEM+'molecule/'+k+'.json',timeout=timeout)
            return mol,n,None
        except InterruptedError:raise
        except HTTPError as err:
            if not isolate or err.code in (429,503):raise
            if _is_isolatable_err(err):return None,0,err
            raise
        except Exception as err:
            if isolate and _is_isolatable_err(err):return None,0,err
            raise

    mols=[]
    s1_errs=0;last_s1_err=None
    with ThreadPoolExecutor(max_workers=min(workers,len(keys))) as ex:
        for mol,n,err in ex.map(fetch_chembl,keys):
            mols.append((mol,err));total_n+=n
            if err is not None:s1_errs+=1;last_s1_err=err
    if stop and stop.is_set():raise InterruptedError('任务已中止')

    # If ChEMBL Stage 1 suffers an outage (>=80% fail), switch immediately to PubChem+Wikidata fallback!
    if isolate and not is_retry_pass and s1_errs and len(keys)>=4 and s1_errs*5>=len(keys)*4:
        _enter_fallback(cat,j)
        final_packets,new_defer,fn=_run_pubchem_fallback(cat,j,olds,prior_map,keys,attempts_map,is_retry_pass,timeout,workers,stop)
        total_n+=fn
        new_cursor=cursor+len(keys)
        new_retry_q=rest_q+new_defer
        nxt=None if (new_cursor>=total_keys and not new_retry_q) else (new_retry_q[0][0] if new_cursor>=total_keys else keys[-1])
        chem_state={'main69':new_cursor,'retry69':new_retry_q,'fallback_mode611':True,'fallback_via611':True,'chembl_down_until':j.get('chembl_down_until',0)}
        return final_packets,nxt,total_n,chem_state
    if not isolate and s1_errs and last_s1_err:
        raise last_s1_err

    stage2=[]
    rev=s['rev']
    for idx,(old,(mol,err)) in enumerate(zip(olds,mols)):
        if err is not None:
            defer_or_finalize(idx,old,'ChEMBL ',err)
            continue
        lvl,why,row,meta,syns=_parse_chembl(old,mol,rev)
        if lvl:
            results[idx]=(old,lvl,why,row,meta)
        else:
            stage2.append((idx,old,row,meta,syns))

    # Stage 2: single batched PubChem InChIKey -> CID/formula/MW/title POST (with single-GET fallback).
    stage3=[]
    if stage2:
        unique_iks=list(dict.fromkeys(x[3]['ik'] for x in stage2))
        props_map,pn,ik_errs=_pubchem_batch_props(unique_iks,stop=stop,timeout=timeout,workers=workers)
        total_n+=pn
        if stop and stop.is_set():raise InterruptedError('任务已中止')
        if not is_retry_pass and ik_errs:
            _check_outage(len(unique_iks),len(ik_errs),next(iter(ik_errs.values())),'PubChem')
        for idx,old,row,meta,syns in stage2:
            if meta['ik'] in ik_errs:
                defer_or_finalize(idx,old,'PubChem ',ik_errs[meta['ik']])
                continue
            bad=_apply_pubchem_hits(old,row,meta,props_map.get(meta['ik'],[]))
            if bad:
                results[idx]=(old,*bad)
            else:
                stage3.append((idx,old,row,meta,syns))

    # Stage 3: concurrent Keep-Alive PubChem pug_view?heading=CAS fetches with isolation.
    if stage3:
        def fetch_cas(cid):
            if stop and stop.is_set():raise InterruptedError('任务已中止')
            try:
                doc,n=_fetch_json_raw(PUB+'pug_view/data/compound/'+cid+'/JSON?heading=CAS',timeout=timeout)
                return doc,n,None
            except InterruptedError:raise
            except HTTPError as err:
                if not isolate or err.code in (429,503):raise
                if _is_isolatable_err(err):return None,0,err
                raise
            except Exception as err:
                if isolate and _is_isolatable_err(err):return None,0,err
                raise

        unique_cids=list(dict.fromkeys(x[3]['cid'] for x in stage3))
        cas_docs={};cas_errs={}
        with ThreadPoolExecutor(max_workers=min(workers,len(unique_cids))) as ex:
            for cid,(doc,n,err) in zip(unique_cids,ex.map(fetch_cas,unique_cids)):
                if err is not None:cas_errs[cid]=err
                else:cas_docs[cid]=doc;total_n+=n
        if stop and stop.is_set():raise InterruptedError('任务已中止')
        if not is_retry_pass and cas_errs:
            _check_outage(len(unique_cids),len(cas_errs),next(iter(cas_errs.values())),'PubChem CAS')
        for idx,old,row,meta,syns in stage3:
            if meta['cid'] in cas_errs:
                defer_or_finalize(idx,old,'PubChem CAS ',cas_errs[meta['cid']])
                continue
            rank,why,row,meta=_apply_cas_doc(old,row,meta,syns,cas_docs[meta['cid']])
            results[idx]=(old,rank,why,row,meta)

    final_packets,bn=_finalize_and_bilingual(cat,j,olds,prior_map,results,stop)
    total_n+=bn
    new_cursor=cursor if is_retry_pass else cursor+len(keys)
    new_retry_q=rest_q+new_defer
    nxt=None if (new_cursor>=total_keys and not new_retry_q) else (new_retry_q[0][0] if new_cursor>=total_keys else keys[-1])
    chem_state={'main69':new_cursor,'retry69':new_retry_q,'fallback_mode611':False,'fallback_via611':bool(j.get('fallback_via611')),'chembl_down_until':0}
    return final_packets,nxt,total_n,chem_state

def download(cat,j):
    packets,nxt,used,state=download_batch(cat,j,batch_size=1,isolate=False)
    j['bytes']+=used
    j['main69']=state['main69'];j['retry69']=state['retry69']
    return packets[0],nxt

def stage(c,cat,j,packet):
    old,rank,why,row,meta=packet
    s=j['stats']['compound'];k=old['key']
    if meta.get('deferred69'):
        s['B']+=1;s['done']+=1;s['skipped69']=s.get('skipped69',0)+1;j['lastKey']=k
        row={f:old[f] for f in FIELDS};row['_meta']=meta
        u.change(c,j,'compound',k,'B',why,old,row,'待补查')
        return
    c.execute('create table if not exists seen63(j integer,field text,value text,k text,primary key(j,field,value))')
    if rank in ('A','B'):
        base,issue=u.grade('compound',row)
        if base not in ('A','B'):rank,why=base,issue
    if rank in ('A','B'):
        for field,value in [('cid',row['cid']),('cas',row['cas']),('ik',meta['ik'])]:
            if not value:continue
            if field=='ik':
                other=has(cat) and cat.execute('select k from cards63 where ik=? and k!=? and batch=(select max(batch) from cards63 b where b.k=cards63.k)',(value,k)).fetchone()
            else:other=cat.execute("select key from items where "+field+"!='' and "+field+"=? and key!=?",(value,k)).fetchone()
            if other:
                rank,why='C',field+' 已关联其他编号 '+other[0];break
            prev=c.execute('select k from seen63 where j=? and field=? and value=?',(j['id'],field,value)).fetchone()
            if prev:
                reason='批内重复 '+field+'，关联 '+prev[0]+' 和 '+k
                rank,why='C',reason
                r=c.execute("select level,proposal,prior from changes where j=? and k=? and level in ('A','B')",(j['id'],prev[0])).fetchone()
                if r:
                    s[r[0]]-=1;s['C']+=1;s['changed']-=1
                    c.execute("update changes set level='C',reason=?,decision='仅检查' where j=? and k=?",(reason,j['id'],prev[0]))
                break
            c.execute('insert into seen63 values(?,?,?,?)',(j['id'],field,value,k))
    ok=rank in ('A','B') and not meta.get('unchanged64')
    if not ok:row={f:old[f] for f in FIELDS}
    if ok and meta.get('zh'):s['zh']=s.get('zh',0)+1
    if ok and meta.get('zhId') and meta.get('zhSource')=='Wikidata 中文标签':s['webzh']=s.get('webzh',0)+1
    row['_meta']=meta
    s[rank]+=1;s['done']+=1;s['changed']+=int(ok);j['lastKey']=k
    for f in ('cas','cid'):s[f]+=int(bool(row[f]))
    u.change(c,j,'compound',k,rank,why,old,row,'' if ok else '暂无新增' if rank in ('A','B') else '仅检查')

def stage_batch(c,cat,j,packets):
    for pkt in packets:
        stage(c,cat,j,pkt)

def prepare(c,j,d,user):
    require(fill64.specially(j) and j['state']=='待审核' and j['id']==d.get('id'),'请刷新当前审核批次')
    item=c.execute("select proposal,prior from changes where id=? and j=? and g='compound' and level in ('A','B') and decision in ('','保留')",(d.get('row'),j['id'])).fetchone()
    require(item,'此行不允许入库')
    new,old=map(json.loads,item)
    if d.get('skip') is True:
        c.execute("update changes set decision='保留',actor=? where id=?",(user,d['row']));return
    zh=d.get('zh','').strip();extra=d.get('custom','').strip();group=d.get('category')
    require(zh==clean(zh,100) and (not zh or re.search('[\u3400-\u9fff]',zh)),'中文名需含汉字且不超过 100 字')
    require(extra==clean(extra,400) and group in GROUPS+['最高阶段 4'],'别名或分类无效')
    meta=new['_meta']
    if zh!=meta.get('zh',''):
        meta.update(zhSource='人工标注',zhNote='已由本机管理员修改')
    meta.update(zh=zh,custom=extra,category=group,manual=user)
    new['aliases']=fill64.combine(old['aliases'],[x for x in [zh,*re.split('[;；]',extra),meta['english'],meta['title'],*meta['synonyms']] if x and fill64.norm(x)!=fill64.norm(old['name'])])
    require(len(new['aliases'])<=8192,'别名过长')
    c.execute("update changes set decision='',actor=?,proposal=? where id=?",(user,u.dump(new),d['row']))

def verify(cat,old,new,k):
    row=cat.execute("select * from items where grp='compound' and key=?",(k,)).fetchone()
    require(row and tuple(old.get(x) for x in ('grp',*FIELDS,'source','rev'))==row,'本地记录已变化，请重新核对')
    require(all(new[f]==old[f] for f in FIELDS if f not in ('cas','cid','aliases')),'保护本地主编号和名称')
    meta=new['_meta']
    require(set(old['aliases'].split('|'))-set(new['aliases'].split('|'))<={''},'不移除已有别名')
    require(meta['cid']==new['cid'] and meta['chembl']==k and meta['ik']==meta['pcKey'] and KEY.fullmatch(meta['ik']),'结构或编号复检失败')
    for f in ('cas','cid'):
        require(not old[f] or new[f]==old[f],'不覆盖已有外部编号')
        require(not new[f] or not cat.execute("select 1 from items where "+f+"!='' and "+f+"=? and key!=?",(new[f],k)).fetchone(),'外部编号已占用')
    if new['cas'] and not old['cas']:require(new['cas']==meta['verifiedCAS'] and cas_ok(new['cas']),'CAS 未核实')
    return meta

def store(cat,bid,cards):
    cat.execute('create table if not exists cards63(batch integer,k text,ik text,doc text,primary key(batch,k))')
    cat.execute('create index if not exists card63_key on cards63(k,batch)')
    cat.execute('create index if not exists card63_ik on cards63(ik)')
    cat.executemany('insert into cards63 values(?,?,?,?)',[(bid,k,m['ik'],u.dump(m)) for k,m in cards.items()])

def search(db,d):
    q=str(d.get('q','')).strip().casefold()[:120]
    group=d.get('category','');off=d.get('offset',0)
    require(type(off)==int and 0<=off<=1000000 and group in GROUPS+['','最高阶段 4','未补全'],'筛选无效')
    with closing(db.connect()) as cat:
        cards=has(cat)
        join='left join cards63 z on z.k=i.key and z.batch=(select max(batch) from cards63 where k=i.key)' if cards else ''
        col='z.doc' if cards else 'null'
        results=[];n=0;ready=0
        for k,name,cas,cid,alias,src,raw in cat.execute("select i.key,i.name,i.cas,i.cid,i.aliases,i.source,"+col+" from items i "+join+" where i.grp='compound' order by i.key"):
            m=json.loads(raw) if raw else {}
            if m.get('cid') and m['cid']!=cid:m={}
            if m:ready+=1
            category=m.get('category') or ('未补全' if src=='ChEMBL' else '其他公开化合物' if src=='PubChem' else '未补全')
            if group and category!=group and not (group=='天然产物' and m.get('natural')):continue
            if q and not any(q in x.casefold() for x in (k,name,cas,cid,alias,m.get('formula',''),m.get('ik',''),m.get('zh',''),m.get('english',''))):continue
            if off<=n<off+20:results.append(dict(key=k,name=name,cas=cas,cid=cid,category=category,aliases=alias,meta=m))
            n+=1
    return dict(rows=results,total=n,ready=ready)
