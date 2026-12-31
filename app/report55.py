"""Offline, non-executable Excel and printable reports for DrugLab 0.6.7.

Includes ADMET-AI predictions (grouped by A/D/M/E/T with model version, raw value,
applicability scope, and validation anomaly), optional cached RDKit druggability
metrics on a separate sheet, and independent manual literature records.
"""
from base64 import b64encode
from html import escape
from io import BytesIO
import re, zipfile
from catalog import require, stamp
import connectors, audit55, evidence55, chemcore67
from admet_ref import LIMITS, MAX_BATCH

CATEGORIES = [
    ('A', '吸收（A）'),
    ('D', '分布（D）'),
    ('M', '代谢（M）'),
    ('E', '排泄（E）'),
    ('T', '毒性（T）'),
    ('Q', '成药性（RDKit）'),
]
CATEGORY_LABELS = dict(CATEGORIES)

FIELDS = {
    'HIA_Hou': ['肠道吸收', '分数', '人体肠道吸收分类分数，不能换算成吸收百分比。'],
    'PPBR_AZ': ['血浆蛋白结合率', '%', '模型估计的血浆蛋白结合比例。'],
    'BBB_Martins': ['血脑屏障通透性', '分数', '血脑屏障通透性分类分数，不表示脑内浓度。'],
    'CYP3A4_Veith': ['CYP3A4 抑制', '分数', '酶抑制分类分数，不提供抑制常数。'],
    'Clearance_Microsome_AZ': ['微粒体清除率', 'µL/min/mg', '按微粒体蛋白质量归一的预测清除率。'],
    'Half_Life_Obach': ['半衰期', 'h', '半衰期的回归估计，不用于确定给药间隔。'],
    'hERG': ['hERG 阻断', '分数', '离子通道阻断分类分数，不能据此判定临床心脏风险。'],
    'DILI': ['药物性肝损伤', '分数', '肝损伤分类分数，不表示临床发生率。'],
    'AMES': ['Ames 致突变性', '分数', 'Ames 试验结果分类分数，需独立实验核实。'],
}
assert set(FIELDS) == set(LIMITS)

FIELD_META = {
    'HIA_Hou': dict(category='A', species='人', scope='分类分数 0–1；未量化适用域'),
    'PPBR_AZ': dict(category='D', species='人', scope='0–100%；未量化适用域'),
    'BBB_Martins': dict(category='D', species='人', scope='分类分数 0–1；未量化适用域'),
    'CYP3A4_Veith': dict(category='M', species='人', scope='分类分数 0–1；未量化适用域'),
    'Clearance_Microsome_AZ': dict(category='E', species='人', scope='连续值 ≥0；未量化适用域'),
    'Half_Life_Obach': dict(category='E', species='人', scope='连续值 ≥0；未量化适用域'),
    'hERG': dict(category='T', species='人', scope='分类分数 0–1；未量化适用域'),
    'DILI': dict(category='T', species='人', scope='分类分数 0–1；未量化适用域'),
    'AMES': dict(category='T', species='鼠伤寒沙门氏菌', scope='分类分数 0–1；未量化适用域'),
}

DRUG_FIELDS = [
    ('mw', '分子量 (MW)', 'g/mol', 'Lipinski 参考 ≤ 500'),
    ('exact_mw', '精确分子量', 'Da', '单同位素质量'),
    ('logp', 'LogP', '无量纲', 'Wildman-Crippen；Lipinski 参考 ≤ 5'),
    ('tpsa', 'TPSA', 'Å²', 'Veber 参考 ≤ 140'),
    ('hbd', '氢键供体 (HBD)', '个', 'Lipinski 参考 ≤ 5'),
    ('hba', '氢键受体 (HBA)', '个', 'Lipinski 参考 ≤ 10'),
    ('rotb', '可旋转键', '个', 'Veber 参考 ≤ 10'),
    ('rings', '环数', '个', '含芳环与脂环'),
    ('arom_rings', '芳香环数', '个', '分子骨架参考'),
    ('fsp3', 'Fsp3', '比例', 'sp³ 碳占比（0–1）'),
    ('heavy_atoms', '重原子数', '个', '不含氢原子'),
    ('qed', 'QED 类药性', '0–1', '定量类药性估计'),
    ('sa', 'SA 合成可及性', '1–10', '越低通常越易合成'),
    ('lipinski_violations', 'Lipinski 违背项', '项', '≤ 1 项通常视为通过'),
    ('lipinski_pass', 'Lipinski 五规则', '判定', '基于 MW/LogP/HBD/HBA'),
    ('veber_pass', 'Veber 规则', '判定', '基于可旋转键与 TPSA'),
    ('chiral_total', '手性中心数', '个', '甾体分子重点核对'),
    ('chiral_unassigned', '未指定手性中心', '个', '大于 0 时提示核对立体构型'),
]

for key, field in FIELDS.items():
    field[2] += ('模型字段标注鼠伤寒沙门氏菌试验。' if key == 'AMES' else '模型字段物种标注为人。')

NOTE = '仅供研究参考。分类分数范围为 0 至 1。未评价模型适用域，结果未经实验验证，不可单独作为临床风险、安全性或用药依据。组合任务仅展示单体。'
SCOPE = (
    f'支持经过结构核验的项目分子（单批 ≤ {MAX_BATCH} 条，来源为 cards63 跨库资料卡、审核通过的 curation56 补录或内置参考），'
    '可按需筛选仅提交 6-6-6-5 甾体类分子；原 3 个内置参考分子保留用于模型自检（--verify）与历史结果兼容。'
    '模型字段以人类终点和 Ames 细菌试验为主；选择小鼠蛋白不会使模型输出变成小鼠实测或小鼠专用预测。'
    '当前接口不提供单分子置信区间、训练集距离或适用域判定。数值校验仅检查格式与范围，不能评定可靠程度。'
)


def clean(s):
    return escape(re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]', '', str(s)))


def enrich(x):
    if x.get('checks'):
        return
    x['checks'] = {row['compound']: {k: audit55.legacy(row.get(k)) for k in FIELDS} for row in x.get('rows', [])}


def _col_ref(idx):
    s = ''
    n = idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        s = chr(65 + rem) + s
    return s


def sheets(t, x, measurements, drug_map=None):
    enrich(x)
    now = stamp()
    source = {m['key']: m for m in t['items'] if m['group'] == 'compound'}
    meta = [
        ['记录项', '内容'],
        ['任务', t['title']],
        ['任务编号', t['id']],
        ['版本', t['version']],
        ['作业编号', x['job']],
        ['来源', '台式机模型预测'],
        ['模型', x['model']],
        ['运行环境', x.get('runner', '旧版记录，未保存运行环境')],
        ['提交时间', x.get('submitted', '未记录')],
        ['启动时间', x.get('started', '未记录')],
        ['记录时间', x['seen']],
        ['导出时间', now],
        ['输入签名 SHA-256', x.get('signature', '未记录')],
        ['请求文件 SHA-256', x.get('requestHash', '未记录')],
        ['结果文件 SHA-256', x.get('files', {}).get('request.result.json', '未记录')],
        ['字段说明来源', 'ADMET-AI 2.0.1 · admet.csv；成药性来自独立 RDKit 缓存（如有）'],
        ['预测可信度', '未量化。分类分数不等于可信度。'],
        ['适用范围', SCOPE],
        ['研究提示', NOTE],
        ['实测来源', '用户据文献录入，系统未核实。条件、单位及终点定义可能不同，请勿直接比较。'],
    ]
    if x.get('excluded67'):
        for ex in x['excluded67']:
            meta.append(['已排除条目 · ' + str(ex.get('key', '')), str(ex.get('reason', ''))])

    out = [['分类', '化合物 ID', '名称', '预测指标', '模型与版本', '原始输出（文本）', '校验后数值', '单位', '适用范围', '校验结果及原因', '原字段', '说明']]
    for row in x['rows']:
        k = row['compound']
        m = source.get(k, {})
        sm = (x.get('structure_meta67') or {}).get(k) or {}
        meta.append([k + ' · 目录快照', f"{m.get('source', '—')} {m.get('rev', '—')} · {m.get('signature', '—')}"])
        if sm:
            meta.append([k + ' · 结构来源', f"{sm.get('source', '—')} {sm.get('rev', '—')} · InChIKey={sm.get('inchikey', '—')}"])
        for key, (label, unit, helptext) in FIELDS.items():
            fm = FIELD_META[key]
            item = x['checks'][k][key]
            v = item['value']
            raw = item['raw'] if item['raw'] is not None else ('旧版未保留' if item.get('legacy') else '未返回')
            out.append([
                CATEGORY_LABELS[fm['category']],
                k,
                m.get('name', '—'),
                label,
                x['model'],
                raw,
                v if v is not None else '',
                unit,
                fm['scope'],
                item['reason'] or '通过数值校验',
                key,
                helptext,
            ])

    drug_rows = [['化合物 ID', '名称', '指标', '数值', '单位', '来源与版本', '参考说明', '结构状态 / 提示']]
    if drug_map:
        for row in x['rows']:
            k = row['compound']
            p = drug_map.get(k)
            if not p:
                continue
            desc = p.get('descriptors') or {}
            warn_text = '；'.join(p.get('warnings') or []) or p.get('error') or '正常'
            ver = 'RDKit ' + str(p.get('rdkit_ver') or 'unknown')
            name = source.get(k, {}).get('name', '—')
            for fk, flabel, funit, fnote in DRUG_FIELDS:
                fv = desc.get(fk)
                if type(fv) == bool:
                    disp = '通过' if fv else '未通过'
                elif fv is None:
                    disp = ''
                else:
                    disp = fv
                drug_rows.append([k, name, flabel, disp, funit, ver, fnote, warn_text])
    if len(drug_rows) == 1:
        drug_rows.append(['暂无已缓存的 RDKit 成药性档案（可在分子档案或评价栏中触发计算）'])

    literature = [['化合物 ID', '实测指标', '原文记录值', '原文单位', '文献来源', '实验条件及定位', '录入时间', '核实状态']]
    for m in measurements:
        literature.append([m['compound'], FIELDS[m['endpoint']][0], m['reading'], m['unit'], m['ref'], m['conditions'], m['at'], '人工录入，系统未核实'])
    if len(literature) == 1:
        literature.append(['尚未录入文献实测值'])

    return [
        ('模型预测', out, [14, 18, 22, 20, 18, 24, 18, 14, 28, 36, 26, 56]),
        ('成药性（RDKit）', drug_rows, [18, 22, 20, 16, 12, 18, 28, 42]),
        ('计算溯源', meta, [32, 106]),
        ('文献实测', literature, [19, 22, 26, 20, 45, 58, 30, 29]),
    ]


def workbook(tables):
    stream = BytesIO()
    main = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    rel = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    pkg = 'http://schemas.openxmlformats.org/package/2006/relationships'
    typ = 'application/vnd.openxmlformats-officedocument.spreadsheetml.'
    with zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED) as z:
        def add(path, s):
            z.writestr(path, '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' + s)
        add('_rels/.rels', f'<Relationships xmlns="{pkg}"><Relationship Id="rId1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        parts = [('workbook.xml', 'sheet.main'), ('styles.xml', 'styles')]
        sheets_xml = ''
        rels = f'<Relationship Id="rId0" Type="{rel}/styles" Target="styles.xml"/>'
        for idx, (name, rows, widths) in enumerate(tables, 1):
            path = f'worksheets/sheet{idx}.xml'
            parts.append((path, 'worksheet'))
            sheets_xml += f'<sheet name="{clean(name)}" sheetId="{idx}" r:id="rId{idx}"/>'
            rels += f'<Relationship Id="rId{idx}" Type="{rel}/worksheet" Target="{path}"/>'
            cols = ''.join(f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths, 1))
            grid = []
            for i, row in enumerate(rows, 1):
                cells = ''
                for j, val in enumerate(row):
                    ref = _col_ref(j) + str(i)
                    if type(val) in (int, float):
                        cells += f'<c r="{ref}" s="0"><v>{val}</v></c>'
                    else:
                        cells += f'<c r="{ref}" s="{1 if i == 1 else 0}" t="inlineStr"><is><t xml:space="preserve">{clean(val)}</t></is></c>'
                grid.append(f'<row r="{i}" ht="{26 if i == 1 else 64 if idx == 3 else 48}" customHeight="1">{cells}</row>')
            last_col = _col_ref(len(widths) - 1)
            filt = f'<autoFilter ref="A1:{last_col}{len(rows)}"/>' if idx == 1 else ''
            add('xl/' + path, f'<worksheet xmlns="{main}"><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews><cols>{cols}</cols><sheetData>' + ''.join(grid) + '</sheetData>' + filt + '</worksheet>')
        add('xl/workbook.xml', f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets>{sheets_xml}</sheets></workbook>')
        add('xl/_rels/workbook.xml.rels', f'<Relationships xmlns="{pkg}">{rels}</Relationships>')
        add('xl/styles.xml', f'''<styleSheet xmlns="{main}">
<fonts count="2"><font><sz val="11"/><name val="Microsoft YaHei"/></font><font><b/><color rgb="FFFFFFFF"/><sz val="11"/><name val="Microsoft YaHei"/></font></fonts>
<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FF163762"/><bgColor indexed="64"/></patternFill></fill></fills>
<borders count="1"><border/></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf><xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1" applyAlignment="1"><alignment vertical="center"/></xf></cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>''')
        add('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>' + ''.join(f'<Override PartName="/xl/{path}" ContentType="{typ}{kind}+xml"/>' for path, kind in parts) + '</Types>')
    return stream.getvalue()


def printable(tables):
    html = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>DrugLab · ADMET 与成药性评价报告</title>
<style>body{margin:4% auto;max-width:1180px;padding:0 3%;color:#173150;font:14px/1.6 'Microsoft YaHei',sans-serif}header{border-top:6px solid #214db1;padding-top:14px;color:#214db1}h1{margin:8px 0}h2{margin-top:32px}td,th{padding:8px;border-bottom:1px solid #dae4ed;text-align:left;overflow-wrap:anywhere}th{background:#edf4fc}table{border-collapse:collapse;width:100%}tr{break-inside:avoid}p{color:#586881}td:nth-child(7){font-variant-numeric:tabular-nums;color:#164898}section{overflow:auto}@media print{body{font-size:9.5pt}section{overflow:visible}h2{break-after:avoid}@page{size:A4 landscape;margin:10mm}}</style>"""
    meta = dict(tables[2][1])
    html += '<header>DrugLab 0.6.12　／　' + clean(meta['模型']) + '　／　' + clean(meta['作业编号']) + '</header><h1>' + clean(meta['任务']) + ' · V' + str(meta['版本']) + '</h1><p>' + NOTE + '</p>'
    for name, rows, _ in tables:
        if name == '文献实测':
            html += '<p>以下为同一任务版本的人工摘录，独立于模型输出。请核对原文、实验条件和单位。</p>'
        if name == '成药性（RDKit）':
            html += '<p>以下为独立 RDKit 分子档案缓存计算的理化与成药性指标，与 ADMET-AI 模型输出分开记录。</p>'
        html += '<h2>' + name + '</h2><section><table><thead><tr>' + ''.join('<th>' + clean(s) + '</th>' for s in rows[0]) + '</tr></thead><tbody>'
        for row in rows[1:]:
            html += '<tr>' + ''.join('<td>' + clean(format(v, '.7g') if type(v) == float else v if v != '' else '—') + '</td>' for v in row) + '</tr>'
        html += '</tbody></table></section>'
    return (html + '</html>').encode('utf8')


def export(db, d, c):
    t = connectors.task(db, d)
    job = d.get('job')
    fmt = d.get('format')
    require(isinstance(job, str) and re.fullmatch('AD-[0-9a-f]{12}', job) and fmt in ('xlsx', 'html'), '导出参数错误')
    found = connectors.load(db, t, 'admet', job)
    require(found and found[0]['state'] in ('已完成', '未通过校验') and found[0]['rows'], '本版本暂无可导出的预测值')
    compounds = [r['compound'] for r in found[0]['rows']]
    drug_map = chemcore67.druggability_map(c, compounds)
    data = sheets(t, found[0], evidence55.entries(c, t), drug_map)
    b = (workbook if fmt == 'xlsx' else printable)(data)
    return dict(file=f"{t['id']}_V{t['version']}_{job}.{fmt}", content=b64encode(b).decode('ascii'))
