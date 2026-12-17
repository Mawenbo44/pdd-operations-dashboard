"""Rehearse installation, migration and detachment without touching system services."""
import base64
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from deploy.pages_release import install, release as r

DEPLOY = Path(__file__).resolve().parents[1] / 'deploy'


class Installation(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(redirect_stdout(io.StringIO()))
        self.real_client = r.client
        self.enterContext(patch.multiple(r, LOGIN=base/'login', ROOT=base/'pages', CONTROL=base/'control'))
        self.enterContext(patch.multiple(install, PROGRAM=base/'program', DROP=base/'drop', SOURCE=base/'source.py'))
        self.system = self.enterContext(patch.object(install, 'system'))
        self.enterContext(patch.object(install, 'provision'))
        self.enterContext(patch.object(r, 'client', side_effect=AssertionError('unexpected network call')))
        install.SOURCE.write_bytes((DEPLOY/'auto/source.py').read_bytes())
        r.LOGIN.mkdir()
        self.old = {name: (DEPLOY/'login'/name).read_bytes() for name in r.NAMES}
        self.new = {name: (DEPLOY/'pages'/name).read_bytes() for name in r.NAMES}
        for name, data in self.old.items():
            r.write(r.LOGIN/name, data, 0o644)
        (r.LOGIN/'auth.py').write_bytes(b'untouched')
        self.hook = install.DROP / install.HOOK

    def live(self):
        self.assertEqual((r.LOGIN/'auth.py').read_bytes(), b'untouched')
        return {name: (r.LOGIN/name).read_bytes() for name in r.NAMES}

    def test_existing_install_updates_and_detaches_without_login_restart(self):
        install.DROP.mkdir(mode=0o700)
        install.install()
        self.assertEqual(install.DROP.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.live(), self.old)
        self.assertTrue(all((r.LOGIN/k).is_symlink() for k in r.NAMES))
        self.assertEqual(self.hook.read_bytes(), (install.HERE/'pages.conf').read_bytes())
        self.assertNotIn('/usr/local/lib/pdd-login', self.hook.read_text())
        self.assertEqual((install.PROGRAM/'source.py').read_bytes(), install.SOURCE.read_bytes())
        self.assertEqual(install.PROGRAM.stat().st_mode & 0o777, 0o755)
        for name in r.NAMES:
            self.assertEqual((r.ROOT/'original'/name).read_bytes(), self.old[name])
            self.assertEqual((r.LOGIN/name).stat().st_mode & 0o777, 0o644)

        def client(action, *args, data=b''):
            if action == 'revision':
                return b'a' * 40
            if action == 'fetch':
                return json.dumps({k: base64.b64encode(v).decode() for k, v in self.new.items()}).encode()
            if action == 'health':
                self.assertEqual(self.live(), self.new)
                self.assertEqual(data, self.new['login.html'])
            else:
                self.assertEqual(action, 'confirm')

        with patch.object(r, 'client', side_effect=client):
            r.sync()
        self.assertEqual(self.live(), self.new)
        install.install()
        self.assertEqual(self.live(), self.new)
        install.detach()
        self.assertFalse(self.hook.exists())
        self.assertTrue(all(not (r.LOGIN/k).is_symlink() for k in r.NAMES))
        self.assertEqual(self.live(), self.new)
        self.assertTrue(all(c.args == ('daemon-reload',) for c in self.system.call_args_list))

    def test_install_reports_pending_until_both_versions_match(self):
        install.install()
        state = r.recover()
        with patch.object(r, 'revision', return_value='a' * 40), redirect_stdout(io.StringIO()) as log:
            install.report()
            r.save(dict(state, sha='b' * 40))
            install.report()
            self.assertEqual(log.getvalue().count('尚未同步'), 2)
            r.save(dict(state, sha='a' * 40))
            install.report()
            self.assertIn('已与工作台登记版本一致', log.getvalue())
            r.save(dict(state, failed='a' * 40))
            with self.assertRaises(r.Refused):
                install.report()

    def test_unreadable_team_file_is_not_accepted(self):
        install.install()
        (r.ROOT / 'blue' / 'team.html').chmod(0o600)
        with self.assertRaisesRegex(r.Refused, '无法读取'):
            r.recover()

    def test_interruption_while_linking_can_be_resumed_and_keeps_original_bytes(self):
        self.old['team.html'] = b'\xef\xbb\xbf' + self.old['team.html'].replace(b'\n', b'\r\n')
        r.write(r.LOGIN/'team.html', self.old['team.html'], 0o644)
        real = r.link

        def interrupted(path, target):
            if path == r.LOGIN/'team.html':
                raise OSError
            real(path, target)

        with patch.object(r, 'link', side_effect=interrupted), self.assertRaises(OSError):
            install.install()
        self.assertEqual(self.live(), self.old)
        self.assertFalse(self.hook.exists())
        install.install()
        self.assertEqual(self.live(), self.old)
        self.assertEqual((r.ROOT/'original'/'team.html').read_bytes(), self.old['team.html'])

    def test_unknown_local_template_stops_before_replacing_any_page(self):
        r.write(r.LOGIN/'team.html', b'custom')
        with self.assertRaises(r.Refused):
            install.install()
        self.assertEqual(self.live()['team.html'], b'custom')
        self.assertFalse((r.LOGIN/'login.html').is_symlink())
        self.assertFalse(self.hook.exists())
        self.system.assert_not_called()

    def test_private_page_directory_refused_before_linking(self):
        r.ROOT.mkdir(mode=0o700)
        with self.assertRaisesRegex(r.Refused, '目录访问权限'):
            install.install()
        self.assertEqual(self.live(), self.old)
        self.assertFalse((r.LOGIN/'team.html').is_symlink())
        self.assertFalse(self.hook.exists())

    def test_only_revision_reader_uses_existing_dashboard_identity(self):
        users = {'pdd-pages': SimpleNamespace(pw_uid=2001, pw_gid=3001),
                 'pdd-dashboard': SimpleNamespace(pw_uid=2002, pw_gid=3002)}
        with (patch.object(r.pwd, 'getpwnam', side_effect=users.__getitem__),
              patch.object(r.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout=b'')) as run):
            # Exercise the original launcher with no subprocess/network.
            for action in ('revision', 'health', 'fetch', 'confirm'):
                self.real_client(action)
                opts = run.call_args.kwargs
                self.assertEqual(opts['user'], 2002 if action == 'revision' else 2001)
                self.assertEqual(opts['extra_groups'], [])
                self.assertNotIn('HOME', opts['env'])
            with self.assertRaises(r.Refused):
                self.real_client('execute')
