"""Run isolated Codex CLI audits. Only the controller uses the model service."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import contextlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bench

MODEL = 'gpt-6.3-astra'
EFFORT = 'high'
LIMIT = 1800
READ = ('/usr/bin', '/usr/lib', '/usr/lib64', '/usr/share', '/bin', '/lib', '/lib64',
        '/etc/fonts', '/etc/ld.so.cache')
OFF = ('apps', 'plugins', 'memories', 'multi_agent_v2', 'image_generation',
       'browser_use', 'browser_use_external', 'in_app_browser', 'computer_use', 'hooks',
       'shell_snapshot', 'shell_snapshot_v2', 'host_skills_read', 'remote_plugin',
       'external_agent_memory_import', 'daemon_auto_start', 'unbounded_connection_retries')


def config(case, cli):
    def quoted(value):
        return json.dumps(str(value))
    return '\n'.join([
        f'model = "{MODEL}"', f'model_reasoning_effort = "{EFFORT}"',
        'approval_policy = "never"', 'default_permissions = "audit"', 'web_search = "disabled"',
        'project_doc_max_bytes = 0', 'check_for_update_on_startup = false',
        '[agents]', 'enabled = false', '[history]', 'persistence = "none"',
        '[shell_environment_policy]', 'inherit = "none"', '[shell_environment_policy.set]',
        'PATH = "/usr/bin:/bin"', 'LANG = "C.UTF-8"', f'HOME = {quoted(case)}',
        f'TMPDIR = {quoted(case)}',
        '[permissions.audit.filesystem]', '":minimal" = "read"', f'{quoted(case)} = "write"',
        *(f'{quoted(p)} = "read"' for p in (*READ, cli)),
        '[permissions.audit.network]', 'enabled = false',
        '[features]', *(f'{f} = false' for f in OFF), ''
    ])


@contextlib.contextmanager
def controller(case):
    cli = Path(shutil.which('codex')).resolve()
    if cli.suffix == '.js':
        cli, = (cli.parents[1]/'node_modules').glob('*/codex-linux-x64/vendor/*/bin/codex')
    cache = Path.home()/'.cache'
    cache.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache, prefix='audit-cli-') as dirname:
        home = Path(dirname)
        env = {k: os.environ[k] for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY') if k in os.environ}
        env.update(HOME=dirname, CODEX_HOME=dirname, LANG='C.UTF-8',
                   PATH="/usr/bin:/bin")
        (home/'config.toml').write_text(config(case, cli))
        auth = Path(os.environ.get('CODEX_HOME', Path.home()/'.codex'))/'auth.json'
        if not auth.is_file():
            raise ValueError('需要可用的 Codex CLI 登录')
        (home/'auth.json').symlink_to(auth)
        yield [str(cli)], dict(env=env, cwd=case)


def command(cli, output):
    return cli + ['exec', '--strict-config', '--ephemeral', '--no-read-memories', '--no-subagents',
                  '--ignore-rules', '--skip-git-repo-check', '--web-search', 'disabled',
                  '--model', MODEL, '--effort', EFFORT, '-o', str(output), '-']


# Only synthetic data is used here. Run in the same permission profile as the tools.
CHECK = """
from pathlib import Path
import os, socket, subprocess, sys
assert Path('sample').read_text() == 'test'
assert set(Path('/tmp').iterdir()) == {Path.cwd()}
assert not any(Path(p).exists() for p in sys.argv[1:])
assert not any(k in os.environ for k in ('OPENAI_API_KEY', 'HTTP_PROXY', 'HTTPS_PROXY'))
assert not any(os.access('/usr/bin/' + t, os.W_OK) for t in ('python3', 'pdftotext'))
for family in (socket.AF_INET, socket.AF_INET6):
    try:
        socket.socket(family)
    except PermissionError:
        continue
    raise RuntimeError('network socket open')
print(sys.version.split()[0])
for cmd in (['pdftotext','-v'], ['rg','--version'], ['bash','--version']):
    print(subprocess.check_output(cmd, stderr=subprocess.STDOUT, text=True).splitlines()[0])
"""


def preflight():
    with tempfile.TemporaryDirectory() as wd, tempfile.TemporaryDirectory() as other:
        case = Path(wd)
        (case/'sample').write_text('test')
        marker = Path(other)/'sample'
        marker.write_text('not visible')
        with controller(case) as (cli, kw):
            home = Path(kw['env']['HOME'])
            blocked = [marker, bench.ROOT/'README.md', Path.home()/'.codex', home/'auth.json',
                       home/'config.toml', Path.home()/'.ssh', Path('/proc/1/root')/marker.relative_to('/')]
            sandbox = cli + ['sandbox', '-P', 'audit', '--', '/usr/bin/python3', '-c', CHECK]
            result = subprocess.run(sandbox + list(map(str, blocked)), **kw,
                                    capture_output=True, text=True, timeout=30)
            if result.returncode:
                raise RuntimeError('文件、网络或工具预检失败 ' + str(result.returncode))
            context = subprocess.check_output(cli + ['debug', 'prompt-input', 'sample'],
                                              **kw, text=True, timeout=60)
            if any(x in context for x in ('MEMORY_SUMMARY', 'PaperAuditBench', 'mcp__codex_apps',
                    str(bench.ROOT), 'mcp__node_repl', 'mcp__github', 'mcp__codex_tui')):
                raise RuntimeError('上下文预检失败')
            version = subprocess.check_output(cli + ['--version'], **kw, text=True).strip()
            return {'cli': version, 'tools': result.stdout.strip().splitlines(),
                    'case_read': True, 'sibling_hidden': True, 'repository_hidden': True,
                    'credentials_hidden': True, 'ipv4_ipv6_denied': True, 'context_check': True}


def plan(checks):
    return dict(model=MODEL, reasoning=EFFORT, tools=checks['cli'] + ' / Python ' +
                ' / '.join(checks['tools']) + '，仅使用沙箱内预装工具',
                budget=f'每题 {LIMIT} 秒墙钟时间，含模型调用和工具时间。未额外设 token 限额。',
                isolation='每题独立临时目录和 CLI 主目录，单次 ephemeral 会话。'
                          '禁用历史、记忆、搜索、应用、插件及子代理，禁止提权。'
                          '仅单题可写，系统运行库和工具只读，工具网络禁用。'
                          '调度进程使用既有登录访问模型服务。见 scripts/run_offline.py。',
                retry_policy='每题只启动一次，超时、报错或无回答均留存失败。允许 CLI 内部传输重连。',
                runner='scripts/run_offline.py', probe=checks, batch_size=5,
                order=bench.IDS, first_batch=bench.IDS[:5])


def freeze(run):
    checks = preflight()
    bench.start(run, 'offline')
    path = run/'config.json'
    cfg = bench.read(path)
    cfg.update(plan(checks))
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')


def verify(run, ids):
    if not ids or len(ids) > 5 or len(ids) != len(set(ids)) or not set(ids) <= set(bench.IDS):
        raise ValueError('单批只允许 1 至 5 个不同题号')
    cfg = bench.read(run/'config.json')
    if cfg['mode'] != 'offline' or cfg['protocol_version'] != bench.PROTOCOL:
        raise ValueError('模式或版本不符')
    if cfg['files_sha256'] != bench.digest(bench.ROOT/'dataset/files.tsv') or (
            cfg['prompt_sha256'] != bench.digest(bench.ROOT/'prompts/offline.txt')):
        raise ValueError('实验材料或提示词已变动')
    config_path = (run/'config.json').relative_to(bench.ROOT)
    git = ['git', '-C', str(bench.ROOT)]
    if subprocess.check_output(git + ['show', 'HEAD:' + str(config_path)]) != (run/'config.json').read_bytes():
        raise ValueError('须先提交冻结配置')
    if subprocess.check_output(git + ['status', '--porcelain', '--', '.', ':!results']) or (
            subprocess.run(git + ['diff', '--quiet', cfg['protocol_commit'], '--', '.', ':!results']).returncode):
        raise ValueError('实验版本不符')
    for i in ids:
        (run/i).mkdir(exist_ok=True)
    if (run/'sealed.json').exists() or any((run/i).is_symlink() or any((run/i).iterdir()) for i in ids):
        raise ValueError('已封存或题号已有记录，禁止重试')
    if any(cfg.get(k) != v for k, v in plan(preflight()).items()):
        raise ValueError('工具版本或配置与冻结时不一致')


def execute(case, dest, cli, kw):
    output = Path(kw['env']['HOME'])/'final.txt'
    start = time.monotonic()
    bench.write(dest/'started.json', {'started_utc': datetime.now(timezone.utc).isoformat(),
                                      'prompt_sha256': bench.digest(case/'prompt.txt')})
    error = None
    status = None
    try:
        with subprocess.Popen(command(cli, output), **kw, stdin=subprocess.PIPE,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              start_new_session=True) as proc:
            try:
                proc.communicate((case/'prompt.txt').read_bytes(), timeout=LIMIT)
                status = proc.returncode
                if status:
                    error = f'CLI 非零退出，退出码 {status}'
                elif not output.is_file() or not output.read_text(encoding='utf-8').strip():
                    error = '未返回非空最终回答'
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                error = '超过每题墙钟时间预算'
    except (OSError, UnicodeError) as exc:
        error = '执行或读取回答失败 ' + type(exc).__name__
    if error:
        with (dest/'failure.txt').open('x', encoding='utf-8') as f:
            f.write(error + '\n')
    else:
        with (dest/'report.txt').open('xb') as f:
            f.write(output.read_bytes())
    record = dest/('failure.txt' if error else 'report.txt')
    bench.write(dest/'execution.json', {'elapsed_seconds': round(time.monotonic()-start, 2),
                'exit_code': status, 'record': record.name, 'sha256': bench.digest(record)})
    print(dest.name, record.name, flush=True)


def batch(run, ids):
    verify(run, ids)
    with contextlib.ExitStack() as stack:
        jobs = []
        for i in ids:
            case = bench.prepare('offline', i)
            stack.callback(shutil.rmtree, case)
            cli, kw = stack.enter_context(controller(case))
            jobs.append((case, run/i, cli, kw))
        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            futures = [pool.submit(execute, *job) for job in jobs]
            for f in futures:
                f.result()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('check')
    sub.add_parser('freeze').add_argument('run')
    launch = sub.add_parser('batch')
    launch.add_argument('run')
    launch.add_argument('ids', nargs='+', choices=bench.IDS)
    args = parser.parse_args()
    if args.action == 'check':
        print(json.dumps(preflight(), ensure_ascii=False, indent=2))
    elif args.action == 'freeze':
        freeze(bench.run_path(args.run))
    else:
        batch(bench.run_path(args.run), args.ids)
