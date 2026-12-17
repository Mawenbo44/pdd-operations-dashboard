"""Read only the two authentication templates from a verified bare Git repository."""

import hashlib
import subprocess
import tempfile
import sys
from pathlib import Path

if __package__:
    from ..auto.auth_form import MAX_BYTES, NAMES, validate
else:
    # Isolated client only imports the administrator-installed sibling.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from auth_form import MAX_BYTES, NAMES, validate


class NotCurrent(RuntimeError):
    """The dashboard revision is no longer the tip of main."""


def _read(repo, sha, source):
    # Non-recursive listing exposes any extra directory, even an empty Git tree.
    try:
        path = sha + ':deploy/pages'
        if source._git(repo, 'cat-file', '-t', path) != b'tree\n':
            raise ValueError('页面目录类型异常')
        tree = source._git(repo, 'ls-tree', '-lz', path)
    except subprocess.CalledProcessError:
        raise ValueError('缺少页面目录或目录类型异常') from None
    records = tree.split(b'\0')
    if records.pop() or len(records) != len(NAMES):
        raise ValueError('页面文件清单不完整或包含额外文件')
    files = {}
    for record in records:
        info, raw = record.split(b'\t', 1)
        mode, kind, oid, size = info.split()
        name = raw.decode('ascii')
        if (mode != b'100644' or kind != b'blob' or name not in NAMES or name in files
                or not 0 < int(size) <= MAX_BYTES):
            raise ValueError('页面文件清单异常')
        files[name] = (source._sha(oid.decode('ascii')), int(size))
    result = {}
    for name, (oid, size) in files.items():
        body = source._git(repo, 'cat-file', 'blob', oid)
        if len(body) != size or hashlib.sha1(b'blob %d\0' % size + body).hexdigest() != oid:
            raise ValueError('页面内容与 Git 清单不符')
        validate(name, body)
        result[name] = body
    return result


def fetch(sha, previous, source) -> dict[str, bytes]:
    source._sha(sha)
    if previous is not None:
        source._sha(previous)
    if source.latest() != sha:
        raise NotCurrent('main 已变化，等待工作台更新')
    if source.verified(sha) is not True:
        raise RuntimeError('仅允许获取已通过发布检查的 main 最新提交')
    with tempfile.TemporaryDirectory() as folder:
        repo = Path(folder)
        source._download(repo, sha, previous)
        return _read(repo, sha, source)
