"""Exercise the HTML switch using real temporary files and an offline worker."""

import base64
import io
import json
import os
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from deploy.pages_release import release as r

OLD, NEW, NEXT = ('a' * 40, 'b' * 40, 'c' * 40)


class PagesReleaseTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        base = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        stack.enter_context(patch.multiple(r, ROOT=base/'pages', LOGIN=base/'login', CONTROL=base/'control'))
        stack.enter_context(redirect_stdout(io.StringIO()))
        self.client = stack.enter_context(patch.object(r, 'client', side_effect=self.worker))
        for path in (r.ROOT, r.LOGIN, r.CONTROL, r.ROOT/'blue', r.ROOT/'green'):
            path.mkdir(mode=0o755)
            path.chmod(0o755)
        self.original = {name: b'old-' + name.encode() for name in r.NAMES}
        self.pages = {name: b'new-' + name.encode() for name in r.NAMES}
        for name, data in self.original.items():
            r.write(r.ROOT/'blue'/name, data, 0o644)
            (r.LOGIN/name).symlink_to(r.ROOT/'current'/name)
        self.pointer = r.ROOT/'current'
        self.pointer.symlink_to('blue')
        self.initial = dict(active='blue', sha=OLD, files=r.hashes(self.original), pending=None, failed=None)
        r.save(self.initial)
        self.sha, self.after_fetch = NEW, None
        self.raw, self.reject = None, None
        self.probes = []

    def visible(self):
        return {name: (r.LOGIN/name).read_bytes() for name in r.NAMES}

    def worker(self, action, *args, data=b''):
        if action == 'revision':
            return self.sha.encode() if self.sha else None
        if action == 'fetch':
            self.sha = self.after_fetch or self.sha
            if self.raw is not None:
                return self.raw
            return json.dumps({k: base64.b64encode(v).decode() for k, v in self.pages.items()}).encode()
        if action == 'health':
            self.probes.append(self.visible())
            self.assertEqual(data, self.probes[-1]['login.html'])
        if action == self.reject:
            self.reject = None
            raise r.Refused(action)
        self.assertIn(action, ('confirm', 'health'))

    def assert_active(self, slot='blue', sha=OLD, failed=None):
        pages = self.original if slot == 'blue' else self.pages
        self.assertEqual(self.pointer.readlink(), Path(slot))
        self.assertEqual(self.visible(), pages)
        self.assertEqual(json.loads((r.ROOT/'state.json').read_bytes()),
                         dict(active=slot, sha=sha, files=r.hashes(pages), pending=None, failed=failed))

    def test_both_pages_switch_together_and_repeat_is_idle(self):
        r.sync()
        self.assert_active('green', NEW)
        self.assertEqual(self.probes, [self.pages])
        self.assertEqual(r.contents('blue'), self.original)
        self.assertEqual([c.args for c in self.client.call_args_list],
                         [('revision',), ('fetch', NEW, OLD), ('revision',), ('confirm', NEW), ('health',)])
        self.client.reset_mock()
        r.sync()
        self.client.assert_called_once_with('revision')

    def test_first_registration_checks_identical_files_then_dashboard_only_is_idle(self):
        r.save(dict(self.initial, sha=None))
        self.pages = self.original
        self.sha = None
        r.sync()
        self.assert_active(sha=None)
        self.sha = OLD
        r.sync()
        self.sha = NEW
        r.sync()
        self.assert_active(sha=NEW)
        self.assertEqual(self.probes, [self.original])
        self.assertFalse(list((r.ROOT/'green').iterdir()))

    def test_dashboard_changes_during_fetch_or_ci_refuses(self):
        self.after_fetch = NEXT
        with self.assertRaises(r.Refused):
            r.sync()
        self.assert_active()
        self.assertNotIn('confirm', [c.args[0] for c in self.client.call_args_list])
        self.reject = 'confirm'
        with self.assertRaisesRegex(r.Refused, 'confirm'):
            r.sync()
        self.assert_active()
        self.assertFalse(self.probes)

    def test_broken_candidate_or_active_drift_cannot_overwrite(self):
        for self.raw in (b'{}', b'{"login.html":"!", "team.html":"!"}', b'{"login.html":"", "team.html":""}'):
            with self.assertRaises((r.Refused, ValueError)):
                r.sync()
            self.assert_active()
        self.client.reset_mock()
        r.write(r.ROOT/'blue'/'team.html', b'local edit', 0o644)
        with self.assertRaises(r.Refused):
            r.sync()
        self.assertEqual(self.visible()['team.html'], b'local edit')
        self.client.assert_not_called()

    def test_health_failure_restores_both_and_quarantines_only_failed_version(self):
        self.reject = 'health'
        with self.assertRaisesRegex(r.Refused, 'health'):
            r.sync()
        self.assert_active(failed=NEW)
        self.assertEqual(self.probes, [self.pages, self.original])
        self.client.reset_mock()
        with self.assertRaises(r.Refused):
            r.sync()
        self.client.assert_called_once_with('revision')
        self.sha = NEXT
        r.sync()
        self.assert_active('green', NEXT)

    def test_boot_restores_pointer_and_failed_health_is_retried(self):
        r.save(dict(self.initial, pending=NEW))
        r.link(self.pointer, 'green')
        hook = r.CONTROL / '50-auth-pages.conf'
        with patch.object(r, 'HOOK', hook), patch.object(r.os, 'umask'):
            for enabled in (False, True):
                if enabled:
                    hook.touch()
                with patch.object(os, 'geteuid', side_effect=[0] + [os.geteuid()] * 20):
                    r.main('boot')
                self.assertEqual(self.pointer.readlink(), Path('blue' if enabled else 'green'))
        self.client.assert_not_called()
        self.reject = 'health'
        with self.assertRaisesRegex(r.Refused, 'health'):
            r.recover()
        self.assertEqual(json.loads((r.ROOT/'state.json').read_bytes())['pending'], NEW)
        r.recover()
        self.assertEqual(self.probes, [self.original, self.original])
        self.assert_active(failed=NEW)
        with self.assertRaises(r.Refused):
            r.sync()
        self.assertEqual(len(self.probes), 2)

    def test_crash_before_or_after_pointer_switch_recovers_once(self):
        for name, data in self.pages.items():
            r.write(r.ROOT/'green'/name, data, 0o644)
        for target in ('blue', 'green'):
            with self.subTest(target=target):
                r.save(dict(self.initial, pending=NEW))
                r.link(self.pointer, target)
                self.probes.clear()
                r.recover()
                r.recover()
                self.assert_active(failed=NEW)
                self.assertEqual(self.probes, [self.original])

    def test_unfinished_dashboard_transaction_prevents_sync(self):
        (r.CONTROL/'interrupted.json').write_bytes(b'{}')
        with patch.object(os, 'geteuid', side_effect=[0, os.geteuid()]), patch.object(os, 'umask'):
            with self.assertRaisesRegex(r.Refused, '尚未恢复'):
                r.main('sync')
        self.client.assert_not_called()
        self.assert_active()
