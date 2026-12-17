"""Run every network, checkout and application operation as pdd-dashboard."""

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if __package__:
    from . import source
else:
    sys.path.insert(0, str(HERE))
    import source

HOME = Path('/var/lib/pdd-dashboard')
APP = HOME / 'pdd-dashboard'
STATE = HOME / 'release-state'
BASE = '483392d15d865a7dbe954a63e9cd29bd34b741ef'
REQUIRED = {
    'work/native_web.py',
    'work/serve_dashboard.py',
    'work/desk.js',
    'work/desk.html',
    'work/shop_backup.py',
    'outputs/pdd-local.py',
}
NO_CHANGE = 10
RETRY_DELAYS = (15 * 60, 60 * 60)


class Refused(Exception):
    pass


def write(path, body, mode=0o600):
    """Atomically replace a regular file in its existing filesystem."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(body)
            tmp.flush()
            os.fchmod(tmp.fileno(), mode)
            os.fsync(tmp.fileno())
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save(path, value):
    write(path, json.dumps(value, sort_keys=True).encode())


def read(path):
    return json.loads(path.read_bytes())


def checked(root, name):
    if root.is_symlink() or not source.allowed(name):
        raise Refused('更新清单包含非程序路径')
    item = root
    for part in Path(name).parts:
        item = item / part
        if item.is_symlink():
            raise Refused('程序路径包含符号链接')
    if item.exists() and not item.is_file():
        raise Refused('程序目标不是普通文件')
    return item


def digest(file):
    return hashlib.sha256(file.read_bytes()).hexdigest() if file.exists() else None


def inventory(root, names):
    return {name: digest(checked(root, name)) for name in sorted(names)}


def initial():
    # Accept an old release with no Git metadata. Only known sources may be replaced.
    with tempfile.TemporaryDirectory(dir=STATE) as folder:
        dest = Path(folder) / 'base'
        return dict(sha=BASE, files=inventory(dest, source.fetch(BASE, dest)))


def guard(current, new, first):
    old = current['files']
    paths = set(old) | set(new)
    live = inventory(APP, paths)
    for name in paths:
        if live[name] == old.get(name):
            continue
        if first and (live[name] is None or live[name] == new.get(name)):
            continue
        raise Refused(f'服务器程序和已知版本不一致，请人工核实 {name}')
    for name, before in live.items():
        if before == new.get(name):
            continue
        parent = checked(APP, name).parent
        while not parent.exists():
            parent = parent.parent
        if not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
            raise Refused(f'程序目录无法写入，请检查 {name} 的上级目录权限')
    return live


def run_check(action):
    subprocess.run(
        [APP / '.runtime/bin/python', '-I', '-B', HERE / 'preflight.py', APP, action, STATE / 'candidate'],
        check=True,
        timeout=600,
    )


def paused(sha):
    path = STATE / 'predeploy-failure.json'
    if not path.exists():
        return False
    entry = read(path)
    if entry['sha'] != sha:
        return False
    retry = entry['retry_at']
    if retry is not None and time.time() >= retry:
        return False
    print('停机前保护已生效，暂不重试', sha, entry['phase'], entry['attempt'],
          retry or '请人工核实后解除')
    return True


def arm(sha):
    # Reserve the failure record *before* stopping services. Even if the disk
    # subsequently fills or the worker dies, repeated hints cannot stop them again.
    path = STATE / 'predeploy-failure.json'
    last = read(path) if path.exists() else None
    attempt = last['attempt'] + 1 if last and last['sha'] == sha else 1
    entry = dict(sha=sha, phase='stopping', attempt=attempt, retry_at=None)
    save(path, entry)
    return entry


def stage():
    current_file = STATE / 'current.json'
    first = not current_file.exists()
    current = None if first else read(current_file)
    sha = source.latest()
    if not re.fullmatch('[0-9a-f]{40}', sha):
        raise Refused('main 版本无效')
    if current and sha == current['sha']:
        return NO_CHANGE
    if (STATE / 'failed.json').exists() and read(STATE / 'failed.json') == sha:
        print('该版本已回退，等待新提交或人工复查', sha)
        return NO_CHANGE
    if paused(sha):
        return NO_CHANGE
    if not source.verified(sha):
        print('等待 main 的发布检查通过', sha)
        return NO_CHANGE
    print('核对服务器程序和已通过检查的候选版本', sha, flush=True)
    if first:
        current = initial()
    dest = STATE / 'candidate'
    if dest.exists():
        shutil.rmtree(dest)
    names = source.fetch(sha, dest, previous=current['sha'])
    if not REQUIRED.issubset(names):
        raise Refused('候选程序不完整')
    files = inventory(dest, names)
    if None in files.values():
        raise Refused('候选文件缺失')
    live = guard(current, files, first)
    revision = dict(sha=sha, files=files)
    # Compile and import with the actual app interpreter, before any interruption.
    subprocess.run(
        [
            APP / '.runtime/bin/python',
            '-I',
            '-B',
            '-c',
            """import sys
from pathlib import Path
root = Path(sys.argv[1])
for path in root.rglob('*.py'):
    compile(path.read_bytes(), str(path), 'exec')
sys.path.insert(0, str(root/'work'))
import native_web, serve_dashboard, playwright.sync_api
try: import xlrd
except ImportError:
    sys.path.append(str(Path(sys.argv[2])/'work'))
    from vendor import xlrd
""",
            dest,
            APP,
        ],
        check=True,
        timeout=50,
        cwd=dest,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if all(value == files.get(name) for name, value in live.items()):
        save(current_file, revision)
        print('应用代码未变化，记录通过检查的提交', sha)
        return NO_CHANGE
    save(STATE / 'plan.json', dict(old=live, current=None if first else current, new=revision))
    run_check('check')
    return 0


def snapshot():
    run_check('backup')
    plan = read(STATE / 'plan.json')
    old = plan['old']
    if inventory(APP, old) != old:
        raise Refused('检查后部署目录已变化')
    # Keep the last restore point until a new one is complete.
    previous = STATE / 'previous'
    with tempfile.TemporaryDirectory(dir=STATE) as temp:
        base = Path(temp) / 'source'
        base.mkdir()
        modes = {}
        for name, expected in old.items():
            if expected is not None:
                src = checked(APP, name)
                modes[name] = stat.S_IMODE(src.stat().st_mode) & 0o777
                write(base / name, src.read_bytes())
        if inventory(base, old) != old:
            raise Refused('源码备份校验失败')
        save(base / 'restore.json', dict(plan, modes=modes))
        if previous.exists():
            shutil.rmtree(previous)
        base.rename(previous)
    # Persist the restored tree's new name before the controller records 'writing'.
    fd = os.open(STATE, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def backup():
    sha = read(STATE / 'plan.json')['new']['sha']
    path = STATE / 'predeploy-failure.json'
    entry = read(path) if path.exists() else arm(sha)
    if entry['sha'] != sha:
        raise Refused('停机记录与候选版本不一致')
    phase = 'backup'
    try:
        snapshot()
        phase = 'confirm'
        if source.latest() != sha or not source.verified(sha):
            raise Refused('分支或验证状态已变化，取消本轮部署')
    except Exception as exc:
        retry = None
        if phase == 'confirm' and entry['attempt'] <= len(RETRY_DELAYS):
            retry = int(time.time()) + RETRY_DELAYS[entry['attempt'] - 1]
        save(path, dict(entry, phase=phase, reason=type(exc).__name__, retry_at=retry))
        print('旧程序将恢复，已记录停机后故障', sha, phase, retry or '暂停该版本')
        raise


def switch(undo=False):
    prev = STATE / 'previous'
    plan = read(prev / 'restore.json')
    old, new = plan['old'], plan['new']['files']
    sha = plan['new']['sha']
    src, target = (prev, old) if undo else (STATE / 'candidate', new)
    if set(new) - set(old) or inventory(src, target) != target:
        raise Refused('程序清单或备份校验失败')
    live = inventory(APP, old)
    for name, value in live.items():
        if value != old[name] and (not undo or value != new.get(name)):
            raise Refused('部署期间源文件发生意外变化，请检查')
    for name in sorted(old):
        path = checked(APP, name)
        if live[name] == target.get(name):
            continue
        if target.get(name) is None:
            path.unlink()
        else:
            mode = plan['modes'].get(name, 0o600)
            write(path, checked(src, name).read_bytes(), mode)
    if inventory(APP, old) != {name: target.get(name) for name in old}:
        raise Refused('部署目标复核失败')
    now = STATE / 'current.json'
    if undo:
        save(STATE / 'failed.json', sha)
        if plan['current'] is None:
            now.unlink(missing_ok=True)
        else:
            save(now, plan['current'])
        print('已恢复上次程序，暂停自动重试', sha)
    else:
        save(now, plan['new'])
        (STATE / 'predeploy-failure.json').unlink(missing_ok=True)
        print('已更新，等待健康检查', sha)


def main(action):
    if os.geteuid() == 0 or HOME.is_symlink() or APP.is_symlink() or STATE.is_symlink():
        raise Refused('请检查运行用户和目录归属')
    STATE.mkdir(mode=0o700, exist_ok=True)
    if action == 'stage':
        return stage()
    if action == 'check':
        run_check('check')
        arm(read(STATE / 'plan.json')['new']['sha'])
    elif action == 'backup':
        backup()
    elif action in ('apply', 'rollback'):
        switch(undo=action == 'rollback')
    elif action == 'health':
        subprocess.run([sys.executable, '-I', '-B', HERE / 'health.py', APP], check=True, timeout=100)
    else:
        raise Refused('未知步骤')
    return 0


if __name__ == '__main__':
    os.umask(0o077)
    try:
        sys.exit(main(sys.argv[1]))
    except (Refused, RuntimeError) as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit(f'部署步骤 {sys.argv[1]} 失败，错误类型 {type(exc).__name__}')
