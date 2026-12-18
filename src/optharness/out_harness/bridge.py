"""Task-scoped loopback API bridge. It never executes tools or runs an agent loop."""
from contextlib import nullcontext
from contextvars import copy_context
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import secrets
from socketserver import ThreadingMixIn, UnixStreamServer
import threading

from optharness.models import ModelError, Usage
from .protocols import get_protocol
from .protocols.base import ProtocolError


class ModelBridge:
    def __init__(self, model, *, phase, sample_id, source='anthropic_messages', target='openai_chat', max_calls=100, tool_handler=None, socket_path=None):
        self.model = model
        self.phase = phase
        self.sample_id = sample_id
        self.source = get_protocol(source)
        self.target = get_protocol(target)
        self.max_calls = max_calls
        self.calls = 0
        self.usage = Usage()
        self.error = None
        self.token = secrets.token_urlsafe(32)
        self.lock = threading.Lock()
        self.tool_handler = tool_handler
        self.context = copy_context()
        self.socket_path = socket_path

    def complete(self, payload):
        request = self.source.decode_request(payload)
        params = self.target.encode_request(request)
        messages = params.pop('messages')
        context = (self.model.task_context(self.phase, self.sample_id)
                   if hasattr(self.model, 'task_context') else nullcontext())
        with self.lock:
            if self.error is not None:
                raise self.error
            if self.calls >= self.max_calls:
                raise ModelError('External Harness model-call limit reached', 'loop_limit')
            self.calls += 1
            try:
                with context:
                    message, usage = self.model.complete(messages, _return_message=True, **params)
            except Exception as exc:
                self.error = exc
                self.usage.add(getattr(exc, 'usage', Usage()))
                raise
            self.usage.add(usage)
        message = self.target.decode_response(message)
        return self.source.encode_response(message, usage, self.model.model), request.stream

    def __enter__(self):
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                super().setup()
                self.connection.settimeout(30)

            def log_message(self, *args):
                pass

            def send_json(self, status, value):
                body = json.dumps(value, ensure_ascii=False).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                credential = self.headers.get('x-api-key') or self.headers.get('Authorization', '').removeprefix('Bearer ')
                if not hmac.compare_digest(credential, bridge.token):
                    self.send_json(401, {'type': 'error', 'error': {'type': 'authentication_error', 'message': 'Invalid bridge token'}})
                    return
                try:
                    path = self.path.split('?', 1)[0]
                    if path == '/project-tool' and bridge.tool_handler is not None:
                        length = int(self.headers.get('Content-Length', '0'))
                        if not 0 < length <= 1024 * 1024:
                            raise ProtocolError('Invalid tool request size')
                        self.send_json(200, bridge.tool_handler(json.loads(self.rfile.read(length))))
                        return
                    if path not in ('/v1/messages', '/messages', '/v1/chat/completions', '/chat/completions'):
                        self.send_json(404, {'type': 'error', 'error': {'type': 'invalid_request_error', 'message': 'Unsupported bridge endpoint'}})
                        return
                    length = int(self.headers.get('Content-Length', '0'))
                    if not 0 < length <= 16 * 1024 * 1024:
                        raise ProtocolError('Request size must be between 1 byte and 16 MiB')
                    payload = json.loads(self.rfile.read(length))
                    result, stream = bridge.context.copy().run(bridge.complete, payload)
                    if not stream:
                        self.send_json(200, result)
                        return
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.send_header('Cache-Control', 'no-cache')
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    for event in bridge.source.stream_response(result):
                        encoded = json.dumps(event, ensure_ascii=False)
                        prefix = f"event: {event['type']}\n" if 'type' in event else ''
                        self.wfile.write(f"{prefix}data: {encoded}\n\n".encode())
                        self.wfile.flush()
                    if bridge.source.__class__.__name__ == 'OpenAIProtocol':
                        self.wfile.write(b'data: [DONE]\n\n')
                    self.close_connection = True
                except (BrokenPipeError, ConnectionResetError):
                    return
                except Exception as exc:
                    bridge.error = exc
                    category = getattr(exc, 'category', 'request')
                    status = 401 if category == 'auth' else 429 if category == 'rate_limit' else 400
                    # Only project-client errors have already had credentials redacted.
                    message = str(exc) if isinstance(exc, (ModelError, ProtocolError)) else type(exc).__name__
                    self.send_json(status, {'type': 'error', 'error': {'type': 'invalid_request_error', 'message': message}})

        if self.socket_path is None:
            self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            self.url = f'http://127.0.0.1:{self.server.server_port}'
        else:
            class UnixHTTPServer(ThreadingMixIn, UnixStreamServer):
                pass

            self.server = UnixHTTPServer(str(self.socket_path), Handler)
        self.server.daemon_threads = False  # Join in-flight model calls before reading final usage.
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .05}, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
