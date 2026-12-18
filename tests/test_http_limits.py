"""Offline tests for the two separately installed HTTP entry points."""
from contextlib import closing
from email.message import Message
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
from io import BytesIO
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import signal
import sys
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'work'))
from http_limits import BodyError, BoundedHTTPServer, read_body, read_json


def request(data=b'', lengths=(), *, transfer=None):
    headers = Message()
    for value in lengths:
        headers['Content-Length'] = value
    if transfer is not None:
        headers['Transfer-Encoding'] = transfer
    return SimpleNamespace(headers=headers, rfile=BytesIO(data))


class BodyTests(unittest.TestCase):
    def test_independent_installations_share_the_same_checks(self):
        self.assertEqual((ROOT/'work/http_limits.py').read_bytes(),
                         (ROOT/'deploy/login/http_limits.py').read_bytes())

    def test_binary_and_optional_empty_body(self):
        self.assertEqual(read_body(request(b'\x00\xff', ['02']), 2), b'\x00\xff')
        for headers in ([], ['0']):
            self.assertEqual(read_body(request(lengths=headers), 5, allow_empty=True), b'')
            with self.assertRaises(BodyError):
                read_body(request(lengths=headers), 5)
        self.assertEqual(read_json(request(b'{}', ['2']), 2), {})

    def test_reject_ambiguous_or_invalid_framing_before_reading(self):
        for lengths in [['+2'], ['-2'], ['2, 2'], ['2', '2'], ['2', '3'], [''], ['2 0']]:
            with self.subTest(lengths=lengths):
                r = request(b'{}', lengths)
                with self.assertRaises(BodyError) as exc:
                    read_body(r, 4, allow_empty=True)
                self.assertEqual(exc.exception.status, 400)
                self.assertTrue(r.close_connection)
                self.assertEqual(r.rfile.tell(), 0)
        for lengths in ([], ['2']):
            with self.assertRaises(BodyError):
                read_body(request(b'{}', lengths, transfer='chunked'), 4, allow_empty=True)
        for size in ['5', '9'*5000]:
            with self.assertRaises(BodyError) as exc:
                read_body(request(lengths=[size]), 4)
            self.assertEqual(exc.exception.status, 413)

    def test_short_or_invalid_json_and_timeout(self):
        with self.assertRaises(BodyError) as exc:
            read_json(request(b'{}', ['3']), 10)
        self.assertEqual(exc.exception.status, 400)
        for data in [b'\xff', b'{"a":', b'NaN', b'Infinity', b'1e400']:
            with self.subTest(data=data), self.assertRaises(BodyError):
                read_json(request(data, [str(len(data))]), 100)
        r = request(lengths=['1'])
        r.rfile = Mock()
        r.rfile.read.side_effect = TimeoutError
        with self.assertRaises(BodyError) as exc:
            read_body(r, 50)
        self.assertEqual(exc.exception.status, 408)
        self.assertTrue(r.close_connection)


class ServerTests(unittest.TestCase):
    def test_full_server_returns_busy_then_recovers(self):
        started = threading.Event()
        release = threading.Event()
        done = threading.Event()
        timeouts = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                timeouts.append(self.connection.gettimeout())
                started.set()
                release.wait(4)
                self.send_response(204)
                self.end_headers()

        class Server(BoundedHTTPServer):
            def process_request_thread(self, *args):
                try:
                    super().process_request_thread(*args)
                finally:
                    done.set()

        with Server(('127.0.0.1', 0), Handler, max_workers=1, request_timeout=2) as server:
            def client():
                return closing(HTTPConnection(*server.server_address, timeout=3))

            worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
            worker.start()
            try:
                with client() as first:
                    first.request('GET', '/')
                    self.assertTrue(started.wait(2))
                    with client() as second:
                        second.request('GET', '/')
                        response = second.getresponse()
                        self.assertEqual(response.status, 503)
                        self.assertEqual(response.getheader('Retry-After'), '1')
                    release.set()
                    self.assertEqual(first.getresponse().status, 204)
                    self.assertTrue(done.wait(2))
                with client() as third:
                    third.request('GET', '/')
                    self.assertEqual(third.getresponse().status, 204)
                self.assertEqual(timeouts, [2, 2])
            finally:
                release.set()
                server.shutdown()
                worker.join(2)

    def test_thread_creation_failure_releases_capacity(self):
        with BoundedHTTPServer(('127.0.0.1', 0), BaseHTTPRequestHandler,
                               max_workers=1, drain_timeout=0) as server:
            with patch('threading.Thread.start', side_effect=RuntimeError):
                with self.assertRaises(RuntimeError):
                    server.process_request(Mock(), ('127.0.0.1', 1))
            self.assertEqual(server._active, 0)

    def test_close_gives_requests_a_bounded_grace_period(self):
        finished = threading.Event()
        draining = threading.Event()
        server = BoundedHTTPServer(('127.0.0.1', 0), BaseHTTPRequestHandler, drain_timeout=1)

        def finish(*args):
            draining.wait(2)
            finished.set()

        wait = server._condition.wait_for

        def on_close(predicate, *, timeout):
            self.assertEqual(timeout, 1)
            self.assertFalse(predicate())
            draining.set()
            return wait(predicate, timeout)

        with patch.object(server, 'finish_request', side_effect=finish), \
             patch.object(server._condition, 'wait_for', side_effect=on_close):
            server.process_request(Mock(), ('127.0.0.1', 1))
            server.server_close()
        self.assertTrue(finished.is_set())
        self.assertEqual(server._active, 0)

    def test_termination_stops_accepting_and_restores_handler(self):
        with BoundedHTTPServer(('127.0.0.1', 0), BaseHTTPRequestHandler) as server:
            previous = signal.getsignal(signal.SIGTERM)
            def stop():
                signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            with patch.object(server, 'handle_request', side_effect=stop) as handle:
                server.serve_until_stopped()
                handle.assert_called_once()
            self.assertEqual(signal.getsignal(signal.SIGTERM), previous)


class ShopRequestTests(unittest.TestCase):
    def submit(self, path, data, lengths, *, transfer=None):
        import serve_dashboard as app
        handler = app.Handler.__new__(app.Handler)
        req = request(data, lengths, transfer=transfer)
        handler.path = path
        handler.rfile = req.rfile
        handler.headers = req.headers
        handler.headers['Host'] = app.HOST
        handler.headers['Origin'] = 'http://' + app.HOST
        handler.headers['X-Dashboard'] = 'sync'
        handler.reply = Mock()
        with patch.object(app, 'PRIMARY', True), patch.object(app, 'persist'), \
             patch.dict(os.environ, PDD_MANAGED_DESKTOP='0'), patch.dict(app.state, busy=False):
            handler.do_POST()
        return handler.reply.call_args.args[0]

    def test_short_reads_never_start_writes(self):
        import serve_dashboard as app
        with patch.object(app.account_manager, 'add') as add, \
             patch.object(app.profit_store, 'save') as save, \
             patch.object(app.account_manager, 'start_task') as start:
            for path in ['/accounts/add', '/profit/save', '/sync/full']:
                self.assertEqual(self.submit(path, b'{}', ['3']), 400)
                self.assertEqual(self.submit(path, b'{}', ['2'], transfer='chunked'), 400)
                self.assertEqual(self.submit(path, b'{}', ['99999']), 413)
            add.assert_not_called()
            save.assert_not_called()
            start.assert_not_called()

    def test_sync_accepts_existing_empty_requests(self):
        import serve_dashboard as app
        with patch.object(app.account_manager, 'start_task') as start:
            self.assertEqual(self.submit('/sync/full', b'', []), 202)
            self.assertEqual(self.submit('/sync/today', b'', ['0']), 202)
            self.assertEqual(self.submit('/sync', b'{}', ['2']), 202)
            self.assertEqual(start.call_count, 3)

    def test_managed_preflight_only_reports_busy(self):
        import serve_dashboard as app
        handler = app.Handler.__new__(app.Handler)
        handler.command = 'GET'
        handler.path = '/status'
        handler.headers = {'Host':app.HOST}
        handler.reply = Mock()
        handler.send_error = Mock()
        with patch.dict(os.environ, PDD_MANAGED_DESKTOP='1', PDD_ACCOUNT_ID=''), \
             patch.object(app, 'PRIMARY', True), patch.dict(app.state, busy=True, message='hidden'):
            handler.do_GET()
            self.assertEqual(json.loads(handler.reply.call_args.args[1]), {'busy':True})
            handler.path = '/accounts/data'
            handler.do_GET()
            handler.send_error.assert_called_once_with(403)
            handler.send_error.reset_mock()
            handler.command = 'POST'
            handler.path = '/sync/full'
            handler.do_POST()
            handler.send_error.assert_called_once_with(403)
