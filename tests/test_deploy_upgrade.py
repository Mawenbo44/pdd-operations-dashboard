"""Offline upgrades of synthetic root-owned publisher trees, no host service access."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from deploy.auto import upgrade as u


@unittest.skipUnless(shutil.which('bash') and Path('/usr/bin/python3').is_file(), 'Linux installer')
class InstallerCheck(unittest.TestCase):
    def test_system_scope_and_all_guarded_services_before_changes(self):
        # Intercept the verifier without touching the host's service manager.
        script = """
        systemd-analyze() { printf '%s\\n' "$@"; return "$result"; }
        . "$1" --check
        """
        for result in (0, 1):
            run = subprocess.run(['bash', '-c', script, '_', u.HERE/'install.sh'],
                                 env=dict(os.environ, result=str(result)), text=True, capture_output=True)
            self.assertEqual(run.returncode, result, run.stderr)
            args = run.stdout.splitlines()
            self.assertIn('--system', args)
            self.assertNotIn('--user', args)
            self.assertIn('verify', args)
            expected = {p.name for p in (u.HERE.parent/'systemd').glob('pdd-*')}
            expected.update('./'+p.name for p in u.HERE.glob('pdd-release*') if p.suffix in ('.service', '.timer'))
            self.assertEqual({v for v in args if v.endswith(('.service', '.timer'))}, expected)
            self.assertEqual('未修改服务' in run.stdout, result == 0)


class Upgrade(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.multiple(u, APP=root/'app', AUTH=root/'auth', CONTROL=root/'control',
                                         UNITS=root/'units', STATE=root/'state.json'))
        self.system = self.enterContext(patch.object(u.host, 'system'))
        for folder in (u.APP, u.AUTH, u.CONTROL, u.UNITS, u.UNITS/'pdd-release.service.d'):
            folder.mkdir()
        self.hook = u.UNITS/'pdd-release.service.d/50-auth-pages.conf'
        self.hook.write_bytes((u.HERE.parent/'pages_release/pages.conf').read_bytes())
        (u.AUTH/'client.py').write_bytes((u.HERE.parent/'pages_release/client.py').read_bytes())
        for name in ('pdd-release.service', 'pdd-release.timer'):
            (u.UNITS/name).write_bytes((u.HERE/name).read_bytes())
        self.original_fast = u.CONTROL/'before-fast-release'
        self.original_fast.mkdir()
        (self.original_fast/'app-source.py').write_bytes(b'prior original')
        u.STATE.write_text(json.dumps(dict(pending=None)))
        self.backup = u.CONTROL/u.BACKUP
        self.new = u.payload()
        self.before = {}
        for path in self.new:
            if ((path.parent == u.APP and path.name in u.OLD_APP)
                    or (path.parent == u.AUTH and path.name in u.OLD_AUTH) or path.name == 'source.py'):
                self.before[path] = b'# synthetic previous ' + path.name.encode()
                u.pages.write(path, self.before[path], 0o644)
            else:
                self.before[path] = None
        for names, base in ((u.OLD_APP, u.APP), (u.OLD_AUTH, u.AUTH)):
            self.enterContext(patch.dict(names, {n: sha256(self.before[base/n]).hexdigest() for n in names}))
        self.enterContext(patch.object(u.host,'KNOWN',{sha256(self.before[u.APP/'source.py']).hexdigest()}))

    def assert_files(self, expected):
        self.assertEqual({p: u.current(p) for p in self.new}, expected)
        self.assertEqual((self.original_fast/'app-source.py').read_bytes(), b'prior original')
        self.assertTrue(self.hook.exists())
        self.assertTrue(all(c.args == ('daemon-reload',) for c in self.system.call_args_list))

    def test_install_repeat_and_restore_with_bootstrap_worker(self):
        self.before[u.APP/'worker.py'] = data = b'# reviewed bootstrap worker'
        (u.APP/'worker.py').write_bytes(data)
        with patch.object(u, 'BOOTSTRAP_WORKER', sha256(data).hexdigest()):
            u.upgrade()
            self.assert_files(self.new)
            saved = self.backup.read_bytes()
            self.assertEqual(self.backup.stat().st_mode & 0o777, 0o600)
            u.upgrade()
            self.assertEqual(saved, self.backup.read_bytes())
            u.upgrade(True)
            self.assert_files(self.before)
            self.assertEqual(saved, self.backup.read_bytes())

    def test_matching_fast_downloaders_survive_upgrade_and_restore(self):
        for path in (u.APP/'source.py', u.AUTH/'source.py'):
            self.before[path] = self.new[path]
            u.pages.write(path, self.before[path], 0o644)
        u.upgrade()
        self.assert_files(self.new)
        u.upgrade(True)
        self.assert_files(self.before)

    def test_drift_corrupt_backup_and_pending_publication_fail_closed(self):
        u.STATE.write_text(json.dumps(dict(pending='a'*40)))
        with self.assertRaisesRegex(RuntimeError, '未完成'):
            u.upgrade()
        u.STATE.write_text(json.dumps(dict(pending=None)))
        path = u.APP/'worker.py'
        path.write_bytes(b'# unknown')
        with self.assertRaisesRegex(RuntimeError, '未知'):
            u.upgrade()
        self.assertFalse(self.backup.exists())
        path.write_bytes(self.before[path])
        u.upgrade()
        path.write_bytes(b'# unknown')
        with self.assertRaisesRegex(RuntimeError, '本机修改'):
            u.upgrade(True)
        self.assertEqual(path.read_bytes(), b'# unknown')
        path.write_bytes(self.new[path])
        self.backup.write_bytes(b'{}')
        with self.assertRaisesRegex(RuntimeError, '清单'):
            u.upgrade(True)
        self.assert_files(self.new)

    def test_write_failure_restores_both_programs(self):
        original = u.pages.write
        def fail(path, data, *args):
            if path == u.AUTH/'health.py' and data == self.new[path]:
                raise OSError('simulated error')
            return original(path, data, *args)
        with patch.object(u.pages,'write',side_effect=fail), self.assertRaises(OSError):
            u.upgrade()
        self.assert_files(self.before)
        u.upgrade()
        self.assert_files(self.new)

    def test_active_publisher_prevents_upgrade(self):
        with (patch.object(os, 'geteuid', side_effect=[0,os.geteuid()]),
              patch.object(os,'chdir'), patch.object(os,'umask'),
              patch.object(subprocess, 'check_output',return_value='active'),
              self.assertRaisesRegex(RuntimeError, '暂停')):
            u.main(False)
        self.assertFalse(self.backup.exists())
        self.system.assert_not_called()

    def test_standalone_upgrade_and_restore_commands_need_no_checkout(self):
        from deploy.auto import command
        import io
        import zipfile
        with zipfile.ZipFile(io.BytesIO(command.bundle())) as bundle:
            self.assertTrue(all(x.startswith('deploy/') for x in bundle.namelist()))
            self.assertNotIn('deploy/login/auth.py', bundle.namelist())
        self.assertEqual(command.bundle(), command.bundle())
        # No sudo or systemctl invocation. Replace the command boundary with
        # an isolated import and verify the extracted payload in a fresh process.
        for restore in (False, True):
            text = command.command(restore)
            python = '\n'.join(text.splitlines()[2:-1])
            def inspect(args, **kwargs):
                self.assertEqual(args[:4], ['sudo','/usr/bin/python3','-I','-B'])
                self.assertEqual(args[5:], ['--restore'] if restore else [])
                entry = Path(args[4])
                self.assertEqual(entry.read_bytes(), Path(u.__file__).read_bytes())
                with patch.object(u, 'HERE', entry.parent):
                    self.assertEqual(u.payload(), self.new)
                real_run(['/usr/bin/python3','-I','-B',str(entry),'--help'],
                         check=True, cwd=entry.parent, stdout=subprocess.DEVNULL)
            real_run = subprocess.run
            with patch.object(subprocess, 'run',side_effect=inspect) as execute:
                exec(python, {})
                self.assertEqual(execute.call_count, 1)
                with self.assertRaisesRegex(SystemExit,'传输校验失败'):
                    exec(python.replace("b64decode('''", "b64decode('''AAAA"), {})
                self.assertEqual(execute.call_count, 1)
