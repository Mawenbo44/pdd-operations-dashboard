"""Offline tests of the unprivileged pages publisher's narrow, single-action protocol."""

import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from deploy.auto import source
from deploy.pages_release import client, fetch, health

SHA = 'a1' * 20
PREVIOUS = 'be' * 20
DASH, PAGES = 1001, 1002


class PagesClient(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.root / 'release-state' / 'current.json'
        self.enterContext(patch.object(client, 'CURRENT', self.state))
        accounts = {'pdd-dashboard': DASH, 'pdd-pages': PAGES}
        self.enterContext(patch.object(client.pwd, 'getpwnam',
                                      side_effect=lambda name: SimpleNamespace(pw_uid=accounts[name])))
        self.latest = self.enterContext(patch.object(source, 'latest', return_value=SHA))
        self.verified = self.enterContext(patch.object(source, 'verified', return_value=True))
        self.fetch = self.enterContext(patch.object(fetch, 'fetch'))
        self.check = self.enterContext(patch.object(health, 'check', return_value=None))

    def call(self, *args, user=PAGES, body=b'', status=0):
        out, err = StringIO(), StringIO()
        ids = user if isinstance(user, tuple) else (user,) * 3
        with (redirect_stdout(out), redirect_stderr(err),
              patch.object(client.os, 'getresuid', return_value=ids),
              patch.object(sys, 'stdin', SimpleNamespace(buffer=BytesIO(body)))):
            self.assertEqual(client.main(args), status)
        self.assertEqual(err.getvalue(), '页面发布客户端检查失败\n' if status == 1 else '')
        if status:
            self.assertEqual(out.getvalue(), '')
        return out.getvalue()

    def test_revision_only_reads_initialized_marker(self):
        self.call('revision', user=DASH, status=10)
        self.assertFalse(self.state.parent.exists())
        self.state.parent.mkdir()
        self.call('revision', user=DASH, status=10)
        record = json.dumps({'sha': SHA, 'files': {'work/example.py': 'f' * 64}})
        self.state.write_text(record)
        self.assertEqual(self.call('revision', user=DASH), SHA + '\n')
        self.assertEqual(self.state.read_text(), record)
        for invalid in ('', '{}', 'null', '{"sha":42}', '{"sha":"' + SHA + '","sha":"' + PREVIOUS + '"}',
                        record + ' ' * client.MAX_STATE, record.replace(SHA, '0' * 40)):
            self.state.write_text(invalid)
            self.call('revision', user=DASH, status=1)
        self.latest.assert_not_called()

    def test_revision_rejects_special_files_and_linked_ancestors(self):
        self.state.parent.mkdir()
        target = self.root / 'marker'
        target.write_text(json.dumps({'sha': SHA}))
        self.state.mkdir()
        self.call('revision', user=DASH, status=1)
        self.state.rmdir()
        os.mkfifo(self.state)
        self.call('revision', user=DASH, status=1)
        self.state.unlink()
        self.state.hardlink_to(target)
        self.call('revision', user=DASH, status=1)
        self.state.unlink()
        self.state.symlink_to(target)
        self.call('revision', user=DASH, status=1)
        self.state.unlink()
        target.rename(self.state)
        folder = self.state.parent.rename(self.root / 'elsewhere')
        self.state.parent.symlink_to(folder)
        self.call('revision', user=DASH, status=1)

    def test_root_and_cross_account_calls_are_rejected_before_access(self):
        with patch.object(client, '_module') as load, patch.object(client, '_revision') as read:
            for args in [('revision',), ('confirm', SHA), ('fetch', SHA, '-'), ('health',)]:
                for uid in (0, (PAGES, 0, PAGES), (PAGES, PAGES, 0), (0, PAGES, PAGES),
                            PAGES if args[0] == 'revision' else DASH):
                    self.call(*args, user=uid, status=1)
            load.assert_not_called()
            read.assert_not_called()

    def test_action_arity_and_identifiers_are_strict(self):
        for args in [(), ('unknown',), ('revision', 'marker'), ('health', 'file'), ('fetch', SHA),
                     ('confirm', SHA, 'extra')]:
            self.call(*args, user=DASH if args[:1] == ('revision',) else PAGES, status=1)
        for bad in ('', 'a' * 39, SHA.upper(), '0' * 40, SHA + '\n', '--option'):
            self.call('confirm', bad, status=1)
            self.call('fetch', bad, '-', status=1)
            self.call('fetch', SHA, bad, status=1)
        self.latest.assert_not_called()
        self.fetch.assert_not_called()
        self.check.assert_not_called()

    def test_fetch_emits_only_two_base64_values_and_passes_the_previous_revision(self):
        def prepare(*args):
            print('suppressed')
            print('suppressed', file=sys.stderr)
            return {'team.html': b'\xff\xef', 'login.html': b'abc'}

        self.fetch.side_effect = prepare
        for previous in ('-', PREVIOUS):
            self.assertEqual(self.call('fetch', SHA, previous), '{"login.html":"YWJj","team.html":"/+8="}')
            self.fetch.assert_called_with(SHA, None if previous == '-' else PREVIOUS, source)

    def test_invalid_or_partial_payload_and_untrusted_errors_never_escape(self):
        for bad in ({}, {'login.html': b'x', 'team.html': b'y', 'extra': b'z'},
                    {'login.html': b'x', 'team.html': b''},
                    {'login.html': b'x', 'team.html': b'y' * (fetch.MAX_BYTES + 1)}):
            self.fetch.return_value = bad
            self.call('fetch', SHA, '-', status=1)
        self.fetch.side_effect = RuntimeError('untrusted server details')
        self.call('fetch', SHA, PREVIOUS, status=1)

    def test_stale_candidate_waits_without_duplicate_github_queries(self):
        self.fetch.side_effect = fetch.NotCurrent('newer revision')
        self.call('fetch', SHA, PREVIOUS, status=10)
        self.fetch.assert_called_once_with(SHA, PREVIOUS, source)
        self.latest.assert_not_called()
        self.verified.assert_not_called()

    def test_confirm_never_downloads_and_stops_on_mismatch(self):
        self.latest.return_value = PREVIOUS
        self.call('confirm', SHA, status=1)
        self.verified.assert_not_called()
        self.latest.return_value = SHA
        self.assertEqual(self.call('confirm', SHA), '')
        self.verified.assert_called_once_with(SHA)
        self.verified.return_value = False
        self.call('confirm', SHA, status=1)
        self.latest.side_effect = TimeoutError('sensitive details')
        self.call('confirm', SHA, status=1)
        self.fetch.assert_not_called()

    def test_health_passes_stdin_bytes_without_text_translation(self):
        data = '合成登录页\r\n'.encode('utf-8-sig')
        for body in (b'', b'x' * (health.MAX_BYTES + 1)):
            self.call('health', body=body, status=1)
        self.check.assert_not_called()
        self.assertEqual(self.call('health', body=data), '')
        self.check.assert_called_once_with(data)
        self.check.side_effect = health.CheckFailed('private response')
        self.call('health', body=data, status=1)

    def test_installed_modules_are_local_even_with_conflicting_imports(self):
        (self.root / 'source.py').write_text(
            f"def latest(): return '{SHA}'\ndef verified(sha): return True\n"
        )
        original = list(sys.path)
        with (patch.object(client, '__package__', None),
              patch.object(client, '__file__', str(self.root / 'client.py')),
              patch.dict(sys.modules, {'source': None})):
            self.assertEqual(self.call('confirm', SHA), '')
            self.assertIsNone(sys.modules['source'])
        self.assertEqual(sys.path, original)
        self.latest.assert_not_called()
