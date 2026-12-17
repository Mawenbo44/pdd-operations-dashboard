"""Build an offline, self-contained command for the guarded publisher upgrade."""
import argparse
import base64
import hashlib
import io
from pathlib import Path
import textwrap
import zipfile

from deploy.auto import upgrade


def bundle():
    deploy = Path(__file__).resolve().parent.parent
    scripts = {
        'auto': (*upgrade.OLD_APP, 'auth_form.py', 'source.py', 'upgrade.py',
                 'pdd-release.service', 'pdd-release.timer', 'pdd-release-restore.service', 'restore.conf'),
        'fast': ('install.py',),
        'pages_release': (*upgrade.OLD_AUTH, 'client.py', 'pages.conf'),
    }
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        archive.writestr(zipfile.ZipInfo('deploy/__init__.py'), b'')
        for parent, names in scripts.items():
            for name in names:
                body = (deploy/parent/name).read_bytes()
                archive.writestr(zipfile.ZipInfo(f'deploy/{parent}/{name}'), body,
                                 compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    return output.getvalue()


def command(restore=False):
    data = bundle()
    digest = hashlib.sha256(data).hexdigest()
    encoded = textwrap.fill(base64.b64encode(data).decode('ascii'), width=76)
    flags = ['--restore'] if restore else []
    title = '恢复升级前原件' if restore else '升级受信发布程序'
    return f"""# {title}。仅用于已接入认证页面扩展的主机，先暂停发布定时器。
/usr/bin/python3 -I -B - <<'PDD_GUARDED_SETUP'
import base64, hashlib, io, subprocess, tempfile, zipfile
from pathlib import Path
payload = base64.b64decode('''
{encoded}
''')
if hashlib.sha256(payload).hexdigest() != '{digest}':
    raise SystemExit('发布程序传输校验失败')
with tempfile.TemporaryDirectory() as folder:
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        archive.extractall(folder)
    entry = Path(folder)/'deploy/auto/upgrade.py'
    subprocess.run(['sudo', '/usr/bin/python3', '-I', '-B', str(entry), *{flags!r}], check=True)
PDD_GUARDED_SETUP"""


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--restore', action='store_true')
    print(command(parser.parse_args().restore))
