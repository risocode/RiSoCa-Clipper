"""Loopback checks, responses, and file ranges for the dashboard."""
from __future__ import annotations

from .dashboard_bridge import g, s

class HttpMixin:

    def log_message(self, _format, *args):
        return

    def _allowed_local_request(self) -> bool:
        peer = self.client_address[0]
        if peer not in {'127.0.0.1', '::1', '::ffff:127.0.0.1'}:
            self.send_error(403, 'Local access only')
            return False
        host = self.headers.get('Host', '').lower()
        if host not in {f"127.0.0.1:{g('PORT')}", f"localhost:{g('PORT')}"}:
            self.send_error(403, 'Unexpected host')
            return False
        origin = self.headers.get('Origin')
        if self.command == 'POST' and origin and (origin.lower() not in {f"http://127.0.0.1:{g('PORT')}", f"http://localhost:{g('PORT')}"}):
            self.send_error(403, 'Unexpected request origin')
            return False
        return True

    def _send(self, status: int, body: bytes, content_type: str='application/json; charset=utf-8'):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; media-src 'self' blob:; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path, content_type: str, download_name: str | None=None):
        size = path.stat().st_size
        requested = self.headers.get('Range', '')
        start, end, status = (0, size - 1, 200)
        match = g('re').fullmatch('bytes=(\\d*)-(\\d*)', requested)
        if match:
            left, right = match.groups()
            if left:
                start = int(left)
                end = min(size - 1, int(right)) if right else size - 1
            elif right:
                start = max(0, size - int(right))
            if start >= size or end < start:
                self.send_response(416)
                self.send_header('Content-Range', f'bytes */{size}')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(length))
        self.send_header('Accept-Ranges', 'bytes')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cache-Control', 'no-store')
        if download_name:
            self.send_header('Content-Disposition', g('_content_disposition')(download_name))
        if status == 206:
            self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        self.end_headers()
        if self.command == 'HEAD':
            return
        with path.open('rb') as file:
            file.seek(start)
            remaining = length
            while remaining:
                block = file.read(min(1024 * 1024, remaining))
                if not block:
                    break
                self.wfile.write(block)
                remaining -= len(block)

    def _json(self, status: int, value):
        self._send(status, g('json').dumps(value, ensure_ascii=False).encode('utf-8'))

    def _read_json(self, limit: int=64 * 1024):
        length = int(self.headers.get('Content-Length', '0'))
        if length < 1 or length > limit:
            raise ValueError('Request is empty or too large.')
        value = g('json').loads(self.rfile.read(length).decode('utf-8'))
        if not isinstance(value, dict):
            raise ValueError('Expected a JSON object.')
        return value

    def _redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header('Location', location)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', '0')
        self.end_headers()
