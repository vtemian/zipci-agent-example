"""Check the headless service preflight and its public diagnostics."""
from contextlib import redirect_stdout
from io import StringIO
import os
import subprocess
import unittest
from unittest.mock import patch

import monitor


class PreflightTest(unittest.TestCase):
    @patch.dict(os.environ, GITHUB_SHA='a' * 40)
    def test_require_exact_dispatch_revision(self):
        result = dict(online=True, listener_active=True, repo=monitor.REPO, branch='main',
                      branch_sha='a' * 40, events=['pull_request'])
        with patch.object(monitor, 'cli', return_value=result) as cli, \
                patch.object(monitor, 'diagnose_fetch') as diagnose, redirect_stdout(StringIO()):
            monitor.preflight()
            cli.assert_called_once_with('server', 'github', 'check', '--online', config=monitor.CONFIG)
            diagnose.assert_not_called()
            result['branch_sha'] = 'b' * 40
            with self.assertRaisesRegex(RuntimeError, 'wrong repository'):
                monitor.preflight()
            diagnose.assert_called_once_with()

    @patch.object(monitor.Path, 'read_bytes', return_value=b'fake-credentials')
    @patch.object(subprocess, 'run')
    def test_no_raw_git_output(self, run, _read):
        run.return_value = subprocess.CompletedProcess([], 1, b'', b'Authentication failed fake-credentials')
        with redirect_stdout(StringIO()) as out:
            monitor.diagnose_fetch(1)
        self.assertEqual(out.getvalue(), 'HTTPS ref check failed, Authentication failed\n')
        args = run.call_args.args[0]
        self.assertEqual(args[-2:], ['refs/heads/main', 'refs/pull/1/head'])
        self.assertNotIn('fake-credentials', str(args))
        self.assertNotIn(run.call_args.kwargs['env']['GIT_CONFIG_VALUE_0'], str(args))
        run.side_effect = [
            subprocess.CompletedProcess([], 0, b'untrusted\trefs/heads/main\n', b''),
            subprocess.CompletedProcess([], 0, b'', b''),
            subprocess.CompletedProcess([], 0, b'raw output', b'fake-credentials'),
        ]
        with redirect_stdout(StringIO()) as out:
            monitor.diagnose_fetch(1)
        self.assertEqual(out.getvalue().splitlines(), [
            'HTTPS ref check refs/heads/main present', 'HTTPS ref check refs/pull/1/head missing',
            'Fresh HTTPS fetch succeeded'])
        self.assertIn('+refs/pull/1/head:refs/zipci/incoming', run.call_args.args[0])
