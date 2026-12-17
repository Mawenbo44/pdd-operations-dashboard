"""Authentication template checks shared by page publication and local HTTPS probes."""

from html.parser import HTMLParser
from pathlib import Path
import re

DEFAULT_HOST = 'pdd.aitianhui.cn'
ORIGIN_FILE = Path('/etc/pdd-dashboard-origin')


def site_host(setting):
    """Only an exact HTTPS origin on the standard port can be used by local TLS probes."""
    prefix = 'PDD_WEB_ORIGIN=https://'
    host = setting.removeprefix(prefix)
    if (not setting.startswith(prefix) or len(host) > 253 or '.' not in host
            or not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
                       for label in host.split('.'))):
        raise ValueError('请填写唯一的 HTTPS 站点域名')
    return host


def configured_host(path=ORIGIN_FILE):
    try:
        setting = path.read_text(encoding='ascii').removesuffix('\n')
    except FileNotFoundError:
        return DEFAULT_HOST
    return site_host(setting)


NAMES = ('login.html', 'team.html')
MAX_BYTES = 160 * 1024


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
