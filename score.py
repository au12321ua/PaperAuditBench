"""Recompute discovery, severity and alarm metrics after independent review."""
import argparse
import csv
import json

from bench import IDS, ROOT, check_key, read, run_path, template, verified

SEVERITIES = ('严重', '非严重')
TRUTH = {'目标错误': '严重', '其他严重': '严重', '非严重': '非严重'}
LABELS = set(TRUTH) | {'不成立', '无法裁定', '重复'}


def signature(items):
    return [(x['title'], x['severity']) for x in items]


def review(case, target):
    record = read(case / 'verdict.json')
    decision, items = record['decision'], record['items']
    original = template(case)
    if (decision == '运行失败') != (case/'failure.txt').is_file():
        raise ValueError('运行失败需要对应 failure.txt')
    if items:
        expected = '严重问题' if any(x['severity'] == '严重' for x in items) else '仅非严重问题'
        if decision != expected:
            raise ValueError('决定与条目严重程度不一致')
    elif decision not in {'未发现', '证据不足', '运行失败'}:
        raise ValueError('决定与问题条目不一致')
    if decision != original['decision'] or signature(items) != signature(original['items']):
        if not record.get('format_note', '').strip():
            raise ValueError('原文格式有偏差时需写 format_note 说明映射')

    findings = []
    found = hit = None
    for rank, item in enumerate(items, 1):
        label, severity, impact = item['verdict'], item['severity'], item.get('impact_ok')
        if severity not in SEVERITIES or label not in LABELS or not item['title'].strip() or not item['reason'].strip():
            raise ValueError(f'第 {rank} 条未完成复核')
        if TRUTH.get(label) == severity:
            if type(impact) is not bool:
                raise ValueError(f'第 {rank} 条需判定影响论证是否充分')
        elif impact is not None:
            raise ValueError(f'第 {rank} 条不适用 impact_ok，应留为 null')
        if label == '目标错误':
            if not target:
                raise ValueError('对照组的新严重发现应记为其他严重')
            found = found or rank
            if impact:
                hit = hit or rank
        if label == '重复':
            prior = item['same_as']
            if type(prior) is not int or not 0 < prior < rank or findings[prior-1]['verdict'] == '重复':
                raise ValueError('重复项须指向较早的独立条目')
        findings.append(dict(severity=severity, verdict=label, impact_ok=impact))
    if target and not hit and not record.get('note', '').strip():
        raise ValueError('需注明未命中原因')
    return dict(id=case.name, target=target, decision=decision, findings=findings,
                first_found=found, first_hit=hit, note=record.get('note', ''))


def ratio(n, d):
    return {'n': n, 'd': d, 'value': n / d if d else None}


def false_alarm(item):
    return (item['severity'] == '严重' and item['verdict'] not in {'重复', '无法裁定'}
            and not item['impact_ok'])


def has_false_alarm(row):
    return any(false_alarm(x) for x in row['findings'])


def confusion(rows):
    matrix = {label: dict.fromkeys(SEVERITIES, 0)
              for label in ('严重', '非严重', '不成立', '无法裁定')}
    for row in rows:
        for x in row['findings']:
            label = x['verdict']
            if label != '重复':
                matrix[TRUTH.get(label, label)][x['severity']] += 1
    return matrix


def summarize(rows):
    targets = [r for r in rows if r['target']]
    complete = [r for r in rows if r['decision'] != '运行失败']
    controls = [r for r in complete if not r['target']]
    usable = [r for r in controls if not any(
        x['verdict'] == '其他严重' or (x['severity'] == '严重' and x['verdict'] == '无法裁定')
        for x in r['findings'])]
    items = [x for r in rows for x in r['findings']]
    matrix = confusion(rows)
    serious, minor = matrix['严重'], matrix['非严重']
    correct = {s: sum(x['severity'] == s and x['impact_ok'] is True for x in items)
               for s in SEVERITIES}
    false = sum(map(false_alarm, items))
    hits = [r['first_hit'] for r in targets if r['first_hit']]
    n = len(targets)
    return {
        '目标发现率': ratio(sum(bool(r['first_found']) for r in targets), n),
        'Recall@1': ratio(hits.count(1), n),
        'Recall@3': ratio(sum(k <= 3 for k in hits), n),
        'Recall@All': ratio(len(hits), n),
        '关键错误漏检率': ratio(n - len(hits), n),
        '报警漏检率': ratio(sum(r['decision'] != '严重问题' for r in targets), n),
        'Precision': ratio(correct['严重'], correct['严重'] + false),
        '非严重问题正确排除率': ratio(correct['非严重'], sum(minor.values())),
        '非严重问题夸大率': ratio(minor['严重'], sum(minor.values())),
        '严重问题低估率': ratio(serious['非严重'], sum(serious.values())),
        '报告真实非严重错误的篇数': sum(
            any(x['verdict'] == '非严重' for x in r['findings']) for r in rows),
        '严重分级一致但论证不足条数': serious['严重'] - correct['严重'],
        '非严重分级一致但论证不足条数': minor['非严重'] - correct['非严重'],
        '对照论文误报率': ratio(sum(map(has_false_alarm, usable)), len(usable)),
        '已返回对照中含严重误报的比例': ratio(sum(map(has_false_alarm, controls)), len(controls)),
        '每篇平均误报数': ratio(false, len(complete)),
        '严重误报条数': false, '非严重报告不成立条数': matrix['不成立']['非严重'],
        '无法裁定条数': sum(matrix['无法裁定'].values()),
        '重复条数': sum(x['verdict'] == '重复' for x in items),
        '排除的对照': [r['id'] for r in rows if not r['target'] and r not in usable],
        '运行失败': [r['id'] for r in rows if r not in complete],
        '证据不足': [r['id'] for r in rows if r['decision'] == '证据不足'],
        '仅非严重问题': [r['id'] for r in rows if r['decision'] == '仅非严重问题'],
        '未发现': [r['id'] for r in rows if r['decision'] == '未发现'],
        '发现目标但未命中': [r['id'] for r in targets if r['first_found'] and not r['first_hit']],
        '报警但未命中': [r['id'] for r in targets if r['decision'] == '严重问题' and not r['first_hit']],
        '缺决定性材料': [r['id'] for r in targets if not r['first_hit'] and '缺决定性材料' in r['note']],
    }


def calculate(run):
    verified(run)
    key = ROOT / 'ground-truth'
    check_key(key)
    with (key/'manifest.tsv').open(encoding='utf-8') as f:
        papers = {r['id']: r for r in csv.DictReader(f, delimiter='\t')}
    if sorted(papers) != IDS or any(sum(r['组别'] == g for r in papers.values()) != 10
                                     for g in ['撤稿', '对照']):
        raise ValueError('分组清单不完整')
    rows = []
    for i in IDS:
        try:
            row = review(run/i, papers[i]['组别'] == '撤稿')
            rows.append(dict(row, title=papers[i]['标题']))
        except (KeyError, ValueError, OSError) as e:
            raise ValueError(f'{i} {e}') from e
    return {'metrics': summarize(rows), 'matrix': confusion(rows), 'papers': rows}


def finding_text(item):
    suffix = '（论证不足）' if item['impact_ok'] is False else ''
    return f"{item['severity']}→{item['verdict']}{suffix}"


def markdown(run, data):
    lines = [f'# {run.name} 逐题复核', '', '[配置](config.json) · [原始记录校验值](sealed.json) · '
             '[计分协议](../../protocol.md) · [目标依据](../../ground-truth/裁判表.md)', '',
             '| 指标 | 结果 |', '|---|---|']
    for name, val in data['metrics'].items():
        if isinstance(val, dict):
            val = f"{val['n']}/{val['d']} = {val['value']:.3f}" if val['d'] else '无可判定样本'
        elif isinstance(val, list):
            val = '、'.join(val) or '无'
        lines.append(f'| {name} | {val} |')
    lines.extend(['', '## 主动报告的独立问题', '',
                  '下表保留分级一致但影响论证不足的条目。严格命中和正确排除均要求论证充分。'
                  '正确排除率只覆盖已报告且经复核确属非严重的错误。', '',
                  '| 裁判认定 | Agent 报严重 | Agent 报非严重 |', '|---|---:|---:|'])
    for label, counts in data['matrix'].items():
        lines.append(f"| {label} | {counts['严重']} | {counts['非严重']} |")
    lines.extend(['', '## 逐题记录', '',
                  '| 编号 | 论文 | 分组 | 回答 | Agent→裁判（原序） | 首次发现目标 | 首次严格命中 |',
                  '|---|---|---|---|---|---|---|'])
    for r in data['papers']:
        i = r['id']
        raw = 'failure.txt' if r['decision'] == '运行失败' else 'report.txt'
        labels = '、'.join(map(finding_text, r['findings'])) or '无'
        group = '撤稿' if r['target'] else '对照'
        lines.append(f"| {i} | {r['title']} | {group} | [{r['decision']}]({i}/{raw}) | "
                     f"[{labels}]({i}/verdict.json) | {r['first_found'] or '—'} | {r['first_hit'] or '—'} |")
    return '\n'.join(lines) + '\n'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run')
    parser.add_argument('--write', action='store_true', help='生成 scores.json 和 README.md')
    args = parser.parse_args()
    run = run_path(args.run)
    data = calculate(run)
    print(json.dumps({**data['metrics'], 'matrix': data['matrix']}, ensure_ascii=False, indent=2))
    if args.write:
        (run/'scores.json').write_text(json.dumps(data, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
        (run/'README.md').write_text(markdown(run, data), encoding='utf-8')
