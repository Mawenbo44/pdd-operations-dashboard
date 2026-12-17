"""Render but never install the matching public origin for a self-hosted HTTPS site."""

import argparse
from pathlib import Path

from deploy.auto.auth_form import DEFAULT_HOST, ORIGIN_FILE, site_host

SITE = Path(__file__).with_name('nginx')/'site.conf'
SERVICES = ('web-login', 'native-web', 'operations-daily', 'operations-review', 'operations-repair')


def render(origin, output):
    setting = 'PDD_WEB_ORIGIN=' + origin
    host = site_host(setting)
    template = SITE.read_text(encoding='utf-8')
    if (f'server_name {DEFAULT_HOST};' not in template
            or f'if ($http_origin != "https://{DEFAULT_HOST}")' not in template):
        raise ValueError('请先核对 Nginx 站点与绑定来源配置')
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    (output/'site.conf').write_text(template.replace(DEFAULT_HOST, host),encoding='utf-8')
    (output/ORIGIN_FILE.name).write_text(setting+'\n',encoding='ascii')
    for name in SERVICES:
        folder = output/f'pdd-{name}.service.d'
        folder.mkdir()
        (folder/'40-site.conf').write_text(f'[Service]\nEnvironmentFile={ORIGIN_FILE}\n',encoding='ascii')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('origin', help='HTTPS 站点来源，不含路径')
    parser.add_argument('output', type=Path, help='新建的配置预览目录')
    args = parser.parse_args()
    render(args.origin,args.output)
