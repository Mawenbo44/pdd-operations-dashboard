"""An unprivileged hint to the existing publisher. Never authorize a release here."""

import os
import re
import signal
import subprocess
import time
from collections import deque
from contextlib import suppress
from pathlib import Path

REMOTE = 'https://github.com/Mawenbo44/pdd-operations-dashboard.git'
NOTIFY = Path('/run/pdd-release-watch/notify')
POLL = 12
GRACE = 5
RETRY = 12
MAX_CHANGES = 4


def main_ref():
    # Git's read-only ref advertisement does not use the anonymous REST quota.
    # No checkout, repository config, credentials or remote-supplied arguments.
    command = [
        '/usr/bin/git', '-c', 'protocol.version=0', '-c', 'http.followRedirects=false',
        '-c', 'credential.helper=', '-c', 'core.hooksPath=/dev/null',
        'ls-remote', '--exit-code', '--refs', REMOTE, 'refs/heads/main',
    ]
    transport = {'http_proxy', 'https_proxy', 'no_proxy', 'ssl_cert_file', 'ssl_cert_dir',
                 'git_ssl_cainfo', 'curl_ca_bundle'}
    env = {k: v for k, v in os.environ.items() if k.lower() in transport}
    env.update(PATH='/usr/bin:/bin', HOME='/nonexistent', GIT_CONFIG_NOSYSTEM='1',
               GIT_CONFIG_GLOBAL='/dev/null', GIT_TERMINAL_PROMPT='0', GIT_ALLOW_PROTOCOL='https')
    with subprocess.Popen(command, cwd='/', env=env, start_new_session=True,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            data, _ = proc.communicate(timeout=6)
        except subprocess.TimeoutExpired:
            # Also stop the HTTPS helper during a DNS or connection stall.
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            raise
    match = re.fullmatch(rb'([0-9a-f]{40})\trefs/heads/main\n', data)
    if proc.returncode or not match or match[1] == b'0' * 40:
        raise ValueError('main 引用不可用')
    return match[1]


def notify():
    # PathChanged watches close-after-write. No SHA, URL or commands cross the boundary.
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(NOTIFY, flags, 0o600), 'wb') as out:
        out.write(b'1\n')


def watch():
    head = due = None
    next_poll = failures = 0
    reminder = False
    changes = deque()
    while True:
        now = time.monotonic()
        if now >= next_poll:
            try:
                new = main_ref()
            except (OSError, ValueError, subprocess.TimeoutExpired):
                if not failures:
                    print('暂时无法读取主线，延后查询。原发布定时器继续运行。', flush=True)
                failures = min(failures + 1, 4)
            else:
                if failures:
                    print('已恢复读取主线。', flush=True)
                failures = 0
                if head is not None and head != new:
                    # A newer observation replaces any pending reminder.
                    due, reminder = time.monotonic() + GRACE, False
                head = new
            next_poll = now + min(POLL * 2**failures, 180)

        now = time.monotonic()
        if due is not None and now >= due:
            while changes and changes[0] <= now - 3600:
                changes.popleft()
            if not reminder and len(changes) >= MAX_CHANGES:
                # Leave room for normal three-minute checks and final verification.
                print(f'最近一小时已提醒 {MAX_CHANGES} 个版本，交由原发布定时器继续检查。', flush=True)
                due = None
            else:
                notify()
                if reminder:
                    print('已发出补充通知。', flush=True)
                    due = None
                else:
                    print('主线已变化，已通知原发布器检查。', flush=True)
                    changes.append(now)
                    due, reminder = now + RETRY, True
        wake = next_poll if due is None else min(due, next_poll)
        time.sleep(max(0, wake - time.monotonic()))


if __name__ == '__main__':
    if os.geteuid() == 0:
        raise SystemExit('主线监听需要非特权用户')
    watch()
