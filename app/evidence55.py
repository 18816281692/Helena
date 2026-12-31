"""Manually transcribed experimental literature, never substituted for predictions.

DrugLab 0.6.7: unlocked for all compounds in the current task version (not limited to the
three legacy reference molecules). Still strictly isolated in table `measured55`.
"""
import re, secrets
import accounts, connectors
from catalog import stamp, require
from admet_ref import LIMITS

SCHEMA = """CREATE TABLE IF NOT EXISTS measured55(
 uid TEXT PRIMARY KEY,task TEXT,ver INTEGER,compound TEXT,endpoint TEXT,reading TEXT,unit TEXT,ref TEXT,
 conditions TEXT,at TEXT,actor TEXT,revoked TEXT DEFAULT NULL);
 CREATE INDEX IF NOT EXISTS observations55 ON measured55(task,ver);"""


def entries(c, t):
    return [
        dict(x)
        for x in c.execute(
            'SELECT uid,compound,endpoint,reading,unit,ref,conditions,at '
            'FROM measured55 WHERE task=? AND ver=? AND revoked IS NULL ORDER BY rowid DESC',
            (t['id'], t['version']),
        )
    ]


def change(db, c, d, u):
    t = connectors.task(db, d)
    tid, v = t['id'], t['version']
    if d['op'] == 'run.retract':
        uid = accounts.clean(d, 'uid', 24)
        updated = c.execute(
            'UPDATE measured55 SET revoked=? WHERE uid=? AND task=? AND ver=? AND revoked IS NULL',
            (stamp(), uid, tid, v),
        )
        require(updated.rowcount == 1, '条目不存在或已撤回')
    else:
        require(d.get('confirmed') is True, '请核对实测数据的原文')
        key = accounts.clean(d, 'compound', 80)
        endpoint = accounts.clean(d, 'endpoint', 60)
        require(
            endpoint in LIMITS and any(i['group'] == 'compound' and i['key'] == key for i in t['items']),
            '条目不属于该任务版本或指标无效',
        )
        reading = accounts.clean(d, 'reading', 64)
        unit = accounts.clean(d, 'unit', 32)
        ref = accounts.clean(d, 'ref', 180)
        conditions = accounts.clean(d, 'conditions', 240)
        require(
            re.fullmatch(r'(?:10\.[0-9]{4,9}/\S+|PMID\s*:?\s*[1-9][0-9]{0,8})', ref, re.I),
            '请填写 DOI（10.…/…）或 PMID 编号（PMID:…）',
        )
        require(len(entries(c, t)) < 150, '本版本实测记录已达 150 条')
        uid = secrets.token_hex(10)
        c.execute(
            'INSERT INTO measured55 VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL)',
            (uid, tid, v, key, endpoint, reading, unit, ref, conditions, stamp(), u['login']),
        )
    accounts.record(c, u['login'], d['op'], tid + ' / ' + uid)
    return dict(ok=True)
