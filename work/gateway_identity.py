"""Server-to-server identities. Loopback alone never grants a workspace."""
import hashlib
import hmac
import os
import re
from pathlib import Path


def credential(name):
    directory = os.environ.get('CREDENTIALS_DIRECTORY')
    if not directory:
        raise ValueError('缺少内部服务凭据目录')
    raw = (Path(directory) / ('pdd-' + name)).read_bytes()
    if not re.fullmatch(rb'[a-f0-9]{64}\n?', raw):
        raise ValueError('内部服务凭据格式无效')
    return raw.strip().decode('ascii')


def matches(headers, field, value):
    # Reject duplicates, even when both header values happen to agree.
    values = [v for k, v in headers.items() if k.lower() == field.lower()]
    return len(values) == 1 and values[0].isascii() and hmac.compare_digest(values[0], value)


def identity(headers, method, path):
    """Return (source, workspace, role). Jobs have no general shop role."""
    if 'X-Pdd-Gateway' in headers:
        if ('X-Pdd-Job-Token' in headers or 'X-Pdd-Schedule' in headers
                or not matches(headers, 'X-Pdd-Gateway', 'public')
                or not matches(headers, 'X-Pdd-Proxy-Token', credential('proxy'))):
            return None
        source = 'public'
    elif 'X-Pdd-Proxy-Token' in headers:
        return None
    elif 'X-Pdd-Schedule' in headers:
        if ('X-Pdd-Workspace' in headers or 'X-Pdd-Role' in headers
                or not matches(headers, 'X-Pdd-Schedule', '1')
                or not matches(headers, 'X-Pdd-Job-Token', credential('schedule'))):
            return None
        endpoints = '/status' if method == 'GET' else '/(?:sync/(?:full|repair|review)|operations/review)'
        if method in ('GET', 'POST') and re.fullmatch('/shop/[a-f0-9]{32}' + endpoints, path):
            return 'schedule', None, None
        return None
    elif method == 'GET' and re.fullmatch('/_binding/[a-f0-9]{32}', path):
        if not matches(headers, 'X-Pdd-Job-Token', credential('binding')):
            return None
        source = 'binding'
    else:
        return None
    workspace = headers.get('X-Pdd-Workspace', '')
    role = headers.get('X-Pdd-Role', '')
    if (re.fullmatch('primary|[a-f0-9]{32}', workspace) and role in ('owner','operator','viewer')
            and matches(headers, 'X-Pdd-Workspace', workspace) and matches(headers, 'X-Pdd-Role', role)):
        return source, workspace, role
    return None


def worker_token(shop):
    if not re.fullmatch('[a-f0-9]{32}', shop):
        raise ValueError('店铺编号无效')
    return hmac.new(credential('worker').encode('ascii'), shop.encode('ascii'), hashlib.sha256).hexdigest()


def worker_headers(shop):
    if os.environ.get('PDD_MANAGED_DESKTOP') != '1':
        return {}
    return {'X-Pdd-Worker-Token': worker_token(shop)}


def allow_dashboard(handler):
    """Keep the standalone desktop usable. The hosted launcher uses HTTPS."""
    if os.environ.get('PDD_MANAGED_DESKTOP') != '1':
        return True
    shop = os.environ.get('PDD_ACCOUNT_ID')
    if not shop:
        # Anonymous preflight needs only main's identity and busy bit.
        return handler.command == 'GET' and handler.path in ('/account-id', '/status')
    try:
        return matches(handler.headers, 'X-Pdd-Worker-Token', worker_token(shop))
    except (OSError, ValueError):
        return False
