"""Try a web project that only works from an address, such as one with JavaScript modules or workers.

A small server on this PC hands out the files of one project, read only, to this PC only. Hidden files, Formics' own and the code graph
are left out, the page can not reach the internet, and versions that wait for a review take the place of the old ones. It ends with
Formics. tryout.py uses it when the locked copy is not enough."""
import mimetypes
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

TYPES = {'.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css', '.html': 'text/html', '.htm': 'text/html', '.json': 'application/json', '.svg': 'image/svg+xml',
         '.wasm': 'application/wasm', '.ogg': 'audio/ogg', '.mp3': 'audio/mpeg', '.wav': 'audio/wav', '.glb': 'model/gltf-binary', '.woff2': 'font/woff2'}
POLICY = ("default-src 'self' data: blob:; script-src 'self' 'unsafe-inline' 'unsafe-eval' blob:; style-src 'self' 'unsafe-inline'; connect-src 'self' data: blob:; "
          "worker-src 'self' blob:; form-action 'none'; base-uri 'self'; frame-ancestors 'none'")
_RUNNING, _LOCK = {}, threading.Lock()


class _Files(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self.do_GET(False)

    def do_GET(self, body=True):
        # Only this address: another website must not reach the files under a name of its own.
        if self.headers.get('Host') != f'127.0.0.1:{self.server.server_port}':
            return self.answer(403, b'', 'text/plain', body)
        path = unquote(urlsplit(self.path).path).lstrip('/')
        path = path+'index.html' if not path or path.endswith('/') else path
        raw = self.server.find(path)
        if raw is None:
            return self.answer(404, b'Not found', 'text/plain', body)
        kind = TYPES.get(Path(path).suffix.lower()) or mimetypes.guess_type(path)[0] or 'application/octet-stream'
        self.answer(200, raw, kind+('; charset=utf-8' if kind.startswith('text/') or kind.endswith('json') else ''), body)

    def answer(self, code, raw, kind, body):
        self.send_response(code)
        for k, v in (('Content-Type', kind), ('Content-Length', str(len(raw))), ('Cache-Control', 'no-store'), ('X-Content-Type-Options', 'nosniff'),
                     ('Content-Security-Policy', POLICY), ('Referrer-Policy', 'no-referrer'), ('Cross-Origin-Resource-Policy', 'same-origin')):
            self.send_header(k, v)
        self.end_headers()
        if body:
            try:
                self.wfile.write(raw)
            except OSError:
                pass


def finder(repo, waiting):
    """path -> bytes, or None. waiting(): {path: bytes} of versions that wait for a review."""
    root = Path(repo).resolve()
    def find(path):
        parts = path.split('/')
        if not path or re.search(r'[\\:\x00-\x1f]', path) or any(p in ('', '..') or p.startswith('.') for p in parts) or parts[0].lower() == 'graphify-out' \
                or path.lower() in ('claude.md', 'agents.md'):
            return None
        new = waiting().get(path)
        if new is not None:
            return new
        try:
            p = (root/path).resolve()
            return p.read_bytes() if p.is_relative_to(root) and p.is_file() and p.stat().st_size <= 512*1024**2 else None
        except OSError:
            return None
    return find


def address(store, repo):
    """Where the project can be opened now. One server for each project, as long as Formics runs."""
    from . import reviews
    def waiting():
        s = store.read()
        return {r['path']: store.get(r['stage']) for r in reviews.pending(s).values() if r.get('stage') and r.get('path')}
    with _LOCK:
        server = _RUNNING.get(str(repo))
        if not server:
            server = _RUNNING[str(repo)] = ThreadingHTTPServer(('127.0.0.1', 0), _Files)
            server.daemon_threads = True
            server.find = finder(repo, waiting)
            threading.Thread(target=server.serve_forever, daemon=True).start()
        return f'http://127.0.0.1:{server.server_port}/'


def stop(repo):
    with _LOCK:
        server = _RUNNING.pop(str(repo), None)
    if server:
        server.shutdown()
        server.server_close()
