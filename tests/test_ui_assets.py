"""Exercise the authenticated asset routes that the browser fixture serves from disk."""

import base64
import hashlib
import io
import re
import sys
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import Mock, patch

from deploy.auto import health, source

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / 'work'
with patch.object(sys, 'path', [str(WORK), *sys.path]):
    from native_web import Gateway

NEW = {'/desk/' + name for name in ('typography.css', 'surface.css', 'orbit.css', 'orbit.js', 'motion.js', 'scene.js')}
SCENE = '/desk/atmosphere.css'


class DeskLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'script' and 'src' in attrs:
            self.paths.append(attrs['src'])
        if tag == 'link' and 'stylesheet' in attrs.get('rel', '').split():
            self.paths.append(attrs['href'])


def request(path, *, workspace='a' * 32, role='viewer', method='GET'):
    # Run both dispatch and send without opening a socket, store or account registry.
    gateway = Gateway.__new__(Gateway)
    gateway.command = method
    gateway.path = path
    gateway.headers = {'X-Pdd-Gateway': 'public', 'X-Pdd-Proxy-Token': 'a'*64}
    if workspace is not None:
        gateway.headers['X-Pdd-Workspace'] = workspace
    if role is not None:
        gateway.headers['X-Pdd-Role'] = role
    gateway.wfile = io.BytesIO()
    gateway.send_response = Mock()
    gateway.send_header = Mock()
    gateway.end_headers = Mock()
    gateway.send_error = Mock()
    with patch('gateway_identity.credential',return_value='a'*64):gateway.dispatch()
    return gateway


class DeskAssets(unittest.TestCase):
    def asset(self, route, mime, **options):
        gateway = request(route, **options)
        gateway.send_error.assert_not_called()
        gateway.send_response.assert_called_once_with(200)
        body = gateway.wfile.getvalue()
        self.assertTrue(body)
        headers = dict(call.args for call in gateway.send_header.call_args_list)
        self.assertEqual(headers['Content-Type'], mime + '; charset=utf-8')
        self.assertEqual(headers['Content-Length'], str(len(body)))
        self.assertEqual(headers['Cache-Control'], 'no-store')
        return body

    def test_entry_points_and_release_health_hashes(self):
        hashes = health.asset_hashes(ROOT)
        for url in ('/', '/accounts', '/desk', '/desk?page=decisions'):
            with self.subTest(url=url):
                html = self.asset(url, 'text/html')
                self.assertEqual(hashlib.sha256(html).digest(), hashes['desk.html'])
        script = self.asset('/desk/app.js', 'application/javascript')
        self.assertEqual(hashlib.sha256(script).digest(), hashes['desk.js'])

    def test_linked_and_lazy_assets_are_served_and_included_in_releases(self):
        parser = DeskLinks()
        parser.feed(self.asset('/desk', 'text/html').decode('utf-8'))
        self.assertEqual(NEW.difference(parser.paths), set())
        self.assertIn('/desk/app.js', parser.paths)
        self.assertIn('/desk/app.css', parser.paths)
        self.assertNotIn(SCENE, parser.paths)
        aliases = {'app.js': 'desk.js', 'app.css': 'desk.css'}
        scripts = []
        for route in [*parser.paths, SCENE]:
            with self.subTest(route=route):
                self.assertRegex(route, r'^/desk/[a-zA-Z0-9_-]+\.(js|css)$')
                name = Path(route).name
                path = WORK / aliases.get(name, name)
                self.assertTrue(source.allowed(path.relative_to(ROOT).as_posix()))
                self.assertTrue(path.is_file())
                self.assertFalse(path.is_symlink())
                self.assertLessEqual(path.stat().st_size, source.MAX_FILE)
                mime = 'text/css' if route.endswith('.css') else 'application/javascript'
                body = self.asset(route, mime)
                self.assertEqual(hashlib.sha256(body).digest(), hashlib.sha256(path.read_bytes()).digest())
                if route.endswith('.js'):
                    scripts.append(body)
                else:
                    self.assertIsNone(re.search(rb'''(?i)@import\b|url\(\s*['"]?(?:https?:)?//''', body))
        self.assertTrue(any(SCENE.encode() in script for script in scripts))

    def test_font_and_earth_are_embedded_without_external_requests(self):
        for route, mime, signature in (
            ('/desk/typography.css', 'font/woff2', b'wOF2'),
            (SCENE, 'image/webp', b'RIFF'),
        ):
            with self.subTest(route=route):
                css = self.asset(route, 'text/css').decode('utf-8')
                urls = re.findall(r'''url\(\s*['"]?([^'")\s]+)''', css, re.I)
                self.assertEqual(len(urls), 1)
                prefix, data = urls[0].split(',', 1)
                self.assertEqual(prefix, f'data:{mime};base64')
                content = base64.b64decode(data, validate=True)
                self.assertEqual(content[:4], signature)
                if mime == 'image/webp':
                    self.assertEqual(content[8:12], b'WEBP')
                    self.assertEqual(int.from_bytes(content[4:8], 'little') + 8, len(content))
                else:
                    self.assertEqual(int.from_bytes(content[8:12], 'big'), len(content))

    def test_new_assets_require_a_valid_workspace_and_role(self):
        for route in NEW | {SCENE}:
            for role in ('viewer', 'operator', 'owner'):
                with self.subTest(route=route, role=role):
                    mime = 'text/css' if route.endswith('.css') else 'application/javascript'
                    self.asset(route, mime, workspace='primary', role=role)
            for options in ({'workspace': None}, {'workspace': '../work'}, {'role': None}, {'role': 'admin'}):
                with self.subTest(route=route, options=options):
                    gateway = request(route, **options)
                    gateway.send_error.assert_called_once_with(403)
                    gateway.send_response.assert_not_called()

    def test_assets_are_get_only_and_do_not_expose_arbitrary_files(self):
        # desk.js and desk.css exist but are only public under their app.* aliases.
        paths = (
            '/desk/desk.js', '/desk/desk.css', '/desk/native_web.py', '/desk/desk.html',
            '/desk/accounts/orbit.js', '/desk/../orbit.js', '/desk/%2e%2e%2forbit.js',
            '/desk/assets/atmosphere.css', '/desk/unlisted.css', '/desk/typography.css.bak',
        )
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('Unexpected file read')):
            for method, routes in [('GET', paths), ('POST', NEW | {SCENE})]:
                for route in routes:
                    with self.subTest(method=method, route=route):
                        gateway = request(route, method=method)
                        gateway.send_error.assert_called_once_with(404)
                        gateway.send_response.assert_not_called()
