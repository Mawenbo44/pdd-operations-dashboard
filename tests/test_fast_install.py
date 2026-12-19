"""Rehearse the opt-in publisher upgrade without host services, Git history or network."""

import hashlib
import io
import os
import subprocess
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, call, patch

from deploy.fast import install
from deploy.pages_release import fetch as pages


class FastInstall(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.root = root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        units = root / 'units'
        sources = {key: (root / key / 'source.py', user)
                   for key, (_, user) in install.SOURCES.items()}
        self.original = {p: f'# original {key}\n'.encode() for key, (p, _) in sources.items()}
        self.enterContext(patch.multiple(
            install, SOURCES=sources, PROGRAM=root/'program', CONTROL=root/'control',
            CACHE=root/'cache', UNITS=units, DROP=units/'pdd-release.service.d',
            KNOWN={hashlib.sha256(data).hexdigest() for data in self.original.values()}))
        self.files = install.payload()
        self.system = self.enterContext(patch.object(install, 'system'))
        self.wait = self.enterContext(patch.object(install, 'wait_idle'))
        self.warm = self.enterContext(patch.object(install, 'warm'))
        self.enterContext(patch.object(subprocess, 'run', side_effect=AssertionError('unexpected command')))

        # Keep actual modes, link counts and filesystem writes. Only ownership is synthetic.
        owners, lstat = {}, Path.lstat

        def chown(path, uid, gid, *, follow_symlinks):
            self.assertFalse(follow_symlinks)
            self.assertEqual(path.parent, install.CACHE)
            owners[path] = (uid, gid)

        def metadata(path):
            fields = list(lstat(path))
            fields[4:6] = owners.get(path, (0, 0))
            return os.stat_result(fields)

        self.owners = owners
        self.enterContext(patch.object(Path, 'lstat', metadata))
        self.enterContext(patch.object(install, 'os', Mock(
            wraps=os, geteuid=Mock(return_value=0), umask=Mock(), chdir=Mock(),
            environ={}, chown=chown)))
        self.users = {'pdd-dashboard': SimpleNamespace(pw_uid=201, pw_gid=301),
                      'pdd-pages': SimpleNamespace(pw_uid=202, pw_gid=302)}
        self.enterContext(patch.object(install.pwd, 'getpwnam', side_effect=self.users.__getitem__))
        for folder in (units, install.DROP, install.CONTROL, install.CACHE, install.PROGRAM):
            folder.mkdir()
            folder.chmod(0o700 if folder == install.CONTROL else 0o755)
        for path, data in self.original.items():
            path.parent.mkdir()
            path.parent.chmod(0o755)
            install.write(path, data)
        self.hook = install.DROP / '50-auth-pages.conf'
        install.write(self.hook, b'ExecStartPost=/usr/local/lib/pdd-pages-release/release.py sync\n')
        self.targets = {units/name: self.files[name] for name in install.WATCH}
        self.targets[install.PROGRAM/'watch.py'] = self.files['watch.py']
        self.targets[install.DROP/'65-fast-cache.conf'] = install.WRITES

    def assert_restored(self):
        self.assertEqual({p: p.read_bytes() for p in self.original}, self.original)
        self.assertTrue(self.hook.is_file())
        for path in self.targets:
            self.assertFalse(path.exists(), path)

    def test_keep_cache_upgrade_never_redownloads_a_live_snapshot(self):
        with patch.object(install, 'warm') as warm:
            install.main(self.files, keep_cache=True)
            warm.assert_not_called()
        self.system.assert_any_call('start', install.TIMER)

    def test_same_revision_fresh_install_and_detach_preserve_actual_original(self):
        for path in self.original:
            install.write(path, self.files['source.py'])
        with patch.object(install, 'KNOWN', set()):
            install.main(self.files)
            install.main(self.files)
            install.main(self.files, detach=True)
        for key, (path, _) in install.SOURCES.items():
            saved = install.CONTROL/'before-fast-release'/(key+'-source.py')
            self.assertEqual(path.read_bytes(), self.files['source.py'])
            self.assertEqual(saved.read_bytes(), path.read_bytes())

    def test_previous_fast_upgrade_keeps_pre_acceleration_originals(self):
        old_payload = dict(self.files, **{'source.py': b'# original accelerated downloader'})
        install.main(old_payload)
        with patch.object(install, 'FAST_4986FA6', hashlib.sha256(old_payload['source.py']).hexdigest()):
            install.main(self.files)
        for key, (path, _) in install.SOURCES.items():
            self.assertEqual(path.read_bytes(), self.files['source.py'])
            self.assertEqual((install.CONTROL/'before-fast-release'/(key+'-source.py')).read_bytes(),
                             self.original[path])
        install.main(self.files, detach=True)
        self.assert_restored()

    def test_detach_after_auth_extension_removed_preserves_other_units(self):
        install.main(self.files)
        self.hook.unlink()
        with self.assertRaises(FileNotFoundError):
            install.main(self.files)
        install.main(self.files, detach=True)
        self.assertFalse(self.hook.exists())
        self.assertEqual({p: p.read_bytes() for p in self.original}, self.original)
        for path in self.targets:
            self.assertFalse(path.exists())
        self.system.assert_any_call('start', install.TIMER)
        self.hook.write_bytes(b'custom')
        with self.assertRaises(RuntimeError):
            install.main(self.files, detach=True)

    def test_install_reinstall_and_detach_preserve_both_originals(self):
        install.PROGRAM.rmdir()
        for _ in range(2):
            install.main(self.files)
            self.assertEqual(install.PROGRAM.stat().st_mode & 0o777, 0o755)
            for path, expected in self.targets.items():
                self.assertEqual(path.read_bytes(), expected)
            for key, (path, user) in install.SOURCES.items():
                self.assertEqual(path.read_bytes(), self.files['source.py'])
                backup = install.CONTROL / 'before-fast-release' / (key + '-source.py')
                self.assertEqual(backup.read_bytes(), self.original[path])
                cache = install.CACHE / ('pdd-release-' + key)
                self.assertEqual(cache.stat().st_mode & 0o777, 0o700)
                account = self.users[user]
                self.assertEqual(self.owners[cache], (account.pw_uid, account.pw_gid))
        self.system.assert_any_call('enable', *install.WATCH)
        self.system.assert_any_call('start', *install.WATCH)
        install.main(self.files, detach=True)
        self.assert_restored()
        self.assertEqual(self.warm.call_count, 2)
        self.assertEqual(self.wait.call_count, 3)
        for name in install.WATCH:
            self.system.assert_any_call('disable', '--now', name)
            self.assertEqual(self.system.call_args_list.count(call('is-active', '--quiet', name)), 4)
        self.assertEqual([c.args for c in self.system.call_args_list if c.args[0] == 'stop'],
                         [('stop', install.TIMER)] * 3)
        self.assertTrue(all(p.is_dir() for p in self.owners))

    def test_packaged_installer_reads_the_same_files(self):
        archive = self.root/'setup.pyz'
        with zipfile.ZipFile(archive, 'w') as bundle:
            for key, data in self.files.items():
                bundle.writestr(key, data)
        with patch.object(install.sys, 'argv', [str(archive)]):
            self.assertEqual(install.payload(), self.files)

    def test_existing_private_program_directory_and_non_root_are_not_upgraded(self):
        install.os.geteuid.return_value = 501
        with self.assertRaises(RuntimeError):
            install.main(self.files)
        install.os.geteuid.return_value = 0
        install.PROGRAM.chmod(0o700)
        with self.assertRaises(RuntimeError):
            install.main(self.files)
        self.assertEqual(install.PROGRAM.stat().st_mode & 0o777, 0o700)
        self.system.assert_not_called()
        self.assert_restored()

    def test_installed_clients_support_original_and_bootstrap_worker_and_auth_pages(self):
        install.configure(self.files, False)
        current, previous = 'a' * 40, 'b' * 40

        def extract(repo, sha, dest):
            dest.mkdir()
            (dest/'revision').write_text(sha)
            return {'revision'}

        def installed(key):
            path, _ = install.SOURCES[key]
            module = ModuleType('source')
            module.__file__ = str(path)
            exec(compile(path.read_bytes(), str(path), 'exec'), module.__dict__)
            return module

        app = installed('app')
        self.assertTrue(issubclass(app.GitTimeout, app.ReleaseError))
        with patch.object(app, '_download') as download, patch.object(app, '_extract', extract):
            app.fetch(previous, self.root/'original')
            app.fetch(current, self.root/'upgrade', previous=previous)
            app.fetch(current, self.root/'candidate', previous=previous, baseline=self.root/'base')
            self.assertEqual([c.args[1:] for c in download.call_args_list],
                             [(previous, None), (current, previous), (current, previous)])
            self.assertEqual((self.root/'base/revision').read_text(), previous)
            self.assertEqual((self.root/'candidate/revision').read_text(), current)
        client = installed('pages')
        with (patch.object(client, 'latest', return_value=current),
              patch.object(client, 'verified', return_value=True),
              patch.object(client, '_download') as download,
              patch.object(pages, '_read', return_value={'login.html': b'login'}) as read):
            self.assertEqual(pages.fetch(current, previous, client), read.return_value)
            self.assertEqual(download.call_args.args[1:], (current, previous))
            read.assert_called_once_with(download.call_args.args[0], current, client)

    def test_unknown_file_or_damaged_backup_stops_before_overwriting_either_publisher(self):
        path, _ = install.SOURCES['pages']
        for item in (path, *self.targets):
            with self.subTest(path=item.name):
                install.write(item, b'custom')
                with self.assertRaises(RuntimeError):
                    install.configure(self.files, False)
                self.assertEqual(item.read_bytes(), b'custom')
                if item == path:
                    install.write(path, self.original[path])
                else:
                    item.unlink()
                self.assert_restored()
        self.system.assert_not_called()
        install.configure(self.files, False)
        install.write(install.CONTROL/'before-fast-release/app-source.py', b'custom')
        with self.assertRaises(RuntimeError):
            install.configure(self.files, True)
        for item in self.original:
            self.assertEqual(item.read_bytes(), self.files['source.py'])

    def test_refuse_links_and_unsafe_cache_or_privileged_user(self):
        path, _ = install.SOURCES['app']
        path.rename(self.root/'other')
        path.symlink_to(self.root/'other')
        with self.assertRaises(RuntimeError):
            install.configure(self.files, False)
        self.assertTrue(path.is_symlink())
        path.unlink()
        (self.root/'other').rename(path)
        cache = install.CACHE/'pdd-release-app'
        cache.mkdir(mode=0o700)
        with self.assertRaises(RuntimeError):
            install.configure(self.files, False)
        self.owners[cache] = (201, 301)
        cache.chmod(0o755)
        with self.assertRaises(RuntimeError):
            install.configure(self.files, False)
        cache.chmod(0o700)
        self.users['pdd-pages'].pw_uid = 0
        with self.assertRaises(RuntimeError):
            install.configure(self.files, False)
        self.system.assert_not_called()
        self.assert_restored()

    def test_interrupted_release_keeps_originals_and_restarts_timer(self):
        (install.CONTROL/'interrupted.json').touch()
        with self.assertRaises(RuntimeError):
            install.main(self.files)
        self.assert_restored()
        self.system.assert_called_with('start', install.TIMER)
        self.warm.assert_not_called()

    def test_partial_source_update_restores_both_files(self):
        write = install.write
        app, pages_path = self.original

        def fail(path, data):
            if path == pages_path and data == self.files['source.py']:
                self.assertEqual(app.read_bytes(), data)
                raise OSError('simulated write failure')
            write(path, data)

        with patch.object(install, 'write', fail), self.assertRaises(OSError):
            install.configure(self.files, False)
        self.assert_restored()

    def test_enable_start_or_one_inactive_watcher_restores_files_and_timer(self):
        for command in (('enable', *install.WATCH), ('start', *install.WATCH),
                        *(('is-active', '--quiet', name) for name in install.WATCH)):
            def fail(*args):
                if args == command:
                    raise subprocess.CalledProcessError(1, 'systemctl')

            with self.subTest(command=command), self.assertRaises(subprocess.CalledProcessError):
                self.system.side_effect = fail
                install.main(self.files)
            self.assert_restored()
            self.assertEqual(self.system.call_args_list[-2:], [call('daemon-reload'), call('start', install.TIMER)])
            self.warm.assert_not_called()
