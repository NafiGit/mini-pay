"""Vercel entry point. Vercel's Python runtime serves a class named `handler`
that extends BaseHTTPRequestHandler, so we reuse the local server's handler.

Storage is SQLite in /tmp, the only writable place on Vercel. It is wiped on
every cold start and not shared between instances, so the demo data resets
often. That is fine for a teaching demo and wrong for anything real.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("MINIPAY_DB", "/tmp/minipay.db")
os.environ.setdefault("MINIPAY_QUIET", "1")

from minipay.server import Handler  # noqa: E402


class handler(Handler):
    pass
