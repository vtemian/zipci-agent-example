"""Coordinate the operator and assert the live ZipCI and GitHub results."""
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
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
    try:
        monitor(sys.argv[1])
    except Exception:
        notify('smoke test failed', state='failure')
        raise
