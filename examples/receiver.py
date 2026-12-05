"""A webhook receiver you can copy into your own backend. Standard library only.

It does the three checks every payment webhook endpoint needs:
  1. Signature: HMAC SHA256 of the RAW body with your webhook secret must
     match the signature header. Parse JSON only after this passes.
  2. Replay by id: remember event ids and drop one you have already seen.
     Gateways deliver at least once, so duplicates are normal, not attacks.
  3. Staleness: refuse events older than the window you remember ids for.
     Otherwise an attacker could replay an old, validly signed event after
     its id has fallen out of your memory. The window must be longer than
     the gateway's retry period (24 hours at Razorpay).

Run it on its own:  python3 examples/receiver.py   (listens on :9000)
"""

import hashlib
import hmac
import json
import os
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

SIG_HEADER = "X-MiniPay-Signature"   # Razorpay sends X-Razorpay-Signature
ID_HEADER = "X-MiniPay-Event-Id"     # Razorpay sends x-razorpay-event-id
WINDOW_SECONDS = 2 * 86400


class WebhookReceiver:
    def __init__(self, secret, now=time.time, window=WINDOW_SECONDS):
        self.secret = secret.encode()
        self.now = now          # pass a clock in, so tests and simulations control time
        self.window = window
        self.seen = {}          # event id -> when we accepted it. Use a database in production.
        self.log = []

    def handle(self, raw_body, headers):
        """Return (http_status, reason). raw_body is bytes, exactly as received."""
        headers = {k.lower(): v for k, v in headers.items()}
        expected = hmac.new(self.secret, raw_body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, headers.get(SIG_HEADER.lower(), "")):
            return self._out(400, "rejected: bad signature", None, None)
        event = json.loads(raw_body)
        event_id = headers.get(ID_HEADER.lower(), "")
        now = self.now()
        for old_id, at in list(self.seen.items()):
            if at < now - self.window:
                del self.seen[old_id]
        if event_id in self.seen:
            # 200, not 4xx: the gateway did its job, we just do not act twice.
            return self._out(200, "rejected: duplicate event id (replay), not processed again", event_id, event)
        if event.get("created_at", 0) < now - self.window:
            return self._out(400, "rejected: stale event (older than the replay window)", event_id, event)
        self.seen[event_id] = now
        return self._out(200, "accepted", event_id, event)

    def _out(self, status, reason, event_id, event):
        self.log.append({"at": self.now(), "status": status, "reason": reason, "event_id": event_id,
                         "event": event.get("event") if event else None})
        return status, reason


if __name__ == "__main__":
    receiver = WebhookReceiver(os.environ.get("MINIPAY_WEBHOOK_SECRET", "demo_webhook_secret"))

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            status, reason = receiver.handle(raw, dict(self.headers))
            print(status, reason, flush=True)
            self.send_response(status)
            self.end_headers()
            self.wfile.write(reason.encode())

    HTTPServer(("127.0.0.1", 9000), Handler).serve_forever()
