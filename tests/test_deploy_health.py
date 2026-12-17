"""Anonymous deployment checks against loopback fixtures, with no merchant data."""

import io
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
from deploy.auto import health


class HealthTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = Path(folder.name)
        (self.app / 'work').mkdir()
        (self.app / 'work' / 'desk.html').write_bytes(b'<html>desk</html>')
        (self.app / 'work' / 'desk.js').write_bytes(b'load();')
        self.hashes = health.asset_hashes(self.app)

    def test_isolated_cli_does_not_leak_local_paths(self):
        missing = self.app / 'private-directory'
        result = subprocess.run(
            [sys.executable, '-I', '-B', str(ROOT / 'deploy/auto/health.py'), str(missing)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn('desk.html', result.stderr)
        self.assertNotIn(str(missing), result.stderr)
        self.assertNotIn('Traceback', result.stderr)

    def test_application_health_and_template_release_share_form_contract(self):
        from deploy.pages_release import fetch
        self.assertIs(fetch.validate, health.validate)
        original = (ROOT/'deploy/pages/login.html').read_bytes()
        bodies = {(18764, '/account-id'): b'main', (18767, '/desk'): b'<html>desk</html>',
                  (18767, '/desk/app.js'): b'load();'}
        marker = b'type="password"'
        self.assertIn(marker, original)
        with patch.object(health, 'get', side_effect=lambda port, path, *a, **k: bodies.get((port, path), b'')):
            for variant in (marker, b"type='password'", b'type = "password"'):
                bodies[443, '/login'] = original.replace(marker, variant)
                fetch.validate('login.html', bodies[443, '/login'])
                health.check_once(self.hashes)
            for malformed in (original.replace(marker, b'type="text"'),
                              original.replace(b'<!--ERROR-->', b'')):
                bodies[443, '/login'] = malformed
                with self.assertRaises(ValueError):
                    fetch.validate('login.html', malformed)
                with self.assertRaises(health.CheckFailed):
                    health.check_once(self.hashes)

    def test_requires_consecutive_successes(self):
        with (
            patch.object(
                health, 'check_once', side_effect=[None, health.CheckFailed('稍后重试'), None, None]
            ) as check,
            patch.object(health.time, 'sleep'),
        ):
            health.wait_ready(self.hashes)
        self.assertEqual(check.call_count, 4)

    def test_retries_have_a_deadline_and_redact_arbitrary_failures(self):
        now = [0.0]

        def advance(delay):
            now[0] += delay

        with (
            patch.object(health.time, 'monotonic', side_effect=lambda: now[0]),
            patch.object(health.time, 'sleep', side_effect=advance),
            patch.object(health, 'check_once', side_effect=health.CheckFailed('无法连接')),
        ):
            with self.assertRaisesRegex(health.CheckFailed, '无法连接'):
                health.wait_ready(self.hashes)
        self.assertEqual(now[0], health.TIME_LIMIT)
        for error in (health.Deadline(), ValueError('private-message')):
            output = io.StringIO()
            with (
                patch.object(health, 'wait_ready', side_effect=error),
                patch.object(health.signal, 'signal'),
                patch.object(health.signal, 'alarm') as alarm,
                redirect_stderr(output),
            ):
                self.assertEqual(health.main([str(self.app)]), 1)
            alarm.assert_called_with(0)
            self.assertNotIn('private-message', output.getvalue())

    def test_untrusted_certificate_fails_closed(self):
        with (
            patch.object(health.http.client, 'HTTPConnection') as connect,
            patch.object(health.ssl, 'create_default_context') as context,
        ):
            context.return_value.wrap_socket.side_effect = ssl.SSLCertVerificationError('private-subject')
            with self.assertRaises(health.CheckFailed) as caught:
                health.get(443, '/desk', 303)
            self.assertIn('证书链', str(caught.exception))
            self.assertNotIn('private-subject', str(caught.exception))
            connect.return_value.request.assert_not_called()

    def serve(self, tls=None):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(handler):
                key = (bool(tls), handler.path)
                self.requests.append((key, handler.headers))
                status, body, locations = self.responses[key]
                handler.send_response(status)
                for location in locations:
                    handler.send_header('Location', location)
                handler.send_header('Content-Length', str(len(body)))
                handler.end_headers()
                if body:
                    handler.wfile.write(body)

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(server.server_close)
        if tls:
            server.socket = tls.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        return server.server_port

    @unittest.skipUnless(shutil.which('openssl'), '需要 openssl 生成一次性本机证书')
    def test_only_expected_loopback_requests_and_authenticated_tls(self):
        cert, key = self.app / 'certificate.pem', self.app / 'temporary.key'
        subprocess.run(
            [
                'openssl',
                'req',
                '-x509',
                '-newkey',
                'rsa:2048',
                '-nodes',
                '-days',
                '1',
                '-keyout',
                str(key),
                '-out',
                str(cert),
                '-subj',
                '/CN=' + health.HOST,
                '-addext',
                'subjectAltName=DNS:' + health.HOST,
            ],
            check=True,
            capture_output=True,
        )
        server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_context.load_cert_chain(cert, key)
        sni = []
        server_context.set_servername_callback(lambda sock, name, ctx: sni.append(name))
        client_context = ssl.create_default_context(cafile=str(cert))
        self.requests = []
        self.responses = {
            (False, '/account-id'): (200, b'main', []),
            (False, '/desk'): (200, b'<html>desk</html>', []),
            (False, '/desk/app.js'): (200, b'load();', []),
            (False, '/me'): (403, b'', []),
            (True, '/desk'): (303, b'', ['https://' + health.HOST + '/login']),
            (True, '/login'): (200, (ROOT/'deploy/pages/login.html').read_bytes(), []),
        }
        http_port, https_port = self.serve(), self.serve(server_context)
        ports = []

        def local(host, port, timeout):
            self.assertEqual(host, '127.0.0.1')
            self.assertIn(port, (18764, 18767, 443))
            ports.append(port)
            return HTTPConnection(host, https_port if port == 443 else http_port, timeout=timeout)

        with (
            patch.object(health.http.client, 'HTTPConnection', side_effect=local),
            patch.object(health.ssl, 'create_default_context', return_value=client_context),
        ):
            health.check_once(self.hashes)
            self.assertEqual(ports, [18764, 18767, 18767, 18767, 443, 443])
            self.assertEqual(sni, [health.HOST, health.HOST])
            self.assertEqual([k for k, headers in self.requests], list(self.responses))
            for (https, route), headers in self.requests:
                if https:
                    self.assertEqual(headers['Host'], health.HOST)
                self.assertEqual(headers.get('X-Pdd-Gateway'), 'public' if route == '/me' else None)
                for field in ('Authorization', 'Cookie', 'X-Pdd-Workspace', 'X-Pdd-Role'):
                    self.assertNotIn(field, headers)
            self.responses[True, '/desk'] = (303, b'', ['/login'])
            health.check_once(self.hashes)
            for key, bad in [
                ((False, '/account-id'), (200, b'private-shop', [])),
                ((False, '/desk'), (200, b'stale', [])),
                ((False, '/desk/app.js'), (200, b'stale', [])),
                ((False, '/me'), (200, b'private-role', [])),
                ((True, '/desk'), (200, b'private-body', [])),
                ((True, '/desk'), (303, b'', ['https://private.invalid/login'])),
                ((True, '/desk'), (303, b'', ['/login', '/login'])),
                ((True, '/login'), (503, b'', [])),
                ((True, '/login'), (200, b'private-error', [])),
            ]:
                with self.subTest(key=key), patch.dict(self.responses, {key: bad}):
                    with self.assertRaises(health.CheckFailed) as caught:
                        health.check_once(self.hashes)
                    self.assertNotIn('private', str(caught.exception))
                    self.assertEqual(self.requests[-1][0], key)
