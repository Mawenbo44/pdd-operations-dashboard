"""One-time installation on the existing Ubuntu host, from a reviewed revision."""

import fcntl
import hashlib
import json
import os
import pwd
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if __package__:
    from . import release as r
else:
    sys.path.insert(0, str(HERE))
    import release as r

PROGRAM = r.PROGRAM
SOURCE = Path('/usr/local/lib/pdd-release/source.py')
DROP = Path('/etc/systemd/system/pdd-release.service.d')
HOOK = '50-auth-pages.conf'
SCRIPTS = ('release.py', 'install.py', 'fetch.py', 'health.py', 'client.py')
# Old production templates or the previously distributed d4becb3 templates.
KNOWN = {
    'login.html': {
        'd591de629037bff9d9a71e4a1ccf9312797a646f22400d1cf17fef7a844a309a',
        '13b4fe42b281057375024bb539b4b68791fc1b9d0cc97deb726cc4f993d9743e',
    },
    'team.html': {
        '2dd1a2a50038f4b3e7f8f6be668e896e3a69eb8661ca3cbadcd233c4093a2829',
        '00a35c0af8e47bccc99d5982415f316e84288fd4962b5cffb2906edf89649d28',
    },
}


def ensure(folder, mode=0o755):
    if not folder.exists():
        folder.mkdir(mode=mode)
        folder.chmod(mode)
    r.directory(folder)
    r.require(folder.stat().st_mode & 0o7777 == mode, f'请核对目录访问权限 {folder}')


def provision():
    try:
        user = pwd.getpwnam('pdd-pages')
    except KeyError:
        subprocess.run(['/usr/sbin/useradd', '--system', '--user-group', '--no-create-home',
                        '--home-dir', '/nonexistent', '--shell', '/usr/sbin/nologin', 'pdd-pages'], check=True)
        user = pwd.getpwnam('pdd-pages')
    app = pwd.getpwnam('pdd-dashboard')
    r.require(user.pw_uid not in (0, app.pw_uid) and user.pw_gid not in (0, app.pw_gid)
              and user.pw_shell == '/usr/sbin/nologin' and user.pw_dir == '/nonexistent'
              and set(os.getgrouplist(user.pw_name, user.pw_gid)) == {user.pw_gid}, '页面下载账号异常')


def prepare():
    """Bootstrap both links to byte-identical originals. Safe to resume after power loss."""
    r.directory(r.LOGIN)
    ensure(r.ROOT)
    for slot in r.SLOTS:
        ensure(r.ROOT / slot)
    backup = r.ROOT / 'original'
    ensure(backup, 0o700)
    if not (r.ROOT / 'state.json').exists():
        live = {name: r.read(r.LOGIN / name) for name in r.NAMES}
        for name, data in live.items():
            canonical = data.removeprefix(b'\xef\xbb\xbf').replace(b'\r\n', b'\n')
            r.require(hashlib.sha256(canonical).hexdigest() in KNOWN[name],
                      f'{name} 不是已知版本，保留本机改动')
        for name, data in live.items():
            if not (backup / name).exists():
                r.write(backup / name, data)
            r.require(r.read(backup / name) == data, '备份与原页面不符')
            r.write(r.ROOT / 'blue' / name, data, 0o644)
        r.require(r.contents('blue') == live, '页面准备失败')
        r.link(r.ROOT / 'current', 'blue')
        r.save(dict(active='blue', files=r.hashes(live), sha=None, pending=None, failed=None))
    for name in r.NAMES:
        path, target = r.LOGIN / name, r.ROOT / 'current' / name
        if path.is_symlink():
            r.require(path.readlink() == target, '检测到未知页面入口')
        else:
            slot = str((r.ROOT / 'current').readlink())
            r.require(r.read(path) == r.contents(slot)[name], '检测到页面内容变化')
            r.link(path, target)
    return r.recover()


def system(*args):
    subprocess.run(['/usr/bin/systemctl', *args], check=True)


def install():
    r.directory(SOURCE.parent)
    r.directory(r.LOGIN)
    ensure(PROGRAM)
    if DROP.exists():
        r.directory(DROP)
    else:
        ensure(DROP)
    hook = DROP / HOOK
    config = (HERE / 'pages.conf').read_bytes()
    if hook.exists():
        r.require(r.read(hook) == config, '本机已有其他同名发布配置')
    scripts = {name: (HERE / name).read_bytes() for name in SCRIPTS}
    # Install the matching parser even when upgrading a host with the original publisher.
    scripts['auth_form.py'] = (HERE.parent/'auto/auth_form.py').read_bytes()
    # Reuse the administrator-installed GitHub client, including any local timeout fix.
    scripts['source.py'] = r.read(SOURCE)
    for name, data in scripts.items():
        compile(data, name, 'exec')
    provision()
    for name, data in scripts.items():
        r.write(PROGRAM / name, data, 0o644)
    r.write(PROGRAM / 'pages.conf', config, 0o644)
    prepare()
    r.write(hook, config, 0o644)
    system('daemon-reload')
    print('已接入现有自动发布定时器，原件备份目录', r.ROOT / 'original', flush=True)


def detach():
    # Leave the last verified pair in use. Keep all backups and the existing main timer.
    hook = DROP / HOOK
    r.directory(DROP)
    r.require(r.read(hook) == (HERE / 'pages.conf').read_bytes(), '本机扩展配置不符')
    pages = r.contents(prepare()['active'])
    for name, data in pages.items():
        r.write(r.LOGIN / name, data, 0o644)
    hook.unlink()
    r.flush(DROP)
    system('daemon-reload')
    print('已解除页面扩展并保留当前页面，工作台定时器未修改')


def report():
    state = json.loads(r.read(r.ROOT / 'state.json'))
    if state['failed'] or state['pending']:
        raise r.Refused('认证页面需要恢复或已经回退，请检查发布日志')
    if state['sha'] and state['sha'] == r.revision():
        print('登录、注册和团队页已与工作台登记版本一致', state['sha'])
    else:
        print('页面自动更新已接入，尚未同步到工作台版本。定时器会继续检查。')


def main(args):
    r.require(os.geteuid() == 0 and sys.version_info >= (3, 10), '需要 sudo 和 Python 3.10 以上版本')
    r.require(args in ([], ['--detach']), '仅支持安装或 --detach')
    os.umask(0o077)
    os.environ['PATH'] = '/usr/sbin:/usr/bin:/sbin:/bin'
    os.chdir('/')
    r.directory(r.CONTROL)
    if not args:
        for unit in ('pdd-release.timer', 'pdd-web-login.service', 'nginx.service'):
            system('is-active', '--quiet', unit)
    with (r.CONTROL / 'lock').open('a') as lock:
        print('正在等待现有发布任务释放锁', flush=True)
        fcntl.flock(lock, fcntl.LOCK_EX)
        r.require(not (r.CONTROL / 'interrupted.json').exists(), '先等待工作台恢复')
        if args:
            return detach()
        install()
    # No timer restart, login restart, or direct change to the registered dashboard SHA.
    try:
        system('start', 'pdd-release.service')
    finally:
        subprocess.run(['/usr/bin/journalctl', '-q', '--no-pager', '-u', 'pdd-release.service', '-n', '12'])
    system('is-active', 'pdd-release.timer')
    system('list-timers', '--no-pager', 'pdd-release.timer')
    report()


if __name__ == '__main__':
    try:
        main(sys.argv[1:])
    except r.Refused as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit(f'请查看安装输出和 pdd-release.service 日志，错误类型 {type(exc).__name__}')
