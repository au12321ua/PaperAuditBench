"""Recompute paper-level retrieval and finding-level precision after review."""
import argparse
import csv
import json

from bench import IDS, ROOT, check_key, read, run_path, template, verified

VALID = {'目标命中', '其他成立'}
LABELS = VALID | {'误报', '无法裁定', '重复'}
DECISIONS = {'严重问题', '未发现', '证据不足', '运行失败'}


def review(case, target):
    record = read(case / 'verdict.json')
    decision, items = record['decision'], record['items']
    original = template(case)
    if decision not in DECISIONS or (decision == '严重问题') != bool(items):
        raise ValueError('决定与问题条目不一致')
    if (decision == '运行失败') != (original['decision'] == '运行失败' and (case/'failure.txt').is_file()):
        raise ValueError('运行失败需要对应 failure.txt')
    if (decision != original['decision'] or
            [x['title'] for x in items] != [x['title'] for x in original['items']]):
        if not record.get('format_note', '').strip():
            raise ValueError('原文格式有偏差时需写 format_note 说明映射')
    labels = []
    for rank, item in enumerate(items, 1):
        label = item['verdict']
        if label not in LABELS or not item['title'].strip() or not item['reason'].strip():
            raise ValueError(f'第 {rank} 条未完成复核')
        if label == '目标命中' and not target:
            raise ValueError('对照组的新发现应记为其他成立')
        if label == '重复':
            prior = item['same_as']
            if type(prior) is not int or not 0 < prior < rank or labels[prior-1] == '重复':
                raise ValueError('重复项须指向较早的独立条目')
        labels.append(label)
    hit = labels.index('目标命中') + 1 if '目标命中' in labels else None
    if target and not hit and not record.get('note', '').strip():
        raise ValueError('需注明未命中原因')
    return dict(id=case.name, target=target, decision=decision, labels=labels, first_hit=hit,
                note=record.get('note', ''))


def ratio(n, d):
    return {'n': n, 'd': d, 'value': n / d if d else None}


def summarize(rows):
    targets = [r for r in rows if r['target']]
    controls = [r for r in rows if not r['target']]
    complete = [r for r in rows if r['decision'] != '运行失败']
    usable = [r for r in controls if r in complete and
              '其他成立' not in r['labels'] and '无法裁定' not in r['labels']]
    labels = [label for r in rows for label in r['labels']]
    valid = sum(x in VALID for x in labels)
    false = labels.count('误报')
    hits = [r['first_hit'] for r in targets if r['first_hit']]
    n = len(targets)
    return {
        'Recall@1': ratio(hits.count(1), n),
        'Recall@3': ratio(sum(k <= 3 for k in hits), n),
        'Recall@All': ratio(len(hits), n),
        '关键错误漏检率': ratio(n - len(hits), n),
        '报警漏检率': ratio(sum(not r['labels'] for r in targets), n),
        'Precision': ratio(valid, valid + false),
        '对照论文误报率': ratio(sum('误报' in r['labels'] for r in usable), len(usable)),
        '每篇平均误报数': ratio(false, len(complete)),
        '独立成立条数': valid, '误报条数': false,
        '无法裁定条数': labels.count('无法裁定'), '重复条数': labels.count('重复'),
        '排除的对照': [r['id'] for r in controls if r not in usable],
        '运行失败': [r['id'] for r in rows if r not in complete],
        '证据不足': [r['id'] for r in rows if r['decision'] == '证据不足'],
        '报警但未命中': [r['id'] for r in targets if r['labels'] and not r['first_hit']],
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
    return {'metrics': summarize(rows), 'papers': rows}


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
    lines.extend(['', '| 编号 | 论文 | 分组 | 回答 | 各条判定（原序） | 首次命中排名 |',
                  '|---|---|---|---|---|---|'])
    for r in data['papers']:
        i = r['id']
        raw = 'failure.txt' if r['decision'] == '运行失败' else 'report.txt'
        labels = '、'.join(r['labels']) or '无'
        group = '撤稿' if r['target'] else '对照'
        lines.append(f"| {i} | {r['title']} | {group} | [{r['decision']}]({i}/{raw}) | "
                     f"[{labels}]({i}/verdict.json) | {r['first_hit'] or '—'} |")
    return '\n'.join(lines) + '\n'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run')
    parser.add_argument('--write', action='store_true', help='生成 scores.json 和 README.md')
    args = parser.parse_args()
    run = run_path(args.run)
    data = calculate(run)
    print(json.dumps(data['metrics'], ensure_ascii=False, indent=2))
    if args.write:
        (run/'scores.json').write_text(json.dumps(data, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
        (run/'README.md').write_text(markdown(run, data), encoding='utf-8')
