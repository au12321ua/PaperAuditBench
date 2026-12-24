"""PaperAuditBench orchestration. No model calls, network access or sandboxing."""
import argparse
import csv
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
IDS = [f'{i:02}' for i in range(1, 21)]
MODES = ('offline', 'paper')
PROTOCOL = '2.2'
FIELDS = ('model', 'reasoning', 'tools', 'budget', 'isolation', 'retry_policy')
KEY = ROOT.parent / 'output' / 'PaperAuditBench-key-v2.1'


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def write(path, data):
    with path.open('x', encoding='utf-8') as out:
        json.dump(data, out, indent=2, ensure_ascii=False)
        out.write('\n')


def check_inputs(mode):
    files = {}
    with (ROOT / 'dataset/files.tsv').open(encoding='utf-8') as f:
        for row in csv.DictReader(f, delimiter='\t'):
            name = row['文件']
            if mode == 'paper' and not name.endswith('/paper.pdf'):
                continue
            if name.split('/')[0] not in IDS or '..' in Path(name).parts or name in files:
                raise ValueError(name)
            path = ROOT / '.local/inputs' / name
            if path.is_symlink() or digest(path) != row['SHA256']:
                raise ValueError(f'题面与清单不符 {name}')
            files[name] = path
    if not all(f'{i}/paper.pdf' in files for i in IDS):
        raise ValueError('缺主文')
    return files


def prepare(mode, case):
    files = check_inputs(mode)
    dest = Path(tempfile.mkdtemp(prefix='audit-'))
    for name, source in files.items():
        if name.startswith(case + '/'):
            target = dest / name.split('/', 1)[1]
            target.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(source, target)
    shutil.copyfile(ROOT / f'prompts/{mode}.txt', dest / 'prompt.txt')
    return dest


def run_path(name):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', name):
        raise ValueError('轮次名仅用字母、数字、连字符和下划线')
    return ROOT / 'results' / name


def start(run, mode):
    check_inputs(mode)
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    if subprocess.check_output(['git', 'status', '--porcelain', '--', '.', ':!results'], cwd=ROOT):
        raise ValueError('先提交实验协议和工具的改动')
    config = dict.fromkeys(FIELDS, '')
    config.update(mode=mode, protocol_version=PROTOCOL, protocol_commit=commit,
                  created_utc=datetime.now(timezone.utc).isoformat(),
                  prompt_sha256=digest(ROOT / f'prompts/{mode}.txt'),
                  files_sha256=digest(ROOT / 'dataset/files.tsv'))
    run.mkdir(parents=True)
    write(run / 'config.json', config)
    for i in IDS:
        (run / i).mkdir()
    print('开跑前填完并提交', run / 'config.json')


def snapshot(run):
    config = read(run / 'config.json')
    if config.get('protocol_version') != PROTOCOL:
        raise ValueError('协议版本不符，请检出该轮的协议提交')
    if config['mode'] not in MODES or not all(config[k].strip() for k in FIELDS):
        raise ValueError('请补全 config.json')
    if config['prompt_sha256'] != digest(ROOT / f"prompts/{config['mode']}.txt") or (
            config['files_sha256'] != digest(ROOT / 'dataset/files.tsv')):
        raise ValueError('提示词或清单有变，请检出对应实验版本')
    files = {'config.json': digest(run / 'config.json')}
    for i in IDS:
        case = run / i
        reports = [p for p in (case/'report.txt', case/'failure.txt') if p.is_file()]
        if len(reports) != 1 or not reports[0].read_text(encoding='utf-8').strip():
            raise ValueError(f'{i} 必须且只能有一份非空 report.txt 或 failure.txt')
        for p in case.rglob('*'):
            if p.is_symlink():
                raise ValueError(f'拒绝符号链接 {p}')
            if p.is_file() and p != case / 'verdict.json':
                files[p.relative_to(run).as_posix()] = digest(p)
    return dict(sorted(files.items()))


def verified(run):
    if read(run / 'sealed.json') != snapshot(run):
        raise ValueError('原始记录或配置在封存后发生变化')


def key_hash(folder):
    return {p.name: digest(p) for p in sorted(folder.iterdir()) if p.is_file()}


def check_key(folder):
    if key_hash(folder) != read(ROOT / 'dataset/key-hashes.json'):
        raise ValueError('裁判文件与预先固定的版本不符')


def template(case):
    if (case/'failure.txt').exists():
        return {'decision': '运行失败', 'items': [], 'note': '见 failure.txt'}
    raw = (case/'report.txt').read_text(encoding='utf-8').strip()
    items = []
    for heading in re.findall(r'^##[ \t]+(?:问题[ \t]*)?\d+[.、)]?[ \t]+(.+)$', raw, re.M):
        match = re.match(r'【(严重|非严重)】(.*)', heading)
        severity, title = match.groups() if match else ('', heading)
        items.append({'title': title.strip(), 'severity': severity, 'verdict': '',
                      'impact_ok': None, 'reason': ''})
    return {'decision': raw.splitlines()[0].strip(), 'items': items, 'note': ''}


def reveal(run, source):
    verified(run)
    dest = ROOT / 'ground-truth'
    if not dest.exists():
        check_key(source)
        dest.mkdir()
        for name in read(ROOT / 'dataset/key-hashes.json'):
            shutil.copyfile(source / name, dest / name)
    check_key(dest)
    for i in IDS:
        path = run / i / 'verdict.json'
        if not path.exists():
            write(path, template(path.parent))
    print('请对照原始回答逐条复核，不要遗漏未按标题格式输出的问题。')


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest='action', required=True)
    for name in ['check', 'prepare', 'start', 'seal', 'reveal']:
        cmd = sub.add_parser(name)
        if name in ('start', 'seal', 'reveal'):
            cmd.add_argument('run')
        if name in ('check', 'prepare', 'start'):
            cmd.add_argument('--mode', choices=MODES, default='offline')
        if name == 'prepare':
            cmd.add_argument('case', choices=IDS)
        if name == 'reveal':
            cmd.add_argument('--key', type=Path, default=KEY)
    args = cli.parse_args()
    if args.action == 'check':
        print(f'{len(check_inputs(args.mode))} 个文件校验通过，共 20 题')
    elif args.action == 'prepare':
        print(prepare(args.mode, args.case))
    elif args.action == 'start':
        start(run_path(args.run), args.mode)
    elif args.action == 'seal':
        run = run_path(args.run)
        write(run / 'sealed.json', snapshot(run))
        print('已封存 20 题。请审查隐私与文件范围后提交，再进入裁判阶段。')
    else:
        reveal(run_path(args.run), args.key)


if __name__ == '__main__':
    main()
