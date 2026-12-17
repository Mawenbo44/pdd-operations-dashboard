"""Read only the two authentication templates from a verified bare Git repository."""

import hashlib
import subprocess
import tempfile
from html.parser import HTMLParser
from pathlib import Path

NAMES = ('login.html', 'team.html')
MAX_BYTES = 160 * 1024


class NotCurrent(RuntimeError):
    """The dashboard revision is no longer the tip of main."""


class _Form(HTMLParser):
    """Check the form contract, without executing any page code."""

    def __init__(self):
        super().__init__()
        self.form = None
        self.inside = self.error = False
        self.controls = []

    def handle_starttag(self, tag, attrs):
        if tag != 'form' and not (self.inside and tag in ('input', 'select', 'button')):
            return
        values = dict(attrs)
        if len(attrs) != len(values) or {'formaction', 'formmethod'}.intersection(values):
            raise ValueError('表单包含重复属性或提交目标覆盖')
        if tag == 'form':
            if self.form is not None:
                raise ValueError('页面包含重复表单')
            self.form = values
            self.inside = True
        else:
            self.controls.append((tag, values))

    def handle_endtag(self, tag):
        if tag == 'form':
            self.inside = False

    def handle_comment(self, data):
        if self.inside and data == 'ERROR':
            self.error = True

    def has(self, tag, required=False, **attrs):
        return any(t == tag and (not required or 'required' in a) and attrs.items() <= a.items()
                   for t, a in self.controls)


def validate(name: str, body: bytes) -> None:
    if name not in NAMES or not 0 < len(body) <= MAX_BYTES or b'\0' in body:
        raise ValueError('页面名称、长度或内容异常')
    text = body.decode('utf-8-sig')
    page = _Form()
    page.feed(text)
    page.close()
    if (page.form is None or page.inside or not text.rstrip().lower().endswith('</html>')
            or not page.has('button', type='submit')):
        raise ValueError('页面或表单不完整')
    if name == 'login.html':
        if not ((page.form.get('method') or '').lower() == 'post' and page.form.get('action') == '/login'
                and page.has('input', name='username') and page.has('input', name='password', type='password')
                and page.error and text.count('<!--ERROR-->') == 1 and '/join' in text):
            raise ValueError('登录或邀请注册表单异常')
    elif not (page.form.get('id') == 'invite' and page.has('select', id='role')
              and page.has('input', id='grant', type='checkbox', required=True) and '/team/api' in text):
        raise ValueError('团队邀请表单异常')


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
