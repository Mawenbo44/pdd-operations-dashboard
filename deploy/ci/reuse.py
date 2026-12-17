"""Reuse a successful PR run only for the identical Git tree and both parents."""
import os
import re
import subprocess
from urllib.parse import urlencode

from deploy.ci.publish import REPO, WORKFLOW, api, completed, git


def _matches(before, merge):
    # Direct pushes, squash merges, and multiple commits pushed together fall back.
    sha, base, head, tree = git('show', '-s', '--format=%H %P %T', 'HEAD').split()
    if sha != merge or base != before:
        return False
    pr, = api(f'commits/{merge}/pulls')
    if (pr['merge_commit_sha'] != merge or not pr['merged_at']
            or pr['base']['repo']['full_name'] != REPO or pr['base']['ref'] != 'main'
            or pr['base']['sha'] != base or pr['head']['repo']['full_name'] != REPO
            or pr['head']['sha'] != head):
        return False

    branch = pr['head']['ref']
    query = urlencode(dict(event='pull_request', head_sha=head, branch=branch, per_page=1))
    run, = api(f'actions/workflows/{WORKFLOW}/runs?{query}')['workflow_runs']
    if (not completed(run, 'pull_request', branch, head)
            or not pr['created_at'] <= run['created_at'] <= run['updated_at'] <= pr['merged_at']):
        return False

    # Actions reports the branch tip in head_sha. The workflow run name records
    # github.sha, the actual temporary merge checked out by the PR tests.
    match = re.fullmatch(r"PR #([0-9]+) · ([0-9a-f]{40})", run['display_title'])
    if not match or int(match[1]) != pr['number']:
        return False
    tested = api('git/commits/' + match[2])
    return (tested['sha'] == match[2] and tested['tree']['sha'] == tree
            and [p['sha'] for p in tested['parents']] == [base, head])


def can_reuse(before, merge):
    try:
        return _matches(before, merge)
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError, RuntimeError):
        # Missing API data, a failed check or an inaccessible temporary commit
        # must never authorize a shortcut or block the ordinary full test run.
        return False


if __name__ == '__main__':
    if can_reuse(os.environ['BEFORE'], os.environ['GITHUB_SHA']):
        print('合并内容和父提交与已通过检查的 PR 完全一致，复用本次测试结果。')
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf8') as out:
            print('verified=true', file=out)
    else:
        print('未确认可复用的测试结果，执行完整回归。')
