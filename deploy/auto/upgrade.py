"""Offline upgrade/restore of trusted publisher files on hosts with the page extension.

Run only from the reviewed checkout, with the publisher timer paused. No Git, app
interpreter, business data, login programs, service start or service stop here.
"""
import argparse
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

HERE = Path(__file__).resolve().parent
if not __package__:
    sys.path.insert(0, str(HERE.parents[1]))
from deploy.fast import install as host
from deploy.pages_release import release as pages

APP = Path('/usr/local/lib/pdd-release')
AUTH = Path('/usr/local/lib/pdd-pages-release')
CONTROL = Path('/var/lib/pdd-release-control')
UNITS = Path('/etc/systemd/system')
STATE = Path('/var/lib/pdd-auth-pages/state.json')
BACKUP = 'before-guarded-release.json'
GUARDED = ('pdd-dashboard.service', 'pdd-native-web.service', 'pdd-web-login.service',
           'pdd-release.service', *(f'pdd-operations-{name}.{kind}'
           for name in ('daily', 'review', 'repair', 'backup') for kind in ('timer', 'service')))
BOOTSTRAP_WORKER = 'eac4dacfe70e7bf84ad1231300503755e8f08fb344feeeae88caa5cf5c07534a'
OLD_APP = {
    'controller.py': '52a5055c8ff1008ec68f59bb4b1055b8bf0fcd84537a4aa49c85933b7275510d',
    'worker.py': '4bf9313434b99a5ada726b80f92c47ef086f3ac73949866154b5c598d2a17e04',
    'preflight.py': '84a3ccfc01ece725101955eea86c6caf73fcb067a49f8b841555095dc42ef42c',
    'health.py': 'fa922def78ee138cb66c6bc838914df23df6c9d7aceea6f6ba28fbf7aebd5a3e',
}
OLD_AUTH = {
    'fetch.py': 'c8bf6a755d0c7635ffd023d4e028b9f7ac50db135e043a42dc3207a357526adc',
    'health.py': 'fa5b8b845e73ea785351a83afb787553e8a79e1315f7f118c7e8eaa9ec8da182',
    'install.py': '25115117262560ea3e7006eb14449886d108f6e77d8ae3ac89e95b9c4570b2b8',
    'release.py': '9880fd336017a27f369952d073db1c81f7b2719619152dba1819a33bec8c1d9c',
}


def payload():
    auth = HERE.parent/'pages_release'
    files = {APP/name: (HERE/name).read_bytes() for name in OLD_APP}
    files.update({AUTH/name: (auth/name).read_bytes() for name in OLD_AUTH})
    for folder in (APP, AUTH):
        for name in ('auth_form.py', 'source.py'):
            files[folder/name] = (HERE/name).read_bytes()
    files[APP/'restore_pages.py'] = files[AUTH/'release.py']
    files[APP/'maintenance.lock'] = b''
    unit = 'pdd-release-restore.service'
    files[UNITS/unit] = (HERE/unit).read_bytes()
    for name in GUARDED:
        files[UNITS/(name+'.d')/'45-pdd-release-restore.conf'] = (HERE/'restore.conf').read_bytes()
    for path, data in files.items():
        if path.suffix == '.py':
            compile(data, str(path), 'exec')
    return files


def current(path):
    if not os.path.lexists(path):
        return None
    data = host.read(path)
    host.require(stat.S_IMODE(path.stat().st_mode) == 0o644, f'请核对原件权限 {path}')
    return data


def validate_originals(originals):
    expected = {APP/name: {sha} for name, sha in OLD_APP.items()}
    expected.update({AUTH/name: {sha} for name, sha in OLD_AUTH.items()})
    expected[APP/'worker.py'].add(BOOTSTRAP_WORKER)
    # The optional fast installer can already have installed this exact downloader.
    downloaders = host.KNOWN | {hashlib.sha256((HERE/'source.py').read_bytes()).hexdigest()}
    for folder in (APP, AUTH):
        expected[folder/'source.py'] = downloaders
    for path, data in originals.items():
        if path in expected:
            host.require(data is not None and hashlib.sha256(data).hexdigest() in expected[path],
                         f'原件缺失或含未知改动，请先审阅 {path}')
        else:
            host.require(data is None, f'保留同名文件，请先核对 {path}')


def replace(files):
    for path, data in files.items():
        if current(path) == data:
            continue
        if data is None:
            path.unlink()
            pages.flush(path.parent)
        else:
            pages.write(path, data, 0o644)
        host.require(current(path) == data, f'落盘校验失败 {path}')
    host.system('daemon-reload')


def upgrade(restore=False):
    new = payload()
    for folder in (CONTROL, APP, AUTH, UNITS):
        host.safe_dir(folder)
    for name in ('pdd-release.service', 'pdd-release.timer'):
        host.require(host.read(UNITS/name) == (HERE/name).read_bytes(), f'请核对现有服务 {name}')
    auth = HERE.parent/'pages_release'
    host.require(host.read(UNITS/'pdd-release.service.d/50-auth-pages.conf') == (auth/'pages.conf').read_bytes()
                 and host.read(AUTH/'client.py') == (auth/'client.py').read_bytes(), '请核对认证发布器')
    host.require(not os.path.lexists(CONTROL/'interrupted.json') and
                 json.loads(host.read(STATE))['pending'] is None, '先恢复未完成的发布')
    for path in new:
        if os.path.lexists(path.parent):
            host.safe_dir(path.parent)
    before = {path: current(path) for path in new}
    backup = CONTROL/BACKUP
    if os.path.lexists(backup):
        raw = json.loads(host.read(backup))
        host.require(set(raw) == {str(p) for p in new}, '控制器备份清单异常')
        old = {p: base64.b64decode(raw[str(p)], validate=True) if raw[str(p)] is not None else None
               for p in new}
        validate_originals(old)
        for path, data in before.items():
            host.require(data in (new[path], old[path]), f'检测到本机修改 {path}')
    else:
        host.require(not restore, '未找到升级前原件')
        validate_originals(before)
        old = before
        raw = {str(p): base64.b64encode(data).decode() if data is not None else None
               for p, data in old.items()}
        encoded = json.dumps(raw, sort_keys=True).encode()
        pages.write(backup, encoded)
        host.require(host.read(backup) == encoded, '原件备份校验失败')
    for path in new:
        if not path.parent.exists():
            path.parent.mkdir(mode=0o755)
            path.parent.chmod(0o755)
        host.safe_dir(path.parent)
    try:
        replace(old if restore else new)
    except BaseException:
        replace(before)
        raise


def main(restore):
    host.require(os.geteuid() == 0 and sys.version_info >= (3, 10), '需使用 sudo 和系统 Python 3.10 以上版本')
    os.umask(0o077)
    os.chdir('/')
    host.safe_dir(CONTROL)
    with (CONTROL/'fast-install.lock').open('a') as install_lock, (CONTROL/'lock').open('a') as lock:
        for handle in (install_lock, lock):
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for unit in (host.TIMER, host.PUBLISHER, *host.WATCH):
            if unit in host.WATCH and not os.path.lexists(UNITS/unit):
                continue  # A host with only the original pages extension has no watch units.
            value = subprocess.check_output(['/usr/bin/systemctl', 'show', '-p', 'ActiveState', '--value', unit],
                                            text=True, timeout=10).strip()
            host.require(value in ('inactive', 'failed'), f'请暂停发布定时器并等待现有发布结束 {unit}')
        upgrade(restore)
    print('已恢复原件。' if restore else '受信发布器已更新。', '核对结果后请恢复 pdd-release.timer。')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--restore', action='store_true')
    args = parser.parse_args()
    try:
        main(args.restore)
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f'请检查受信程序与备份，定时器状态未改动。{exc}')
