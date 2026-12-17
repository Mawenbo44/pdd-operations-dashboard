"""Build a self-contained, checksummed terminal command from the reviewed sources."""

import argparse
import base64
import hashlib
import io
from pathlib import Path
import textwrap
import zipfile

from deploy.fast import install


def bundle():
    output = io.BytesIO()
    files = {'__main__.py': Path(install.__file__).read_bytes(), **install.payload()}
    with zipfile.ZipFile(output, 'w') as archive:
        for name, data in files.items():
            archive.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    return output.getvalue()


def command(detach=False):
    data = bundle()
    digest = hashlib.sha256(data).hexdigest()
    encoded = textwrap.fill(base64.b64encode(data).decode('ascii'), width=76)
    option = ' --detach' if detach else ''
    title = '撤下快速通知，恢复原发布器' if detach else '安装主线快速通知，保留原定时器'
    return f"""(
# 腾讯云店账看板专用，{title}。只在已接入页面扩展的服务器上执行。
set -eu
umask 077
kit=$(mktemp -d)
trap 'rm -f -- "$kit/upgrade.pyz"; rmdir -- "$kit"' EXIT
base64 --decode > "$kit/upgrade.pyz" <<'PDD_FAST_BUNDLE'
{encoded}
PDD_FAST_BUNDLE
printf '%s  %s\\n' '{digest}' "$kit/upgrade.pyz" | sha256sum --check -
sudo /usr/bin/python3 -I -B "$kit/upgrade.pyz"{option}
)"""


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--detach', action='store_true')
    print(command(parser.parse_args().detach))
