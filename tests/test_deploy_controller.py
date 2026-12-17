"""Exercise deploy and recovery ordering without systemd, user lookups or network."""

import fcntl
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from deploy.auto import controller as ctl

TIMERS = (ctl.TIMERS[0], ctl.TIMERS[2])
PAUSE = ('stop', *TIMERS)
RESUME = ('start', *TIMERS)
STOP = [('stop', ctl.WEB), ('stop', ctl.DESKTOP)]
START = [('start', ctl.DESKTOP), ('start', ctl.WEB)]


class Controller(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(ctl, ROOT=root, JOURNAL=root / 'interrupted.json',
                                         GATE=root/'maintenance.lock'))
        ctl.GATE.touch()
        ctl.GATE.chmod(0o644)
        self.enterContext(patch.object(ctl.os, 'umask'))
        self.enterContext(redirect_stdout(StringIO()))
        self.account = self.enterContext(
            patch.object(ctl.pwd, 'getpwnam', return_value=SimpleNamespace(pw_uid=1111, pw_gid=2222))
        )
        self.run = self.enterContext(patch.object(ctl.subprocess, 'run', side_effect=self.execute))
        self.states = {unit: 'active' for unit in (ctl.WEB, ctl.DESKTOP, *TIMERS)}
        self.events = []
        self.phases = []
        self.results = {}
        self.race = False

    def record(self):
        return json.loads(ctl.JOURNAL.read_bytes()) if ctl.JOURNAL.exists() else {}

    def execute(self, args, **kwargs):
        """Simulate systemctl and the separate worker process, including nonzero exits."""
        if args[0] == '/usr/bin/python3':
            self.assertEqual(args[1:-1], ['-I', '-B', ctl.HERE / 'worker.py'])
            event = args[-1]
        else:
            self.assertEqual(args[0], '/usr/bin/systemctl')
            self.assertTrue(kwargs['check'])
            self.assertGreater(kwargs['timeout'], 0)
            if args[1] == 'show':
                self.assertEqual(args[2:-1], ['--property=ActiveState', '--value'])
                state = self.states.get(args[-1], 'inactive')
                return subprocess.CompletedProcess(args, 0, stdout=state + '\n')
            self.assertIn(args[1], ('start', 'stop'))
            self.assertGreater(len(args), 2)
            event = tuple(args[1:])
            if event == PAUSE and self.race:
                self.states[ctl.JOBS[0]] = 'activating'
        self.events.append(event)
        self.phases.append(self.record().get('phase'))
        codes = self.results.get(event)
        code = codes.pop(0) if codes else 0
        if code and kwargs.get('check'):
            raise subprocess.CalledProcessError(code, args)
        return subprocess.CompletedProcess(args, code)

    def test_busy_gate_defers_and_excludes_new_writes_through_stop(self):
        with ctl.GATE.open('rb') as active:
            fcntl.flock(active, fcntl.LOCK_SH)
            ctl.main('deploy')
            self.assertEqual(self.events, ['stage', 'health', PAUSE, RESUME])
        self.events.clear()
        checked = []

        def step(args, **kwargs):
            result = self.execute(args, **kwargs)
            if args[-1] == 'check' or args[1:3] in (['stop', ctl.WEB], ['stop', ctl.DESKTOP]):
                with ctl.GATE.open('rb') as writer, self.assertRaises(BlockingIOError):
                    fcntl.flock(writer, fcntl.LOCK_SH | fcntl.LOCK_NB)
                checked.append(args[-1])
            if args[-1] == 'backup':
                with ctl.GATE.open('rb') as snapshot:
                    fcntl.flock(snapshot, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return result

        self.run.side_effect = step
        ctl.main('deploy')
        self.assertEqual(checked, ['check', ctl.WEB, ctl.DESKTOP])
        self.assertFalse(ctl.JOURNAL.exists())

    def test_invalid_gate_prevents_stop(self):
        ctl.GATE.chmod(0o666)
        with self.assertRaises(RuntimeError):
            ctl.main('deploy')
        self.assertEqual(self.events, ['stage', 'health', PAUSE, RESUME])

    def test_boot_reverts_files_before_any_service_or_network(self):
        ctl.remember('writing', TIMERS)
        self.results['rollback'] = [1, 0]
        with self.assertRaises(subprocess.CalledProcessError):
            ctl.main('boot')
        self.assertEqual(self.record()['phase'], 'writing')
        ctl.main('boot')
        ctl.main('boot')
        self.assertEqual(self.events, ['rollback', 'rollback'])
        self.assertEqual(self.record()['phase'], 'restored')
        ctl.main('deploy')
        self.assertEqual(self.events[2:], [*START, 'health', RESUME])
        self.assertFalse(ctl.JOURNAL.exists())

    def test_boot_guard_orders_services_and_timers_without_a_start_cycle(self):
        unit = (ctl.HERE/'pdd-release-restore.service').read_text()
        self.assertIn('DefaultDependencies=no', unit)
        self.assertIn('RemainAfterExit=true', unit)
        self.assertIn('controller.py boot', unit)
        self.assertIn('restore_pages.py boot', unit)
        self.assertNotIn('systemctl', unit)
        self.assertNotIn('network-online.target', unit)
        drop = (ctl.HERE/'restore.conf').read_text()
        for directive in ('Requires', 'After'):
            self.assertIn(directive+'=pdd-release-restore.service', drop)
        setup = (ctl.HERE/'install.sh').read_text()
        for unit in (ctl.DESKTOP, ctl.WEB, 'pdd-web-login.service', 'pdd-release.service',
                     'pdd-operations-{daily,review,repair,backup}.{timer,service}'):
            self.assertIn(unit, setup)
        self.assertIn('45-pdd-release-restore.conf', setup)

    def test_normal_order_and_only_previously_active_timers_resume(self):
        self.states[ctl.TIMERS[3]] = 'failed'
        ctl.main('deploy')
        self.assertEqual(
            self.events,
            ['stage', 'health', PAUSE, 'check', *STOP, 'backup', 'apply', *START, 'health', RESUME],
        )
        self.assertEqual(
            self.phases,
            [
                None,
                None,
                'pausing',
                'pausing',
                'stopping',
                'stopping',
                'stopping',
                'writing',
                'writing',
                'writing',
                'writing',
                'healthy',
            ],
        )
        self.assertFalse(ctl.JOURNAL.exists())

    def test_no_timers_configured_never_sends_empty_service_commands(self):
        for timer in TIMERS:
            self.states[timer] = 'inactive'
        ctl.main('deploy')
        self.assertEqual(
            self.events, ['stage', 'health', 'check', *STOP, 'backup', 'apply', *START, 'health']
        )

    def test_unavailable_application_or_busy_job_defers_before_any_service_changes(self):
        for unit, value in [
            (ctl.WEB, 'failed'),
            (ctl.DESKTOP, 'inactive'),
            *[(job, 'active') for job in ctl.JOBS],
        ]:
            with self.subTest(unit=unit), patch.dict(self.states, {unit: value}):
                self.events.clear()
                ctl.main('deploy')
                self.assertEqual(self.events, ['stage'])
                self.assertFalse(ctl.JOURNAL.exists())
        self.states[ctl.JOBS[0]] = ''
        with self.assertRaises(RuntimeError):
            ctl.main('deploy')
        self.assertFalse(ctl.JOURNAL.exists())

    def test_job_started_while_pausing_timers_only_restores_timers(self):
        self.race = True
        ctl.main('deploy')
        self.assertEqual(self.events, ['stage', 'health', PAUSE, RESUME])
        self.assertFalse(ctl.JOURNAL.exists())

    def test_partial_pause_or_service_stop_failure_restores_without_switching_code(self):
        for failed, expected in [
            (PAUSE, [PAUSE, RESUME]),
            (STOP[1], [PAUSE, 'check', *STOP, *START, 'health', RESUME]),
        ]:
            with self.subTest(failed=failed):
                self.events.clear()
                self.results[failed] = [1]
                with self.assertRaises(subprocess.CalledProcessError):
                    ctl.main('deploy')
                self.assertEqual(self.events, ['stage', 'health', *expected])
                self.assertFalse(ctl.JOURNAL.exists())

    def test_health_preflight_and_backup_failures_do_not_attempt_rollback(self):
        for step, expected in [
            ('health', ['stage', 'health']),
            ('check', ['stage', 'health', PAUSE, 'check', RESUME]),
            ('backup', ['stage', 'health', PAUSE, 'check', *STOP, 'backup', *START, 'health', RESUME]),
        ]:
            with self.subTest(step=step):
                self.events.clear()
                self.results[step] = [1]
                with self.assertRaises(subprocess.CalledProcessError):
                    ctl.main('deploy')
                self.assertEqual(self.events, expected)
                self.assertFalse(ctl.JOURNAL.exists())

    def test_every_persisted_phase_is_recoverable_and_recovery_is_idempotent(self):
        for phase, expected in {
            'pausing': [RESUME],
            'stopping': [*START, 'health', RESUME],
            'writing': [*STOP, 'rollback', *START, 'health', RESUME],
            'restored': [*START, 'health', RESUME],
            'healthy': [RESUME],
        }.items():
            with self.subTest(phase=phase):
                self.events.clear()
                ctl.remember(phase, TIMERS)
                self.assertEqual(self.record(), dict(phase=phase, timers=list(TIMERS)))
                ctl.main('recover')
                self.assertEqual(self.events, expected)
                self.assertFalse(ctl.JOURNAL.exists())
                ctl.main('recover')
                self.assertEqual(self.events, expected)

    def test_failed_rollback_and_recovery_health_resume_from_last_durable_step(self):
        self.results = {'health': [0, 1, 1], 'rollback': [1]}
        with self.assertRaises(subprocess.CalledProcessError):
            ctl.main('deploy')
        self.assertEqual(self.record()['phase'], 'writing')
        self.assertEqual(self.events[-3:], [*STOP, 'rollback'])
        self.assertNotIn(RESUME, self.events)
        self.events.clear()
        with self.assertRaises(subprocess.CalledProcessError):
            ctl.main('recover')
        self.assertEqual(self.events, [*STOP, 'rollback', *START, 'health'])
        self.assertEqual(self.record()['phase'], 'restored')
        self.events.clear()
        # A fresh timer tick must resolve the old transaction before trying a new one.
        ctl.main('deploy')
        self.assertEqual(self.events, [*START, 'health', RESUME])
        self.assertFalse(ctl.JOURNAL.exists())

    def test_timer_restart_failure_after_success_does_not_undo_healthy_release(self):
        self.results[RESUME] = [1]
        with self.assertRaises(subprocess.CalledProcessError):
            ctl.main('deploy')
        self.assertEqual(self.record(), dict(phase='healthy', timers=list(TIMERS)))
        self.events.clear()
        ctl.main('recover')
        self.assertEqual(self.events, [RESUME])
        self.assertFalse(ctl.JOURNAL.exists())

    def test_invalid_journal_is_retained_without_running_any_command(self):
        invalid = [
            [],
            {},
            dict(phase='writing'),
            dict(phase=[], timers=[]),
            dict(phase='unknown', timers=[]),
            dict(phase='writing', timers=[ctl.WEB]),
            dict(phase='writing', timers=['nginx.service']),
            dict(phase='stopping', timers=[TIMERS[0], TIMERS[0]]),
            dict(phase='stopping', timers={TIMERS[0]: True}),
            dict(phase='healthy', timers=''),
            dict(phase='restored', timers=[], extra=True),
        ]
        for record in invalid:
            with self.subTest(record=record):
                ctl.JOURNAL.write_text(json.dumps(record))
                with self.assertRaises(RuntimeError):
                    ctl.main('deploy')
                self.assertEqual(self.record(), record)
        ctl.JOURNAL.write_bytes(b'{"phase":')
        with self.assertRaises((RuntimeError, json.JSONDecodeError)):
            ctl.main('recover')
        self.assertEqual(ctl.JOURNAL.read_bytes(), b'{"phase":')
        self.run.assert_not_called()
        self.account.assert_not_called()

    def test_concurrent_controller_cannot_start_another_transaction(self):
        with (ctl.ROOT / 'lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                ctl.main('deploy')
        self.run.assert_not_called()

    def test_worker_drops_ids_groups_and_inherited_environment(self):
        with patch.dict(ctl.os.environ, {'PYTHONPATH': '/fixture', 'GIT_DIR': '/fixture'}):
            self.assertTrue(ctl.worker('stage'))
        self.account.assert_called_once_with('pdd-dashboard')
        args, kwargs = self.run.call_args
        self.assertEqual(args, (['/usr/bin/python3', '-I', '-B', ctl.HERE / 'worker.py', 'stage'],))
        self.assertEqual((kwargs['user'], kwargs['group'], kwargs['extra_groups']), (1111, 2222, []))
        self.assertEqual(kwargs['cwd'], '/')
        self.assertEqual(
            kwargs['env'], dict(HOME='/var/lib/pdd-dashboard', PATH='/usr/bin:/bin', LANG='C.UTF-8')
        )
        self.assertFalse(kwargs.get('shell'))

    def test_no_privileged_worker_or_privileged_primary_group(self):
        for uid, gid in [(0, 2222), (1111, 0)]:
            with self.subTest(uid=uid, gid=gid):
                self.account.return_value = SimpleNamespace(pw_uid=uid, pw_gid=gid)
                with self.assertRaises(RuntimeError):
                    ctl.worker('apply')
        self.run.assert_not_called()

    def test_only_stage_treats_no_change_as_success(self):
        self.results = {'stage': [10], 'apply': [10]}
        ctl.main('deploy')
        self.assertEqual(self.events, ['stage'])
        self.assertFalse(ctl.JOURNAL.exists())
        with self.assertRaises(subprocess.CalledProcessError):
            ctl.worker('apply')

    def test_command_and_unit_allowlists(self):
        for func, args in [
            (ctl.main, ('rollback',)),
            (ctl.service, ('restart', ctl.WEB)),
            (ctl.service, ('stop', ctl.WEB, 'nginx.service')),
            (ctl.service, ('start', ctl.JOBS[0])),
            (ctl.state, ('--all',)),
            (ctl.state, ('nginx.service',)),
            (ctl.worker, ('exec',)),
        ]:
            with self.subTest(func=func.__name__, args=args), self.assertRaises(ValueError):
                func(*args)
        self.run.assert_not_called()
