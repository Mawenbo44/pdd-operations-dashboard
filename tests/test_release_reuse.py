"""Offline checks for reusing a successful pull request's tested merge tree."""

import subprocess
import unittest
from unittest.mock import patch

from deploy.ci import reuse


BEFORE, HEAD, MERGE, TESTED, TREE = (c * 40 for c in 'abcde')
REPO = {'full_name': reuse.REPO}
BRANCH = 'release/example'
SHOW = f'{MERGE} {BEFORE} {HEAD} {TREE}'


class ReleaseReuse(unittest.TestCase):
    def setUp(self):
        self.pr = dict(number=12, created_at='2026-01-01T00:00:00Z', merged_at='2026-01-01T00:10:00Z',
                       merge_commit_sha=MERGE, base=dict(repo=REPO, ref='main', sha=BEFORE),
                       head=dict(repo=REPO, ref=BRANCH, sha=HEAD))
        self.run = dict(repository=REPO, head_repository=REPO, head_branch=BRANCH, head_sha=HEAD,
                        path='.github/workflows/dashboard-release.yml', event='pull_request',
                        status='completed', conclusion='success', display_title=f'PR #12 · {TESTED}',
                        created_at='2026-01-01T00:01:00Z', updated_at='2026-01-01T00:09:00Z')
        self.preview = dict(sha=TESTED, tree=dict(sha=TREE), parents=[dict(sha=BEFORE), dict(sha=HEAD)])
        self.git = self.enterContext(patch.object(reuse, 'git', return_value=SHOW))
        self.api = self.enterContext(patch.object(reuse, 'api', side_effect=self.response))

    def response(self, path):
        if path == f'commits/{MERGE}/pulls':
            return [self.pr]
        if path.startswith('actions/workflows/dashboard-release.yml/runs?'):
            return dict(workflow_runs=[self.run])
        if path == f'git/commits/{TESTED}':
            return self.preview
        self.fail(path)

    def test_same_tree_and_parents_allow_different_merge_sha(self):
        self.assertIs(reuse.can_reuse(BEFORE, MERGE), True)

    def test_direct_push_octopus_or_wrong_checkout_requires_full_checks(self):
        for line in (f'{MERGE} {BEFORE} {TREE}', f'{MERGE} {BEFORE} {TESTED} {HEAD} {TREE}',
                     f'{MERGE} {TESTED} {HEAD} {TREE}', f'{TESTED} {BEFORE} {HEAD} {TREE}'):
            with self.subTest(line=line):
                self.git.return_value = line
                self.assertIs(reuse.can_reuse(BEFORE, MERGE), False)

    def test_matching_head_alone_does_not_identify_the_tested_merge(self):
        for record, changes in (
            (self.preview, dict(tree=dict(sha=HEAD))),
            (self.preview, dict(parents=[dict(sha=HEAD), dict(sha=BEFORE)])),
            (self.preview, dict(sha=MERGE)),
            (self.pr, dict(base=dict(self.pr['base'], ref='other'))),
            (self.pr, dict(head=dict(self.pr['head'], repo=dict(full_name='other/fork')))),
            (self.pr, dict(merge_commit_sha=TESTED)),
            (self.pr, dict(number=13)),
            (self.run, dict(event='push')),
            (self.run, dict(head_sha=MERGE)),
            (self.run, dict(status='in_progress', conclusion=None)),
            (self.run, dict(conclusion='failure')),
            (self.run, dict(display_title='PR #12 · invalid')),
            (self.run, dict(created_at='2025-12-31T23:59:00Z')),
            (self.run, dict(updated_at='2026-01-01T00:11:00Z')),
        ):
            with self.subTest(changes=changes), patch.dict(record, changes):
                self.assertIs(reuse.can_reuse(BEFORE, MERGE), False)

    def test_unavailable_api_requires_full_checks(self):
        self.api.side_effect = subprocess.CalledProcessError(1, 'gh')
        self.assertIs(reuse.can_reuse(BEFORE, MERGE), False)
