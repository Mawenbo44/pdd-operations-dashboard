"""Offline release checks against synthetic GitHub responses."""

import unittest
from unittest.mock import patch

from deploy.auto.source import MANUAL
from deploy.ci import publish


REPO = {'full_name': 'Mawenbo44/pdd-operations-dashboard'}
FORK = {'full_name': 'other/pdd-operations-dashboard'}
BRANCH, SHA, BASE = 'release/example', 'ab' * 20, 'cd' * 20


class PublishChecks(unittest.TestCase):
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
