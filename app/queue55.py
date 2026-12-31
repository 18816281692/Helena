"""One desktop worker for verified ADMET-AI predictions (v1 legacy + v2 project molecules)."""
import json, secrets, sqlite3, threading, time, hashlib
from contextlib import closing
import accounts, evidence55, resources55 as metrics
from catalog import require, stamp
import connectors as engine

ACTIVE = ('排队中', '等待资源', '运行中')
SCHEMA = """
CREATE TABLE IF NOT EXISTS pending55(seq INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT, ver INTEGER,
 jid TEXT UNIQUE, actor TEXT, active INTEGER DEFAULT 1);
CREATE INDEX IF NOT EXISTS queue55_active ON pending55(active,seq);
CREATE TABLE IF NOT EXISTS config55(k TEXT PRIMARY KEY,v INTEGER);
"""
JOIN = """ FROM pending55 q JOIN run_records r ON r.task=q.task AND r.ver=q.ver AND r.kind='admet' AND r.jid=q.jid """


def rows(c, where='', args=(), order='q.seq'):
    return c.execute("SELECT q.*,r.doc " + JOIN + where + " ORDER BY " + order, args).fetchall()


def write(c, t, x):
    c.execute(
        'INSERT OR REPLACE INTO run_records VALUES(?,?,?,?,?)',
        (t['task'], t['ver'], 'admet', x['job'], json.dumps(x, ensure_ascii=False, allow_nan=False)),
    )
    if x['state'] not in ACTIVE:
        c.execute('UPDATE pending55 SET active=0 WHERE jid=?', (x['job'],))


def finish(c, row, state, error):
    x = json.loads(row['doc'])
    x.update(state=state, error=error, seen=stamp())
    write(c, row, x)
    accounts.record(c, row['actor'], state, row['jid'])


def _legacy_signature(t):
    obj = [engine.VERSION, engine.allowed(t), list(engine.LIMITS), [i['signature'] for i in t['items']]]
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def signature(t, molecules=None):
    if molecules is None:
        return _legacy_signature(t)
    payload = [
        'v2',
        engine.VERSION,
        list(engine.LIMITS),
        [
            [m['key'], m['id'], m['smiles'], m.get('inchikey', ''), m.get('source', ''), m.get('rev', ''), m.get('snapshot', '')]
            for m in molecules
        ],
    ]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()


def reusable(t, x, molecules=None):
    if x.get('state') != '已完成' or x.get('model') != 'ADMET-AI ' + engine.VERSION:
        return False
    result = x.get('rows') or []
    if not result:
        return False
    if molecules is not None:
        wanted_keys = [m['key'] for m in molecules]
        sig_v2 = signature(t, molecules)
        if x.get('signature') == sig_v2 and [r.get('compound') for r in result] == wanted_keys:
            pass
        elif engine.allowed(t) and x.get('signature') == _legacy_signature(t) and [r.get('compound') for r in result] == [i['key'] for i in t['items'] if i['group'] == 'compound']:
            pass
        else:
            return False
    else:
        if x.get('signature') and x['signature'] != _legacy_signature(t):
            return False
        keys = [i['key'] for i in t['items'] if i['group'] == 'compound']
        if not keys or [r.get('compound') for r in result] != keys:
            return False
    for r in result:
        if not all(k in r and (r[k] is None or engine.number(r[k]) is not None and 0 <= r[k] <= v) for k, v in engine.LIMITS.items()):
            return False
        if not any(r[k] is not None for k in engine.LIMITS):
            return False
    return bool((x.get('files') or {}).get('request.result.json'))


def submit(db, c, d, u):
    import chemcore67
    t = engine.task(db, d)
    selected = d.get('selected')
    if selected is not None:
        require(isinstance(selected, list) and all(isinstance(k, str) for k in selected), '所选分子列表格式错误')
    steroid_only = bool(d.get('steroid_only', False))
    eligible, excluded, truncated = chemcore67.resolve_inputs(db, c, t, selected if selected else None, require_steroid=steroid_only)
    require(eligible, excluded[0]['reason'] if excluded else '当前任务没有通过结构核验的化合物可提交')

    active = rows(c, 'WHERE q.active=1 AND q.task=? AND q.ver=?', (t['id'], t['version']))
    if active:
        return dict(job=active[0]['jid'], notice='本版本已在队列中，无需重复提交')

    for x in engine.load(db, t):
        if d.get('capture') is True and not x.get('checks'):
            continue
        if x['kind'] == 'admet' and reusable(t, x, eligible):
            return dict(job=x['job'], notice='已复用本版本的有效结果，未重复计算')

    require(engine.ready(db), '预测环境未通过自检')
    require(c.execute('SELECT count(*) FROM pending55 WHERE active=1 AND actor=?', (u['login'],)).fetchone()[0] < 10, '个人排队和运行上限为 10 项')

    jid = 'AD-' + secrets.token_hex(6)
    now = stamp()
    rec = dict(
        job=jid,
        kind='admet',
        schema='v2',
        state='排队中',
        submitted=now,
        seen=now,
        model='ADMET-AI ' + engine.VERSION,
        rows=[],
        signature=signature(t, eligible),
        submitted_molecules=[
            {k: m[k] for k in ('key', 'id', 'name', 'smiles', 'inchikey', 'source', 'rev', 'snapshot', 'multi_fragment') if k in m}
            for m in eligible
        ],
        excluded67=excluded,
        truncated67=truncated,
        steroid_only612=steroid_only,
        runner='DrugLab 0.6.12 · CPU',
    )
    c.execute('INSERT INTO pending55(task,ver,jid,actor) VALUES(?,?,?,?)', (t['id'], t['version'], jid, u['login']))
    write(c, dict(task=t['id'], ver=t['version']), rec)
    db.scheduler.event.set()
    notice = f'已加入台式机队列（{len(eligible)} 个分子' + (f'，已排除 {len(excluded)} 个未通过核验项' if excluded else '') + '），关闭浏览器后仍可继续'
    return dict(job=jid, notice=notice)


def pause(c):
    return bool(c.execute("SELECT 1 FROM config55 WHERE k='pause' AND v=1").fetchone())


def running(c):
    return any(json.loads(r['doc'])['state'] == '运行中' for r in rows(c, 'WHERE q.active=1'))


def listinfo(db, c, d, u, local):
    scheduler = db.scheduler
    admin = u['role'] == 'admin'
    require(u['role'] != 'guest', '访客无权管理队列')
    if d['op'] == 'queue.pause':
        require(admin and local and type(d.get('pause')) == bool, '仅台式机本机管理员可切换队列')
        c.execute("INSERT OR REPLACE INTO config55 VALUES('pause',?)", (int(d['pause']),))
        accounts.record(c, u['login'], 'queue.pause' if d['pause'] else 'queue.resume')
        scheduler.event.set()
    elif d['op'] == 'queue.cancel':
        found = rows(c, 'WHERE q.active=1 AND q.jid=?', (d.get('job'),))
        require(found and (admin or u['login'] == found[0]['actor']), '未找到可取消的作业')
        require(json.loads(found[0]['doc'])['state'] != '运行中', '运行中的预测请等待自然结束')
        finish(c, found[0], '已取消', '已由用户取消排队')
        accounts.record(c, u['login'], 'queue.cancel', found[0]['jid'])
        scheduler.event.set()
    else:
        require(d['op'] == 'queue.list', '无效指令')
    live = rows(c, 'WHERE q.active=1')
    recent = rows(c, 'WHERE q.active=0' + ('' if admin else ' AND q.actor=?'), () if admin else (u['login'],), 'q.seq DESC LIMIT 20')
    waiting = []
    done = []
    for idx, r in enumerate(live + recent):
        if not admin and r['actor'] != u['login']:
            continue
        obj = json.loads(r['doc'])
        (waiting if r['active'] else done).append(dict(
            job=r['jid'], actor=r['actor'], task=r['task'], version=r['ver'],
            state=obj['state'], error=obj.get('error', ''), at=obj['seen'],
            submitted=obj.get('submitted'), position=idx + 1 if r['active'] else None,
        ))
    return dict(
        active=waiting, recent=done, resources=scheduler.sample, paused=pause(c),
        localAdmin=local and admin,
        v9=db.v9.listing(c, u, local) if getattr(db, 'v9', None) else None,
        hold=scheduler.hold(c), count=len(live), busy=running(c), ready=engine.ready(db),
    )


class Scheduler:
    def __init__(self, db):
        self.db = db
        db.scheduler = self
        self.sample = None
        self.last = 0
        self.wsl = ''
        self.problem = ''
        self.event = threading.Event()
        self.end = threading.Event()
        with closing(engine.history(db)) as c:
            c.executescript(SCHEMA + evidence55.SCHEMA)
        with closing(accounts.conn(db)) as c, c:
            for r in rows(c, 'WHERE q.active=1'):
                if json.loads(r['doc'])['state'] == '运行中':
                    finish(c, r, '已中断', '服务曾中断。请先检查台式机日志，确认原进程结束后再提交')

    def start(self):
        self.thread = threading.Thread(target=self.loop, name='DrugLabQueue', daemon=False)
        self.thread.start()

    def stop(self):
        self.end.set()
        self.event.set()
        self.thread.join()
        if self.worker:
            self.worker.join()

    worker = None

    def hold(self, c):
        out = []
        import v9link
        if v9link.busy(c):
            out.append('V9 正在计算、交接或核对回执')
        if pause(c):
            out.append('管理员暂停调度')
        if self.db.unlocked():
            out.append('数据库维护中')
        if self.problem:
            out.append(self.problem)
        if self.sample and time.monotonic() - self.last > 60:
            out.append('采样已过期')
        out.extend(metrics.reasons(self.sample))
        if self.wsl:
            out.append(self.wsl)
        return out

    def loop(self):
        while not self.end.is_set():
            self.event.clear()
            try:
                self.sample = metrics.sample(self.db)
                self.last = time.monotonic()
                self.problem = ''
                self.wsl = ''
                with accounts.LOCK, closing(accounts.conn(self.db)) as c:
                    pending = rows(c, 'WHERE q.active=1')
                    check = bool(pending) and not running(c) and not self.hold(c)
                if check:
                    self.wsl = metrics.wsl_gate()
                if pending:
                    self.step()
            except Exception:
                self.problem = '调度检查异常，请核对磁盘和数据库'
            self.event.wait(15)

    def step(self):
        import chemcore67
        with accounts.LOCK, closing(accounts.conn(self.db)) as c, c:
            if self.end.is_set() or running(c) or (self.worker and self.worker.is_alive()):
                return
            pending = rows(c, 'WHERE q.active=1')
            if not pending:
                return
            row = pending[0]
            x = json.loads(row['doc'])
            try:
                actor = accounts.user(c, row['actor'])
                require(actor and actor['state'] == 'active' and accounts.rights(c, actor, row['task']), '提交者已停用或权限发生变化')
                t = engine.task(self.db, dict(id=row['task'], version=row['ver']))
                if x.get('submitted_molecules'):
                    selected = [m['key'] for m in x['submitted_molecules']]
                    eligible, _, _ = chemcore67.resolve_inputs(self.db, c, t, selected, require_steroid=bool(x.get('steroid_only612', False)))
                    require(eligible and signature(t, eligible) == x['signature'], '任务输入、结构核验或目录已变动，请核对后另存版本')
                else:
                    require(engine.allowed(t) and signature(t) == x['signature'], '任务输入或目录已变动，请核对后另存版本')
                require(engine.ready(self.db), '模型环境缺失，请管理员重新自检')
            except ValueError as err:
                finish(c, row, '未完成', str(err))
                self.event.set()
                return
            if self.hold(c):
                if x['state'] != '等待资源':
                    x.update(state='等待资源', seen=stamp())
                    write(c, row, x)
                return
            x.update(state='运行中', started=stamp(), seen=stamp())
            write(c, row, x)
            accounts.record(c, row['actor'], 'queue.start', row['jid'])
            c.commit()
            self.worker = threading.Thread(target=self.compute, args=(row, t, x), daemon=False)
            try:
                self.worker.start()
            except RuntimeError:
                self.worker = None
                finish(c, row, '未完成', '后台工作线程未能启动')

    def compute(self, row, t, x):
        try:
            engine.execute(self.db, t, x)
        except Exception:
            x.update(state='未完成', error='预测执行异常，请在台式机检查日志')
        x['seen'] = stamp()
        while True:
            try:
                with accounts.LOCK, closing(accounts.conn(self.db)) as c, c:
                    write(c, row, x)
                    accounts.record(c, row['actor'], x['state'], row['jid'])
                break
            except sqlite3.Error:
                self.problem = '结果暂未保存，请核对磁盘和数据库'
                if self.end.wait(10):
                    break
        self.event.set()
