"""Exercise the authenticated asset routes that the browser fixture serves from disk."""

import base64
import gzip
import json
import hashlib
import io
import re
import sys
import unittest
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit
from unittest.mock import Mock, patch

from deploy.auto import health, source

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / 'work'
with patch.object(sys, 'path', [str(WORK), *sys.path]):
    from native_web import Gateway, desk_page, summary_gate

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


def request(path, *, workspace='a' * 32, role='viewer', method='GET', http_headers=None, loopback=False):
    # Run both dispatch and send without opening a socket, store or account registry.
    gateway = Gateway.__new__(Gateway)
    gateway.command = method
    gateway.path = path
    gateway.headers = {'X-Pdd-Gateway': 'public', 'X-Pdd-Proxy-Token': 'a'*64}
    if workspace is not None:
        gateway.headers['X-Pdd-Workspace'] = workspace
    if role is not None:
        gateway.headers['X-Pdd-Role'] = role
    gateway.headers.update(http_headers or {})
    if loopback:
        gateway.headers.clear()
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
        if urlsplit(route).path.endswith(('.css','.js')):
            self.assertEqual(headers['Cache-Control'], 'private, no-cache')
            self.assertIn('ETag', headers)
        else:
            self.assertEqual(headers['Cache-Control'], 'no-store')
            self.assertNotIn('ETag', headers)
        return body

    def test_gzip_and_authorized_revalidation(self):
        path = '/desk/app.css'
        def response(**headers):
            result = request(path, http_headers=headers)
            values = dict(call.args for call in result.send_header.call_args_list)
            return result, values, result.wfile.getvalue()

        _, default, raw = response()
        _, headers, compressed = response(**{'Accept-Encoding':'br, gzip;q=0.8'})
        self.assertEqual(gzip.decompress(compressed), raw)
        self.assertLess(len(compressed), len(raw))
        self.assertEqual(headers['Vary'], 'Accept-Encoding')
        self.assertNotEqual(headers['ETag'], default['ETag'])
        options = {'Accept-Encoding':'gzip','If-None-Match':headers['ETag']}
        cached, _, body = response(**options)
        cached.send_response.assert_called_once_with(304)
        self.assertEqual(body, b'')
        request(path, workspace=None, http_headers=options).send_error.assert_called_once_with(403)
        options['Accept-Encoding']='gzip;q=0, br'
        full, _, body = response(**options)
        self.assertEqual(body,raw)
        full.send_response.assert_called_once_with(200)

    def test_summary_compression_preserves_business_data_and_never_caches(self):
        row = dict(label='测试店', status='ready', mall='1', workspace='a'*32)
        data = {'days':[{'profit':None, 'income':123, 'cost':None}]*90}
        with patch('account_manager.belongs',return_value=True), patch('account_manager.get',return_value=row), patch('merchant_console.fetch',return_value=data):
            result = request('/shop/'+'f'*32+'/desk/summary',http_headers={
                'Accept-Encoding':'gzip','If-None-Match':'*'})
        result.send_response.assert_called_once_with(200)
        values = dict(call.args for call in result.send_header.call_args_list)
        self.assertEqual(values['Cache-Control'],'no-store')
        self.assertEqual(values['X-Desk-Version'],desk_page()[0])
        self.assertNotIn('ETag',values)
        self.assertEqual(json.loads(gzip.decompress(result.wfile.getvalue())), data)

    def test_gate_is_scoped_to_the_current_workspace(self):
        with summary_gate('primary'):
            self.assertTrue(summary_gate('primary').locked())
            self.assertFalse(summary_gate('b'*32).locked())

    def test_warm_overview_skips_cold_queue_and_revalidates_binding(self):
        row=dict(label='样例',status='ready',mall='6',workspace='a'*32)
        path='/shop/'+'f'*32+'/desk/summary'
        with (patch('account_manager.belongs',return_value=True),patch('account_manager.get') as read,
              patch('merchant_console.cached_summary',return_value={'days':[]}) as warm,
              patch('native_web.summary_gate') as gate,patch('merchant_console.fetch') as cold):
            read.return_value=row
            result=request(path)
            result.send_response.assert_called_once_with(200)
            self.assertEqual(json.loads(result.wfile.getvalue()),{'days':[]})
            read.side_effect=[row,dict(row,mall='7')]
            request(path).send_error.assert_called_once_with(404)
            gate.assert_not_called()
            warm.return_value=None
            read.side_effect=[row,dict(row,workspace='b'*32)]
            request(path).send_error.assert_called_once_with(404)
            gate.assert_called_once_with(row['workspace'])
            cold.assert_not_called()

    def test_finished_reads_recheck_the_original_shop_before_returning_data(self):
        row=dict(label='样例',status='ready',mall='6',workspace='a'*32)
        prefix='/shop/'+'f'*32
        for route in ('/desk/cash','/desk/items','/desk/export','/checks/data',
                      '/desk/costs','/desk/costtemplate'):
            for change in (dict(row,status='retry'),dict(row,mall='7'),dict(row,workspace='b'*32)):
                with (self.subTest(route=route,change=change),patch('account_manager.belongs',return_value=True),
                      patch('account_manager.get',side_effect=[row,change]),patch('account_manager.account_operation'),
                      patch('merchant_console.fetch',return_value=b'data' if route.endswith('export') else {}),
                      patch('cost_book.handle',return_value={}),patch('cost_sheet.template',return_value=b'file'),
                      patch('collection_report.report',return_value={})):
                    response=request(prefix+route,role='owner')
                    response.send_error.assert_called_once_with(404)
                    self.assertFalse(response.wfile.getvalue())

    def test_entry_points_and_release_health_hashes(self):
        hashes = health.asset_hashes(ROOT)
        for url, file, mime in (('/desk','desk.html','text/html'),('/desk/app.js','desk.js','application/javascript')):
            self.assertEqual(hashlib.sha256(self.asset(url,mime,loopback=True)).digest(),hashes[file])
        version=desk_page()[0]
        self.assertRegex(version,r'^[0-9a-f]{20}$')
        for url in ('/', '/accounts', '/desk', '/desk?page=decisions'):
            with self.subTest(url=url):
                html = self.asset(url, 'text/html')
                self.assertEqual(html.count(('/desk/app.js?v='+version+'"').encode()),2)
                original=re.sub(rb'\?v=[0-9a-f]{20}(?=")',b'',html)
                self.assertEqual(hashlib.sha256(original).digest(), hashes['desk.html'])
        script = self.asset('/desk/app.js', 'application/javascript')
        self.assertEqual(hashlib.sha256(script).digest(), hashes['desk.js'])
        with patch('account_manager.listing',return_value=[]):
            for url in ('/accounts/data','/me'):
                response=request(url)
                self.assertEqual(dict(c.args for c in response.send_header.call_args_list)['X-Desk-Version'],version)
        request('/desk/app.js?v='+version,loopback=True).send_error.assert_called_once_with(403)

    def test_new_server_asset_changes_the_entry_and_not_unrelated_styles(self):
        version,html=desk_page()
        original=Path.read_bytes
        def changed(path):
            return original(path)+(b'\n/* change */' if path.name=='costs.js' else b'')
        self.addCleanup(desk_page.cache_clear)
        desk_page.cache_clear()
        with patch.object(Path,'read_bytes',changed):
            updated,body=desk_page()
        self.assertNotEqual(updated,version)
        def url(source,name):
            return re.search(rb'/desk/'+re.escape(name)+rb'\?v=[0-9a-f]{20}',source)[0]
        self.assertNotEqual(url(html,b'app.js'),url(body,b'app.js'))
        self.assertNotEqual(url(html,b'costs.js'),url(body,b'costs.js'))
        self.assertEqual(url(html,b'app.css'),url(body,b'app.css'))

    def test_linked_and_lazy_assets_are_served_and_included_in_releases(self):
        parser = DeskLinks()
        parser.feed(self.asset('/desk', 'text/html').decode('utf-8'))
        paths=[urlsplit(url).path for url in parser.paths]
        self.assertEqual(NEW.difference(paths), set())
        self.assertIn('/desk/app.js', paths)
        self.assertIn('/desk/app.css', paths)
        self.assertNotIn(SCENE, paths)
        aliases = {'app.js': 'desk.js', 'app.css': 'desk.css'}
        scripts = []
        for route in [*parser.paths, SCENE]:
            with self.subTest(route=route):
                if route!=SCENE:self.assertRegex(route,r'^/desk/[a-zA-Z0-9_-]+\.(js|css)\?v=[a-f0-9]{20}$')
                name = Path(urlsplit(route).path).name
                path = WORK / aliases.get(name, name)
                self.assertTrue(source.allowed(path.relative_to(ROOT).as_posix()))
                self.assertTrue(path.is_file())
                self.assertFalse(path.is_symlink())
                self.assertLessEqual(path.stat().st_size, source.MAX_FILE)
                mime = 'text/css' if name.endswith('.css') else 'application/javascript'
                body = self.asset(route, mime)
                self.assertEqual(hashlib.sha256(body).digest(), hashlib.sha256(path.read_bytes()).digest())
                if name.endswith('.js'):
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
