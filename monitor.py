"""Coordinate the operator and assert the live ZipCI and GitHub results."""
import base64
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

REPO = 'vtemian/zipci-agent-example'
CONFIG = '/srv/zipci/dashboard/repositories/demo/repo.toml'
CONTEXT = 'zipci/pull-request'


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def wait_for(description, check, timeout=300):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(2)
    raise TimeoutError(description)


def github(path, body=None):
    connection = http.client.HTTPSConnection('api.github.com', timeout=15)
    try:
        headers = {
            'Authorization': 'Bearer ' + Path('github.token').read_text().strip(),
            'User-Agent': 'zipci-agent-smoke',
            'Content-Type': 'application/json',
        }
        data = json.dumps(body) if body else None
        connection.request('POST' if body else 'GET', f'/repos/{REPO}/{path}', data, headers)
        response = connection.getresponse()
        require(response.status in (200, 201), f'GitHub {path} returned {response.status}')
        return json.load(response)
    finally:
        connection.close()


def notify(description, state='pending', url=None):
    print(description, flush=True)
    context = f"zipci/smoke-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    data = dict(state=state, context=context, description=description)
    if url:
        data['target_url'] = url
    github('statuses/' + os.environ['GITHUB_SHA'], data)


def cli(*args, config='client.toml'):
    command = ['zipci', *args, '--json', '--config', config]
    return json.loads(subprocess.check_output(command, timeout=30))


def diagnose_fetch(number=None):
    """Report only fixed labels, even if Git includes credentials in its errors."""
    refs = ['refs/heads/main']
    if type(number) is int and number > 0:
        refs.append(f'refs/pull/{number}/head')
    try:
        raw = b'x-access-token:' + Path('github.token').read_bytes().strip()
    except OSError:
        print('HTTPS ref check unavailable', flush=True)
        return
    env = dict(PATH=os.environ['PATH'], LANG='C', GIT_CONFIG_NOSYSTEM='1',
               GIT_CONFIG_GLOBAL='/dev/null', GIT_TERMINAL_PROMPT='0',
               GIT_ALLOW_PROTOCOL='https', GIT_CONFIG_COUNT='1',
               GIT_CONFIG_KEY_0='http.https://github.com/.extraHeader',
               GIT_CONFIG_VALUE_0='Authorization: Basic ' + base64.b64encode(raw).decode())
    remote = f'https://github.com/{REPO}.git'
    git = ['git', '-c', 'http.followRedirects=false']
    options = dict(env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
    try:
        result = subprocess.run([*git, 'ls-remote', '--refs', remote, *refs], cwd='/', **options)
        if not result.returncode:
            for ref in refs:
                found = any(line.endswith(b'\t' + ref.encode()) for line in result.stdout.splitlines())
                print('HTTPS ref check', ref, 'present' if found else 'missing', flush=True)
            if len(refs) == 1:
                return
            with tempfile.TemporaryDirectory(dir='.') as tmp:
                result = subprocess.run([*git, 'init', '--bare', '--template='], cwd=tmp, **options)
                if not result.returncode:
                    args = [*git, 'fetch', '--no-tags', '--no-recurse-submodules', '--no-write-fetch-head',
                            remote, f'+{refs[-1]}:refs/zipci/incoming']
                    result = subprocess.run(args, cwd=tmp, **options)
                    if not result.returncode:
                        print('Fresh HTTPS fetch succeeded', flush=True)
                        return
    except (OSError, subprocess.TimeoutExpired):
        print('HTTPS ref check unavailable', flush=True)
        return
    if result.returncode:
        reason = 'other transport error'
        for message in (b'Authentication failed', b'Repository not found', b'Could not resolve host',
                        b'403', b'401', b'certificate problem', b'HTTP/2'):
            if message in result.stderr:
                reason = message.decode()
                break
        print('HTTPS ref check failed,', reason, flush=True)
        return


def preflight():
    try:
        result = cli('server', 'github', 'check', '--online', config=CONFIG)
        require(result['online'] and result['listener_active'] and result['repo'] == REPO and
                result['branch'] == 'main' and result['branch_sha'] == os.environ['GITHUB_SHA'] and
                'pull_request' in result['events'], 'wrong repository, revision or listener')
    except Exception:
        diagnose_fetch()
        raise
    print('zipci server github check --online verified main at', result['branch_sha'], flush=True)


def ping():
    check = cli('server', 'github', 'check', config=CONFIG)
    require(check['listener_active'] and 'pull_request' in check['events'], 'inactive PR listener')
    return check['last_ping']


def finished(after, expected, attempt):
    def poll():
        for run in reversed(cli('runs')['runs']):
            if run['id'] <= after:
                continue
            if run['phase'] in ('queued', 'running'):
                return None
            if run.get('failure_stage') == 'fetch':
                diagnose_fetch(run['target']['review']['number'])
            require(run['phase'] == expected,
                    f"Run {run['id']} ended in {run['phase']}, stage {run.get('failure_stage')}")
            return run if run['status_sent'] else None

    run = wait_for(f'awaiting published {expected} run after {after}', poll)
    require(run['context'] == CONTEXT and run['attempt'] == attempt, 'unexpected run or attempt')
    sha = run['target']['sha']
    require(run["target"]["review"]["author"] == 639771, "unexpected PR author")
    require(re.fullmatch('[a-f0-9]{40}', sha), 'invalid SHA')
    message = 'fixture passed' if expected == 'success' else 'fixture failed'
    logs = cli('logs', str(run['id']), '--job', 'verify')
    require(logs['done'] and message in logs['text'].splitlines(), 'missing verify output')

    print(f"zipci logs {run['id']} --job verify -> {message}", flush=True)

    def published():
        statuses = github(f'commits/{sha}/statuses?per_page=30')
        states = [s['state'] for s in statuses if s['context'] == CONTEXT]
        return states and states[0] == expected and states.count(expected) >= attempt

    wait_for(f'GitHub {expected} status for {sha}', published, timeout=40)
    print(f"Run {run['id']} at {sha}, attempt {attempt}, logs and status confirmed {expected}", flush=True)
    return run


def monitor(url):
    require(re.fullmatch(r'https://[a-z0-9-]+\.trycloudflare\.com/github/demo', url), 'invalid URL')
    notify('register hook', url=url)
    hook = wait_for('signed ping', ping)
    notify(f"open PR (hook {int(hook['hook_id'])})")
    first = finished(0, 'failure', 1)
    result = cli('rerun', str(first['id']), '--failed')
    print(f"zipci rerun {first['id']} --failed -> {result['id']}", flush=True)
    retry = finished(first['id'], 'failure', 2)
    require(retry['failed_only'] and retry['id'] == result['id'] and
            retry['rerun_of'] == first['id'] and retry['target'] == first['target'], 'wrong retry')
    number = first['target']['review']['number']
    notify(f'fix PR {number}')
    fixed = finished(retry['id'], 'success', 1)
    require(fixed['target']['review'] == first['target']['review'] and
            fixed['target']['sha'] != first['target']['sha'], 'wrong PR or unchanged revision')
    notify(f'confirmed PR {number}', state='success')


if __name__ == '__main__':
    if sys.argv[1:] == ['--preflight']:
        preflight()
        sys.exit(0)
    try:
        monitor(sys.argv[1])
    except Exception:
        notify('smoke test failed', state='failure')
        raise
