"""Offline release checks against synthetic GitHub responses."""

import subprocess
import sys
import unittest
from unittest.mock import call, patch

from deploy.auto.source import MANUAL
from deploy.ci import publish


REPO = {'full_name': 'Mawenbo44/pdd-operations-dashboard'}
FORK = {'full_name': 'other/pdd-operations-dashboard'}
BRANCH, SHA, BASE = 'release/example', 'ab' * 20, 'cd' * 20


class PublishChecks(unittest.TestCase):
    def test_delivery_does_not_forward_operator_environment(self):
        with (
            patch.object(publish.delivery, 'packet', return_value=b'public pack'),
            patch.object(subprocess, 'run') as send,
        ):
            self.assertEqual(publish.delivery.send('/trusted/ssh', BASE, SHA), 11)
        send.assert_called_once()
        call_args = send.call_args
        self.assertEqual(call_args.args[0][0], '/trusted/ssh')
        self.assertEqual(call_args.kwargs['env'], {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'})
        self.assertEqual(call_args.kwargs['input'], b'public pack')
        self.assertTrue(call_args.kwargs['check'])
        self.assertLessEqual(call_args.kwargs['timeout'], 30)

    def test_page_templates_are_exact_paths(self):
        pages = ['deploy/pages/login.html', 'deploy/pages/team.html']
        for path in pages:
            publish.validate_paths([path])
        publish.validate_paths([*pages, 'deploy/pages_release/fetch.py', 'deploy/pages-check.py'])
        for path in ('deploy/pages', 'deploy/pages/other.html', 'deploy/pages/login.html.bak',
                     'deploy/pages/team.html/extra', 'deploy/pages/sub/login.html',
                     'deploy/login/login.html', 'deploy/login/team.html'):
            with self.subTest(path=path), self.assertRaises(RuntimeError):
                publish.validate_paths([*pages, path])

    def test_watch_main_reports_checks_and_host_requirement(self):
        with (
            patch.object(publish, 'wait_for_checks') as checks,
            patch.object(publish, 'api', return_value={'commit': {'sha': SHA}}) as api,
            patch('builtins.print') as output,
        ):
            publish.watch_main(SHA)
        checks.assert_called_once_with('push', 'main', SHA)
        api.assert_called_once_with('branches/main')
        message = ' '.join(arg for call in output.call_args_list for arg in call.args)
        for text in ('GitHub 主线检查通过', SHA, '尚未核验上线状态', '页面扩展', '登录页和团队页'):
            self.assertIn(text, message)

    def test_manual_changes_block_the_entire_release(self):
        safe = ['work/desk.js', 'tests/test_ui_assets.py', 'README.md', 'deploy/login-check.py']
        publish.validate_paths(safe)
        for path in (*MANUAL, 'deploy/login/team.html', 'deploy/nginx/site.conf',
                     'deploy/systemd/pdd-native-web.service'):
            with self.subTest(path=path), self.assertRaises(RuntimeError):
                publish.validate_paths([*safe, path])

    def test_only_the_exact_successful_run_passes(self):
        self.assertEqual(publish.REPO, REPO['full_name'])
        self.assertEqual(publish.WORKFLOW, 'dashboard-release.yml')
        for event, branch in [('pull_request', BRANCH), ('push', 'main')]:
            run = dict(repository=REPO, head_repository=REPO, event=event,
                       path='.github/workflows/dashboard-release.yml', head_branch=branch,
                       head_sha=SHA, status='completed', conclusion='success')
            self.assertIs(publish.completed(run, event, branch, SHA), True)
            for status in ('queued', 'in_progress'):
                pending = dict(run, status=status, conclusion=None)
                self.assertIs(publish.completed(pending, event, branch, SHA), False)
            for changes in (
                dict(repository=FORK), dict(head_repository=FORK), dict(head_repository=None),
                dict(path='.github/workflows/mobile-contract.yml'), dict(event='workflow_dispatch'),
                dict(head_branch='other'), dict(head_sha=BASE), dict(conclusion='failure'),
                dict(conclusion='cancelled'), dict(conclusion='skipped'), dict(conclusion=None),
                dict(status=None), dict(status='in_progress'), dict(status='unknown', conclusion=None),
                dict(head_sha=BASE, status='in_progress', conclusion=None),
            ):
                with self.subTest(event=event, changes=changes), self.assertRaises(RuntimeError):
                    publish.completed(dict(run, **changes), event, branch, SHA)
            with self.assertRaises(RuntimeError):
                publish.completed({}, event, branch, SHA)

    def test_pr_must_still_have_the_reviewed_head_and_base(self):
        pr = dict(state='open', draft=False, head=dict(repo=REPO, ref=BRANCH, sha=SHA),
                  base=dict(repo=REPO, ref='main', sha=BASE))
        publish.validate_pr(pr, BRANCH, SHA, BASE)
        for changes in (dict(state='closed'), dict(draft=True), dict(head=None), dict(base={})):
            with self.subTest(changes=changes), self.assertRaises(RuntimeError):
                publish.validate_pr(dict(pr, **changes), BRANCH, SHA, BASE)
        for side in ('head', 'base'):
            for changes in (dict(repo=FORK), dict(repo=None), dict(ref='other'), dict(sha='ef' * 20)):
                changed = {**pr, side: dict(pr[side], **changes)}
                with self.subTest(side=side, changes=changes), self.assertRaises(RuntimeError):
                    publish.validate_pr(changed, BRANCH, SHA, BASE)

    def test_pr_requires_positive_number_and_base_evidence(self):
        pr = dict(number=13, created_at='2026-01-02T00:00:00Z', base=dict(sha=BASE))
        run = dict(id=42, html_url='https://example.invalid/check', created_at=pr['created_at'],
                   repository=REPO, head_repository=REPO, event='pull_request', head_branch=BRANCH,
                   head_sha=SHA, status='completed', conclusion='success',
                   path='.github/workflows/dashboard-release.yml')
        with patch.object(publish, 'api') as api, patch('builtins.print'):
            for refs in (None, [], [{}], [dict(pr, base=None)], [dict(pr, number=12)]):
                api.return_value = dict(workflow_runs=[dict(run, pull_requests=refs)])
                with self.subTest(refs=refs), self.assertRaises(RuntimeError):
                    publish.wait_for_checks('pull_request', BRANCH, SHA, pr)
            api.return_value = dict(workflow_runs=[dict(run, pull_requests=[pr])])
            publish.wait_for_checks('pull_request', BRANCH, SHA, pr)

    def test_matching_head_cannot_reuse_an_older_or_unrelated_pr_run(self):
        pr = dict(number=12, created_at='2026-01-02T00:00:00Z', base=dict(sha=BASE))
        run = dict(id=13, html_url='https://example.invalid/run', created_at=pr['created_at'],
                   repository=REPO, head_repository=REPO, event='pull_request',
                   path='.github/workflows/dashboard-release.yml', head_branch=BRANCH,
                   head_sha=SHA, status='completed', conclusion='success')
        for changes in (
            dict(created_at='2026-01-01T00:00:00Z', pull_requests=[]),
            dict(pull_requests=[dict(pr, number=11)]),
            dict(pull_requests=[dict(pr, base=dict(sha='ef' * 20))]),
        ):
            response = dict(workflow_runs=[dict(run, **changes)])
            with (
                self.subTest(changes=changes),
                patch.object(publish, 'api', return_value=response),
                patch.object(publish.time, 'sleep', side_effect=AssertionError),
                patch('builtins.print'),
                self.assertRaises(RuntimeError),
            ):
                publish.wait_for_checks('pull_request', BRANCH, SHA, pr)


class ReleaseCommand(unittest.TestCase):
    def setUp(self):
        self.commands = {
            ('branch', '--show-current'): BRANCH, ('status', '--porcelain'): '',
            ('remote', 'get-url', '--all', 'origin'): publish.REMOTE,
            ('remote', 'get-url', '--push', '--all', 'origin'): publish.REMOTE,
            ('fetch', '--no-tags', 'origin', 'refs/heads/main'): '',
            ('rev-parse', 'HEAD'): SHA, ('rev-parse', 'FETCH_HEAD'): BASE,
            ('merge-base', BASE, SHA): BASE,
            ('diff', '--name-only', '--no-renames', '-z', BASE, SHA): 'work/desk.js\0',
            ('diff', '--check', BASE, SHA): '',
            ('push', 'origin', f'{SHA}:refs/heads/main'): '',
            ('push', 'origin', f'{SHA}:refs/heads/{BRANCH}'): '',
        }
        self.git = self.enterContext(patch.object(publish, 'git', side_effect=self.command))
        self.tree = self.enterContext(patch.object(publish, 'validate_tree'))
        self.api = self.enterContext(patch.object(publish, 'api', side_effect=AssertionError))
        self.watch = self.enterContext(patch.object(publish, 'watch_main'))
        self.enterContext(patch('builtins.print'))

    def command(self, *args):
        value = self.commands[args]
        if isinstance(value, Exception):
            raise value
        return value

    def pushes(self):
        return [op.args for op in self.git.call_args_list if op.args[0] == 'push']

    def test_default_pushes_only_reviewed_sha_and_watches_receipt(self):
        publish.publish()
        self.assertEqual(self.pushes(), [('push', 'origin', f'{SHA}:refs/heads/main')])
        self.assertIn(call('diff', '--check', BASE, SHA), self.git.call_args_list)
        self.api.assert_not_called()
        self.watch.assert_called_once_with(SHA)

    def test_upload_starts_only_after_push_and_cannot_replace_a_receipt(self):
        def send(ssh, base, sha):
            self.assertEqual(self.pushes(), [('push', 'origin', f'{SHA}:refs/heads/main')])
            self.assertEqual((ssh, base, sha), (sys.executable, BASE, SHA))
            return 55
        with patch.object(publish.delivery, 'send', side_effect=send) as offer:
            self.watch.side_effect = RuntimeError('receipt refused')
            with self.assertRaisesRegex(RuntimeError, 'receipt refused'):
                publish.publish(deliver_with=sys.executable)
            offer.assert_called_once()

    def test_no_upload_before_a_successful_push(self):
        with patch.object(publish.delivery, 'send') as offer:
            self.commands['push', 'origin', f'{SHA}:refs/heads/main'] = subprocess.CalledProcessError(1, 'git')
            with self.assertRaises(subprocess.CalledProcessError):
                publish.publish(deliver_with=sys.executable)
            offer.assert_not_called()
            self.watch.assert_not_called()

    def test_transport_failure_still_checks_the_same_public_receipt(self):
        with patch.object(publish.delivery, 'send', side_effect=subprocess.TimeoutExpired('ssh', 30)):
            publish.publish(deliver_with=sys.executable)
        self.watch.assert_called_once_with(SHA)
        self.assertEqual(len(self.pushes()), 1)

    def test_invalid_delivery_mode_does_not_push(self):
        with self.assertRaises(RuntimeError):
            publish.publish(deliver_with='./ssh')
        with self.assertRaises(RuntimeError):
            publish.publish(deliver_with=sys.executable, via_pr=True)
        self.assertFalse(self.pushes())

    def test_bad_target_tree_stops_before_publication(self):
        self.tree.side_effect = RuntimeError('bad target')
        for via_pr in (True, False):
            with self.assertRaisesRegex(RuntimeError, 'bad target'):
                publish.publish(via_pr=via_pr)
            self.tree.assert_called_with(SHA)
        self.assertFalse(self.pushes())
        self.api.assert_not_called()

    def test_retry_existing_main_only_watches_receipt(self):
        self.commands[('rev-parse', 'HEAD')] = BASE
        publish.publish()
        self.assertFalse(self.pushes())
        self.watch.assert_called_once_with(BASE)

    def test_invalid_local_or_remote_state_stops_before_push(self):
        for command, value in [
            (('branch', '--show-current'), 'main'),
            (('status', '--porcelain'), ' M work/desk.js'),
            (('remote', 'get-url', '--all', 'origin'), 'other'),
            (('remote', 'get-url', '--push', '--all', 'origin'), 'other'),
            (('merge-base', BASE, SHA), 'ff' * 20),
            (('diff', '--name-only', '--no-renames', '-z', BASE, SHA), 'deploy/login/login.html\0'),
            (('diff', '--check', BASE, SHA), subprocess.CalledProcessError(2, 'git')),
        ]:
            with self.subTest(command=command), patch.dict(self.commands, {command: value}):
                with self.assertRaises((RuntimeError, subprocess.CalledProcessError)):
                    publish.publish()
                self.assertFalse(self.pushes())
                self.watch.assert_not_called()

    def test_changed_local_commit_during_fetch_does_not_publish(self):
        with patch.object(publish, 'local_revision', side_effect=[(BRANCH, SHA), (BRANCH, BASE)]):
            with self.assertRaisesRegex(RuntimeError, '已变化'):
                publish.publish()
        self.assertFalse(self.pushes())
        self.watch.assert_not_called()

    def test_rejected_push_never_retries_or_changes_strategy(self):
        self.commands[('push', 'origin', f'{SHA}:refs/heads/main')] = subprocess.CalledProcessError(1, 'git')
        with self.assertRaises(subprocess.CalledProcessError):
            publish.publish()
        self.assertEqual(self.pushes(), [('push', 'origin', f'{SHA}:refs/heads/main')])
        self.api.assert_not_called()
        self.watch.assert_not_called()

    def test_title_or_body_cannot_unintentionally_publish_directly(self):
        with self.assertRaisesRegex(RuntimeError, '--pr'):
            publish.publish(title='Example', body='Example')
        self.git.assert_not_called()

    def test_explicit_pr_mode_preserves_checks_and_merge(self):
        pr = dict(number=12, html_url='https://example.invalid/pr', state='open', draft=False,
                  head=dict(repo=REPO, ref=BRANCH, sha=SHA), base=dict(repo=REPO, ref='main', sha=BASE))
        merged = 'ef' * 20
        self.api.side_effect = [[], pr, pr, dict(merged=True, sha=merged)]
        with patch.object(publish, 'wait_for_checks') as wait:
            publish.publish(title='Example', body='Reviewed', via_pr=True)
        self.assertEqual(self.pushes(), [('push', 'origin', f'{SHA}:refs/heads/{BRANCH}')])
        self.assertEqual(self.api.call_args_list[1],
                         call('pulls', 'POST', base='main', head=BRANCH, title='Example', body='Reviewed'))
        wait.assert_called_once_with('pull_request', BRANCH, SHA, pr)
        self.api.assert_called_with('pulls/12/merge', 'PUT', sha=SHA, merge_method='merge')
        self.watch.assert_called_once_with(merged)

    def test_quick_polling_then_backoff(self):
        run = dict(id=13, html_url='https://example.invalid/run', repository=REPO, head_repository=REPO,
                   event='push', path='.github/workflows/dashboard-release.yml', head_branch='main',
                   head_sha=SHA, status='completed', conclusion='success')
        self.api.side_effect = [dict(workflow_runs=[])] * 3 + [dict(workflow_runs=[run])]
        with (
            patch.object(publish.time, 'monotonic', side_effect=[0, 0, 1, 60, 61, 180, 181, 193]),
            patch.object(publish.time, 'sleep') as sleep,
        ):
            publish.wait_for_checks('push', 'main', SHA)
        self.assertEqual(sleep.call_args_list, [call(2), call(6), call(12)])
