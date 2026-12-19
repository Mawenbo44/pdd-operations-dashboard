"""Optional delivery of a public Git pack over an already authenticated SSH link."""

import hashlib
import os
from pathlib import Path
import shlex
import subprocess
import tempfile

from deploy.auto import source


def packet(repo, base, sha):
    """Restrict thin-pack delta bases to the one tree kept in each service's cache."""
    source._sha(base)
    source._sha(sha)
    if sha == base:
        raise ValueError('版本未变化')
    source._git(repo, 'merge-base', '--is-ancestor', base, sha)
    with tempfile.TemporaryDirectory() as tmp:
        shallow = Path(tmp) / 'shallow'
        shallow.write_text(base + '\n', encoding='ascii')
        pack = source._git(
            repo, '--shallow-file', str(shallow), 'pack-objects', '--stdout', '--revs',
            '--threads=1', '--thin', '--delta-base-offset', data=f'{sha}\n^{base}\n'.encode(),
        )
    if not pack.startswith(b'PACK') or len(pack) > source.MAX_CACHE:
        raise ValueError('增量文件大小或格式异常')
    digest = hashlib.sha256(pack).hexdigest()
    return f'PDD1 {base} {sha} {digest}\n'.encode('ascii') + pack


# Runs as the transfer account, with no service permissions. A single replace
# bounds the spool. Never run or extract any payload supplied on stdin here.
RECEIVER = """
import hashlib, os, stat, sys, tempfile
from pathlib import Path
folder = Path('/var/cache/pdd-release-incoming')
st = folder.lstat()
if (not os.geteuid() or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid()
        or stat.S_IMODE(st.st_mode) != 0o711):
    sys.exit(2)
payload = sys.stdin.buffer.read(32 * 1024 * 1024 + 161)
if not 0 < len(payload) <= 32 * 1024 * 1024 + 160 or hashlib.sha256(payload).hexdigest() != sys.argv[1]:
    sys.exit(3)
with tempfile.NamedTemporaryFile(dir=folder, delete=False) as out:
    name = Path(out.name)
    try:
        out.write(payload)
        out.flush()
        os.fchmod(out.fileno(), 0o644)
        os.replace(name, folder / 'ready.pack')
    finally:
        name.unlink(missing_ok=True)
"""


def send(ssh, base, sha):
    """Call only after a successful public main push. No private Git metadata."""
    payload = packet(Path.cwd(), base, sha)
    command = shlex.join(['/usr/bin/python3', '-IB', '-c', RECEIVER, hashlib.sha256(payload).hexdigest()])
    subprocess.run([ssh, command], input=payload, check=True, timeout=30,
                   env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'})
    return len(payload)
