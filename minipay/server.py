"""Local HTTP server. Run with:  python3 -m minipay.server

Port from MINIPAY_PORT (default 8090), database from MINIPAY_DB
(default minipay.db). Test mode only: no real money, no real gateway.
"""

import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .api import App
from .engine import Engine
from .store import SqliteStore

_app = None


def get_app():
    """One App per process. Vercel calls this on every request; locally it is built once."""
    global _app
    if _app is None:
        _app = App(Engine(SqliteStore(os.environ.get("MINIPAY_DB", "minipay.db"))))
    return _app


class Handler(BaseHTTPRequestHandler):
    server_version = "mini-pay/0.1"

    def log_message(self, fmt, *args):
        if os.environ.get("MINIPAY_QUIET") != "1":
            super().log_message(fmt, *args)  # logs the request line only, never bodies

    def _run(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        status, headers, out = get_app().handle(self.command, self.path, dict(self.headers), body)
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    do_GET = do_POST = do_PATCH = do_DELETE = _run

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS")
        self.end_headers()


def main():
    port = int(os.environ.get("MINIPAY_PORT", "8090"))
    get_app()
    print(f"mini-pay (TEST MODE) on http://127.0.0.1:{port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
