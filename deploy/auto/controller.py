"""Systemd entry point. Only this fixed, locally installed controller runs as root."""

import fcntl
import json
import os
import pwd
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path('/var/lib/pdd-release-control')
JOURNAL = ROOT / 'interrupted.json'
HERE = Path(__file__).resolve().parent
GATE = HERE / 'maintenance.lock'
DESKTOP = 'pdd-dashboard.service'
WEB = 'pdd-native-web.service'
JOBS = tuple(f'pdd-operations-{name}.service' for name in ('daily', 'repair', 'review', 'backup'))
TIMERS = tuple(name.replace('.service', '.timer') for name in JOBS)
PHASES = {'pausing', 'stopping', 'writing', 'restored', 'healthy'}


def worker(action):
    # Never start Git, the application interpreter or code from the server as root.
    if action not in ('stage', 'check', 'backup', 'apply', 'rollback', 'health'):
        raise ValueError('未知发布步骤')
    user = pwd.getpwnam('pdd-dashboard')
    if not user.pw_uid or not user.pw_gid:
        raise RuntimeError('需要非特权的 pdd-dashboard 系统账号')
    result = subprocess.run(
        ['/usr/bin/python3', '-I', '-B', HERE / 'worker.py', action],
        check=False,
        user=user.pw_uid,
        group=user.pw_gid,
        extra_groups=[],
        cwd='/',
        env={'HOME': '/var/lib/pdd-dashboard', 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'},
    )
    if action == 'stage' and result.returncode == 10:
        return False
    result.check_returncode()
    return True


def service(action, *names):
    if not names:
        return
    if not set(names) <= {WEB, DESKTOP, *TIMERS} or action not in ('stop', 'start'):
        raise ValueError('未授权的服务操作')
    subprocess.run(['/usr/bin/systemctl', action, *names], check=True, timeout=150)


def state(unit):
    if unit not in (WEB, DESKTOP, *JOBS, *TIMERS):
        raise ValueError('未知服务')
    result = subprocess.run(
        ['/usr/bin/systemctl', 'show', '--property=ActiveState', '--value', unit],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    value = result.stdout.strip()
    if not value:
        raise RuntimeError('无法确定 systemd 单元状态')
    return value


def idle():
    return all(state(unit) in ('inactive', 'failed') for unit in JOBS)


def remember(phase, timers):
    tmp = JOURNAL.with_suffix('.tmp')
    with tmp.open('w') as out:
        json.dump(dict(phase=phase, timers=timers), out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, JOURNAL)
    fd = os.open(ROOT, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def stop():
    service('stop', WEB)
    service('stop', DESKTOP)


def start():
    service('start', DESKTOP)
    service('start', WEB)


def restore(*, offline=False):
    """Resume only timers that were active. Never restore business databases."""
    if not JOURNAL.exists():
        return
    record = json.loads(JOURNAL.read_bytes())
    if not isinstance(record, dict) or set(record) != {'phase', 'timers'}:
        raise RuntimeError('恢复记录字段不符')
    phase, timers = record['phase'], record['timers']
    if (
        not isinstance(phase, str)
        or phase not in PHASES
        or not isinstance(timers, list)
        or any(timer not in TIMERS for timer in timers)
        or len(timers) != len(set(timers))
    ):
        raise RuntimeError('恢复记录异常，需人工复核')
    if phase == 'writing':
        if not offline:
            stop()
        worker('rollback')
        remember('restored', timers)
        phase = 'restored'
    if offline:
        # The boot prerequisite cannot start any of the units that depend on it.
        # Keep the journal for the subsequent online health and timer recovery.
        return
    if phase in ('stopping', 'restored'):
        start()
        worker('health')
    service('start', *timers)
    JOURNAL.unlink()


def deploy():
    if not worker('stage'):
        return
    if not idle() or any(state(unit) != 'active' for unit in (WEB, DESKTOP)):
        print('业务服务忙或原服务未就绪，延至下次检查')
        return
    worker('health')
    timers = [timer for timer in TIMERS if state(timer) == 'active']
    remember('pausing', timers)
    try:
        service('stop', *timers)
        if not idle():
            print('定时任务已经启动，延至下次检查')
            return
        # Stable, root-owned inode shared with all dashboard write admissions.
        # Release only after both services stop so the snapshot can take shop locks.
        with os.fdopen(os.open(GATE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as gate:
            meta = os.fstat(gate.fileno())
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid()
                    or meta.st_nlink != 1 or stat.S_IMODE(meta.st_mode) != 0o644):
                raise RuntimeError('维护锁属性异常')
            try:
                fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print('业务正在写入，延至下次检查')
                return
            worker('check')
            remember('stopping', timers)
            stop()
        worker('backup')
        remember('writing', timers)
        worker('apply')
        start()
        worker('health')
        remember('healthy', timers)
        print('应用部署和本机健康检查成功')
    finally:
        restore()


def main(action):
    if action not in ('deploy', 'recover', 'boot'):
        raise ValueError('未知操作')
    os.umask(0o077)
    with (ROOT / 'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if JOURNAL.exists():
            restore(offline=action == 'boot')
        elif action == 'deploy':
            deploy()


if __name__ == '__main__':
    try:
        main(sys.argv[1])
    except Exception as exc:
        sys.exit(f'发布检查中止，请查看前序日志和恢复状态。{type(exc).__name__}')
