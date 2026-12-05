"""Webhooks: events, signed deliveries and retries.

Every event is stored once with its exact body bytes, so a retry sends the
same bytes and the same signature. Headers on each delivery:

  X-MiniPay-Signature  hex HMAC SHA256 of the raw body, keyed with the
                       webhook secret (Razorpay: X-Razorpay-Signature)
  X-MiniPay-Event-Id   unique per event, the same on every retry, so the
                       receiver can drop duplicates (Razorpay: x-razorpay-event-id)

Delivery is at least once and order is not guaranteed, like Razorpay
(https://razorpay.com/docs/webhooks/validate-test). A non-2xx answer or no
answer within 5 seconds is a failure; retries back off exponentially for 24
hours from the event, then the webhook is disabled
(https://razorpay.com/docs/webhooks).
"""

import json

from . import config, signatures
from .clock import fmt

EVENTS = [
    "subscription.authenticated", "subscription.activated", "subscription.charged",
    "subscription.pending", "subscription.halted", "subscription.cancelled",
    "subscription.completed", "subscription.paused", "subscription.resumed", "subscription.updated",
    "payment.authorized", "payment.captured", "payment.failed", "order.paid",
    "refund.processed", "invoice.paid", "payment_link.paid", "settlement.processed",
]


def _err(*a, **k):
    from .engine import ApiError
    return ApiError(*a, **k)


class Webhooks:
    def create_webhook(self, url, secret, events=None):
        events = events or ["*"]
        bad = [e for e in events if e != "*" and e not in EVENTS]
        if bad:
            raise _err("Unknown events: " + ", ".join(bad), field="events")
        if not secret:
            raise _err("A webhook secret is required", field="secret")
        hook = self.new("webhook", "wh", url=url, events=events, active=True)
        self.store.meta_set("whsecret:" + hook["id"], secret)  # kept out of API responses
        return hook

    def emit(self, name, **entities):
        event = self.new("event", "evt", event=name, contains=list(entities))
        body = {"entity": "event", "account_id": "acc_minipay_test", "event": name,
                "contains": list(entities),
                "payload": {k: {"entity": v} for k, v in entities.items() if v is not None},
                "created_at": event["created_at"]}
        event["body"] = json.dumps(body, separators=(",", ":"))
        self.save(event)
        for hook in self.store.list("webhook", active=True):
            if "*" in hook["events"] or name in hook["events"]:
                d = self.new("delivery", "dlv", event_id=event["id"], event=name, webhook_id=hook["id"],
                             url=hook["url"], status="pending", attempts=[], next_attempt_at=self.now())
                self._attempt(d)
        return event

    def _attempt(self, d):
        event = self.get("event", d["event_id"])
        hook = self.get("webhook", d["webhook_id"])
        body = event["body"].encode()
        headers = {"Content-Type": "application/json",
                   "X-MiniPay-Signature": signatures.sign(body, self.store.meta_get("whsecret:" + hook["id"])),
                   "X-MiniPay-Event-Id": event["id"]}
        try:
            code = self.deliver(hook["url"], body, headers) if self.deliver else 0
        except Exception as e:  # timeouts and refused connections are failures too
            code = 0
            d.setdefault("errors", []).append(str(e)[:120])
        d["attempts"].append({"at": self.now(), "status": code})
        if 200 <= code < 300:
            d.update(status="delivered", next_attempt_at=None)
        else:
            wait = config.WEBHOOK_FIRST_RETRY_SECONDS * 2 ** (len(d["attempts"]) - 1)
            nxt = self.now() + wait
            if nxt > event["created_at"] + config.WEBHOOK_RETRY_WINDOW_SECONDS:
                d.update(status="failed", next_attempt_at=None)
                hook["active"] = False
                self.save(hook)
                self.log("webhook", f"{hook['url']} disabled after 24h of failed deliveries")
            else:
                d.update(status="retrying", next_attempt_at=nxt)
        self.save(d)

    def webhook_jobs(self):
        return [(d["next_attempt_at"], "webhook retry", lambda d=d: self._attempt(self.get("delivery", d["id"])))
                for d in self.store.list("delivery", status="retrying")]

    def delivery_log(self, limit=100):
        out = []
        for d in self.store.list("delivery")[-limit:]:
            out.append({"id": d["id"], "event": d["event"], "event_id": d["event_id"], "url": d["url"],
                        "status": d["status"],
                        "attempts": [f"{fmt(a['at'])} -> {a['status']}" for a in d["attempts"]]})
        return out
