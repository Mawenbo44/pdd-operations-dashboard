"""Exercise the page release reader with synthetic, offline Git objects."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deploy.auto import source
from deploy.pages_release import fetch


LOGIN = (b'<html><form action="/login" method="post"><input name="username">'
         b'<input name="password" type="password"><!--ERROR--><button type="submit"></button>'
         b'</form><a href="/join">Join</a></html>\r\n')
TEAM = (b'<html><form id="invite"><select id="role"></select>'
        b'<input type="checkbox" id="grant" required><button type="submit"></button>'
        b'</form><script>fetch("/team/api")</script></html>')
PAGES = {'login.html': LOGIN, 'team.html': TEAM}


class PageChecks(unittest.TestCase):
    def test_repository_pages_match_the_release_contract(self):
        deploy = Path(__file__).resolve().parents[1] / 'deploy'
        root = deploy / 'pages'
        self.assertFalse(deploy.is_symlink() or root.is_symlink())
        self.assertEqual({p.name for p in root.iterdir()}, set(PAGES))
        for name in PAGES:
            path = root / name
            self.assertFalse(path.is_symlink())
            self.assertTrue(path.is_file())
            self.assertFalse(path.stat().st_mode & 0o111)
            fetch.validate(name, path.read_bytes())

    def test_invalid_template_never_passes(self):
        for name, body in (
            ('other.html', LOGIN), ('login.html', b'\xff' + LOGIN), ('team.html', b'\0' + TEAM),
            ('login.html', LOGIN.replace(b'<!--ERROR-->', b'')),
            ('login.html', LOGIN.replace(b'<!--ERROR-->', b'<!--ERROR-->' * 2)),
            ('login.html', LOGIN.replace(b'/login', b'/elsewhere')),
            ('login.html', LOGIN.replace(b'<form ', b'<form action="/elsewhere" ')),
            ('login.html', LOGIN.replace(b'<button ', b'<button formaction="/elsewhere" ')),
            ('login.html', LOGIN.replace(b'type="password"', b'type="text"')),
            ('login.html', LOGIN.replace(b'/join', b'/other')),
            ('login.html', b'<html><!--' + LOGIN.replace(b'<!--ERROR-->', b'') + b'--><!--ERROR--></html>'),
            ('team.html', TEAM.replace(b'required', b'')),
            ('team.html', TEAM.replace(b'/team/api', b'/other')), ('team.html', TEAM[:-9]),
        ):
            with self.subTest(name=name, body=body), self.assertRaises(ValueError):
                fetch.validate(name, body)

    def test_full_sha_and_verified_tip_required_before_download(self):
        sha = 'ab' * 20
        with patch.object(source, 'latest', return_value=sha) as latest, \
                patch.object(source, 'verified', return_value=False) as verified, \
                patch.object(source, '_download') as download:
            for current, previous in ((sha[:7], None), ('0' * 40, None), (sha, '--help')):
                with self.assertRaises(ValueError):
                    fetch.fetch(current, previous, source)
            latest.assert_not_called()
            with self.assertRaises(fetch.NotCurrent):
                fetch.fetch('cd' * 20, None, source)
            verified.assert_not_called()
            with self.assertRaises(RuntimeError) as failure:
                fetch.fetch(sha, None, source)
            self.assertNotIsInstance(failure.exception, fetch.NotCurrent)
            latest.side_effect = TimeoutError
            with self.assertRaises(TimeoutError):
                fetch.fetch(sha, None, source)
            verified.assert_called_once_with(sha)
            download.assert_not_called()


class LocalGit(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name).resolve()
        self.git('init', '--bare', '--template=')
        self.base = self.commit({'work': {'desk.js': b'old'}})

    def git(self, *args, data=b''):
        return source._git(self.repo, *args, data=data).decode().strip()

    def blob(self, raw, mode='100644'):
        return mode + ' blob ' + self.git('hash-object', '-w', '--stdin', data=raw)

    def tree(self, entries):
        lines = []
        for name, value in entries.items():
            if isinstance(value, bytes):
                value = self.blob(value)
            elif isinstance(value, dict):
                value = '040000 tree ' + self.tree(value)
            lines.append(f'{value}\t{name}\n')
        return self.git('mktree', data=''.join(lines).encode())

    def commit(self, entries, previous=None):
        author = 'Fixture <test@example.invalid> 1000000000 +0000'
        parent = f'parent {previous}\n' if previous else ''
        raw = f'tree {self.tree(entries)}\n{parent}author {author}\ncommitter {author}\n\nfixture\n'
        return self.git('hash-object', '-w', '-t', 'commit', '--stdin', data=raw.encode())

    def read(self, sha, previous=None):
        # Substitute the transport only. Real fetch, ancestry checks and raw blob reads run locally.
        run = subprocess.run

        def local(command, **kwargs):
            if 'fetch' in command:
                self.assertEqual(command[-2:], [source.REMOTE, sha])
                command[-2] = self.repo.as_uri()
                kwargs['env']['GIT_ALLOW_PROTOCOL'] = 'file'
            return run(command, **kwargs)

        with patch.object(source, 'latest', return_value=sha), \
                patch.object(source, 'verified', return_value=True), \
                patch.object(subprocess, 'run', local):
            return fetch.fetch(sha, previous, source)

    def test_local_pre_push_checks_actual_tree_and_auth_contract(self):
        from deploy.ci import publish
        work = {f.split('/')[1]: b'fixture' for f in publish.REQUIRED if f.startswith('work/')}
        def tree(pages=PAGES, app=work):
            return self.commit({'work': app, 'deploy': {'pages': pages}, 'outputs': {'pdd-local.py': b'app'}})

        with patch.object(Path, 'cwd', return_value=self.repo):
            publish.validate_tree(tree())
            for bad in (tree({'login.html': LOGIN}),
                        tree({**PAGES, 'team.html': self.blob(TEAM, '100755')}),
                        tree({**PAGES, 'team.html': self.blob(TEAM, '120000')}),
                        tree({**PAGES, 'login.html': b'broken'}),
                        tree(app={**work, 'subdirectory': {'theme.css': b'body{}'}}),
                        tree(app={k:v for k,v in work.items() if k != 'native_web.py'}),
                        tree(app={**work, 'desk.js': b''})):
                with self.subTest(sha=bad), self.assertRaises(RuntimeError):
                    publish.validate_tree(bad)

    def test_exact_blobs_first_and_fast_forward(self):
        pages = {**PAGES, 'team.html': TEAM.rjust(160 * 1024)}
        sha = self.commit({'deploy': {'pages': pages}, 'work': {'login.html': b'wrong'}}, self.base)
        self.assertEqual(self.read(sha), pages)
        self.assertEqual(self.read(sha, self.base), pages)
        with self.assertRaises(RuntimeError):
            self.read(self.base, sha)

    def test_wrong_file_set_or_mode_fails_closed(self):
        cases = {
            'missing': {'login.html': LOGIN},
            'extra': {**PAGES, 'extra.html': b'x'},
            'empty subtree': {**PAGES, 'empty': {}},
            'symlink': {**PAGES, 'team.html': self.blob(b'../login/team.html', '120000')},
            'executable': {**PAGES, 'login.html': self.blob(LOGIN, '100755')},
            'oversize': {**PAGES, 'team.html': TEAM.rjust(160 * 1024 + 1)},
            'invalid HTML': {**PAGES, 'login.html': b'bad'},
            'linked directory': self.blob(b'login', '120000'),
            'gitlink': '160000 commit ' + self.commit(PAGES),
        }
        for label, pages in cases.items():
            with self.subTest(case=label), self.assertRaises(ValueError):
                self.read(self.commit({'deploy': {'pages': pages}}))
        with self.assertRaises(ValueError):
            self.read(self.base)
