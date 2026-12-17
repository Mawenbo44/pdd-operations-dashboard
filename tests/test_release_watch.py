"""Exercise the read-only release hint without GitHub, credentials or systemd."""

import os
import signal
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from deploy.auto import source
from deploy.fast import watch

FIRST, SECOND, THIRD = (c * 40 for c in (b'a', b'b', b'c'))
REF = FIRST + b'\trefs/heads/main\n'


class PublicReference(unittest.TestCase):
    def setUp(self):
        self.proc = MagicMock(returncode=0, pid=123)
        self.proc.__enter__.return_value = self.proc
        self.proc.communicate.return_value = (REF, None)
        self.spawn = self.enterContext(patch.object(watch.subprocess, 'Popen', return_value=self.proc))

    def test_read_only_git_with_fixed_target_and_clean_environment(self):
        transport = dict(HTTPS_PROXY='https://proxy.invalid', http_proxy='http://proxy.invalid',
                         NO_PROXY='localhost', ssl_cert_file='/example.crt', SSL_CERT_DIR='/certs',
                         GIT_SSL_CAINFO='/bundle.crt', curl_ca_bundle='/curl.crt')
        with patch.dict(os.environ, transport, clear=True, GIT_DIR='/other', GH_TOKEN='unused',
                        GIT_CONFIG_COUNT='3', GIT_SSL_NO_VERIFY='1', GIT_ASKPASS='unused'):
            self.assertEqual(watch.main_ref(), FIRST)
        command, = self.spawn.call_args.args
        options = self.spawn.call_args.kwargs
        self.assertEqual(command[-5:], ['ls-remote', '--exit-code', '--refs', source.REMOTE, 'refs/heads/main'])
        self.assertIn('http.followRedirects=false', command)
        self.assertIn('credential.helper=', command)
        self.assertEqual(options['cwd'], '/')
        self.assertTrue(options['start_new_session'])
        self.assertFalse({'GIT_DIR', 'GH_TOKEN', 'GIT_CONFIG_COUNT', 'GIT_SSL_NO_VERIFY',
                          'GIT_ASKPASS'} & options['env'].keys())
        self.assertTrue(transport.items() <= options['env'].items())
        self.assertEqual(options['env']['GIT_ALLOW_PROTOCOL'], 'https')
        self.assertLess(self.proc.communicate.call_args.kwargs['timeout'], watch.POLL)

    def test_ref_must_be_one_exact_nonzero_main_tip(self):
        for body in (b'', b'0' * 40 + REF[40:], REF * 2, REF.replace(b'main', b'other'), b'!' + REF[1:]):
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.proc.communicate.return_value = (body, None)
                watch.main_ref()
        self.proc.returncode = 1
        self.proc.communicate.return_value = (REF, None)
        with self.assertRaises(ValueError):
            watch.main_ref()

    def test_timeout_also_stops_https_helper(self):
        self.proc.communicate.side_effect = subprocess.TimeoutExpired('git', 6)
        with patch.object(os, 'killpg') as kill, self.assertRaises(subprocess.TimeoutExpired):
            watch.main_ref()
        kill.assert_called_once_with(self.proc.pid, signal.SIGKILL)


class Notifications(unittest.TestCase):
    def simulate(self, refs):
        now = 0
        polls, hints = [], []
        log = StringIO()

        def advance(seconds):
            nonlocal now
            self.assertGreater(seconds, 0)
            now += seconds

        responses = iter(refs)

        def read():
            tip = next(responses)
            polls.append(now)
            if tip is None:
                raise ValueError
            return tip

        with (patch.object(watch, 'time', SimpleNamespace(monotonic=lambda: now, sleep=advance)),
              patch.object(watch, 'main_ref', read),
              patch.object(watch, 'notify', lambda: hints.append(now)),
              redirect_stdout(log), self.assertRaises(StopIteration)):
            watch.watch()
        return polls, hints, log.getvalue()

    def test_initial_start_and_unchanged_head_do_not_notify(self):
        polls, hints, _ = self.simulate([FIRST] * 6)
        self.assertEqual(polls, [0, 12, 24, 36, 48, 60])
        self.assertFalse(hints)

    def test_one_change_with_one_reminder_and_coalesced_burst(self):
        _, hints, _ = self.simulate([FIRST] + [SECOND] * 9)
        self.assertEqual(hints, [17, 29])
        _, hints, _ = self.simulate([FIRST, SECOND] + [THIRD] * 8)
        self.assertEqual(hints, [17, 29, 41])

    def test_network_failure_backs_off_without_fabricating_a_change(self):
        polls, hints, _ = self.simulate([FIRST] + [None] * 5 + [FIRST, SECOND, SECOND])
        self.assertEqual(polls, [0, 12, 36, 84, 180, 360, 540, 552, 564])
        self.assertEqual(hints, [557, 569])

    def test_hourly_budget_defers_repeated_changes_to_the_existing_timer(self):
        _, hints, log = self.simulate([FIRST, SECOND, THIRD, FIRST, SECOND] + [THIRD] * 297 + [FIRST] * 4)
        self.assertEqual(hints, [17, 29, 41, 53, 3629, 3641])
        self.assertIn('原发布定时器', log)

    def test_signal_is_fixed_and_does_not_follow_links(self):
        with tempfile.TemporaryDirectory() as folder:
            signal_file, existing = Path(folder) / 'notify', Path(folder) / 'existing'
            with patch.object(watch, 'NOTIFY', signal_file):
                watch.notify()
                self.assertEqual(signal_file.read_bytes(), b'1\n')
                signal_file.rename(existing)
                signal_file.symlink_to(existing)
                with self.assertRaises(OSError):
                    watch.notify()

    def test_timer_controls_both_units_and_watches_only_a_fixed_path(self):
        root = Path(watch.__file__).parent
        service = (root / 'pdd-release-watch.service').read_text()
        path = (root / 'pdd-release-watch.path').read_text()
        for unit in (service, path):
            for relation in ('PartOf', 'WantedBy', 'Requisite'):
                self.assertIn(f'{relation}=pdd-release.timer\n', unit)
        self.assertIn('DynamicUser=yes', service)
        self.assertIn('RuntimeDirectory=' + watch.NOTIFY.parent.name + '\n', service)
        self.assertIn(f'PathChanged={watch.NOTIFY}\nUnit=pdd-release.service', path)
