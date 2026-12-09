"""Opt-in LAN remote. HTTP handlers never call Tk or the Muse workers."""
import hmac
import json
import queue
import secrets
import socket
import threading
from urllib.parse import parse_qs, urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class MobileControl:
    PORT = 8765

    def __init__(self, data_root: Path | None = None):
        # Keep pairing valid across PC restarts so the phone can reconnect
        # without requiring another manual copy/paste.
        token_file = (data_root or Path.home() / '.local' / 'share' /
                      'MuseVideoParallelStudio') / 'mobile_pairing.json'
        self.token = self._load_token(token_file)
        self.commands = queue.Queue(maxsize=16)
        self.snapshot = b'{}'
        self.screenshots = {}
        self.command_results = {}
        remote = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def setup(self):
                self.request.settimeout(4)
                super().setup()

            def send_data(self, status, data, content_type='application/json'):
                self.send_response(status)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(data)))
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Referrer-Policy', 'no-referrer')
                self.end_headers()
                self.wfile.write(data)

            def authorized(self):
                return hmac.compare_digest(
                    self.headers.get('Authorization', '').encode(),
                    ('Bearer ' + remote.token).encode())

            def do_GET(self):
                parsed = urlparse(self.path)
                if self.path == '/':
                    self.send_data(200, Path(__file__).with_name('mobile.html').read_bytes(),
                                   'text/html; charset=utf-8')
                elif parsed.path == '/status' and self.authorized():
                    self.send_data(200, remote.snapshot)
                elif parsed.path == '/screenshot' and self.authorized():
                    query = parse_qs(parsed.query)
                    tab = query.get('tab', [''])[0]
                    request_id = query.get('id', [''])[0]
                    result = remote.screenshots.get(tab)
                    if result is None or result[0] != request_id or result[1] is None:
                        self.send_data(404, b'{}')
                    elif isinstance(result[1], str):
                        self.send_data(409, result[1].encode('utf-8'), 'text/plain; charset=utf-8')
                    else:
                        self.send_data(200, result[1], 'image/png')
                elif parsed.path == '/command-result' and self.authorized():
                    request_id = parse_qs(parsed.query).get('id', [''])[0]
                    result = remote.command_results.get(request_id)
                    if result is None:
                        self.send_data(404, b'{}')
                    else:
                        self.send_data(200, json.dumps(result, ensure_ascii=False).encode('utf-8'))
                else:
                    self.send_data(403, b'{}')

            def do_POST(self):
                if self.path != '/command' or not self.authorized():
                    self.send_data(403, b'{}')
                    return
                data = None
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    if not 0 < size <= 65536:
                        raise ValueError()
                    data = json.loads(self.rfile.read(size))
                    if not isinstance(data, dict) or data.get('action') not in (
                        'run', 'pause', 'account', 'stop', 'open_chrome',
                        'select_tab', 'reset', 'screenshot', 'send_text', 'backup_account',
                        'toggle_chain', 'toggle_parallel', 'open_all_chrome'
                    ):
                        raise ValueError()
                    if any(not isinstance(data.get(field, ''), str) for field in ('tab', 'account')):
                        raise ValueError()
                    if data['action'] == 'screenshot':
                        request_id = data.get('request_id')
                        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 64:
                            raise ValueError()
                    if data['action'] == 'send_text':
                        request_id = data.get('request_id')
                        text = data.get('text')
                        if (not isinstance(request_id, str) or not 1 <= len(request_id) <= 64
                                or not isinstance(text, str) or not text.strip() or len(text) > 12000):
                            raise ValueError()
                        remote.command_results[request_id] = None
                        if len(remote.command_results) > 100:
                            for old_id in list(remote.command_results)[:-75]:
                                remote.command_results.pop(old_id, None)
                    remote.commands.put_nowait(data)
                except (ValueError, queue.Full):
                    if (isinstance(data, dict) and data.get('action') == 'send_text'
                            and isinstance(data.get('request_id'), str)):
                        remote.command_results.pop(data.get('request_id', ''), None)
                    self.send_data(400, b'{}')
                    return
                self.send_data(202, b'{}')

        self.server = ThreadingHTTPServer(('0.0.0.0', self.PORT), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @staticmethod
    def _load_token(token_file: Path) -> str:
        try:
            token = json.loads(token_file.read_text(encoding='utf-8')).get('token', '')
            if isinstance(token, str) and len(token) == 32 and all(
                    char.isalnum() or char in '-_' for char in token):
                return token
        except (OSError, ValueError, AttributeError):
            pass
        token = secrets.token_urlsafe(24)
        token_file.parent.mkdir(parents=True, exist_ok=True)
        temporary = token_file.with_suffix('.tmp')
        temporary.write_text(json.dumps({'token': token}), encoding='utf-8')
        temporary.replace(token_file)
        return token

    def url(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            try:
                probe.connect(('192.0.2.1', 9))
                host = probe.getsockname()[0]
            except OSError:
                host = socket.gethostbyname(socket.gethostname())
        return f'http://{host}:{self.server.server_port}/#{self.token}'

    def close(self):
        self.server.shutdown()
        self.server.server_close()
