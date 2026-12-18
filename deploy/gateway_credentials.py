"""Stage a new private identity set. Never overwrite installed keys or print them."""
import argparse
import os
from pathlib import Path
import re
import secrets
import stat

NAMES = ('proxy', 'schedule', 'binding', 'worker')
INCLUDE = 'pdd-gateway-identity.conf'


def directive(token):
    return b'proxy_set_header X-Pdd-Proxy-Token "' + token + b'";\n'


def check(directory, include):
    def private(path, directory=False):
        info = path.lstat()
        kind = stat.S_ISDIR if directory else stat.S_ISREG
        if (not kind(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid()
                or (not directory and info.st_nlink != 1)):
            raise ValueError('请核对内部凭据文件的类型、属主与权限')
    private(directory, True)
    keys = {}
    for name in NAMES:
        path = directory / ('pdd-' + name)
        private(path)
        token = path.read_bytes()
        if not re.fullmatch(rb'[a-f0-9]{64}\n?', token):
            raise ValueError('内部凭据格式无效')
        keys[name] = token.strip()
    if len(set(keys.values())) != len(NAMES):
        raise ValueError('不同用途不能共用内部凭据')
    private(include)
    if include.read_bytes() != directive(keys['proxy']):
        raise ValueError('代理凭据与网关不一致')


def generate(directory):
    directory.mkdir(mode=0o700, exist_ok=False)
    for name in NAMES:
        token = secrets.token_hex(32).encode('ascii')
        write_new(directory / ('pdd-' + name), token + b'\n')
        if name == 'proxy':
            write_new(directory / INCLUDE, directive(token))
    check(directory, directory / INCLUDE)


def write_new(path, value):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as f:
        f.write(value)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--check-include', type=Path, help='只核对现有凭据和 Nginx 配套文件')
    args = parser.parse_args()
    try:
        if args.check_include is None:
            root = Path(__file__).resolve().parents[1]
            if args.directory.resolve().is_relative_to(root):
                raise ValueError('请将内部凭据保存在代码目录以外')
            generate(args.directory)
        else:
            check(args.directory, args.check_include)
    except (ValueError, OSError) as exc:
        parser.exit(1, str(exc) + '\n')
    print('内部服务凭据检查通过')
