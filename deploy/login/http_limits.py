"""HTTP guardrails shared by the independently installed login and shop services."""
from http.server import ThreadingHTTPServer
import json
import math
import re
import signal
import threading


class BodyError(ValueError):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


def read_body(handler, limit, *, allow_empty=False):
    """Accept only an unambiguous byte count and consume exactly that many bytes."""
    lengths = []
    for name, value in handler.headers.items():
        if name.lower() == 'transfer-encoding':
            handler.close_connection = True
            raise BodyError(400, '不支持分块传输')
        if name.lower() == 'content-length':
            lengths.append(value.strip(' \t'))
    if not lengths and allow_empty:
        return b''
    if len(lengths) != 1 or not re.fullmatch('[0-9]+', lengths[0]):
        handler.close_connection = True
        raise BodyError(400, '请求长度无效')
    digits = lengths[0].lstrip('0') or '0'
    if len(digits) > len(str(limit)) or int(digits) > limit:
        handler.close_connection = True
        raise BodyError(413, '请求内容过长')
    size = int(digits)
    if not size:
        if allow_empty:
            return b''
        raise BodyError(400, '请求内容为空')
    try:
        data = handler.rfile.read(size)
    except TimeoutError:
        handler.close_connection = True
        raise BodyError(408, '读取请求超时') from None
    except OSError:
        handler.close_connection = True
        raise BodyError(400, '读取请求失败') from None
    if len(data) != size:
        handler.close_connection = True
        raise BodyError(400, '请求内容不完整')
    return data


def _finite(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError
    return number


def read_json(handler, limit):
    data = read_body(handler, limit)
    try:
        return json.loads(data.decode('utf-8'), parse_constant=_finite, parse_float=_finite)
    except (ValueError, RecursionError):
        raise BodyError(400, 'JSON 格式无效') from None


class BoundedHTTPServer(ThreadingHTTPServer):
    """Limit handler threads before spawning them. Timeouts cover idle I/O only."""
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, server_address, RequestHandlerClass, bind_and_activate=True, *,
                 max_workers=32, request_timeout=15, drain_timeout=30):
        if max_workers < 1 or request_timeout <= 0 or drain_timeout < 0:
            raise ValueError('HTTP 服务限额无效')
        self.max_workers = max_workers
        self.request_timeout = request_timeout
        self.drain_timeout = drain_timeout
        self._active = 0
        self._condition = threading.Condition()
        super().__init__(server_address, RequestHandlerClass, bind_and_activate)

    def process_request(self, request, client_address):
        request.settimeout(self.request_timeout)
        with self._condition:
            full = self._active >= self.max_workers
            if not full:
                self._active += 1
        if full:
            try:
                request.settimeout(0.1)
                request.sendall(b'HTTP/1.1 503 Service Unavailable\r\nRetry-After: 1\r\n'
                                b'Connection: close\r\nContent-Length: 0\r\n\r\n')
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._release()
            raise

    def _release(self):
        with self._condition:
            self._active -= 1
            if not self._active:
                self._condition.notify_all()

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._release()

    def server_close(self):
        super().server_close()
        with self._condition:
            self._condition.wait_for(lambda: self._active == 0, timeout=self.drain_timeout)

    def serve_until_stopped(self):
        """Main-thread service loop. Leave the context manager to drain accepted work."""
        stopping = False

        def stop(*_):
            nonlocal stopping
            stopping = True

        previous = signal.signal(signal.SIGTERM, stop)
        self.timeout = 0.25
        try:
            while not stopping:
                self.handle_request()
        finally:
            signal.signal(signal.SIGTERM, previous)
