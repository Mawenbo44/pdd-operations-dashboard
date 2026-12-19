"""Offline GitHub checks and a temporary Git object store with synthetic revisions."""

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs

from deploy.auto import source
from deploy.ci import delivery

SHA = '2a' * 20
REPO = 'Mawenbo44/pdd-operations-dashboard'
RUN = dict(
    repository={'full_name': REPO},
    head_repository={'full_name': REPO},
    head_sha=SHA,
    head_branch='main',
    path='.github/workflows/dashboard-release.yml',
    event='push',
    status='completed',
    conclusion='success',
)


class GitHubChecks(unittest.TestCase):
    def test_cache_defaults_only_for_the_two_installed_copies(self):
        with patch.dict(os.environ, clear=True):
            self.assertIsNone(source._cache_path())
            for service, suffix in [('pdd-release', 'app'), ('pdd-pages-release', 'pages')]:
                path = f'/usr/local/lib/{service}/source.py'
                with patch.object(source, '__file__', path):
                    self.assertEqual(source._cache_path(), Path('/var/cache/pdd-release-' + suffix))
                    with patch.dict(os.environ, PDD_RELEASE_CACHE=''):
                        self.assertIsNone(source._cache_path())
                    with patch.dict(os.environ, PDD_RELEASE_CACHE='/tmp/override'):
                        self.assertEqual(source._cache_path(), Path('/tmp/override'))
                with patch.object(source, '__file__', '/tmp' + path):
                    self.assertIsNone(source._cache_path())

    def test_latest_uses_one_anonymous_ref_request(self):
        response = io.BytesIO(
            json.dumps({'ref': 'refs/heads/main', 'object': {'sha': SHA, 'type': 'commit'}}).encode()
        )
        response.url = f'https://api.github.com/repos/{REPO}/git/ref/heads/main'
        response.status = 200
        with patch.object(source, 'build_opener') as make:
            make.return_value.open.return_value = closing(response)
            self.assertEqual(source.latest(), SHA)
        make.return_value.open.assert_called_once()
        request = make.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url, response.url)
        self.assertFalse(request.has_header('Authorization'))
        self.assertIsNone(make.call_args.args[0].redirect_request())

    def test_latest_rejects_wrong_ref_type_and_short_sha(self):
        ref = dict(ref='refs/heads/main', object=dict(sha=SHA, type='commit'))
        for response in (
            dict(ref, ref='refs/heads/other'),
            dict(ref, object=dict(sha=SHA, type='tag')),
            dict(ref, object=dict(sha=SHA[:8], type='commit')),
        ):
            with patch.object(source, '_api', return_value=response), self.assertRaises(ValueError):
                source.latest()

    def test_verified_queries_only_latest_push_for_exact_sha(self):
        with patch.object(source, '_api', return_value=dict(total_count=2, workflow_runs=[RUN])) as api:
            self.assertTrue(source.verified(SHA))
        api.assert_called_once()
        route, query = api.call_args.args[0].split('?')
        self.assertEqual(route, 'actions/workflows/dashboard-release.yml/runs')
        self.assertEqual(
            parse_qs(query), dict(branch=['main'], event=['push'], head_sha=[SHA], per_page=['1'])
        )

    def test_unverified_runs_never_fall_back_to_an_older_success(self):
        wrong = {
            'repository': {'full_name': 'other/repo'},
            'head_repository': {'full_name': 'other/repo'},
            'head_sha': 'a' * 40,
            'head_branch': 'release',
            'path': '.github/workflows/other.yml',
            'event': 'pull_request',
            'status': 'in_progress',
            'conclusion': 'failure',
        }
        for key, value in wrong.items():
            result = dict(total_count=2, workflow_runs=[dict(RUN, **{key: value})])
            with self.subTest(field=key), patch.object(source, '_api', return_value=result):
                self.assertFalse(source.verified(SHA))
        for runs in (None, [], [{}], [None], [dict(RUN, status='queued'), RUN]):
            with patch.object(source, '_api', return_value=dict(total_count=2, workflow_runs=runs)):
                self.assertFalse(source.verified(SHA))
        for count in (0, True, '1', None):
            with patch.object(source, '_api', return_value=dict(total_count=count, workflow_runs=[RUN])):
                self.assertFalse(source.verified(SHA))

    def test_api_errors_and_bad_sha_fail_closed(self):
        with patch.object(source, '_api', side_effect=TimeoutError) as api:
            for sha in (None, SHA + '\n', '0' * 40, SHA[:-1], '--help', 'g' * 40):
                self.assertFalse(source.verified(sha))
            api.assert_not_called()
            self.assertFalse(source.verified(SHA))
            api.assert_called_once()
        for body in (b'invalid', b'[]', b' ' * 524289):
            reply = io.BytesIO(body)
            reply.status = 200
            with patch.object(source, 'build_opener') as make:

                def respond(request, timeout, reply=reply):
                    reply.url = request.full_url
                    return closing(reply)

                make.return_value.open.side_effect = respond
                self.assertFalse(source.verified(SHA))


class SourceFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / 'objects.git'
        self.dest = self.root / 'candidate'
        self.repo.mkdir()
        self.git('init', '--bare', '--template=')
        self.add('work/serve_dashboard.py')
        self.add('outputs/pdd-local.py')
        self.base = self.revision()
        self.enterContext(patch.dict(os.environ, PDD_RELEASE_CACHE=''))
        self.depths = []

        # Exercise real fetch, merge-base, diff, ls-tree and cat-file. Only the
        # transport is replaced, with no network or access to the user's checkout.
        run = subprocess.run

        def offline(command, **kwargs):
            env = kwargs['env']
            self.assertIn('core.hooksPath=' + os.devnull, command)
            self.assertNotIn('GIT_DIR', env)
            self.assertNotIn('GIT_ASKPASS', env)
            self.assertNotIn('GITHUB_TOKEN', env)
            if 'fetch' in command:
                self.depths.extend(arg for arg in command if arg.startswith('--depth='))
                self.assertEqual(command[-2], f'https://github.com/{REPO}.git')
                self.assertEqual(env['GIT_ALLOW_PROTOCOL'], 'https')
                self.assertIn('http.followRedirects=false', command)
                self.assertIn('--no-recurse-submodules', command)
                command[-2] = self.repo.as_uri()
                env['GIT_ALLOW_PROTOCOL'] = 'file'
            return run(command, **kwargs)

        self.enterContext(patch.object(source.subprocess, 'run', offline))

    def git(self, *args, data=b''):
        return source._git(self.repo, *args, data=data).decode().strip()

    def add(self, path, body=b'fixture\n', mode='100644'):
        oid = self.git('hash-object', '-w', '--stdin', data=body)
        self.git('update-index', '--add', '--cacheinfo', f'{mode},{oid},{path}')

    def revision(self, parent=None):
        # Anonymous commit objects only. No repository identity, branch or ref.
        identity = 'Fixture <test@example.invalid> 1000000000 +0000'
        history = f'parent {parent}\n' if parent else ''
        data = (
            f'tree {self.git("write-tree")}\n{history}author {identity}\ncommitter {identity}\n\nfixture\n'
        )
        return self.git('hash-object', '-t', 'commit', '-w', '--stdin', data=data.encode())

    def test_fast_forward_exports_only_program_blobs(self):
        expected = {
            'work/serve_dashboard.py',
            'outputs/pdd-local.py',
            'work/desk.css',
            'work/desk.webmanifest',
            'work/desk-192.png',
            'work/accounts.html',
            'work/skills/pdd-sync-shop/scripts/_miniws.py',
            'work/desk.js',
        }
        excluded = {
            'work/accounts/shop/a.py',
            'work/live-data/a.js',
            'work/vendor/lib.py',
            'work/test.db',
            'work/.env',
            'work/secret.py',
            'work/a.log',
            'work/private.js',
            'work/local.py',
            'work/api_key.js',
            'work/runtime.py',
            'work/data.json',
            'outputs/live-cockpit.html',
            'outputs/other.py',
            'deploy/auto/pdd-auto-release.service',
            'deploy/auto/pdd-auto-release.timer',
        }
        for name in expected | excluded:
            self.add(name)
        self.add('work/.gitattributes', b'desk.js export-subst\n')
        self.add('work/desk.js', b'$Format:%H$\r\n')
        head = self.revision(self.base)
        with patch.dict(os.environ, GIT_DIR='wrong', GIT_ASKPASS='wrong', GITHUB_TOKEN='fixture'):
            self.assertEqual(source.fetch(head, self.dest, previous=self.base), expected)
        actual = {p.relative_to(self.dest).as_posix() for p in self.dest.rglob('*') if p.is_file()}
        self.assertEqual(actual, expected)
        self.assertEqual((self.dest / 'work/desk.js').read_bytes(), b'$Format:%H$\r\n')
        self.assertTrue(all(source.allowed(p) for p in expected))
        self.assertFalse(any(source.allowed(p) for p in excluded))
        self.assertEqual(set(self.root.iterdir()), {self.repo, self.dest})

    def test_initial_fetch_and_existing_paths(self):
        names = source.fetch(self.base, self.dest)
        self.assertEqual(names, {'work/serve_dashboard.py', 'outputs/pdd-local.py'})
        link = self.root / 'shortcut'
        link.symlink_to(self.dest)
        with patch.object(source, '_download') as download:
            for target in (self.dest, link, link / 'child'):
                with self.assertRaises(ValueError):
                    source.fetch(self.base, target)
            with self.assertRaises(ValueError):
                source.fetch(self.base, self.root / 'other', previous='')
            download.assert_not_called()

    def seed(self):
        cache = self.root / 'cache'
        cache.mkdir(mode=0o700)
        os.environ['PDD_RELEASE_CACHE'] = str(cache)
        source.fetch(self.base, self.root / 'base')
        self.assertEqual(self.depths, ['--depth=1'])
        self.depths.clear()
        pack = cache / source.CACHE_FILE
        self.assertEqual(pack.read_bytes()[:4], b'PACK')
        return pack

    def test_cache_seeds_each_new_repo_with_objects_only(self):
        pack = self.seed()
        (pack.parent / 'config').write_text('invalid configuration')
        (pack.parent / 'HEAD').write_text('bad ref')
        previous = self.base
        for count in (1, 2, 3):
            tip = previous
            for _ in range(count):
                self.add('work/desk.js', tip.encode())
                tip = self.revision(tip)
            dest = self.root / f'candidate{count}'
            baseline = self.root / f'baseline{count}'
            source.fetch(tip, dest, previous, baseline=baseline)
            self.assertEqual((dest / 'work/desk.js').read_bytes(), self.git('show', tip + ':work/desk.js').encode())
            self.assertEqual((baseline / 'work/serve_dashboard.py').read_bytes(), b'fixture\n')
            self.assertEqual(self.depths, ['--depth=4'] * count)
            previous = tip

    def offer(self, base, sha):
        inbox = self.root / 'incoming'
        inbox.mkdir(exist_ok=True)
        inbox.chmod(0o711)
        self.enterContext(patch.object(source, 'INCOMING', inbox))
        path = inbox / source.OFFER
        path.write_bytes(delivery.packet(self.repo, base, sha))
        path.chmod(0o644)
        return path

    def test_delivered_commits_check_ancestry_restore_reverted_blobs_and_never_fetch(self):
        self.add('work/desk.js', b'old version\n' * 300)
        ancestor = self.revision(self.base)
        self.add('work/desk.js', b'next version\n' * 300)
        self.base = self.revision(ancestor)
        self.seed()
        tip = self.base
        for i in range(8):
            self.add('work/desk.js', b'old version\n' * 300 if i == 7 else str(i).encode())
            tip = self.revision(tip)
        self.offer(self.base, tip)
        self.assertTrue(source._offered(recent=True))
        for i in range(2):
            dest = self.root / f'offered{i}'
            source.fetch(tip, dest, self.base)
            self.assertEqual((dest / 'work/desk.js').read_bytes(), b'old version\n' * 300)
        self.assertEqual([], self.depths)

    def test_wrong_or_truncated_offers_never_change_the_downloaded_revision(self):
        self.seed()
        self.add('work/desk.js', b'changed')
        tip = self.revision(self.base)
        path = self.offer(self.base, tip)
        data = path.read_bytes()
        self.assertFalse(source._offered(tip, self.base))
        for n, raw in enumerate((b'wrong', data[:-1], data + b'x', data.replace(tip.encode(), self.base.encode()))):
            path.write_bytes(raw)
            dest = self.root / f'retry{n}'
            source.fetch(tip, dest, self.base)
            self.assertEqual((dest / 'work/desk.js').read_bytes(), b'changed')
            self.assertEqual(self.depths.pop(), '--depth=4')
        path.write_bytes(data)
        path.chmod(0o666)
        self.assertIsNone(source._offered(self.base, tip))
        path.chmod(0o644)
        original = path.rename(self.root / 'other.pack')
        path.symlink_to(original)
        self.assertIsNone(source._offered(self.base, tip))
        self.assertEqual(original.read_bytes(), data)

    def test_offer_cannot_change_the_approved_commit_or_bypass_manual_review(self):
        self.seed()
        self.add('work/desk.js', b'wrong')
        other = self.revision(self.base)
        path = self.offer(self.base, other)
        self.add('work/desk.js', b'right')
        target = self.revision(self.base)
        path.write_bytes(path.read_bytes().replace(other.encode(), target.encode(), 1))
        source.fetch(target, self.dest, self.base)
        self.assertEqual((self.dest / 'work/desk.js').read_bytes(), b'right')
        self.assertEqual(self.depths, ['--depth=4'])
        self.add('deploy/login/auth.py')
        unsafe = self.revision(target)
        self.offer(target, unsafe)
        with self.assertRaises(source.ReleaseError):
            source.fetch(unsafe, self.root / 'blocked', target)
        self.assertFalse((self.root / 'blocked').exists())
        self.assertEqual(self.depths, ['--depth=4'])

    def test_only_a_recent_delivery_revalidates_the_github_response(self):
        self.seed()
        tip = self.revision(self.base)
        path = self.offer(self.base, tip)
        with patch.object(source, 'build_opener') as make:
            response = io.BytesIO(b'{}')
            def open_api(request, timeout):
                response.url, response.status = request.full_url, 200
                return closing(response)
            make.return_value.open.side_effect = open_api
            source._api('git/ref/heads/main')
            self.assertRegex(response.url, r'/git/ref/heads/main\?observed=[0-9]+$')
            os.utime(path, (1, 1))
            self.assertFalse(source._offered(recent=True))
            self.assertTrue(source._offered(self.base, tip))

    def test_deferral_rollback_and_next_candidate_keep_registered_cache(self):
        pack = self.seed()
        self.add('work/desk.js', b'candidate')
        candidate = self.revision(self.base)
        for index in range(3):
            source.fetch(candidate, self.root / f'deferred{index}', self.base)
        self.add('work/desk.js', b'next')
        following = self.revision(candidate)
        source.fetch(following, self.dest, self.base)
        self.assertEqual(self.depths, ['--depth=4'] * 4)
        self.assertEqual((self.dest/'work/desk.js').read_bytes(), b'next')
        self.assertEqual({p.name for p in pack.parent.iterdir()},
                         {source.CACHE_FILE, source.REGISTERED_FILE})
        # A protected file change must still be rejected after falling back to slot two.
        self.add('deploy/systemd/changed.service')
        with self.assertRaises(source.ReleaseError):
            source.fetch(self.revision(following), self.root/'blocked', self.base)
        self.assertEqual(self.depths[-1], '--depth=4')

    def test_cold_cache_tracks_first_unpublished_candidate_and_previous_revision(self):
        cache = self.root/'cache'
        cache.mkdir(mode=0o700)
        with patch.dict(os.environ, PDD_RELEASE_CACHE=str(cache)):
            candidate = self.revision(self.base)
            source.fetch(candidate, self.dest, self.base)
            source.fetch(candidate, self.root/'repeat', self.base)
            self.assertEqual(self.depths, ['--depth=256', '--depth=4'])
            for name in (source.CACHE_FILE, source.REGISTERED_FILE):
                (cache/name).write_bytes(b'broken')
            source.fetch(candidate, self.root/'retry', self.base)
            self.assertEqual(self.depths[-1], '--depth=256')

    def test_distant_and_unrelated_revisions_use_normal_ancestry_limit(self):
        self.seed()
        tip = self.base
        for _ in range(5):
            tip = self.revision(tip)
        source.fetch(tip, self.dest, self.base)
        self.assertEqual(self.depths, ['--depth=4', '--depth=256'])
        self.add('work/desk.js')
        with self.assertRaises(source.ReleaseError):
            source.fetch(self.revision(), self.root / 'unrelated', tip)
        self.assertEqual(self.depths[2:], ['--depth=4', '--depth=256'])
        self.assertFalse((self.root / 'unrelated').exists())

    def test_cache_never_skips_manual_release_guard(self):
        pack = self.seed()
        prior = pack.read_bytes()
        self.add('deploy/nginx/site.conf')
        with self.assertRaises(source.ReleaseError):
            source.fetch(self.revision(self.base), self.dest, self.base)
        self.assertEqual(self.depths, ['--depth=4'])
        self.assertEqual(pack.read_bytes(), prior)
        self.assertFalse(self.dest.exists())

    def test_bad_cache_falls_back_to_an_empty_repository(self):
        pack = self.seed()
        data = pack.read_bytes()
        self.add('work/desk.js', b'new')
        next_commit = self.revision(self.base)
        for i, damaged in enumerate([b'', b'junk', data[:-1], data[:-8] + b'01234567']):
            (pack.parent/source.REGISTERED_FILE).unlink(missing_ok=True)
            pack.write_bytes(damaged)
            dest = self.root / f'candidate{i}'
            source.fetch(next_commit, dest, self.base)
            self.assertEqual((dest / 'work/desk.js').read_bytes(), b'new')
        (pack.parent/source.REGISTERED_FILE).unlink()
        # A complete, well-formed pack for a different revision is also a miss.
        source.fetch(next_commit, self.dest, self.base)
        self.assertEqual(self.depths, ['--depth=256'] * 5)
        pack.write_bytes(data)
        with patch.object(source, 'MAX_CACHE', len(data) - 1):
            source.fetch(next_commit, self.root / 'oversized', self.base)
        self.assertEqual(self.depths[-1], '--depth=256')
        self.assertEqual(pack.read_bytes(), data)

    def test_untrusted_directories_and_links_are_not_touched(self):
        pack = self.seed()
        alias = self.root / 'alias'
        alias.symlink_to(pack.parent)
        sentinel = self.root / 'sentinel'
        pack.rename(sentinel)
        pack.symlink_to(sentinel)
        tip = self.revision(self.base)
        original = sentinel.read_bytes()
        for i, path in enumerate([alias, pack.parent, self.root / 'missing', alias / '..' / 'cache']):
            with patch.dict(os.environ, PDD_RELEASE_CACHE=str(path)):
                source.fetch(tip, self.root / f'candidate{i}', self.base)
            self.assertTrue(pack.is_symlink())
            self.assertEqual(sentinel.read_bytes(), original)
        pack.unlink()
        sentinel.rename(pack)
        pack.parent.chmod(0o755)
        source.fetch(tip, self.dest, self.base)
        self.assertEqual(self.depths, ['--depth=256'] * 5)
        self.assertEqual(pack.read_bytes(), original)

    def test_first_deployment_extracts_two_distinct_trees_with_one_fetch(self):
        self.add('work/old.py')
        self.add('work/accounts/shop/private.py')
        previous = self.revision(self.base)
        self.git('update-index', '--index-info', data=b'0 ' + b'0' * 40 + b'\twork/old.py\n')
        self.add('work/desk.js')
        self.add('work/serve_dashboard.py', b'new\n')
        head = self.revision(previous)
        baseline = self.root / 'inventory' / 'base'
        baseline.parent.mkdir()
        with patch.object(source, '_git', wraps=source._git) as git:
            names = source.fetch(head, self.dest, previous, baseline=baseline)
        downloads = [call for call in git.call_args_list if call.args[1] == 'fetch']
        self.assertEqual(len(downloads), 1)
        self.assertEqual(downloads[0].args[-1], head)
        common = {'outputs/pdd-local.py', 'work/serve_dashboard.py'}
        self.assertEqual(names, common | {'work/desk.js'})
        self.assertEqual(
            {p.relative_to(baseline).as_posix() for p in baseline.rglob('*') if p.is_file()},
            common | {'work/old.py'},
        )
        self.assertEqual((baseline / 'work/serve_dashboard.py').read_bytes(), b'fixture\n')
        self.assertEqual((self.dest / 'work/serve_dashboard.py').read_bytes(), b'new\n')
        self.assertFalse((self.dest / 'work/old.py').exists())

    def test_baseline_requires_previous_and_separate_new_paths_without_links(self):
        baseline = self.root / 'base'
        link = self.root / 'link'
        link.symlink_to(self.root)
        dangling = self.root / 'dangling'
        dangling.symlink_to(baseline)
        with patch.object(source, '_download') as download:
            for previous, path in (
                (None, baseline),
                ('short', baseline),
                (self.base, self.repo),
                (self.base, self.dest),
                (self.base, self.dest / 'inside'),
                (self.base, link / 'base'),
                (self.base, dangling),
            ):
                with self.subTest(path=path, previous=previous), self.assertRaises(ValueError):
                    source.fetch(self.base, self.dest, previous, baseline=path)
            with self.assertRaises(ValueError):
                source.fetch(self.base, baseline / 'inside', self.base, baseline=baseline)
            download.assert_not_called()
        self.assertFalse(self.dest.exists())
        self.assertFalse(baseline.exists())

    def test_invalid_ancestor_tree_prevents_candidate_publication(self):
        self.add('work/helper.py', b'../../outside', mode='120000')
        previous = self.revision(self.base)
        self.add('work/helper.py')
        head = self.revision(previous)
        with self.assertRaises(ValueError):
            source.fetch(head, self.dest, previous, baseline=self.root / 'base')
        self.assertEqual(set(self.root.iterdir()), {self.repo})

    def test_unverified_ancestry_cannot_publish_either_tree(self):
        self.add('work/desk.js')
        unrelated = self.revision()
        self.add('requirements-reports.txt')
        changed = self.revision(self.base)
        for sha in (unrelated, changed):
            with self.subTest(sha=sha), self.assertRaises(RuntimeError):
                source.fetch(sha, self.dest, self.base, baseline=self.root / 'base')
            self.assertEqual(set(self.root.iterdir()), {self.repo})

    def test_only_fetch_has_extended_timeout_and_logs_no_arguments(self):
        for action, seconds in (('fetch', 240), ('merge-base', 90), ('cat-file', 90)):
            expired = subprocess.TimeoutExpired(['git', action, 'sensitive'], seconds, stderr=b'private')
            with (
                self.subTest(action=action),
                patch.object(source.subprocess, 'run', side_effect=expired) as run,
                self.assertRaises(source.GitTimeout) as caught,
            ):
                source._git(self.repo, action, 'sensitive')
            self.assertEqual(run.call_args.kwargs['timeout'], seconds)
            self.assertEqual(str(caught.exception), f'git {action} 超时（{seconds} 秒）')
            self.assertTrue(caught.exception.__suppress_context__)

    def test_timeout_leaves_both_directories_unpublished(self):
        offline = source.subprocess.run

        def stall(command, **kwargs):
            if 'fetch' in command:
                raise subprocess.TimeoutExpired(command, kwargs['timeout'])
            return offline(command, **kwargs)

        with (
            patch.object(source.subprocess, 'run', stall),
            self.assertRaisesRegex(RuntimeError, 'git fetch.*240'),
        ):
            source.fetch(self.base, self.dest, self.base, baseline=self.root / 'base')
        self.assertEqual(set(self.root.iterdir()), {self.repo})

    def test_unrelated_revision_is_not_a_fast_forward(self):
        self.add('work/desk.js')
        with self.assertRaises(RuntimeError):
            source.fetch(self.revision(), self.dest, previous=self.base)
        self.assertFalse(self.dest.exists())

    def test_infrastructure_changes_require_manual_release(self):
        for name in (
            'requirements-reports.txt',
            'deploy/login/auth.py',
            'deploy/nginx/site.conf',
            'deploy/systemd/service.timer',
            'deploy/pdd-desktop',
        ):
            self.add(name)
            head = self.revision(self.base)
            with self.subTest(name=name), self.assertRaises(RuntimeError):
                source.fetch(head, self.dest, previous=self.base)
            self.assertFalse(self.dest.exists())
            self.base = head

    def test_symlink_aborts_entire_candidate(self):
        self.add('work/helper.py', b'../../outside', mode='120000')
        with self.assertRaises(ValueError):
            source.fetch(self.revision(self.base), self.dest)
        self.assertEqual(set(self.root.iterdir()), {self.repo})

    def test_manifest_rejects_unsafe_paths_and_submodules(self):
        def row(name, info='100644 blob'):
            return f'{info} {SHA} 10\t{name}\0'.encode()

        base = row('work/serve_dashboard.py') + row('outputs/pdd-local.py')
        for name in (
            '/work/a.py',
            'work/../a.py',
            'work/./a.py',
            'work/.git/config',
            'work//a.py',
            'work\\a.py',
            'work/a.py\n',
            'work/' + 'a' * 260 + '.py',
        ):
            self.assertFalse(source.allowed(name))
            with self.subTest(path=name), self.assertRaises(ValueError):
                source._manifest(base + row(name))
        with self.assertRaises(ValueError):
            source._manifest(base + row('work/sub', '160000 commit'))
        with self.assertRaises(ValueError):
            source._manifest(base[:-1])

    def test_file_count_and_sizes_limit_extraction(self):
        for limit, value in (('MAX_FILE', 6), ('MAX_TOTAL', 15), ('MAX_FILES', 1)):
            with (
                self.subTest(limit=limit),
                patch.object(source, limit, value),
                self.assertRaises(ValueError),
            ):
                source.fetch(self.base, self.dest)
            self.assertFalse(self.dest.exists())

    def test_wrong_fetch_head_or_truncated_batch_never_published(self):
        git = source._git
        for operation, result in (('rev-parse', SHA.encode()), ('cat-file', b'partial')):

            def damaged(repo, action, *args, operation=operation, result=result, **kwargs):
                return result if action == operation else git(repo, action, *args, **kwargs)

            with (
                self.subTest(operation=operation),
                patch.object(source, '_git', damaged),
                self.assertRaises(ValueError),
            ):
                source.fetch(self.base, self.dest)
            self.assertEqual(set(self.root.iterdir()), {self.repo})
