from contextlib import redirect_stdout
from io import StringIO
import unittest
from unittest.mock import patch, call

import monitor


class MonitorTest(unittest.TestCase):
    def run_fixture(self, *, changed_pr=False, missing_logs=False, author=639771):
        first = dict(id=1, phase='failure', attempt=1, status_sent=True,
                     context=monitor.CONTEXT, target=dict(sha='a'*40, review=dict(number=7, author=639771)))
        retry = dict(first, id=2, attempt=2, failed_only=True, rerun_of=1)
        fixed = dict(first, id=3, phase='success',
                     target=dict(sha='b'*40, review=dict(number=8 if changed_pr else 7, author=author)))

        def cli(*args, **kwargs):
            if args[0] == 'server':
                return dict(listener_active=True, events=['pull_request'], last_ping=dict(hook_id=13))
            if args[0] == 'runs':
                return dict(runs=[fixed, retry, first])
            if args[0] == 'logs':
                text = 'fixture passed' if args[1] == '3' else 'fixture failed'
                return dict(done=True, text='' if missing_logs else text)
            self.assertEqual(args, ('rerun', '1', '--failed'))
            return retry

        def github(path):
            state = 'success' if 'b'*40 in path else 'failure'
            return [dict(context=monitor.CONTEXT, state=state)] * 2

        url = 'https://test.trycloudflare.com/github/demo'
        with patch.object(monitor, 'cli', cli), patch.object(monitor, 'github', github), \
                patch.object(monitor, 'notify') as notify:
            with redirect_stdout(StringIO()) as output:
                monitor.monitor(url)
            self.assertIn('zipci logs 1 --job verify -> fixture failed', output.getvalue())
            self.assertIn('zipci rerun 1 --failed -> 2', output.getvalue())
            self.assertIn('zipci logs 3 --job verify -> fixture passed', output.getvalue())
            self.assertEqual(notify.call_args_list, [
                call('register hook', url=url), call('open PR (hook 13)'),
                call('fix PR 7'), call('confirmed PR 7', state='success')])

    def test_operator_protocol(self):
        self.run_fixture()

    def test_require_logs(self):
        with self.assertRaisesRegex(RuntimeError, 'missing verify output'):
            self.run_fixture(missing_logs=True)

    def test_reject_other_authors(self):
        with self.assertRaisesRegex(RuntimeError, "unexpected PR author"):
            self.run_fixture(author=1)

    def test_require_same_pr(self):
        with self.assertRaisesRegex(RuntimeError, 'wrong PR'):
            self.run_fixture(changed_pr=True)


if __name__ == '__main__':
    unittest.main()
