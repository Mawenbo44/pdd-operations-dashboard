"""Check the public boundary and CSP against the templates shipped with it."""
from html.parser import HTMLParser
from pathlib import Path
import re
import tempfile
import unittest

from deploy.site_origin import render, SITE


ROOT = Path(__file__).resolve().parents[1]


class Scripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.sources = []
        self.handlers = []

    def handle_starttag(self, tag, attrs):
        if tag == 'script':
            self.sources.append(dict(attrs).get('src'))
        self.handlers.extend(name for name, _ in attrs if name.startswith('on'))


class NginxPolicy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = SITE.read_text(encoding='utf-8')

    def location(self, key):
        return self.config.split('location ' + key + ' {', 1)[1].split('\n    }', 1)[0]

    def test_gateway_identity_is_replaced_and_internal_credentials_removed(self):
        proxy = self.location('/')
        self.assertIn('include /etc/nginx/pdd-gateway-identity.conf;', proxy)
        for name, value in [('Gateway', 'public'), ('Workspace', '$pdd_workspace'),
                            ('Role', '$pdd_role'), ('Schedule', '""'),
                            ('Job-Token', '""'), ('Worker-Token', '""')]:
            self.assertIn(f'proxy_set_header X-Pdd-{name} {value};', proxy)
        self.assertIn('auth_request /_session;', self.config)
        self.assertIn('auth_request /_shop_session;', self.config)
        self.assertEqual(self.config.count('include /etc/nginx/pdd-gateway-identity.conf;'), 1)

    def test_limited_routes_have_separate_ip_budgets(self):
        for path, zone in [('~ ^/(login|join)$', 'pdd_signin'),
                           ('~ ^/(team|team/api)$', 'pdd_team'), ('= /logout', 'pdd_logout')]:
            self.assertIn('limit_req_zone $binary_remote_addr zone=' + zone + ':', self.config)
            location = self.location(path)
            self.assertIn('limit_req zone=' + zone + ' ', location)
            self.assertIn('limit_req_status 429;', location)

    def test_header_inheritance_and_self_hosted_binding(self):
        with tempfile.TemporaryDirectory() as folder:
            dest = Path(folder) / 'render'
            render('https://store.example.org', dest)
            config = (dest / 'site.conf').read_text(encoding='utf-8')
        headers = re.findall(r'^\s*add_header (\S+) (.+);$', config, re.M)
        self.assertCountEqual([k for k, _ in headers], [
            'Strict-Transport-Security', 'X-Content-Type-Options', 'Referrer-Policy',
            'X-Frame-Options', 'Content-Security-Policy'])
        self.assertTrue(all(v.endswith(' always') for _, v in headers))
        self.assertNotRegex(config, r'(?m)^        +add_header ')
        self.assertIn('~^/bind-ui/ SAMEORIGIN;', config)
        self.assertIn("frame-ancestors 'self'; connect-src 'self' wss://store.example.org", config)
        self.assertIn("frame-src 'self'; frame-ancestors 'none'", config)
        self.assertIn("default \"script-src 'self'; frame-src 'none'; frame-ancestors 'none'", config)
        self.assertIn("script-src-attr 'none'", config)
        self.assertNotIn("'unsafe-eval'", config)

    def test_inline_exceptions_match_auth_and_desk_templates(self):
        for name in ('work/desk.html', 'work/bind_accounts.html',
                     'deploy/login/login.html', 'deploy/login/team.html',
                     'deploy/pages/login.html', 'deploy/pages/team.html'):
            with self.subTest(template=name):
                parser = Scripts()
                parser.feed((ROOT / name).read_text(encoding='utf-8-sig'))
                self.assertEqual(parser.handlers, [])
                self.assertTrue(parser.sources)
                if name == 'work/desk.html':
                    self.assertTrue(all(src and src.startswith('/desk/') for src in parser.sources))
                else:
                    self.assertTrue(all(src is None for src in parser.sources))
