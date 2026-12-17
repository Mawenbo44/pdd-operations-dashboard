"""Offline pages-release probes. No listening socket or real TLS endpoint."""

import http.client
import io
import ssl
import unittest
from unittest.mock import Mock, call, patch

from deploy.pages_release import health

PAGE = '登录\n<form></form>\n'.encode()
WINDOWS = b'\xef\xbb\xbf' + PAGE.replace(b'\n', b'\r\n')
ROUND = ['/team', '/team/api', '/login', '/join']


def reply(status, body=b'', headers=b''):
    # Have the standard HTTP parser handle duplicate headers and short bodies.
    wire = f'HTTP/1.1 {status} Test\r\n'.encode() + headers + b'\r\n' + body
    sock = Mock()
    sock.makefile.return_value = io.BytesIO(wire)
    response = http.client.HTTPResponse(sock)
    response.begin()
    return response


class PagesHealthTests(unittest.TestCase):
    def setUp(self):
        def mock(module, name, **kw):
            target = patch.object(module, name, **kw)
            self.addCleanup(target.stop)
            return target.start()

        self.pages = {
            '/team': (303, b'', b'Location: /login\r\n'),
            '/team/api': (401,),
            '/login': (200, PAGE, f'Content-Length: {len(PAGE)}\r\n'.encode()),
            '/join': (200, WINDOWS),
        }
        self.paths = []
        self.sleep = mock(health.time, 'sleep')
        self.handler = mock(health.signal, 'signal')
        self.alarm = mock(health.signal, 'alarm')
        self.tls = mock(health.ssl, 'create_default_context').return_value
        self.connect = mock(health.http.client, 'HTTPConnection', side_effect=self.client)

    def client(self, host, port, timeout):
        self.assertEqual((host, port), ('127.0.0.1', 443))
        self.assertGreater(timeout, 0)
        client = Mock()
        raw = client.sock

        def response():
            self.tls.wrap_socket.assert_called_with(raw, server_hostname='pdd.aitianhui.cn')
            self.assertIs(client.sock, self.tls.wrap_socket.return_value)
            path = client.request.call_args.args[1]
            client.request.assert_called_once_with('GET', path, headers={'Host': 'pdd.aitianhui.cn'})
            self.paths.append(path)
            return reply(*self.pages[path])

        client.getresponse.side_effect = response
        return client

    def test_two_rounds_local_sni_anonymous_and_exact_template(self):
        for target in health.LOGIN_TARGETS:
            with self.subTest(target=target):
                self.pages['/team'] = (303, b'', f'Location: {target}\r\n'.encode())
                health.check(WINDOWS)
                self.assertEqual(self.paths, ROUND * 2)
                self.paths.clear()
        self.assertEqual(self.sleep.call_count, 3)
        self.assertGreaterEqual(health.INTERVAL, 10)
        self.alarm.assert_called_with(0)
        self.handler.assert_called_with(health.signal.SIGALRM, self.handler.return_value)

    def test_fails_closed_without_following_redirects_or_leaking_data(self):
        for path, values in [
            ('/team', (303,)),
            ('/team', (303, b'', b'Location: //private.invalid/login\r\n')),
            ('/team', (303, b'', b'Location: /login\r\nLocation: /login\r\n')),
            ('/team/api', (200, b'private roster')),
            ('/login', (302, b'', b'Location: /join\r\n')),
            ('/login', (200, PAGE + b'private')),
            ('/join', (200, PAGE, b'Content-Length: 9000\r\n')),
            ('/join', (200, b'private')),
            ('/join', (200, b'x' * (health.MAX_BYTES + 1))),
        ]:
            with self.subTest(path=path), patch.dict(self.pages, {path: values}):
                self.paths.clear()
                with self.assertRaises(health.CheckFailed) as caught:
                    health.check(PAGE)
                self.assertNotIn('private', str(caught.exception))
                self.assertEqual(self.paths, ROUND[:ROUND.index(path) + 1] * 2)

    def test_first_round_throttled_requires_two_further_successes(self):
        self.pages['/join'] = (429,)
        self.sleep.side_effect = lambda _: self.pages.update({'/join': (200, PAGE)})
        health.check(PAGE)
        self.assertEqual(self.paths, ROUND * 3)
        self.assertEqual(self.sleep.call_args_list, [call(health.INTERVAL)] * 2)

    def test_second_round_failure_cannot_count_as_stable(self):
        self.sleep.side_effect = lambda _: self.pages.update({'/join': (503,)})
        with self.assertRaisesRegex(health.CheckFailed, '503'):
            health.check(PAGE)
        self.assertEqual(self.paths, ROUND * 2)

    def test_tls_rejection_and_deadline_are_sanitized(self):
        for error in (ssl.SSLCertVerificationError('private'), TimeoutError('private'),
                      ValueError('private'), health._Deadline()):
            with self.subTest(error=type(error)):
                self.tls.wrap_socket.side_effect = error
                with self.assertRaises(health.CheckFailed) as caught:
                    health.check(PAGE)
                self.assertNotIn('private', str(caught.exception))
                self.assertFalse(self.paths)
                self.alarm.assert_called_with(0)

    def test_invalid_release_never_connects(self):
        for data in (b'', b'\xef\xbb\xbf', b'\xff', b'  ', b'x' * (health.MAX_BYTES + 1)):
            with self.assertRaises(health.CheckFailed):
                health.check(data)
        self.connect.assert_not_called()
