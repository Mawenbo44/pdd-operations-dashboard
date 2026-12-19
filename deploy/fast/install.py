"""One-time opt-in acceleration for the installed dashboard and auth-page publishers."""
import argparse
import fcntl
import hashlib
import os
from pathlib import Path
import pwd
import stat
import subprocess
import sys
import tempfile
import time
import zipfile

PROGRAM = Path('/usr/local/lib/pdd-fast-release')
CONTROL = Path('/var/lib/pdd-release-control')
UNITS = Path('/etc/systemd/system')
DROP = UNITS / 'pdd-release.service.d'
CACHE = Path('/var/cache')
SOURCES = {
    'app': (Path('/usr/local/lib/pdd-release/source.py'), 'pdd-dashboard'),
    'pages': (Path('/usr/local/lib/pdd-pages-release/source.py'), 'pdd-pages'),
}
WATCH = ('pdd-release-watch.path', 'pdd-release-watch.service')
TIMER = 'pdd-release.timer'
PUBLISHER = 'pdd-release.service'
FAST_4986FA6 = '21ef9c1f531bb109d8441c1d49032ee3e9f2c228d2d1fb420e43317f91165f96'
FAST_REGISTERED = 'bf3f3b26dc8e7e68f5d6ea23f903e9b401fcd0d5124a97850b63bac440ab0fb5'
KNOWN = {
    FAST_4986FA6,
    FAST_REGISTERED,
    '9cc59c1132eff4e679ea1263aad499c23f846016de0dd3620ee59d85d51d9eda',  # original
    'ba184aa0aa0fd5cdb8a3857bf08476d5dd82fa1d91bf96896eb8b93f6401158c',  # production bootstrap fix
}
WRITES = b'[Service]\nReadWritePaths=-/var/cache/pdd-release-app -/var/cache/pdd-release-pages\n'


def payload():
    if sys.argv[0].endswith('.pyz'):
        with zipfile.ZipFile(sys.argv[0]) as bundle:
            return {name: bundle.read(name) for name in ('watch.py', 'source.py', *WATCH)}
    here = Path(__file__).resolve().parent
    return {name: (here / name).read_bytes() for name in ('watch.py', *WATCH)} | {
        'source.py': (here.parent / 'auto/source.py').read_bytes()
    }


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def safe_dir(folder):
    meta = folder.lstat()
    require(folder.resolve() == folder and stat.S_ISDIR(meta.st_mode) and
            meta.st_uid == os.geteuid() and not meta.st_mode & 0o022, f'请核对目录 {folder}')


def read(file):
    safe_dir(file.parent)
    meta = file.lstat()
    require(stat.S_ISREG(meta.st_mode) and meta.st_uid == os.geteuid() and meta.st_nlink == 1
            and not meta.st_mode & 0o022 and meta.st_size < 262144, f'文件不符合安装条件 {file}')
    return file.read_bytes()


def write(file, data):
    safe_dir(file.parent)
    with tempfile.NamedTemporaryFile(dir=file.parent, delete=False) as tmp:
        try:
            tmp.write(data)
            tmp.flush()
            os.fchmod(tmp.fileno(), 0o644)
            os.fsync(tmp.fileno())
            tmp.close()
            os.replace(tmp.name, file)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def system(*args):
    subprocess.run(['/usr/bin/systemctl', *args], check=True, timeout=60)


def wait_idle():
    limit = time.monotonic() + 2100
    while time.monotonic() < limit:
        status = subprocess.check_output(['/usr/bin/systemctl', 'show', '-p', 'ActiveState',
                                          '--value', PUBLISHER], text=True, timeout=10).strip()
        if status in ('inactive', 'failed'):
            return
        require(status in ('activating', 'active', 'deactivating', 'reloading'), '无法确定发布任务状态')
        time.sleep(3)
    raise RuntimeError('现有发布仍在执行，请稍后重试')


def cache_dir(key, user):
    account = pwd.getpwnam(user)
    require(account.pw_uid and account.pw_gid, '缓存必须由非特权用户持有')
    safe_dir(CACHE)
    path = CACHE / ('pdd-release-' + key)
    if not os.path.lexists(path):
        path.mkdir(mode=0o700)
        os.chown(path, account.pw_uid, account.pw_gid, follow_symlinks=False)
    meta = path.lstat()
    require(stat.S_ISDIR(meta.st_mode) and stat.S_IMODE(meta.st_mode) == 0o700 and
            (meta.st_uid, meta.st_gid) == (account.pw_uid, account.pw_gid), f'缓存目录权限异常 {path}')
    return account


def plan(files):
    for name in ('watch.py', 'source.py'):
        compile(files[name], name, 'exec')
    targets = {PROGRAM / 'watch.py': files['watch.py'], DROP / '65-fast-cache.conf': WRITES}
    targets.update({UNITS / name: files[name] for name in WATCH})
    for path, expected in targets.items():
        if os.path.lexists(path):
            require(read(path) == expected, f'保留现有同名文件，请人工核对 {path}')
    backup = CONTROL / 'before-fast-release'
    backup.mkdir(mode=0o700, exist_ok=True)
    safe_dir(backup)
    old, new = {}, {}
    # A fresh installation already has the reviewed payload. Existing hosts
    # can also upgrade the prior accelerated downloader without losing originals.
    known = KNOWN | {hashlib.sha256(files['source.py']).hexdigest()}
    for key, (path, user) in SOURCES.items():
        current = read(path)
        saved = backup / (key + '-source.py')
        if not os.path.lexists(saved):
            require(hashlib.sha256(current).hexdigest() in known, f'发布器含有未知本机修改 {path}')
            write(saved, current)
        original = read(saved)
        require(hashlib.sha256(original).hexdigest() in known
                and (current in (original, files['source.py']) or
                     hashlib.sha256(current).hexdigest() in (FAST_4986FA6, FAST_REGISTERED)),
                f'发布器或备份与已知版本不一致 {path}')
        old[path], new[path] = original, files['source.py']
    return targets, old, new


def restore(targets, old):
    if any(os.path.lexists(UNITS / name) for name in WATCH):
        for name in WATCH:
            if os.path.lexists(UNITS / name):
                system('disable', '--now', name)
    for path, data in old.items():
        write(path, data)
    for path, expected in targets.items():
        if os.path.lexists(path):
            require(read(path) == expected, f'有本机修改，停止移除 {path}')
            path.unlink()
    system('daemon-reload')


def configure(files, detach):
    targets, old, new = plan(files)
    if detach:
        restore(targets, old)
        print('已恢复原发布器，保留原定时器和缓存目录。')
        return
    for key, (_, user) in SOURCES.items():
        cache_dir(key, user)
    try:
        for path, data in (targets | new).items():
            write(path, data)
            require(read(path) == data, f'安装文件校验失败 {path}')
        system('daemon-reload')
        # Both units are WantedBy the existing timer; it is started in the finally block.
        system('enable', *WATCH)
    except BaseException:
        restore(targets, old)
        raise


# Invoked only under the existing, separate non-root accounts. Populate the Git
# object caches, without extracting or executing anything from the network.
WARM = """
from pathlib import Path
import sys, tempfile
sys.path.insert(0, sys.argv[1])
import source
with tempfile.TemporaryDirectory() as directory:
    source._download(Path(directory), source.latest(), None)
if not (source._cache_path() / source.CACHE_FILE).is_file():
    sys.exit(1)
"""


def warm():
    for key, (path, user) in SOURCES.items():
        account = cache_dir(key, user)
        try:
            subprocess.run(['/usr/bin/python3', '-I', '-B', '-c', WARM, str(path.parent)],
                           user=account.pw_uid, group=account.pw_gid, extra_groups=[], cwd='/',
                           env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}, check=True,
                           stderr=subprocess.DEVNULL, timeout=265)
            print('已预热 Git 缓存', key, flush=True)
        except (OSError, subprocess.SubprocessError):
            print('缓存预热未完成，下次发布自动重新下载', key, flush=True)


def check_running():
    for unit in (TIMER, *WATCH):
        system('is-active', '--quiet', unit)


def main(files, detach=False, *, keep_cache=False):
    require(os.geteuid() == 0 and sys.version_info >= (3, 10), '需使用 sudo 和系统 Python 3.10 以上版本')
    os.umask(0o077)
    os.chdir('/')
    os.environ['PATH'] = '/usr/sbin:/usr/bin:/sbin:/bin'
    for folder in (CONTROL, UNITS, DROP):
        safe_dir(folder)
    hook = DROP / '50-auth-pages.conf'
    if not detach or os.path.lexists(hook):
        require(b'/usr/local/lib/pdd-pages-release/release.py sync' in read(hook),
                '需先接入原工作台和认证页面发布器')
    if not os.path.lexists(PROGRAM):
        PROGRAM.mkdir(mode=0o755)
        PROGRAM.chmod(0o755)
    safe_dir(PROGRAM)
    require(stat.S_IMODE(PROGRAM.stat().st_mode) == 0o755, f'请核对目录权限 {PROGRAM}')
    with (CONTROL / 'fast-install.lock').open('a') as install_lock:
        fcntl.flock(install_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        system('is-active', '--quiet', TIMER)
        # Do not interrupt a running publish or touch the dashboard/business timers.
        system('stop', TIMER)
        try:
            print('等待正在执行的发布完成。', flush=True)
            wait_idle()
            with (CONTROL / 'lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                require(not os.path.lexists(CONTROL / 'interrupted.json'), '先完成上次发布恢复')
                configure(files, detach)
        finally:
            system('start', TIMER)
        system('is-active', '--quiet', TIMER)
        if not detach:
            try:
                system('start', *WATCH)
                check_running()
            except BaseException:
                print('快速通知未启动，正在恢复原发布器。', flush=True)
                system('stop', TIMER)
                try:
                    wait_idle()
                    with (CONTROL / 'lock').open('a') as lock:
                        fcntl.flock(lock, fcntl.LOCK_EX)
                        configure(files, True)
                finally:
                    system('start', TIMER)
                raise
            if not keep_cache:
                print('快速通知已启用。正在为两套发布账号预热，首次下载可能需要数分钟。', flush=True)
                warm()
            check_running()
            print('快速通知与原发布定时器均已启动。业务保持运行。')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--detach', action='store_true', help='移除快速通知，恢复原版文件')
    mode.add_argument('--keep-cache', action='store_true', help='保留已验证的对象缓存，不再主动下载')
    args = parser.parse_args()
    try:
        main(payload(), args.detach, keep_cache=args.keep_cache)
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f'请核对安装结果和 pdd-release.timer 状态。{exc}')
