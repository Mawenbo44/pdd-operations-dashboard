"""Read a verified public GitHub revision without a checkout or stored credentials."""

import hashlib
import http.client
import io
import json
import os
import re
import secrets
import stat
import subprocess
import tempfile
import time
from contextlib import ExitStack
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
MAX_CACHE = 32 * 1024 * 1024
CACHE_FILE = 'snapshot.pack'
REGISTERED_FILE = 'registered.pack'
INCOMING = Path('/var/cache/pdd-release-incoming')
OFFER = 'ready.pack'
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
    # Public GitHub responses can be cached for a minute, including a pending
    # workflow. Only a recent delivery warrants a separate observation.
    if _offered(recent=True):
        path += ('&' if '?' in path else '?') + urlencode({'observed': int(time.time())})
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


class ReleaseError(RuntimeError):
    """Public reason for a failed source check."""


class GitTimeout(ReleaseError):
    """A timeout safe to report without the command arguments or child output."""


def _git(folder, action, *args, data=b''):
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
        action,
        *args,
    ]
    timeout = 240 if action == 'fetch' else 90
    try:
        return subprocess.run(
            command,
            cwd=folder,
            env=env,
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=timeout,
        ).stdout
    except subprocess.TimeoutExpired:
        raise GitTimeout(f'git {action} 超时（{timeout} 秒）') from None


def _cache_path():
    installed = {
        '/usr/local/lib/pdd-release/source.py': '/var/cache/pdd-release-app',
        '/usr/local/lib/pdd-pages-release/source.py': '/var/cache/pdd-release-pages',
    }
    value = os.environ.get('PDD_RELEASE_CACHE', installed.get(str(__file__)))
    return Path(value) if value else None


def _offered(previous=None, sha=None, *, recent=False):
    """Read only public Git objects. Neither the header nor this file authorizes a release."""
    if not _cache_path():
        return None
    try:
        with ExitStack() as stack:
            folder = os.open(INCOMING, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_PATH)
            stack.callback(os.close, folder)
            owner = os.fstat(folder)
            if stat.S_IMODE(owner.st_mode) != 0o711:
                return None
            fd = os.open(OFFER, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_NOCTTY, dir_fd=folder)
            stack.callback(os.close, fd)
            meta = os.fstat(fd)
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != owner.st_uid or meta.st_nlink != 1
                    or stat.S_IMODE(meta.st_mode) != 0o644 or not 0 < meta.st_size <= MAX_CACHE + 160):
                return None
            with os.fdopen(fd, 'rb', closefd=False) as stream:
                line = stream.readline(160)
                match = re.fullmatch(rb'PDD1 ([0-9a-f]{40}) ([0-9a-f]{40}) ([0-9a-f]{64})\n', line)
                if not match:
                    return None
                if recent:
                    return 0 <= time.time() - meta.st_mtime <= 120
                if match[1] != previous.encode() or match[2] != sha.encode():
                    return None
                pack = stream.read(MAX_CACHE + 1)
                if (not 0 < len(pack) <= MAX_CACHE or len(pack) + len(line) != meta.st_size
                        or hashlib.sha256(pack).hexdigest().encode() != match[3]):
                    return None
                return pack
    except OSError:
        return None


def _check_pack(meta):
    if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid() or meta.st_nlink != 1
            or stat.S_IMODE(meta.st_mode) != 0o600):
        raise ValueError


def _cache_dir(stack, path):
    """Pin an existing private directory. Never read Git configuration from it."""
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError
    fd = None
    for part in path.parts:
        fd = os.open(part, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        stack.callback(os.close, fd)
    meta = os.fstat(fd)
    if meta.st_uid != os.geteuid() or stat.S_IMODE(meta.st_mode) != 0o700:
        raise ValueError
    for name in (CACHE_FILE, REGISTERED_FILE):
        try:
            _check_pack(os.stat(name, dir_fd=fd, follow_symlinks=False))
        except FileNotFoundError:
            pass
    return fd


def _snapshot(cache, name):
    with ExitStack() as stack:
        directory = _cache_dir(stack, cache)
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY,
                     dir_fd=directory)
        stack.callback(os.close, fd)
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            meta = os.fstat(fd)
            _check_pack(meta)
            if not 0 < meta.st_size <= MAX_CACHE:
                raise ValueError
            pack = stream.read(MAX_CACHE + 1)
            if len(pack) != meta.st_size:
                raise ValueError
            return pack


def _save_snapshot(cache, repo, sha, name=CACHE_FILE):
    # Only the tip and its complete tree, without refs, configuration or older history.
    with ExitStack() as stack:
        directory = _cache_dir(stack, cache)
        ids = _git(repo, 'rev-list', '--objects', '--no-object-names', '--max-count=1', sha)
        pack = _git(repo, 'pack-objects', '--stdout', '--threads=1', data=ids)
        if not 0 < len(pack) <= MAX_CACHE:
            return
        temp = '.pack-' + secrets.token_hex(12)
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(pack)
            os.replace(temp, name, src_dir_fd=directory, dst_dir_fd=directory)
        finally:
            try:
                os.unlink(temp, dir_fd=directory)
            except FileNotFoundError:
                pass


def _pull(repo, sha, depth):
    _git(
        repo,
        'fetch',
        '--quiet',
        f'--depth={depth}',
        '--no-tags',
        '--no-recurse-submodules',
        '--no-auto-maintenance',
        REMOTE,
        sha,
    )
    if _git(repo, 'rev-parse', '--verify', 'FETCH_HEAD^{commit}').strip() != sha.encode():
        raise ValueError('Git 提交与待发布版本不符')


def _incremental(cache, repo, sha, previous, offer=None):
    # The previous revision comes from the release record, never from the cache.
    # Use a disposable repo so an incomplete pack cannot taint a later cold fetch.
    for name in (CACHE_FILE, REGISTERED_FILE):
        with tempfile.TemporaryDirectory(dir=repo.parent) as folder:
            scratch = Path(folder) / 'repo'
            try:
                pack = _snapshot(cache, name)
                scratch.mkdir()
                _git(scratch, 'init', '--bare', '--template=')
                (scratch / 'shallow').write_text(previous + '\n', encoding='ascii')
                _git(scratch, 'index-pack', '--stdin', '--strict', '--threads=1', data=pack)
                _git(scratch, 'update-ref', 'refs/heads/previous', previous)
                if _git(scratch, 'fsck', '--connectivity-only', '--unreachable', previous):
                    continue
                if offer:
                    # Never import refs, files, hooks or Git config. The trusted
                    # boundary is the registered commit, even when many commits
                    # were pushed. Discard this repo entirely on any failure.
                    _git(scratch, 'index-pack', '--stdin', '--strict', '--fix-thin', '--threads=1',
                         data=offer)
                    _git(scratch, 'merge-base', '--is-ancestor', previous, sha)
                    if (_git(scratch, 'rev-parse', '--verify', sha + '^{commit}').strip() != sha.encode()
                            or _git(scratch, 'fsck', '--strict', '--unreachable', sha)):
                        continue
                    scratch.rename(repo)
                    return name
            except (OSError, ValueError, GitTimeout, subprocess.CalledProcessError):
                continue
            _pull(scratch, sha, 4)
            try:
                _git(scratch, 'merge-base', '--is-ancestor', previous, sha)
            except subprocess.CalledProcessError:
                # More than three new generations, or unrelated. Verify from scratch.
                return False
            scratch.rename(repo)
            return name
    return False


def _download(repo, sha, previous):
    cache = _cache_path()
    warm = False
    if cache and previous:
        offer = _offered(previous, sha)
        if offer:
            warm = _incremental(cache, repo, sha, previous, offer)
        if not warm:
            warm = _incremental(cache, repo, sha, previous)
    if not warm:
        _git(repo, 'init', '--bare', '--template=')
        _pull(repo, sha, 256 if previous else 1)
    if previous:
        try:
            if not warm:
                _git(repo, 'merge-base', '--is-ancestor', previous, sha)
            _git(repo, 'diff', '--quiet', '--no-ext-diff', '--no-textconv', previous, sha, '--', *MANUAL)
        except subprocess.CalledProcessError:
            raise ReleaseError('提交无法快进或依赖、服务配置已变化，需人工核对') from None
    if cache:
        try:
            # The worker may defer this candidate or roll it back. Keep the
            # previously registered revision until the worker actually advances.
            if previous and warm != REGISTERED_FILE:
                _save_snapshot(cache, repo, previous, REGISTERED_FILE)
            _save_snapshot(cache, repo, sha)
        except (OSError, ValueError, GitTimeout, subprocess.CalledProcessError):
            pass  # Caching is optional. Publication still uses the verified fresh repo.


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


def _check_new(path):
    if (
        path.exists()
        or path.is_symlink()
        or not path.parent.is_dir()
        or path.parent.resolve(strict=True) != path.parent
    ):
        raise ValueError('候选和基线目录必须是新路径，且不能经过符号链接')


def fetch(sha, dest: Path, previous=None, *, baseline: Path | None = None) -> set[str]:
    """Extract a candidate and optional ancestor from one verified Git fetch."""
    _sha(sha)
    if previous is not None or baseline is not None:
        _sha(previous)
    dest = Path(dest).absolute()
    if baseline is not None:
        baseline = Path(baseline).absolute()
        if dest.is_relative_to(baseline) or baseline.is_relative_to(dest):
            raise ValueError('基线目录和候选目录不能重叠')
        _check_new(baseline)
    _check_new(dest)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix='.fetch-') as directory:
        repo = Path(directory) / 'repo'
        repo.mkdir()
        _download(repo, sha, previous)
        stage = Path(directory) / 'candidate'
        files = _extract(repo, sha, stage)
        if baseline is not None:
            # Both trees must pass the same checks before either becomes visible.
            with tempfile.TemporaryDirectory(dir=baseline.parent, prefix='.base-') as temp:
                base = Path(temp) / 'baseline'
                _extract(repo, previous, base)
                _check_new(baseline)
                _check_new(dest)
                base.rename(baseline)
        _check_new(dest)
        stage.rename(dest)
    return files
