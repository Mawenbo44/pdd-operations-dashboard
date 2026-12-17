"""Anonymous, loopback-only checks for the single-threaded pages release job."""

import http.client
import signal
import ssl
import time
from contextlib import closing

if __package__:
    from ..auto.auth_form import configured_host
else:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from auth_form import configured_host

HOST = configured_host()
LOGIN_TARGETS = ('/login', f'https://{HOST}/login', f'https://{HOST}:443/login')
MAX_BYTES = 2 * 1024 * 1024
TIME_LIMIT = 50
# /login and /join share 12 requests/minute. Refill both slots before another
# round, leaving the Nginx burst allowance available to the dashboard publisher.
INTERVAL = 11


class CheckFailed(RuntimeError):
    """Safe to log. Never include untrusted headers, bodies or network errors."""


class _Deadline(Exception):
    pass


def _expire(*_):
    raise _Deadline()


def _template(data):
    if not isinstance(data, bytes) or not data or len(data) > MAX_BYTES:
        raise CheckFailed('登录模板为空或过大')
    try:
        text = data.decode('utf-8-sig').replace('\r\n', '\n')
    except UnicodeDecodeError:
        raise CheckFailed('登录模板不是有效 UTF-8') from None
    if not text.strip():
        raise CheckFailed('登录模板为空')
    return text


def _get(context, path, status, expected=None):
    # No proxy, DNS lookup of the public hostname, cookie jar or redirect handler.
    try:
        with closing(http.client.HTTPConnection('127.0.0.1', 443, timeout=3)) as client:
            client.connect()
            client.sock = context.wrap_socket(client.sock, server_hostname=HOST)
            client.request('GET', path, headers={'Host': HOST})
            with client.getresponse() as response:
                if response.status != status:
                    raise CheckFailed(f'{path} 返回 HTTP {response.status}，预期 {status}')
                if status == 303:
                    targets = response.headers.get_all('Location', [])
                    if len(targets) != 1 or targets[0] not in LOGIN_TARGETS:
                        raise CheckFailed('团队页面未跳转至本站登录页')
                if status == 200:
                    body = response.read(MAX_BYTES + 1)
                    if response.length or _template(body) != expected:
                        raise CheckFailed(f'{path} 与预期登录模板不一致')
    except ssl.SSLCertVerificationError:
        raise CheckFailed('本机 HTTPS 证书链或域名校验失败') from None
    except (OSError, http.client.HTTPException):
        raise CheckFailed(f'{path} 连接、TLS 或 HTTP 读取失败') from None


def _wait_ready(expected):
    context = ssl.create_default_context()
    consecutive = 0
    for attempt in range(3):
        try:
            # Check the anonymous boundary before spending any sign-in quota.
            _get(context, '/team', 303)
            _get(context, '/team/api', 401)
            _get(context, '/login', 200, expected)
            _get(context, '/join', 200, expected)
        except CheckFailed:
            # After a failure in round two or three, two consecutive passes
            # are impossible within the three-round budget.
            if attempt:
                raise
            consecutive = 0
        else:
            consecutive += 1
            if consecutive == 2:
                return
        time.sleep(INTERVAL)


def check(expected_login: bytes) -> None:
    """Require two consecutive clean rounds or raise a sanitized CheckFailed."""
    expected = _template(expected_login)
    # Socket timeouts alone cannot bound a peer trickling headers or data.
    previous = signal.signal(signal.SIGALRM, _expire)
    try:
        signal.alarm(TIME_LIMIT)
        _wait_ready(expected)
    except _Deadline:
        raise CheckFailed('本机页面检查超时') from None
    except CheckFailed:
        raise
    except Exception:
        raise CheckFailed('未能完成本机 HTTPS 页面检查') from None
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)
