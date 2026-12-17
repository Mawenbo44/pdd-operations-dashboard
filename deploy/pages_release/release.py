"""Root-owned switch for two public HTML files. No networking or Git as root."""

import base64
import fcntl
import hashlib
import json
import os
import pwd
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

PROGRAM = Path('/usr/local/lib/pdd-pages-release')
ROOT = Path('/var/lib/pdd-auth-pages')
LOGIN = Path('/usr/local/lib/pdd-login')
CONTROL = Path('/var/lib/pdd-release-control')
HOOK = Path('/etc/systemd/system/pdd-release.service.d/50-auth-pages.conf')
NAMES = ('login.html', 'team.html')
LIMIT = 160 * 1024
SLOTS = ('blue', 'green')


class Refused(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise Refused(message)


def directory(path):
    meta = path.lstat()
    require(stat.S_ISDIR(meta.st_mode) and path.resolve(strict=True) == path and
            meta.st_uid == os.geteuid() and not meta.st_mode & 0o022, '页面目录权限异常')


def read(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
            info.st_uid == os.geteuid() and not info.st_mode & 0o7022 and
            0 < info.st_size <= LIMIT, '页面或记录文件属性异常')
    return path.read_bytes()


def flush(folder):
    fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write(path, data, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        try:
            temp.write(data)
            temp.flush()
            os.fchmod(temp.fileno(), mode)
            os.fsync(temp.fileno())
            temp.close()
            os.replace(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)
    flush(path.parent)


def link(path, target):
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        temp = Path(folder) / 'next'
        temp.symlink_to(target)
        os.replace(temp, path)
    flush(path.parent)


def client(action, *args, data=b''):
    # Only the old worker's account may read its version record. The network
    # worker cannot write the deployment slots or access the member database.
    require(action in ('revision', 'fetch', 'confirm', 'health'), '未知页面操作')
    account = 'pdd-dashboard' if action == 'revision' else 'pdd-pages'
    user = pwd.getpwnam(account)
    require(user.pw_uid and user.pw_gid, '需要独立的非特权账号')
    result = subprocess.run(
        ['/usr/bin/python3', '-I', '-B', PROGRAM / 'client.py', action, *args],
        input=data, stdout=subprocess.PIPE, user=user.pw_uid, group=user.pw_gid,
        extra_groups=[], cwd='/', env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'},
        timeout=420 if action == 'fetch' else 70,
    )
    if action in ('revision', 'fetch') and result.returncode == 10:
        return None
    require(result.returncode == 0, f'页面步骤 {action} 失败')
    return result.stdout


def revision():
    raw = client('revision')
    if raw is None:
        return None
    value = raw.decode('ascii').strip()
    require(re.fullmatch('[a-f0-9]{40}', value), '工作台登记版本异常')
    return value


def candidate(sha, previous):
    raw = client('fetch', sha, previous or '-')
    if raw is None:
        return None
    require(len(raw) < 3 * LIMIT, '候选页面超限')
    encoded = json.loads(raw)
    require(isinstance(encoded, dict) and set(encoded) == set(NAMES), '页面清单异常')
    pages = {key: base64.b64decode(encoded[key], validate=True) for key in NAMES}
    require(all(0 < len(b) <= LIMIT for b in pages.values()), '页面大小异常')
    return pages


def hashes(pages):
    return {key: hashlib.sha256(pages[key]).hexdigest() for key in NAMES}


def contents(slot):
    require(slot in SLOTS, '页面版本槽异常')
    directory(ROOT / slot)
    for folder in (ROOT, ROOT / slot):
        require(folder.stat().st_mode & stat.S_IXOTH, '登录服务无法访问页面目录')
    for name in NAMES:
        require((ROOT / slot / name).lstat().st_mode & stat.S_IROTH, '登录服务无法读取页面')
    return {name: read(ROOT / slot / name) for name in NAMES}


def save(record):
    write(ROOT / 'state.json', json.dumps(record, sort_keys=True).encode())


def verify_links():
    directory(LOGIN)
    for key in NAMES:
        path = LOGIN / key
        require(path.is_symlink() and path.readlink() == ROOT / 'current' / key,
                '认证服务页面入口已更改')


def recover(*, offline=False):
    """The recorded slot stays authoritative until the health check commits."""
    directory(ROOT)
    verify_links()
    state = json.loads(read(ROOT / 'state.json'))
    active = state['active']
    old = contents(active)
    require(hashes(old) == state['files'], '在用页面与已登记摘要不符')
    for field in ('sha', 'pending', 'failed'):
        require(state[field] is None or re.fullmatch('[a-f0-9]{40}', state[field]), '页面登记版本不符')
    pointer = ROOT / 'current'
    if state['pending']:
        if not pointer.is_symlink() or str(pointer.readlink()) != active:
            link(pointer, active)
        # Keep pending until the original slot has passed its online checks.
        # A power loss or another failed probe must retry this step on recovery.
        if not offline:
            client('health', data=old['login.html'])
            state = dict(state, pending=None, failed=state['pending'])
            save(state)
            print('已恢复原认证页面，暂停重试该版本', state['failed'], flush=True)
    require(pointer.is_symlink() and str(pointer.readlink()) == active, '页面指向已变化')
    return state


def sync():
    state = recover()
    sha = revision()
    if not sha or sha == state['sha']:
        return
    if sha == state['failed']:
        raise Refused('该版本的认证页面已回退，等待新提交')
    pages = candidate(sha, state['sha'])
    if pages is None:
        print('等待工作台与主线版本一致')
        return
    digests = hashes(pages)
    slot = state['active']
    if digests != state['files']:
        slot = SLOTS[1 - SLOTS.index(slot)]
        directory(ROOT / slot)
        for key in NAMES:
            write(ROOT / slot / key, pages[key], 0o644)
        require(contents(slot) == pages, '页面落盘校验失败')
    # Recheck the installed dashboard revision and the matching main push.
    require(revision() == sha and recover() == state, '切换前工作台或认证页面已变化')
    client('confirm', sha)
    if slot == state['active']:
        if not state['sha']:
            client('health', data=pages['login.html'])
        save(dict(state, sha=sha, failed=None))
        print('页面内容一致，登记版本', sha)
        return
    save(dict(state, pending=sha))
    try:
        link(ROOT / 'current', slot)
        client('health', data=pages['login.html'])
        verify_links()
        require((ROOT / 'current').readlink() == Path(slot) and contents(slot) == pages, '切换期间页面发生变化')
        save(dict(active=slot, files=digests, sha=sha, pending=None, failed=None))
    except BaseException:
        recover()
        raise
    print('登录、邀请注册和团队页面已更新，文件及匿名访问检查通过', sha)


def main(action):
    require(os.geteuid() == 0, '请由系统发布服务执行')
    os.umask(0o077)
    directory(CONTROL)
    with (CONTROL / 'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action == 'boot':
            if os.path.lexists(HOOK):
                recover(offline=True)
        elif action == 'recover':
            recover()
        elif action == 'sync':
            require(not (CONTROL / 'interrupted.json').exists(), '工作台发布尚未恢复')
            sync()
        else:
            raise Refused('未知发布步骤')


if __name__ == '__main__':
    try:
        main(sys.argv[1])
    except Refused as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit(f'认证页面发布异常，错误类型 {type(exc).__name__}')
