"""Read a verified public GitHub revision without a checkout or stored credentials."""

import http.client
import io
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

REPO = 'Mawenbo44/pdd-operations-dashboard'
REMOTE = f'https://github.com/{REPO}.git'
WORKFLOW = 'dashboard-release.yml'
MANUAL = (
    'requirements-reports.txt',
    'deploy/login',
    'deploy/nginx',
    'deploy/systemd',
    'deploy/pdd-desktop',
)
MAX_FILE = 4 * 1024 * 1024
MAX_TOTAL = 32 * 1024 * 1024
MAX_FILES = 1024
PRIVATE = {
    'private',
    'secret',
    'secrets',
    'credential',
    'credentials',
    'cookie',
    'cookies',
    'token',
    'tokens',
    'key',
    'keys',
    'password',
    'passwords',
    'local',
    'runtime',
}


def _sha(value):
    if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{40}', value) or value == '0' * 40:
        raise ValueError('需要完整的 Git 提交编号')
    return value


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _api(path):
    url = f'https://api.github.com/repos/{REPO}/' + path
    request = Request(
        url,
        headers={
            'User-Agent': 'pdd-dashboard-release',
            'Accept': 'application/vnd.github+json',
            'X-GitHub-Api-Version': '2022-11-28',
            'Cache-Control': 'no-cache',
        },
    )
    with build_opener(_NoRedirect()).open(request, timeout=15) as response:
        data = response.read(524289)
        if response.status != 200 or response.url != url or len(data) > 524288:
            raise ValueError('GitHub 接口响应不符合预期')
    result = json.loads(data)
    if not isinstance(result, dict):
        raise ValueError('GitHub 接口响应格式不符')
    return result


def latest() -> str:
    ref = _api('git/ref/heads/main')
    if ref.get('ref') != 'refs/heads/main' or ref['object']['type'] != 'commit':
        raise ValueError('未能确定 main 的提交')
    return _sha(ref['object']['sha'])


def verified(sha) -> bool:
    """Ask for only the newest matching push. Never fall back to an older success."""
    try:
        query = urlencode(dict(branch='main', event='push', head_sha=_sha(sha), per_page=1))
        result = _api(f'actions/workflows/{WORKFLOW}/runs?' + query)
        runs = result['workflow_runs']
        count = result['total_count']
        if type(count) is not int or count < 1 or not isinstance(runs, list) or len(runs) != 1:
            return False
        run = runs[0]
        return (
            run['repository']['full_name'] == REPO
            and run['head_repository']['full_name'] == REPO
            and run['path'] == '.github/workflows/' + WORKFLOW
            and run['event'] == 'push'
            and run['head_branch'] == 'main'
            and run['head_sha'] == sha
            and run['status'] == 'completed'
            and run['conclusion'] == 'success'
        )
    except (OSError, http.client.HTTPException, KeyError, TypeError, ValueError, RecursionError):
        return False


def allowed(path) -> bool:
    """The same relative names are valid for extraction and old manifest cleanup."""
    if not isinstance(path, str):
        return False
    if path in (
        'outputs/pdd-local.py',
        'work/desk.webmanifest',
        'work/desk-180.png',
        'work/desk-192.png',
        'work/desk-512.png',
    ):
        return True
    if not re.fullmatch(
        r'work/(?:[A-Za-z0-9_-]{1,96}\.(?:py|css|html|js)|'
        r'skills/pdd-sync-shop/scripts/[A-Za-z0-9_-]{1,96}\.py)',
        path,
    ):
        return False
    stem = path.rsplit('/', 1)[-1].split('.')[0].lower()
    return stem not in {'dashboard', 'live-cockpit', 'sync-status'} and PRIVATE.isdisjoint(
        re.split('[-_]', stem)
    )


def _git(folder, *args, data=b''):
    # No inherited Git dir/config, auth, hooks, URL rewrites, or caller-provided commands.
    env = {
        k: v
        for k, v in os.environ.items()
        if k.lower()
        in (
            'http_proxy',
            'https_proxy',
            'no_proxy',
            'ssl_cert_file',
            'ssl_cert_dir',
            'git_ssl_cainfo',
            'curl_ca_bundle',
        )
    }
    env.update(
        PATH='/usr/bin:/bin',
        HOME=str(folder),
        GIT_CONFIG_NOSYSTEM='1',
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_ALLOW_PROTOCOL='https',
        GIT_TERMINAL_PROMPT='0',
        GIT_NO_REPLACE_OBJECTS='1',
    )
    command = [
        'git',
        '-c',
        'core.hooksPath=' + os.devnull,
        '-c',
        'credential.helper=',
        '-c',
        'http.followRedirects=false',
        '-c',
        'fetch.fsckObjects=true',
        *args,
    ]
    return subprocess.run(
        command,
        cwd=folder,
        env=env,
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=90,
    ).stdout


def _download(repo, sha, previous):
    _git(repo, 'init', '--bare', '--template=')
    _git(
        repo,
        'fetch',
        '--quiet',
        '--depth=256' if previous else '--depth=1',
        '--no-tags',
        '--no-recurse-submodules',
        '--no-auto-maintenance',
        REMOTE,
        sha,
    )
    if _git(repo, 'rev-parse', '--verify', 'FETCH_HEAD^{commit}').strip() != sha.encode():
        raise ValueError('Git 提交与待发布版本不符')
    if previous:
        try:
            _git(repo, 'merge-base', '--is-ancestor', previous, sha)
            _git(repo, 'diff', '--quiet', '--no-ext-diff', '--no-textconv', previous, sha, '--', *MANUAL)
        except subprocess.CalledProcessError:
            raise RuntimeError('提交无法快进或依赖、服务配置已变化，需人工核对') from None


def _manifest(tree):
    files = {}
    total = 0
    if not tree.endswith(b'\0'):
        raise ValueError('Git 文件清单缺失或不完整')
    for record in tree.removesuffix(b'\0').split(b'\0'):
        info, raw = record.split(b'\t', 1)
        mode, kind, oid, size = info.split()
        path = raw.decode('utf-8')
        if (
            kind != b'blob'
            or mode not in (b'100644', b'100755')
            or len(raw) > 255
            or not re.fullmatch('[a-zA-Z0-9_./-]+', path)
            or {'', '.', '..', '.git'}.intersection(path.lower().split('/'))
        ):
            raise ValueError('发布目录含有非法路径、链接或特殊文件')
        if not allowed(path):
            continue
        size = int(size)
        total += size
        if size < 0 or size > MAX_FILE or total > MAX_TOTAL or len(files) >= MAX_FILES:
            raise ValueError('发布文件过大或过多')
        if path in files:
            raise ValueError('发布文件路径重复')
        files[path] = (_sha(oid.decode()).encode(), size)
    if 'outputs/pdd-local.py' not in files or 'work/serve_dashboard.py' not in files:
        raise ValueError('发布目录缺少必要的启动文件')
    return files


def _extract(repo, sha, stage):
    # Use raw blobs, bypassing .gitattributes filters, export-subst and checkout hooks.
    tree = _git(repo, 'ls-tree', '-rlz', sha, '--', 'work', 'outputs/pdd-local.py')
    files = _manifest(tree)
    ids = b''.join(oid + b'\n' for oid, _ in files.values())
    blobs = io.BytesIO(_git(repo, 'cat-file', '--batch', data=ids))
    for path, (oid, size) in files.items():
        if blobs.readline() != oid + b' blob %d\n' % size:
            raise ValueError('Git 文件清单不符')
        body = blobs.read(size)
        if blobs.read(1) != b'\n':
            raise ValueError('Git 文件内容不完整')
        dest = stage / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open('xb') as out:
            out.write(body)
    if blobs.read(1):
        raise ValueError('Git 响应包含额外内容')
    return set(files)


def fetch(sha, dest: Path, previous=None) -> set[str]:
    """Publish a new candidate directory only after validating the entire release."""
    _sha(sha)
    if previous is not None:
        _sha(previous)
    dest = Path(dest).absolute()
    if dest.exists() or dest.is_symlink() or dest.parent.resolve(strict=True) != dest.parent:
        raise ValueError('候选目录必须是新路径，且不能经过符号链接')
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix='.fetch-') as directory:
        repo = Path(directory) / 'repo'
        repo.mkdir()
        _download(repo, sha, previous)
        stage = Path(directory) / 'candidate'
        files = _extract(repo, sha, stage)
        if dest.exists() or dest.is_symlink():
            raise FileExistsError('候选目录已存在')
        stage.rename(dest)
    return files
