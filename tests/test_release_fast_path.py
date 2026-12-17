"""Exercise the Actions receipt and generated installation command without publishing."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

from deploy.auto.source import REPO, WORKFLOW
from deploy.fast import command


class FastPath(unittest.TestCase):
    def test_main_push_only_confirms_the_exact_version(self):
        path = Path(__file__).resolve().parents[1] / '.github/workflows' / WORKFLOW
        jobs = yaml.safe_load(path.read_text(encoding='utf8'))['jobs']
        receipt = jobs.pop('confirm-release')
        self.assertEqual(receipt['if'], "github.event_name == 'push'")
        self.assertEqual(set(jobs), {'dashboard-checks', 'mobile-contract'})
        for job in jobs.values():
            self.assertEqual(job['if'], "github.event_name != 'push'")
        step, = receipt['steps']
        self.assertEqual(step['env']['PUSHED_SHA'], '${{ github.event.after }}')
        self.assertEqual(step['env']['FORCED'], '${{ github.event.forced }}')
        script = """gh() {
            test "$1" = api && test "$2" = "repos/$GITHUB_REPOSITORY/git/ref/heads/main" || return 1
            echo "$REMOTE_SHA"
        }
        """ + step['run']
        sha = 'a' * 40
        base = dict(GITHUB_REPOSITORY=REPO, GITHUB_REF='refs/heads/main', FORCED='false',
                    PUSHED_SHA=sha, GITHUB_SHA=sha, REMOTE_SHA=sha)
        for patch in ({}, {'GITHUB_REF': 'refs/heads/other'}, {'GITHUB_REPOSITORY': 'fork/other'},
                      {'FORCED': 'true'}, {'PUSHED_SHA': 'b' * 40}, {'REMOTE_SHA': 'b' * 40}):
            with self.subTest(patch=patch):
                result = subprocess.run(['/bin/bash', '-eo', 'pipefail', '-c', script],
                                        env=base | patch, capture_output=True)
                self.assertEqual(result.returncode == 0, not patch)

    def test_copy_and_paste_bundle_checks_digest_and_never_runs_a_corrupt_copy(self):
        # Replace sudo with a shell function that can only show the CLI help.
        # No host unit, directory or credential is accessed.
        wrapper = """sudo() {
            test "$1" = /usr/bin/python3 && test "$2" = -I && test "$3" = -B || return 2
            test "${5-}" = "$EXPECTED" || return 3
            /usr/bin/python3 -I -B "$4" --help
        }
        """
        with tempfile.TemporaryDirectory() as root:
            for detach in (False, True):
                cmd = command.command(detach)
                env = dict(PATH='/usr/bin:/bin', TMPDIR=root, EXPECTED='--detach' if detach else '')
                result = subprocess.run(['/bin/bash'], env=env, input=wrapper + cmd, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('--detach', result.stdout)
                bad = cmd.replace("<<'PDD_FAST_BUNDLE'\n", "<<'PDD_FAST_BUNDLE'\nAAAA")
                result = subprocess.run(['/bin/bash'], env=env, input=wrapper + bad, text=True, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('--detach', result.stdout)
                self.assertFalse(os.listdir(root))
