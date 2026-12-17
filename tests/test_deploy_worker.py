"""Offline release transactions. Use temporary trees and fake every external call."""

import stat
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path
from unittest.mock import call, patch

# The standalone worker locates source.py beside its script.
with patch.object(sys, 'path', sys.path.copy()):
    from deploy.auto import controller, worker


OLD = 'a' * 40
NEW = 'b' * 40
ADDED = 'work/skills/pdd-sync-shop/scripts/extra.py'
REMOVED = 'work/retired.py'
UPDATED = 'work/desk.js'


def manifest(sha, files):
    return dict(sha=sha, files={k: sha256(v).hexdigest() for k, v in files.items()})


def populate(root, files):
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


class Worker(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.app = home / 'app'
        self.state = home / 'state'
        self.current = self.state / 'current.json'
        self.candidate = self.state / 'candidate'
        self.previous = self.state / 'previous'
        self.enterContext(patch.multiple(worker, HOME=home, APP=self.app, STATE=self.state))
        self.enterContext(patch.object(worker, 'os', SimpleNamespace(**vars(worker.os))))
        self.uid = self.enterContext(patch.object(worker.os, 'geteuid', return_value=1001))
        self.latest = self.enterContext(patch.object(worker.source, 'latest', return_value=NEW))
        self.verified = self.enterContext(patch.object(worker.source, 'verified', return_value=True))
        self.fetch = self.enterContext(patch.object(worker.source, 'fetch', side_effect=self.checkout))
        self.run = self.enterContext(patch.object(worker.subprocess, 'run', side_effect=self.external))
        self.enterContext(redirect_stdout(StringIO()))
        self.actions = []
        self.before = {name: b'# fixture\n' for name in worker.REQUIRED}
        self.before.update({UPDATED: b'old()', REMOVED: b'old = True\n'})
        self.after = dict(self.before)
        del self.after[REMOVED]
        self.after.update({UPDATED: 'run("新版")'.encode(), ADDED: b'new = True\n'})
        self.other = {
            'work/accounts/registry.db': b'registry',
            'work/accounts/store/operations.db': b'receipts',
            'work/live-data/pdd.db': b'ledger',
            'work/vendor/xlrd.py': b'library',
            'work/local.py': b'unmanaged',
            'outputs/live-cockpit.html': b'generated',
            'outputs/sync-status.json': b'{"busy":false}',
            '.runtime/bin/python': b'never executed',
        }
        populate(self.app, {**self.before, **self.other})
        (self.app / UPDATED).chmod(0o640)
        (self.app / REMOVED).chmod(0o750)

    def checkout(self, sha, dest, previous=None):
        if sha == worker.BASE:
            self.assertIsNone(previous)
            files = self.before
        else:
            self.assertEqual(sha, NEW)
            self.assertIn(previous, (worker.BASE, OLD))
            files = self.after
        self.assertFalse(dest.exists())
        populate(dest, files)
        return set(files)

    def external(self, args, **kwargs):
        self.assertTrue(kwargs['check'])
        self.assertGreater(kwargs['timeout'], 0)
        self.assertEqual(args[1:3], ['-I', '-B'])
        if args[3] == worker.HERE / 'health.py':
            self.assertEqual(args[4:], [self.app])
            self.actions.append('health')
        else:
            self.assertEqual(args[0], self.app / '.runtime/bin/python')
            if args[3] == '-c':
                self.assertEqual(args[-2:], [self.candidate, self.app])
                self.assertEqual(kwargs['cwd'], self.candidate)
                self.actions.append('compile')
            else:
                self.assertEqual(args[3:5], [worker.HERE / 'preflight.py', self.app])
                self.assertEqual(args[6:], [self.candidate])
                self.assertIn(args[5], ('check', 'backup'))
                self.actions.append(args[5])
        return subprocess.CompletedProcess(args, 0)

    def installed(self):
        worker.save(self.current, manifest(OLD, self.before))

    def assert_tree(self, expected):
        actual = {
            p.relative_to(self.app).as_posix(): p.read_bytes() for p in self.app.rglob('*') if p.is_file()
        }
        self.assertEqual(actual, {**expected, **self.other})

    def prepare(self):
        self.installed()
        self.assertEqual(worker.main('stage'), 0)
        self.assertEqual(worker.main('backup'), 0)

    def fake_supervisor(self):
        # Run the real transaction ordering with local worker calls. No service
        # management commands, root account lookup or machine state access.
        root = self.app.parent / 'control'
        root.mkdir()
        self.enterContext(patch.multiple(controller, ROOT=root, JOURNAL=root / 'interrupted.json',
                                         GATE=root/'maintenance.lock'))
        controller.GATE.touch()
        controller.GATE.chmod(0o644)
        self.enterContext(
            patch.object(
                controller, 'worker', side_effect=lambda action: worker.main(action) != worker.NO_CHANGE
            )
        )
        running = {controller.WEB, controller.DESKTOP, controller.TIMERS[0]}
        self.enterContext(
            patch.object(
                controller, 'state', side_effect=lambda unit: 'active' if unit in running else 'inactive'
            )
        )
        return self.enterContext(patch.object(controller, 'service'))

    def test_first_release_preserves_unknown_files_and_can_restore_unmanaged_baseline(self):
        self.assertEqual(worker.main('stage'), 0)
        self.assert_tree(self.before)
        self.assertFalse(self.current.exists())
        self.assertEqual(self.fetch.call_args_list[0].args[0], worker.BASE)
        self.assertEqual(self.fetch.call_args_list[1], call(NEW, self.candidate, previous=worker.BASE))
        self.assertEqual(worker.main('check'), 0)
        self.assertEqual(worker.main('backup'), 0)
        self.assertEqual(self.actions, ['compile', 'check', 'check', 'backup'])
        self.assertEqual(self.verified.call_args_list, [call(NEW), call(NEW)])
        restore = worker.read(self.previous / 'restore.json')
        self.assertIsNone(restore['current'])
        self.assertIsNone(restore['old'][ADDED])
        self.assertEqual(restore['modes'][REMOVED], 0o750)
        self.assertEqual(worker.inventory(self.previous, self.before), manifest(OLD, self.before)['files'])
        self.assert_tree(self.before)
        self.assertEqual(worker.main('apply'), 0)
        self.assert_tree(self.after)
        self.assertEqual(worker.read(self.current), manifest(NEW, self.after))
        self.assertEqual(stat.S_IMODE((self.app / UPDATED).stat().st_mode), 0o640)
        self.assertEqual(stat.S_IMODE((self.app / ADDED).stat().st_mode), 0o600)
        self.assertEqual(worker.main('stage'), worker.NO_CHANGE)
        self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual(worker.main('rollback'), 0)
        self.assert_tree(self.before)
        self.assertFalse(self.current.exists())
        self.assertEqual(stat.S_IMODE((self.app / REMOVED).stat().st_mode), 0o750)

    def test_initial_rollback_recovers_the_actual_partial_source_tree(self):
        (self.app / UPDATED).write_bytes(self.after[UPDATED])
        (self.app / 'work/shop_backup.py').unlink()
        original = dict(self.before)
        del original['work/shop_backup.py']
        original[UPDATED] = self.after[UPDATED]
        self.assertEqual(worker.main('stage'), 0)
        worker.main('backup')
        worker.main('apply')
        self.assert_tree(self.after)
        worker.main('rollback')
        self.assert_tree(original)
        self.assertFalse(self.current.exists())

    def test_first_release_when_code_is_already_current_skips_restart(self):
        (self.app / REMOVED).unlink()
        populate(self.app, self.after)
        service = self.fake_supervisor()
        controller.deploy()
        service.assert_not_called()
        self.assertEqual(worker.read(self.current), manifest(NEW, self.after))
        self.assert_tree(self.after)

    def test_read_only_destination_is_rejected_before_stop(self):
        self.installed()
        service = self.fake_supervisor()
        with patch.object(worker.os, 'access', return_value=False):
            with self.assertRaisesRegex(worker.Refused, '目录无法写入'):
                controller.deploy()
        service.assert_not_called()
        self.assert_tree(self.before)

    def test_document_only_commit_advances_revision_without_interrupting_services(self):
        self.installed()
        self.after = self.before.copy()
        service = self.fake_supervisor()
        controller.deploy()
        service.assert_not_called()
        self.assertEqual(worker.read(self.current), manifest(NEW, self.before))
        self.fetch.assert_called_once_with(NEW, self.candidate, previous=OLD)
        self.assertFalse((self.state / 'plan.json').exists())
        self.assertFalse(self.previous.exists())
        self.assertNotIn('check', self.actions)
        self.assert_tree(self.before)

    def test_unverified_or_unavailable_main_never_starts_preflight(self):
        self.installed()
        self.latest.return_value = 'not-a-sha'
        with self.assertRaises(worker.Refused):
            worker.main('stage')
        self.verified.assert_not_called()
        self.latest.return_value = NEW
        self.verified.return_value = False
        self.assertEqual(worker.main('stage'), worker.NO_CHANGE)
        self.fetch.assert_not_called()
        self.verified.return_value = True
        self.latest.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            worker.main('stage')
        self.latest.side_effect = None
        self.fetch.side_effect = OSError('offline')
        with self.assertRaises(OSError):
            worker.main('stage')
        self.run.assert_not_called()
        self.assertEqual(worker.read(self.current), manifest(OLD, self.before))
        self.assert_tree(self.before)

    def test_incomplete_or_unimportable_candidate_never_becomes_active(self):
        self.installed()
        del self.after['work/native_web.py']
        with self.assertRaises(worker.Refused):
            worker.main('stage')
        self.run.assert_not_called()
        self.after['work/native_web.py'] = b'invalid'
        self.run.side_effect = subprocess.CalledProcessError(1, 'compile')
        with self.assertRaises(subprocess.CalledProcessError):
            worker.main('stage')
        self.assertFalse((self.state / 'plan.json').exists())
        self.assertEqual(worker.read(self.current), manifest(OLD, self.before))
        self.assert_tree(self.before)

    def test_unmanaged_collision_and_source_drift_stop_even_the_first_deployment(self):
        local = self.app / UPDATED
        local.write_bytes(b'local edits')
        with self.assertRaises(worker.Refused):
            worker.main('stage')
        self.assertEqual(local.read_bytes(), b'local edits')
        local.write_bytes(self.before[UPDATED])
        self.installed()
        self.after['work/local.py'] = b'new tracked path'
        with self.assertRaises(worker.Refused):
            worker.main('stage')
        self.run.assert_not_called()
        self.assert_tree(self.before)

    def test_recheck_before_and_after_snapshot_rejects_source_drift(self):
        self.installed()
        worker.main('stage')
        local = self.app / UPDATED
        local.write_bytes(b'changed after staging')
        with self.assertRaises(worker.Refused):
            worker.main('backup')
        self.assertFalse(self.previous.exists())
        local.write_bytes(self.before[UPDATED])
        worker.main('backup')
        local.write_bytes(b'changed after backup')
        with self.assertRaises(worker.Refused):
            worker.main('apply')
        self.assert_tree({**self.before, UPDATED: b'changed after backup'})

    def test_backup_failure_preserves_old_restore_point_and_running_version(self):
        self.installed()
        worker.main('stage')
        populate(self.previous, {'restore.json': b'old snapshot'})
        self.run.side_effect = subprocess.CalledProcessError(1, 'backup')
        with self.assertRaises(subprocess.CalledProcessError):
            worker.main('backup')
        self.assertEqual((self.previous / 'restore.json').read_bytes(), b'old snapshot')
        self.assertEqual(worker.read(self.current), manifest(OLD, self.before))
        self.assert_tree(self.before)

    def test_moved_branch_revoked_check_or_outage_after_snapshot_aborts(self):
        self.installed()
        worker.main('stage')
        self.latest.return_value = 'c' * 40
        with self.assertRaises(worker.Refused):
            worker.main('backup')
        self.latest.return_value = NEW
        self.verified.return_value = False
        with self.assertRaises(worker.Refused):
            worker.main('backup')
        self.latest.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            worker.main('backup')
        self.assertEqual(worker.read(self.current), manifest(OLD, self.before))
        self.assert_tree(self.before)

    def test_timeout_stops_only_once_and_manual_release_allows_retry(self):
        self.installed()
        service = self.fake_supervisor()
        marker = self.state/'predeploy-failure.json'

        def timeout(args, **kwargs):
            if 'backup' in args:
                self.assertEqual(worker.read(marker)['phase'], 'stopping')
                raise subprocess.TimeoutExpired('backup', 600)
            return self.external(args, **kwargs)

        self.run.side_effect = timeout
        with self.assertRaises(subprocess.TimeoutExpired):
            controller.deploy()
        self.assertEqual(worker.read(marker), dict(
            sha=NEW, attempt=1, phase='backup', reason='TimeoutExpired', retry_at=None))
        controller.deploy()
        controller.deploy()
        self.assertEqual(service.call_args_list.count(call('stop', controller.WEB)), 1)
        self.assertEqual(worker.read(self.current)['sha'], OLD)
        self.assertFalse(controller.JOURNAL.exists())
        marker.rename(self.state/'reviewed.json')
        self.run.side_effect = self.external
        controller.deploy()
        self.assertEqual(worker.read(self.current)['sha'], NEW)
        self.assertFalse(marker.exists())

    def test_final_confirmation_has_bounded_backoff_per_revision(self):
        self.installed()
        service = self.fake_supervisor()
        marker = self.state/'predeploy-failure.json'
        self.latest.side_effect = [NEW, TimeoutError(), NEW] * 3
        now = 1000
        for attempt, delay in enumerate((*worker.RETRY_DELAYS, None), 1):
            with patch.object(worker.time, 'time', return_value=now):
                with self.assertRaises(TimeoutError):
                    controller.deploy()
                record = worker.read(marker)
                self.assertEqual(record['attempt'], attempt)
                self.assertEqual(record['retry_at'], now + delay if delay else None)
                controller.deploy()
                self.assertEqual(service.call_args_list.count(call('stop', controller.WEB)), attempt)
                self.assertFalse(worker.paused('c' * 40))
            now += delay or 0
        self.assertEqual(worker.read(self.current)['sha'], OLD)

    def test_failed_reservation_never_stops_the_original_services(self):
        self.installed()
        service = self.fake_supervisor()
        with patch.object(worker, 'arm', side_effect=OSError('disk full')), self.assertRaises(OSError):
            controller.deploy()
        self.assertNotIn(call('stop', controller.WEB), service.call_args_list)
        self.assertFalse(controller.JOURNAL.exists())

    def test_last_network_check_failure_restarts_original_program_without_applying(self):
        self.installed()
        service = self.fake_supervisor()
        self.latest.side_effect = [NEW, TimeoutError()]
        with self.assertRaises(TimeoutError):
            controller.deploy()
        self.assert_tree(self.before)
        self.assertEqual(worker.read(self.current), manifest(OLD, self.before))
        self.assertFalse((self.state / 'failed.json').exists())
        self.assertFalse(controller.JOURNAL.exists())
        self.assertEqual(self.actions.count('health'), 2)
        self.assertEqual(
            service.call_args_list[-3:],
            [
                call('start', controller.DESKTOP),
                call('start', controller.WEB),
                call('start', controller.TIMERS[0]),
            ],
        )

    def test_health_failure_can_restore_old_release_and_quarantine_failed_sha(self):
        self.installed()
        service = self.fake_supervisor()

        def fail_new_release(args, **kwargs):
            result = self.external(args, **kwargs)
            if self.actions[-1] == 'health' and self.actions.count('health') == 2:
                self.assert_tree(self.after)
                raise subprocess.CalledProcessError(1, 'health')
            return result

        self.run.side_effect = fail_new_release
        with self.assertRaises(subprocess.CalledProcessError):
            controller.deploy()
        self.assertEqual(self.actions.count('health'), 3)
        self.assertFalse(controller.JOURNAL.exists())
        self.assertEqual(service.call_args, call('start', controller.TIMERS[0]))
        self.assert_tree(self.before)
        self.assertEqual(worker.read(self.current), manifest(OLD, self.before))
        self.assertEqual(worker.read(self.state / 'failed.json'), NEW)
        self.fetch.reset_mock()
        self.assertEqual(worker.main('stage'), worker.NO_CHANGE)
        self.fetch.assert_not_called()

    def test_interrupted_apply_restores_mixed_tree_and_rollback_is_repeatable(self):
        self.prepare()
        self.fake_supervisor()
        controller.remember('writing', [controller.TIMERS[0]])
        write = worker.write

        def interrupt(path, *args, **kwargs):
            if path == self.app / ADDED:
                raise OSError('disk full')
            write(path, *args, **kwargs)

        with patch.object(worker, 'write', side_effect=interrupt):
            with self.assertRaises(OSError):
                worker.main('apply')
        self.assertEqual((self.app / UPDATED).read_bytes(), self.after[UPDATED])
        self.assertFalse((self.app / REMOVED).exists())
        self.assertFalse((self.app / ADDED).exists())
        self.assertEqual(worker.read(self.current), manifest(OLD, self.before))
        controller.restore()
        self.assertFalse(controller.JOURNAL.exists())
        self.assert_tree(self.before)
        self.assertEqual(worker.main('rollback'), 0)
        self.assert_tree(self.before)

    def test_candidate_and_restore_integrity_checked_before_any_writes(self):
        self.prepare()
        (self.candidate / ADDED).write_bytes(b'substituted')
        with self.assertRaises(worker.Refused):
            worker.main('apply')
        self.assert_tree(self.before)
        (self.candidate / ADDED).write_bytes(self.after[ADDED])
        worker.main('apply')
        (self.previous / REMOVED).write_bytes(b'damaged')
        with self.assertRaises(worker.Refused):
            worker.main('rollback')
        self.assert_tree(self.after)

    def test_rollback_preserves_unexpected_edits_instead_of_overwriting_them(self):
        self.prepare()
        worker.main('apply')
        (self.app / UPDATED).write_bytes(b'unknown')
        with self.assertRaises(worker.Refused):
            worker.main('rollback')
        self.assert_tree({**self.after, UPDATED: b'unknown'})

    def test_untrusted_paths_and_symlinks_are_rejected_even_with_matching_bytes(self):
        for path in ('../remote.py', 'work/accounts/registry.db', 'outputs/live-cockpit.html'):
            with self.subTest(path=path), self.assertRaises(worker.Refused):
                worker.checked(self.app, path)
        outsider = self.app.parent / 'outside'
        outsider.write_bytes(self.before[UPDATED])
        local = self.app / UPDATED
        local.unlink()
        local.symlink_to(outsider)
        with self.assertRaises(worker.Refused):
            worker.main('stage')
        self.assertEqual(outsider.read_bytes(), self.before[UPDATED])
        local.unlink()
        local.write_bytes(self.before[UPDATED])
        self.prepare()
        (self.app / 'work/skills').symlink_to(self.app.parent, target_is_directory=True)
        with self.assertRaises(worker.Refused):
            worker.main('apply')
        self.assertFalse((self.app.parent / 'pdd-sync-shop').exists())

    def test_root_execution_and_redirected_application_directory_fail_closed(self):
        self.uid.return_value = 0
        with self.assertRaises(worker.Refused):
            worker.main('stage')
        self.uid.return_value = 1001
        redirect = self.app.parent / 'alias'
        redirect.symlink_to(self.app, target_is_directory=True)
        for key in ('APP', 'STATE'):
            with patch.object(worker, key, redirect), self.assertRaises(worker.Refused):
                worker.main('stage')
        self.latest.assert_not_called()
        self.run.assert_not_called()

    def test_candidate_and_rollback_roots_cannot_be_swapped_for_links(self):
        self.prepare()
        for root, action, expected in (
            (self.candidate, 'apply', self.before),
            (self.previous, 'rollback', self.after),
        ):
            with self.subTest(action=action):
                real = root.rename(root.with_suffix('.real'))
                root.symlink_to(real, target_is_directory=True)
                with self.assertRaises(worker.Refused):
                    worker.main(action)
                self.assert_tree(expected)
                root.unlink()
                real.rename(root)
                self.assertEqual(worker.main(action), 0)
