"""Bounded connection recovery before the first model HTTP request write."""
from __future__ import annotations

import http.client
import socket
import ssl
import time
import urllib.request

MAX_CONNECTION_ATTEMPTS = 3


class ConnectionTrace:
    def __init__(self, observer=None, *, recovery=None, before_write=None):
        self.started = time.monotonic()
        self.phase = 'open'
        self.request_write_started = False
        self.attempts = []
        self.observer = observer
        self.recovery = recovery
        self.before_write = before_write
        self.transfer_deadline = None

    def stage(self, phase):
        self.phase = phase
        if self.attempts:
            self.attempts[-1]['stages'].append(dict(phase=phase, elapsed_seconds=time.monotonic()-self.started))

    def begin(self):
        number = len(self.attempts)+1
        if (self.recovery is None and number > MAX_CONNECTION_ATTEMPTS) or self.request_write_started:
            raise OSError('Connection retry is outside the pre-send boundary.')
        # The native observer durably reserves a network attempt first.
        if self.observer:
            self.observer('prepared', number)
        self.attempts.append(dict(attempt=number, stages=[], outcome='pending'))

    def finish(self, outcome, error=None):
        item = self.attempts[-1]
        item.update(outcome=outcome, elapsed_seconds=time.monotonic()-self.started)
        if error is not None:
            item['error'] = dict(type=type(error).__name__, errno=getattr(error,'errno',None), phase=self.phase)
        if self.observer:
            self.observer(outcome, item['attempt'])


def transient_connection_error(error):
    if isinstance(error, ssl.SSLCertVerificationError):
        return False
    return (isinstance(error, (TimeoutError, ConnectionError, ssl.SSLEOFError))
            or isinstance(error, socket.gaierror) and error.errno == socket.EAI_AGAIN
            or getattr(error,'errno',None) in {101, 110, 111, 113, 10051, 10060, 10061, 10065})


class TrackedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, trace, **kwargs):
        super().__init__(*args, **kwargs)
        self.trace = trace
        self._create_connection = self._connect_socket
        self._in_tunnel = False
        self._deadline = None

    def _remaining(self):
        deadline = self._deadline
        if self.trace.transfer_deadline is not None:
            deadline = min(deadline, self.trace.transfer_deadline)
        remaining = deadline-time.monotonic()
        if remaining <= 0:
            raise TimeoutError('Connection deadline exhausted.')
        return remaining

    def _connect_socket(self, address, timeout, source_address):
        self.trace.stage('dns')
        # The OS resolver itself is synchronous and cannot be cancelled here.
        # Its elapsed time still consumes the shared deadline before any socket
        # or model request is allowed to proceed.
        addresses = socket.getaddrinfo(*address, type=socket.SOCK_STREAM)
        if not addresses:
            raise socket.gaierror(socket.EAI_NONAME, 'No address returned.')
        family, socktype, proto, _, destination = addresses[(len(self.trace.attempts)-1) % len(addresses)]
        self.trace.stage('tcp_connect')
        sock = socket.socket(family,socktype,proto)
        try:
            sock.settimeout(self._remaining())
            if source_address:
                sock.bind(source_address)
            sock.connect(destination)
            return sock
        except BaseException:
            sock.close()
            raise

    def _tunnel(self):
        self.trace.stage('proxy_connect')
        self._in_tunnel = True
        try:
            return super()._tunnel()
        finally:
            self._in_tunnel = False

    def connect(self):
        if self._deadline is None:
            self._deadline = time.monotonic()+self.timeout
        while True:
            self._remaining()
            if self.trace.recovery is not None:
                remaining = self.trace.recovery.before_attempt()
                self._deadline = min(self._deadline, time.monotonic()+min(self.timeout, remaining if remaining is not None else self.timeout))
            self._remaining()
            self.trace.begin()
            try:
                http.client.HTTPConnection.connect(self)
                self.trace.stage('tls')
                self.sock.settimeout(self._remaining())
                self.sock = self._context.wrap_socket(self.sock, server_hostname=self._tunnel_host or self.host)
            except OSError as error:
                if self.sock is not None:
                    self.sock.close()
                    self.sock = None
                self.trace.finish('failed', error)
                if self.trace.recovery is not None:
                    self.trace.recovery.finish('failed', error)
                    if self.trace.recovery.can_retry(error):
                        continue
                if (self.trace.request_write_started or len(self.trace.attempts) >= MAX_CONNECTION_ATTEMPTS
                        or not transient_connection_error(error) or time.monotonic() >= self._deadline):
                    raise
                time.sleep(min(0.25, self._remaining()))
                continue
            self.trace.finish('success')
            if self.trace.recovery is not None:
                self.trace.recovery.finish('success')
            # Connection, writes, headers and body share the transfer deadline.
            self.sock.settimeout(self._remaining())
            return

    def send(self, data):
        if self.sock is None:
            self.connect()
        if not self._in_tunnel:
            if not self.trace.request_write_started and self.trace.before_write is not None:
                self.trace.before_write()
            # Mark BEFORE sendall: a write error may already have sent bytes.
            self.trace.request_write_started = True
            self.trace.stage('request_write')
        self.sock.settimeout(self._remaining())
        return super().send(data)

    def getresponse(self):
        self.sock.settimeout(self._remaining())
        self.trace.stage('response_headers')
        return super().getresponse()


class TrackedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, trace):
        super().__init__()
        self.trace = trace

    def https_open(self, request):
        def connection(*args, **kwargs):
            return TrackedHTTPSConnection(*args, trace=self.trace, **kwargs)
        return self.do_open(connection, request, context=self._context)


class NoModelRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A redirect would submit a second request after the first was sent.
        return None
