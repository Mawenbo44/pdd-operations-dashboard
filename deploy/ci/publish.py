"""Publish a reviewed, locally tested branch to main and confirm its GitHub receipt.

Run from the repository root with python -B -m deploy.ci.publish.
Use --pr to require a checked pull request before merging instead.
Uses the operator's existing git and gh logins. No server credentials required.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import urlencode

from deploy.auto import source
from deploy.auto.health import MAX_BYTES
from deploy.auto.source import MANUAL, REMOTE, REPO, WORKFLOW
from deploy.auto.worker import REQUIRED
from deploy.ci import delivery
from deploy.pages_release import fetch as pages

PAGE_TEMPLATES = {'deploy/pages/login.html', 'deploy/pages/team.html'}


def validate_paths(paths):
    for path in paths:
        if any(path == root or path.startswith(root + '/') for root in MANUAL):
            raise RuntimeError(f'{path} 需配套升级，请与看板发布分开提交')
        if (path == 'deploy/pages' or path.startswith('deploy/pages/')) and path not in PAGE_TEMPLATES:
            raise RuntimeError(f'{path} 不在页面发布范围内，仅支持 deploy/pages 下的 login.html 和 team.html')


def validate_tree(sha):
    """Inspect the exact Git objects before sending anything to the public remote."""
    repo = Path.cwd()
    try:
        tree = source._git(repo, 'ls-tree', '-rlz', sha, '--', 'work', 'outputs')
        files = source._manifest(tree)
        for row in tree.rstrip(b'\0').split(b'\0'):
            name = row.split(b'\t', 1)[1].decode('utf-8')
            if name not in files:
                raise RuntimeError(f'{name} 未纳入服务器运行文件清单，请单独安排升级')
        if not REQUIRED.issubset(files):
            raise RuntimeError('缺少工作台发布必需文件')
        for name in ('work/desk.html', 'work/desk.js'):
            if not 0 < files[name][1] <= MAX_BYTES:
                raise RuntimeError(f'{name} 为空或超过工作台健康检查上限')
        pages._read(repo, sha, source)
    except ValueError as exc:
        raise RuntimeError(f'目标提交无法自动发布，{exc}') from None


def validate_pr(pr, branch, sha, base):
    if pr.get('state') != 'open' or pr.get('draft') is not False:
        raise RuntimeError('合并请求已关闭或仍为草稿')
    for key, ref, commit in [('head', branch, sha), ('base', 'main', base)]:
        side = pr.get(key) or {}
        if ((side.get('repo') or {}).get('full_name') != REPO
                or side.get('ref') != ref or side.get('sha') != commit):
            raise RuntimeError('合并请求的仓库、分支或提交已变化，需重新核对')


def completed(run, event, branch, sha):
    if ((run.get('repository') or {}).get('full_name') != REPO
            or (run.get('head_repository') or {}).get('full_name') != REPO
            or run.get('path') != '.github/workflows/' + WORKFLOW
            or run.get('event') != event or run.get('head_branch') != branch
            or run.get('head_sha') != sha):
        raise RuntimeError('检查结果与目标提交不符')
    if run.get('status') in {'queued', 'in_progress', 'waiting', 'requested', 'pending'} and run.get('conclusion') is None:
        return False
    if run.get('status') != 'completed' or run.get('conclusion') != 'success':
        raise RuntimeError('发布检查未通过，请查看 GitHub Actions')
    return True


def git(*args):
    return subprocess.check_output(['git', *args], text=True).rstrip('\n')


def api(path, method='GET', **fields):
    args = ['gh', 'api', '--hostname', 'github.com', '--method', method, f'repos/{REPO}/{path}']
    for key, value in fields.items():
        args.extend(['-f', f'{key}={value}'])
    return json.loads(subprocess.check_output(args, timeout=45))


def wait_for_checks(event, branch, sha, pr=None):
    query = urlencode(dict(branch=branch, event=event, head_sha=sha, per_page=1))
    path = f'actions/workflows/{WORKFLOW}/runs?{query}'
    start = time.monotonic()
    last = None
    while time.monotonic() - start < 35 * 60:
        runs = api(path)['workflow_runs']
        if runs:
            run = runs[0]
            if last != run['id']:
                print(event, run['html_url'], flush=True)
                last = run['id']
            if completed(run, event, branch, sha):
                if pr:
                    # A matching head and timestamp cannot identify the tested base.
                    refs = run.get('pull_requests')
                    if (not isinstance(refs, list) or not refs or
                            (run.get('created_at') or '') < pr['created_at'] or
                            not any(isinstance(r, dict) and r.get('number') == pr['number']
                                    and isinstance(r.get('base'), dict)
                                    and r['base'].get('sha') == pr['base']['sha'] for r in refs)):
                        raise RuntimeError('无法核实检查所属的合并请求和基线，请核对后重试')
                return
        elapsed = time.monotonic() - start
        time.sleep(2 if elapsed < 60 else 6 if elapsed < 180 else 12)
    raise RuntimeError(f'{event} 检查仍未完成，请核实 GitHub Actions 状态')


def watch_main(sha):
    if not re.fullmatch('[a-f0-9]{40}', sha):
        raise RuntimeError('需给出完整主线提交号')
    wait_for_checks('push', 'main', sha)
    if api('branches/main')['commit']['sha'] != sha:
        raise RuntimeError('主线已推进，请检查最新提交的发布结果')
    print('GitHub 主线检查通过，已确认发布版本', sha)
    print('尚未核验上线状态，请以服务器拉取结果和健康检查为准。主机需已安装页面扩展才能自动更新登录页和团队页。')


def local_revision():
    branch = git('branch', '--show-current')
    if not branch or branch == 'main' or git('status', '--porcelain'):
        raise RuntimeError('请在干净的功能分支提交后再发布')
    return branch, git('rev-parse', 'HEAD')


def release_base(sha):
    for args in ([], ['--push']):
        if git('remote', 'get-url', *args, '--all', 'origin').removesuffix('.git') != REMOTE.removesuffix('.git'):
            raise RuntimeError('origin 与目标仓库不符')
    git('fetch', '--no-tags', 'origin', 'refs/heads/main')
    base = git('rev-parse', 'FETCH_HEAD')
    if base == sha:
        return base
    if git('merge-base', base, sha) != base:
        raise RuntimeError('请基于最新主线整理变更并重新验证')
    paths = git('diff', '--name-only', '--no-renames', '-z', base, sha).split('\0')
    validate_paths(paths)
    git('diff', '--check', base, sha)
    validate_tree(sha)
    return base


def merge_pr(branch, sha, base, title, body):
    git('push', 'origin', f'{sha}:refs/heads/{branch}')
    query = urlencode(dict(state='open', base='main', head=REPO.split('/')[0] + ':' + branch))
    prs = api('pulls?' + query)
    if len(prs) > 1:
        raise RuntimeError('同一分支存在多个合并请求')
    pr = prs[0] if prs else api(
        'pulls', 'POST', base='main', head=branch, title=title or git('log', '-1', '--format=%s', sha),
        body=body or '由项目发布命令提交。通过此分支的发布检查后合并，主线检查通过后由服务器拉取。')
    print(pr['html_url'], flush=True)
    validate_pr(pr, branch, sha, base)
    wait_for_checks('pull_request', branch, sha, pr)
    path = 'pulls/' + str(pr['number'])
    validate_pr(api(path), branch, sha, base)
    if local_revision() != (branch, sha):
        raise RuntimeError('等待 PR 检查时本地分支或提交已变化，请重新核对')
    result = api(path + '/merge', 'PUT', sha=sha, merge_method='merge')
    if result.get('merged') is not True:
        raise RuntimeError('合并未完成，请检查分支规则')
    print('已合并，正在检查主线', result['sha'], flush=True)
    return result['sha']


def publish(title=None, body=None, *, via_pr=False, deliver_with=None):
    if deliver_with and (via_pr or not Path(deliver_with).is_absolute()
                         or not Path(deliver_with).is_file() or not os.access(deliver_with, os.X_OK)):
        raise RuntimeError('加速传输仅支持直接推送，需指定受信的 SSH 连接程序绝对路径')
    if not via_pr and (title is not None or body is not None):
        raise RuntimeError('--title 和 --body 仅用于 --pr 模式')
    start = time.monotonic()
    branch, sha = local_revision()
    base = release_base(sha)
    if local_revision() != (branch, sha):
        raise RuntimeError('检查期间本地分支或提交已变化，请重新核对')
    if base == sha:
        print('当前提交已在主线，直接核对发布结果', sha, flush=True)
    elif via_pr:
        sha = merge_pr(branch, sha, base, title, body)
    else:
        # A single ordinary push pins the reviewed commit. Git rejects a
        # non-fast-forward or concurrent ref update. Never force or retry it.
        git('push', 'origin', f'{sha}:refs/heads/main')
        print('已推送 main，正在确认发布版本', sha, flush=True)
    if deliver_with and base != sha:
        # Transfer only after a successful public push. The host will check
        # the revision and receipt independently before using any objects.
        with ThreadPoolExecutor(max_workers=1) as pool:
            transfer = pool.submit(delivery.send, deliver_with, base, sha)
            watch_main(sha)
            try:
                size = transfer.result()
            except (OSError, ValueError, subprocess.SubprocessError, source.ReleaseError) as exc:
                print('增量传输未完成，服务器将使用原下载流程', type(exc).__name__, flush=True)
            else:
                print('已传输公开 Git 增量', size, '字节', flush=True)
    else:
        watch_main(sha)
    print(f'本次 GitHub 发布耗时 {time.monotonic() - start:.1f} 秒，不含服务器部署。')


if __name__ == '__main__':
    os.environ.pop('PDD_SUDO_PASSWORD', None)
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--deliver-with', metavar='SSH', help='推送成功后通过受信 SSH 程序传输公开 Git 增量')
    mode.add_argument('--pr', action='store_true', help='通过 PR 完整回归后合并，默认直接快进 main')
    mode.add_argument('--watch-main', metavar='SHA', help='仅核对主线提交，不推送或合并')
    parser.add_argument('--title', help='仅用于 --pr 创建合并请求时的标题')
    parser.add_argument('--body', help='仅用于 --pr 创建合并请求时的说明')
    args = parser.parse_args()
    if not args.pr and (args.title is not None or args.body is not None):
        parser.error('--title 和 --body 仅用于 --pr 模式')
    try:
        if args.watch_main is not None:
            watch_main(args.watch_main)
        else:
            publish(args.title, args.body, via_pr=args.pr, deliver_with=args.deliver_with)
    except (RuntimeError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc)) from None
