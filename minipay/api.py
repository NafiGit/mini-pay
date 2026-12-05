"""HTTP routing with no web framework, so the same code runs everywhere.

App.handle(method, path, headers, body) returns (status, headers, body).
server.py wraps it in http.server for local runs; api/index.py wraps it for
Vercel. Nothing here knows which one is calling.

Three groups of routes:
  /v1/...        the merchant API, HTTP basic auth with key id and secret
  /checkout/...  what the checkout widget calls, public key id only
  /demo/...      a pretend merchant backend for static/merchant-demo.html
"""

import base64
import json
import mimetypes
import os
import re
import urllib.request
from urllib.parse import parse_qs, urlparse

from . import config, network, signatures
from .clock import fmt
from .engine import ApiError, Engine

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(ROOT, "static")
HIDDEN = ("instrument", "body")  # internal fields never sent out

LISTS = {"plans": "plan", "customers": "customer", "subscriptions": "subscription", "invoices": "invoice",
         "orders": "order", "payments": "payment", "refunds": "refund", "payment_links": "payment_link",
         "settlements": "settlement", "webhooks": "webhook", "offers": "offer", "mandates": "mandate",
         "addons": "addon"}


def public(obj):
    if isinstance(obj, list):
        return [public(o) for o in obj]
    if isinstance(obj, dict):
        return {k: public(v) for k, v in obj.items() if k not in HIDDEN}
    return obj


def collection(items):
    return {"entity": "collection", "count": len(items), "items": public(items)}


class App:
    def __init__(self, engine=None):
        from examples.receiver import WebhookReceiver
        self.engine = engine or Engine()
        if self.engine.deliver is None:
            self.engine.deliver = self.deliver
        self.receiver = WebhookReceiver(config.DEMO_WEBHOOK_SECRET, now=self.engine.now)
        self.seed_demo()

    def seed_demo(self):
        """Plans and a webhook for the demo pages. Runs once per store."""
        e = self.engine
        if e.store.meta_get("demo"):
            return
        monthly = e.create_plan("monthly", 1, {"name": "Pro Monthly", "amount": 49900})
        plus = e.create_plan("monthly", 1, {"name": "Pro Plus Monthly", "amount": 99900})
        e.create_webhook("/demo/webhook", config.DEMO_WEBHOOK_SECRET, ["*"])
        e.store.meta_set("demo", {"plan_id": monthly["id"], "plus_plan_id": plus["id"]})

    def deliver(self, url, body, headers):
        """Webhook transport. A path like /demo/webhook is delivered in process
        (handy on Vercel); a full URL gets a real POST with a 5 second timeout."""
        if url.startswith("/"):
            return self.handle("POST", url, headers, body)[0]
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=config.WEBHOOK_TIMEOUT_SECONDS) as r:
                return r.status
        except urllib.error.HTTPError as err:
            return err.code

    # entry point

    def handle(self, method, raw_path, headers, body=b""):
        url = urlparse(raw_path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        path = url.path.rstrip("/") or "/"
        headers = {k.lower(): v for k, v in headers.items()}
        try:
            with self.engine.store.lock:
                if path.startswith("/v1/"):
                    self.auth(headers)
                    return self.json(self.v1(method, path[4:], q, self.body(body)))
                if path.startswith("/checkout/api/"):
                    return self.json(self.checkout_api(method, path[14:], q, self.body(body)))
                if path.startswith("/demo/"):
                    return self.demo(method, path[6:], q, headers, body)
                if path == "/dashboard/data":
                    return self.json(self.dashboard_data())
            return self.static_route(path)
        except ApiError as err:
            return self.json(err.to_json(), err.status)
        except (ValueError, KeyError, TypeError) as err:
            return self.json(ApiError(f"Bad request: {err}").to_json(), 400)

    def body(self, raw):
        return json.loads(raw) if raw else {}

    def json(self, obj, status=200):
        return status, {"Content-Type": "application/json"}, json.dumps(public(obj), indent=2).encode()

    def auth(self, headers):
        h = headers.get("authorization", "")
        if not h.startswith("Basic "):
            raise ApiError("Authentication failed: send key id and secret as HTTP basic auth", 401)
        key_id, _, secret = base64.b64decode(h[6:]).decode().partition(":")
        if key_id.startswith("mp_live_") and not config.LIVE_MODE_ENABLED:
            raise ApiError("Live mode is disabled: mini-pay is test mode only", 400)
        if key_id != config.KEY_ID or not signatures.hmac.compare_digest(secret, config.KEY_SECRET):
            raise ApiError("Authentication failed", 401)

    # merchant API

    def v1(self, method, path, q, b):
        e = self.engine
        parts = path.split("/")
        if parts[0] == "_sim":
            if method == "POST" and parts[1:] == ["advance"]:
                secs = int(b.get("seconds", 0)) + int(float(b.get("days", 0)) * 86400)
                return {**e.advance(secs), "now_utc": fmt(e.now())}
            return {"now": e.now(), "now_utc": fmt(e.now())}
        if parts[0] not in LISTS:
            raise ApiError("No such endpoint", 404)
        kind = LISTS[parts[0]]
        if len(parts) == 1 and method == "GET":
            return collection(e.store.list(kind, **{k: v for k, v in q.items() if k.endswith("_id")}))
        if len(parts) == 1 and method == "POST":
            return self.create(parts[0], b)
        if parts[0] == "webhooks" and parts[1] == "deliveries":
            return {"entity": "collection", "items": e.delivery_log()}
        obj_id = parts[1]
        action = parts[2] if len(parts) > 2 else None
        if action is None and method == "GET":
            return e.get(kind, obj_id)
        if kind == "subscription":
            if method == "PATCH" and action is None:
                return e.update(obj_id, b.get("plan_id"), b.get("quantity"), b.get("schedule_change_at", "now"))
            if action == "cancel":
                return e.cancel(obj_id, bool(int(b.get("cancel_at_cycle_end", 0))))
            if action == "pause":
                return e.pause(obj_id)
            if action == "resume":
                return e.resume(obj_id)
            if action == "addons":
                return e.create_addon(obj_id, b["item"], b.get("quantity", 1))
        if kind == "payment" and action == "capture":
            return e.capture(obj_id, b["amount"])
        if kind == "payment" and action == "refund":
            return e.refund(obj_id, b.get("amount"), b.get("notes"))
        if kind == "order" and action == "payments":
            return collection(e.store.list("payment", order_id=obj_id))
        raise ApiError("No such endpoint", 404)

    def create(self, resource, b):
        e = self.engine
        if resource == "plans":
            return e.create_plan(b["period"], b.get("interval", 1), b["item"], b.get("notes"))
        if resource == "customers":
            return e.create_customer(b["name"], b.get("email", ""), b.get("contact", ""), b.get("notes"))
        if resource == "subscriptions":
            return e.create_subscription(b["plan_id"], b["total_count"], b.get("customer_id"),
                                         b.get("quantity", 1), b.get("start_at"), b.get("expire_by"),
                                         b.get("offer_id"), b.get("notes"))
        if resource == "offers":
            return e.create_offer(b["name"], b["type"], b["value"], b.get("cycles", 1))
        if resource == "orders":
            return e.create_order(b["amount"], b.get("currency", "INR"), b.get("receipt"),
                                  b.get("payment_capture", 1), b.get("notes"))
        if resource == "payment_links":
            return e.create_payment_link(b["amount"], b.get("description", ""), b.get("customer"),
                                         b.get("expire_by"))
        if resource == "webhooks":
            return e.create_webhook(b["url"], b["secret"], b.get("events"))
        raise ApiError("This resource cannot be created through the API", 400)

    # checkout widget API

    def target(self, b):
        for k in ("order_id", "subscription_id", "payment_link_id"):
            if b.get(k):
                return {k: b[k]}
        raise ApiError("Pass order_id, subscription_id or payment_link_id")

    def checkout_api(self, method, path, q, b):
        e = self.engine
        if path == "session":
            if q.get("key_id") != config.KEY_ID:
                raise ApiError("Unknown key id", 401)
            return self.session(self.target(q))
        if b.get("key_id") != config.KEY_ID and not path.startswith("upi_intent/"):
            raise ApiError("Unknown key id", 401)
        if path == "pay" and method == "POST":
            pay = e.checkout_pay(self.target(b), b.get("method"), b)
            return self.widget_result(pay)
        if path == "upi_intent" and method == "POST":
            return e.create_upi_intent(self.target(b))
        if path == "simulate_scan" and method == "POST":
            return self.widget_result(e.simulate_scan(b["intent_id"], b.get("outcome", "success")))
        if path.startswith("upi_intent/"):
            intent = e.get("upi_intent", path[11:])
            if intent["payment_id"]:
                return {"status": intent["status"],
                        "result": self.widget_result(e.get("payment", intent["payment_id"]), raise_on_fail=False)}
            return {"status": intent["status"]}
        raise ApiError("No such endpoint", 404)

    def session(self, target):
        """What the widget shows: who is charging what, and the test values."""
        e = self.engine
        out = {"test_mode": True, "target": target, "banks": network.TEST_BANKS,
               "test_cards": list(network.TEST_CARDS), "test_vpas": list(network.TEST_VPAS)}
        if "order_id" in target:
            o = e.get("order", target["order_id"])
            out.update(amount=o["amount"], status=o["status"], label="One time payment")
        elif "payment_link_id" in target:
            link = e.get("payment_link", target["payment_link_id"])
            out.update(amount=link["amount"], status=link["status"], label=link["description"])
        else:
            sub = e.get("subscription", target["subscription_id"])
            plan = e.get("plan", sub["plan_id"])
            due = e._unpaid_invoice(sub["id"])
            trial = sub["start_at"] and sub["status"] == "created"
            out.update(amount=due["amount"] if due else (config.TRIAL_AUTH_AMOUNT_PAISE if trial
                                                         else plan["item"]["amount"] * sub["quantity"]),
                       status=sub["status"], label=plan["item"]["name"], plan_amount=plan["item"]["amount"],
                       period=plan["period"], start_at=sub["start_at"],
                       start_at_utc=fmt(sub["start_at"]) if sub["start_at"] else None,
                       mandate_max=config.MANDATE_DEFAULT_MAX_PAISE, trial=bool(trial))
        return out

    def widget_result(self, pay, raise_on_fail=True):
        """What the widget hands to the merchant's handler(), signed like Razorpay."""
        if pay["status"] == "failed":
            if not raise_on_fail:
                return {"error": {"description": pay["error_description"], "payment_id": pay["id"]}}
            err = ApiError(pay["error_description"], 400, code="PAYMENT_FAILED")
            err.field = pay["id"]
            raise err
        res = {"minipay_payment_id": pay["id"]}
        if pay.get("order_id"):
            res["minipay_order_id"] = pay["order_id"]
            target = {"order_id": pay["order_id"]}
        elif pay.get("subscription_id"):
            res["minipay_subscription_id"] = pay["subscription_id"]
            target = {"subscription_id": pay["subscription_id"]}
        else:
            res["minipay_payment_link_id"] = pay["payment_link_id"]
            target = {"payment_link_id": pay["payment_link_id"]}
        res["minipay_signature"] = signatures.checkout_signature(config.KEY_SECRET, pay["id"], **target)
        return res

    # pretend merchant backend

    def demo(self, method, path, q, headers, raw):
        e = self.engine
        seed = e.store.meta_get("demo")
        if path == "webhook" and method == "POST":
            status, reason = self.receiver.handle(raw, headers)
            return self.json({"result": reason}, status)
        if path == "webhook_log":
            return self.json({"log": self.receiver.log[-50:], "now_utc": fmt(e.now())})
        b = self.body(raw)
        if path == "key":  # the public key id is meant to be public, like Razorpay's
            return self.json({"key_id": config.KEY_ID})
        if path == "create_order":  # server side, with the secret key, never in the browser
            o = e.create_order(19900, receipt="ebook-" + str(len(e.store.list("order")) + 1))
            return self.json({"order_id": o["id"], "amount": o["amount"], "key_id": config.KEY_ID})
        if path == "start_trial":
            cust = e.create_customer("Demo Customer", "customer@example.com")
            sub = e.create_subscription(seed["plan_id"], 12, cust["id"], start_at=e.now() + 7 * 86400)
            return self.json({"subscription_id": sub["id"], "key_id": config.KEY_ID,
                              "trial_ends_utc": fmt(sub["start_at"])})
        if path == "verify":
            ok = signatures.verify_checkout(
                config.KEY_SECRET, b.get("minipay_payment_id", ""), b.get("minipay_signature"),
                order_id=b.get("minipay_order_id"), subscription_id=b.get("minipay_subscription_id"))
            return self.json({"verified": ok, "status": "paid" if ok else "signature mismatch"}, 200 if ok else 400)
        if path == "state":
            sub = e.get("subscription", q["subscription_id"])
            return self.json({k: sub[k] for k in ("id", "status", "paid_count", "total_count", "start_at")} |
                             {"charge_at_utc": fmt(sub["charge_at"]) if sub["charge_at"] else None,
                              "trial_ends_utc": fmt(sub["start_at"]) if sub["start_at"] else None,
                              "now_utc": fmt(e.now())})
        if path == "advance" and method == "POST":  # the demo page's "skip ahead" button
            e.advance(int(float(b.get("days", 1)) * 86400))
            return self.json({"now_utc": fmt(e.now())})
        raise ApiError("No such endpoint", 404)

    def dashboard_data(self):
        e = self.engine
        s = e.store
        return {"now_utc": fmt(e.now()), "subscriptions": s.list("subscription")[-50:],
                "invoices": s.list("invoice")[-50:], "payments": s.list("payment")[-50:],
                "settlements": s.list("settlement")[-20:], "webhooks": e.delivery_log(50),
                "log": [{"at": fmt(x["created_at"]), "text": x["text"]} for x in s.list("log")[-50:]]}

    # pages and files

    def static_route(self, path):
        pages = {"/": "merchant-demo.html", "/merchant": "merchant-demo.html", "/dashboard": "dashboard.html"}
        if path in pages:
            return self.file(pages[path])
        if re.fullmatch(r"/(checkout|pl)/[A-Za-z0-9_]+", path):
            return self.file("checkout.html")
        if path.startswith("/static/"):
            return self.file(path[8:])
        return self.json({"error": {"code": "NOT_FOUND", "description": "not found"}}, 404)

    def file(self, name):
        full = os.path.normpath(os.path.join(STATIC, name))
        if not full.startswith(STATIC + os.sep) or not os.path.isfile(full):
            return self.json({"error": {"code": "NOT_FOUND", "description": "not found"}}, 404)
        with open(full, "rb") as f:
            data = f.read()
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        return 200, {"Content-Type": ctype}, data
