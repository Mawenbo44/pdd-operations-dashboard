"""Local-only, anonymous release checks. Run with python3 -I -B health.py APP_DIR."""

import hashlib
import http.client
import signal
import ssl
import sys
import time
from contextlib import closing
from pathlib import Path

if __package__:
    from .auth_form import configured_host, validate
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from auth_form import configured_host, validate

HOST = configured_host()
TIME_LIMIT = 52
MAX_BYTES = 2 * 1024 * 1024


class CheckFailed(Exception):
    """Only fixed messages and numeric HTTP status codes are safe to log."""


class Deadline(Exception):
    pass


def get(port, path, expected, *, gateway=False):
    # HTTPConnection never consults proxy variables or follows redirects. TLS
    # authenticates the public hostname without resolving or connecting to it.
    stage = f'{port} {path}'
    headers = {'X-Pdd-Gateway': 'public'} if gateway else {}
    try:
        with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=3)) as client:
            if port == 443:
                client.connect()
                client.sock = ssl.create_default_context().wrap_socket(client.sock, server_hostname=HOST)
                headers['Host'] = HOST
            client.request('GET', path, headers=headers)
            with client.getresponse() as response:
                if response.status != expected:
                    raise CheckFailed(f'{stage} 返回 HTTP {response.status}，预期 {expected}')
                if expected == 303:
                    targets = response.headers.get_all('Location', [])
                    if len(targets) != 1 or targets[0] not in (
                        '/login',
                        f'https://{HOST}/login',
                        f'https://{HOST}:443/login',
                    ):
                        raise CheckFailed('匿名访问工作台未跳转到本站登录页')
                if expected != 200:
                    return b''
                body = response.read(MAX_BYTES + 1)
                if not body or len(body) > MAX_BYTES:
                    raise CheckFailed(f'{stage} 响应为空或过大')
                return body
    except ssl.SSLCertVerificationError:
        raise CheckFailed('本机 Nginx 证书链或域名验证失败') from None
    except ssl.SSLError:
        raise CheckFailed('本机 Nginx TLS 握手或传输失败') from None
    except (OSError, http.client.HTTPException):
        raise CheckFailed(f'{stage} 连接、超时或 HTTP 协议错误') from None


def asset_hashes(app):
    result = {}
    for name in ('desk.html', 'desk.js'):
        try:
            with (app / 'work' / name).open('rb') as file:
                content = file.read(MAX_BYTES + 1)
        except OSError:
            raise CheckFailed(f'无法读取发布文件 work/{name}') from None
        if not content or len(content) > MAX_BYTES:
            raise CheckFailed(f'发布文件 work/{name} 为空或过大')
        result[name] = hashlib.sha256(content).digest()
    return result


def check_once(hashes):
    if get(18764, '/account-id', 200).strip() != b'main':
        raise CheckFailed('主看板身份不匹配')
    for path, name in (('/desk', 'desk.html'), ('/desk/app.js', 'desk.js')):
        if hashlib.sha256(get(18767, path, 200)).digest() != hashes[name]:
            raise CheckFailed(f'工作台 {path} 与发布文件摘要不一致')
    get(18767, '/me', 403, gateway=True)
    get(443, '/desk', 303)
    login = get(443, '/login', 200)
    try:
        validate('login.html', login)
    except ValueError:
        raise CheckFailed('本站登录页表单不符合要求') from None


def wait_ready(hashes):
    deadline = time.monotonic() + TIME_LIMIT
    reason = '尚未连续两次通过检查'
    consecutive = 0
    while time.monotonic() < deadline:
        try:
            check_once(hashes)
        except CheckFailed as exc:
            reason = str(exc)
            consecutive = 0
        else:
            consecutive += 1
            if consecutive == 2 and time.monotonic() < deadline:
                return
        # Keep repeated login-page requests below the Nginx burst limit.
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(remaining, 2 if consecutive else 5))
    raise CheckFailed(reason)


def expire(*_):
    raise Deadline()


def main(argv):
    if len(argv) != 1:
        print('用法：python3 -I -B health.py APP_DIR', file=sys.stderr)
        return 2
    # A socket timeout alone cannot bound a peer sending one byte at a time.
    signal.signal(signal.SIGALRM, expire)
    signal.alarm(TIME_LIMIT + 2)
    try:
        wait_ready(asset_hashes(Path(argv[0])))
    except CheckFailed as exc:
        print(f'发布检查失败，{exc}', file=sys.stderr)
        return 1
    except Deadline:
        print('发布检查超时，未能连续两次验证服务', file=sys.stderr)
        return 1
    except Exception:
        # Never print response bodies, redirects, paths or exception text.
        print('发布检查失败，无法完成本机服务验证', file=sys.stderr)
        return 1
    finally:
        signal.alarm(0)
    print('主看板、工作台文件、身份边界和 HTTPS 登录连续两次检查通过')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
