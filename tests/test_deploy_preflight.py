"""Deployment smoke tests. No browser, real store, systemd or network required."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch

if os.name != 'posix':
    raise unittest.SkipTest('自动部署需要 Linux 服务账户与文件锁')
import fcntl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'work'))
import shop_backup

from deploy.auto import preflight


class Preflight(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.app = self.base / 'app'
        self.accounts = self.app / 'work/accounts'
        self.registry = self.accounts / 'registry.db'
        self.shop = self.accounts / ('a' * 32)
        self.live = self.app / 'work/live-data'
        self.out = self.app / 'outputs'
        self.backups = self.base / 'predeploy-backups'
        for folder in (self.shop, self.live, self.out):
            folder.mkdir(parents=True)
        # An older production schema predates workspaces.
        self.sql(
            self.registry,
            "create table accounts(id text,mall,status);"
            "insert into accounts values('" + self.shop.name + "','5','retry');"
            "insert into accounts values('" + 'b' * 32 + "',null,'retry');",
        )
        self.sql(
            self.shop / 'pdd.db', 'create table detail_daily(mall_id); insert into detail_daily values(5);'
        )
        self.sql(
            self.shop / 'collection.db', 'create table source_days(mid); insert into source_days values(5);'
        )
        self.main = self.enterContext(patch.object(preflight, 'check_main'))

    @staticmethod
    def sql(path, sql):
        with closing(sqlite3.connect(path)) as db:
            db.executescript(sql)

    def check(self):
        return preflight.check(self.app, shop_backup)

    def snapshot(self):
        return self.backups / preflight.snapshot(self.app, shop_backup, self.check())

    def test_check_never_migrates_or_creates_missing_files(self):
        before = {p: p.read_bytes() for p in self.app.rglob('*') if p.is_file()}
        self.assertEqual(self.check(), {self.shop.name: '5'})
        self.main.assert_called_once()
        self.assertEqual({p: p.read_bytes() for p in self.app.rglob('*') if p.is_file()}, before)
        self.assertFalse(self.backups.exists())
        self.registry.rename(self.accounts / 'old.db')
        with self.assertRaises(preflight.Blocked):
            self.check()
        self.assertFalse(self.registry.exists())

    def test_check_sees_uncheckpointed_registration_and_leaves_no_wal_sidecars(self):
        with closing(sqlite3.connect(self.registry)) as db:
            db.execute('pragma journal_mode=wal')
            db.executescript("update accounts set status='binding' where mall is null;")
            with self.assertRaisesRegex(preflight.Blocked, '绑定'):
                self.check()
            db.executescript("update accounts set status='retry' where mall is null;")
        self.assertEqual(list(self.accounts.glob('registry.db-*')), [])
        self.check()
        self.assertEqual(list(self.accounts.glob('registry.db-*')), [])

    def test_held_locks_and_recent_busy_status_block_but_crash_residue_expires(self):
        pending = self.accounts / ('b' * 32)
        pending.mkdir()
        for folder in (self.shop, self.live, self.out, pending):
            with self.subTest(folder=folder.name):
                status = folder / 'sync-status.json'
                status.write_text('{"busy":true}')
                with self.assertRaises(preflight.Blocked):
                    self.check()
                stale = time.time() - preflight.STALE_SECONDS - 1
                os.utime(status, (stale, stale))
                with (folder / 'operation.lock').open('wb') as f:
                    fcntl.flock(f, fcntl.LOCK_EX)
                    with self.assertRaises(preflight.Blocked):
                        self.check()
                self.check()
                self.assertTrue(json.loads(status.read_bytes())['busy'])

    def test_binding_invalid_registration_and_bad_state_block(self):
        self.sql(self.registry, "update accounts set status='binding' where mall is null;")
        with self.assertRaisesRegex(preflight.Blocked, '绑定'):
            self.check()
        self.sql(self.registry, "update accounts set status='retry',id='../other' where mall is null;")
        with self.assertRaisesRegex(preflight.Blocked, '编号'):
            self.check()
        self.sql(self.registry, "delete from accounts where mall is null;")
        (self.shop / 'sync-status.json').write_text('{"busy":"false"}')
        with self.assertRaisesRegex(preflight.Blocked, '状态'):
            self.check()
        self.sql(self.registry, 'alter table accounts rename column status to legacy;')
        with self.assertRaisesRegex(preflight.Blocked, '字段'):
            self.check()

    def test_low_space_rejected_before_pausing_services(self):
        usage = shutil.disk_usage(self.base)._replace(free=256 * 1024**2 + 1)
        with patch.object(preflight.shutil, 'disk_usage', return_value=usage):
            with self.assertRaisesRegex(preflight.Blocked, '空间不足'):
                self.check()
        self.assertFalse(self.backups.exists())

    def test_invalid_main_database_and_unsafe_backup_root_never_publish(self):
        self.backups.mkdir()
        self.backups.chmod(0o755)
        with self.assertRaisesRegex(preflight.Blocked, '独占'):
            self.snapshot()
        self.backups.chmod(0o700)
        (self.live / 'pdd.db').write_bytes(b'not a database')
        with self.assertRaises(sqlite3.DatabaseError):
            self.snapshot()
        self.assertEqual(list(self.backups.iterdir()), [])

    def test_private_snapshot_restores_live_database_including_wal_and_whitelisted_files(self):
        (self.out / 'live-cockpit.html').write_text('main')
        (self.shop / 'dashboard.html').write_text('shop')
        (self.live / 'incremental-v1.json').write_text('{"mid":1}')
        (self.live / 'shops.yaml').write_text('excluded')
        (self.shop / 'profile').mkdir()
        (self.shop / 'profile/Cookies').write_text('excluded')
        with closing(sqlite3.connect(self.live / 'pdd.db')) as db:
            db.execute('pragma journal_mode=wal')
            db.executescript('create table sales(amount); insert into sales values(150);')
            self.assertTrue((self.live / 'pdd.db-wal').is_file())
            package = self.snapshot()
            self.assertEqual(db.execute('select amount from sales').fetchall(), [(150,)])
        self.assertEqual(package.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.backups.stat().st_mode & 0o777, 0o700)
        with zipfile.ZipFile(package) as z:
            manifest = json.loads(z.read('manifest.json'))
            self.assertEqual(manifest['stores'], 1)
            self.assertEqual(set(z.namelist()), set(manifest['files']) | {'manifest.json'})
            self.assertFalse(any('profile' in n or 'yaml' in n for n in z.namelist()))
            self.assertEqual(z.read('local/outputs/live-cockpit.html'), b'main')
            self.assertEqual(z.read(f'local/work/accounts/{self.shop.name}/dashboard.html'), b'shop')
            self.assertEqual(z.read('local/work/live-data/incremental-v1.json'), b'{"mid":1}')
            for name, digest in manifest['files'].items():
                with z.open(name) as f:
                    self.assertEqual(preflight.checksum(f), digest)
            copy = self.base / 'copy.db'
            copy.write_bytes(z.read('local/work/live-data/pdd.db'))
            with closing(sqlite3.connect(copy)) as db:
                self.assertEqual(db.execute('select amount from sales').fetchall(), [(150,)])
            stores = self.base / 'stores.zip'
            stores.write_bytes(z.read(next(n for n in z.namelist() if n.startswith('shops/'))))
        self.assertEqual(shop_backup.restore_copy(stores, self.base / 'restore'), 1)

    def test_rotation_preserves_unrelated_archives_and_failed_attempts_publish_nothing(self):
        with patch.object(preflight, 'RETAIN', 2):
            first = self.snapshot()
            unrelated = self.backups / 'predeploy-20200101T110000000000Z.zip'
            unrelated.write_bytes(b'foreign')
            second = self.snapshot()
            third = self.snapshot()
            self.assertFalse(first.exists())
            expected = {second, third, unrelated}
            self.assertEqual(set(self.backups.iterdir()), expected)
            linked = self.out / 'live-cockpit.html'
            linked.symlink_to(self.registry)
            with self.assertRaisesRegex(preflight.Blocked, '符号链接'):
                self.check()
            with self.assertRaisesRegex(preflight.Blocked, '符号链接'):
                self.snapshot()
            self.assertEqual(set(self.backups.iterdir()), expected)
            linked.unlink()
            self.sql(self.shop / 'pdd.db', 'insert into detail_daily values(9);')
            with self.assertRaises(ValueError):
                self.snapshot()
            self.assertEqual(set(self.backups.iterdir()), expected)

    def test_cli_uses_candidate_modules_even_with_incompatible_installed_code(self):
        candidate = self.base / 'new'
        (candidate / 'work').mkdir(parents=True)
        for name in ('shop_backup', 'profit_store', 'account_manager', 'business_ledger', 'cash_rules', 'source_identity'):
            shutil.copyfile(ROOT / 'work' / (name + '.py'), candidate / 'work' / (name + '.py'))
        (self.app / 'work/shop_backup.py').write_text('raise AssertionError("old")')
        # Exercise the command entry point in a fresh interpreter without opening a socket.
        launch = """import runpy, sys
from unittest.mock import patch
sys.argv=sys.argv[1:]
with patch('http.client.HTTPConnection.connect',side_effect=ConnectionRefusedError):
    runpy.run_path(sys.argv[0],run_name='__main__')"""
        args = [
            sys.executable,
            '-I',
            '-B',
            '-c',
            launch,
            str(Path(preflight.__file__).resolve()),
            str(self.app),
        ]
        for mode in ('check', 'backup'):
            result = subprocess.run(
                [*args, mode, str(candidate)],
                cwd=self.app,
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn(self.shop.name, result.stdout)
        self.assertEqual(len(list(self.backups.glob('*.zip'))), 1)
        self.assertFalse((candidate / 'work/__pycache__').exists())
        (self.shop / 'sync-status.json').write_text('not-json')
        result = subprocess.run(
            [*args, 'backup', str(candidate)],
            cwd=self.app,
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn('JSONDecodeError', result.stderr)
        self.assertNotIn(self.shop.name, result.stderr)
        self.assertNotIn(str(self.app), result.stderr)
        self.assertEqual(len(list(self.backups.glob('*.zip'))), 1)


class PrimaryStatus(unittest.TestCase):
    @patch('http.client.HTTPConnection')
    def test_loopback_only_and_unexpected_responses_fail_closed(self, connect):
        client = connect.return_value
        main, state = MagicMock(status=200), MagicMock(status=200)
        main.read.return_value = b'main'
        for body, accepted in [(b'{"busy":false}', True), (b'{"busy":true}', False), (b'{}', False)]:
            client.getresponse.side_effect = [main, state]
            state.read.return_value = body
            if accepted:
                preflight.check_main()
            else:
                with self.assertRaises(preflight.Blocked):
                    preflight.check_main()
        self.assertTrue(all(call.args == ('127.0.0.1', 18764) for call in connect.call_args_list))
        self.assertEqual(
            [c.args for c in client.request.call_args_list],
            [('GET', '/account-id'), ('GET', '/status')] * 3,
        )
        client.connect.side_effect = ConnectionRefusedError
        preflight.check_main()
        client.connect.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            preflight.check_main()
