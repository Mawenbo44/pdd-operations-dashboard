"""Unprivileged, single-action helper for the locally installed page controller."""

import base64
import importlib.util
import json
import os
import pwd
import re
import stat
import sys
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path

CURRENT = Path('/var/lib/pdd-dashboard/release-state/current.json')
MAX_STATE = 512 * 1024  # The worker records up to 1024 paths and their SHA-256 digests.
NAMES = ('login.html', 'team.html')
NO_CHANGE = 10


def _module(name):
    if __package__:
        return importlib.import_module('..auto.source' if name == 'source' else '.' + name, __package__)
    # python3 -I excludes the script directory. Only load fixed siblings from the installation.
    path = Path(__file__).resolve().with_name(name + '.py')
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sha(value):
    if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{40}', value) or value == '0' * 40:
        raise ValueError
    return value


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _revision():
    # Pin each directory as we walk it. O_NONBLOCK prevents a FIFO from hanging this reader.
    with ExitStack() as stack:
        directory = None
        for part in CURRENT.parent.parts:
            directory = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_PATH, dir_fd=directory)
            stack.callback(os.close, directory)
        fd = os.open(CURRENT.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY,
                     dir_fd=directory)
        stack.callback(os.close, fd)
        file = os.fstat(fd)
        if not stat.S_ISREG(file.st_mode) or file.st_nlink != 1 or not 0 < file.st_size <= MAX_STATE:
            raise ValueError
        data = os.read(fd, MAX_STATE + 1)
        if len(data) != file.st_size:
            raise ValueError
    return _sha(json.loads(data.decode('utf-8'), object_pairs_hook=_unique)['sha'])


def _run(args):
    action, *params = args
    if len(params) != {'revision': 0, 'fetch': 2, 'confirm': 1, 'health': 0}[action]:
        raise ValueError
    account = 'pdd-dashboard' if action == 'revision' else 'pdd-pages'
    uid = pwd.getpwnam(account).pw_uid
    if not uid or os.getresuid() != (uid, uid, uid):
        raise PermissionError

    if action == 'revision':
        try:
            return _revision() + '\n'
        except FileNotFoundError:
            return None
    if action == 'health':
        health = _module('health')
        body = sys.stdin.buffer.read(health.MAX_BYTES + 1)
        if not 0 < len(body) <= health.MAX_BYTES:
            raise ValueError
        health.check(body)
        return ''

    sha = _sha(params[0])
    source = _module('source')
    if action == 'confirm':
        if source.latest() != sha or source.verified(sha) is not True:
            raise ValueError
        return ''

    previous = None if params[1] == '-' else _sha(params[1])
    fetch = _module('fetch')
    try:
        files = fetch.fetch(sha, previous, source)
    except fetch.NotCurrent:
        return None
    if set(files) != set(NAMES):
        raise ValueError
    payload = {}
    for name in NAMES:
        body = files[name]
        if not isinstance(body, bytes) or not 0 < len(body) <= fetch.MAX_BYTES:
            raise ValueError
        payload[name] = base64.b64encode(body).decode('ascii')
    return json.dumps(payload, separators=(',', ':'))


def main(args):
    try:
        # stdout belongs exclusively to the controller protocol. Do not relay helper logs.
        with redirect_stdout(None), redirect_stderr(None):
            result = _run(args)
        if result is None:
            return NO_CHANGE
        sys.stdout.write(result)
        return 0
    except Exception:
        print('页面发布客户端检查失败', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
