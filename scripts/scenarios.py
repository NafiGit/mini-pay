"""Run the six scenarios from part 8 and print their logs.

    python3 scripts/scenarios.py            # all, also saved to sim_output/
    python3 scripts/scenarios.py b          # just one

Each scenario uses a fresh in-memory store, the simulated clock and the
demo merchant's webhook receiver, so the output shows what the merchant saw.
IDs are random, so they change on every run; everything else is the same.
"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from examples.receiver import WebhookReceiver  # noqa: E402
from minipay import config  # noqa: E402
from minipay.api import App  # noqa: E402
from minipay.clock import fmt  # noqa: E402
from minipay.engine import Engine  # noqa: E402

DAY = 86400


class Run:
    def __init__(self):
        self.app = App(Engine())
        self.e = self.app.engine
        self.lines = []
        self.seen_log = 0
        self._handle = self.app.receiver.handle
        self.app.receiver.handle = self._receive
        seed = self.e.store.meta_get("demo")
        self.plan, self.plus = seed["plan_id"], seed["plus_plan_id"]
        self.cust = self.e.create_customer("Demo Customer", "customer@example.com")["id"]

    def say(self, text):
        self.flush()
        self.lines.append(f"{fmt(self.e.now())}  >> {text}")

    def flush(self):
        """Move new engine log lines (which include webhook receipts) into the output."""
        rows = self.e.store.list("log")
        for x in rows[self.seen_log:]:
            self.lines.append(f"{fmt(x['created_at'])}     {x['text']}")
        self.seen_log = len(rows)

    def _receive(self, raw, headers):
        """Wrap the merchant's receiver so each receipt lands in the same timeline."""
        status, reason = self._handle(raw, headers)
        event = self.app.receiver.log[-1]["event"] or "?"
        self.e.log("recv", f"webhook {event:<27} -> {status} {reason}")
        return status, reason

    def advance(self, days):
        self.say(f"advance the clock {days} day" + ("" if days == 1 else "s"))
        self.e.advance(int(days * DAY))
        self.flush()

    def table(self, title, rows, cols):
        self.flush()
        self.lines.append(f"\n{title}")
        self.lines.append("  " + " | ".join(cols))
        for r in rows:
            self.lines.append("  " + " | ".join(str(r.get(c, "")) for c in cols))
        self.lines.append("")

    def invoices(self, sub_id):
        rows = []
        for i in self.e.store.list("invoice", subscription_id=sub_id):
            rows.append({"invoice": i["id"], "status": i["status"], "period": fmt(i["billing_start"])[:10] + " to " +
                         fmt(i["billing_end"])[:10], "amount": rs(i["amount"]), "of which GST": rs(i["tax_amount"]),
                         "discount": rs(i["discount"])})
        self.table("Invoices", rows, ["invoice", "status", "period", "amount", "of which GST", "discount"])


def rs(p):
    return f"Rs {p / 100:,.2f}"


def trial():
    r = Run()
    r.say("create subscription: Pro Monthly Rs 499, 12 cycles, start_at = now + 7 days (free trial)")
    s = r.e.create_subscription(r.plan, 12, r.cust, start_at=r.e.now() + 7 * DAY)
    r.say(f"{s['id']} status={s['status']}; customer opens {s['short_url']} and approves UPI AutoPay on success@mini")
    pay = r.e.authenticate(s["id"], r.e.instrument_from("upi", {"vpa": "success@mini"}))
    r.say(f"authorisation payment {pay['id']}: Rs {pay['amount'] / 100:.2f}, status {pay['status']}")
    r.advance(7)
    r.advance(31)
    s = r.e.get("subscription", s["id"])
    r.say(f"status={s['status']} paid_count={s['paid_count']} remaining_count={s['remaining_count']}")
    r.invoices(s["id"])
    return r


def halted():
    r = Run()
    r.say("create subscription: Pro Monthly Rs 499, starts now; customer approves low_balance@mini "
          f"(balance Rs {600:.2f})")
    s = r.e.create_subscription(r.plan, 12, r.cust)
    r.e.authenticate(s["id"], r.e.instrument_from("upi", {"vpa": "low_balance@mini"}))
    r.advance(40)
    s = r.e.get("subscription", s["id"])
    r.say(f"status={s['status']} paid_count={s['paid_count']}")
    pays = r.e.store.list("payment", subscription_id=s["id"])
    r.table("Payments", [{"payment": p["id"], "at": fmt(p["created_at"]), "amount": rs(p["amount"]),
                          "status": p["status"], "error": p["error_code"] or ""} for p in pays],
            ["payment", "at", "amount", "status", "error"])
    r.say("customer tops up and pays the open invoice from the hosted page")
    r.e.store.meta_set("low_balance", 500000)
    r.e.pay_open_invoice(s["id"], r.e.instrument_from("upi", {"vpa": "low_balance@mini"}))
    r.flush()
    r.say(f"status={r.e.get('subscription', s['id'])['status']}")
    return r


def replay():
    r = Run()
    captured = []
    real = r.e.deliver
    r.e.deliver = lambda url, body, headers: (captured.append((body, headers)), real(url, body, headers))[1]
    s = r.e.create_subscription(r.plan, 12, r.cust)
    r.e.authenticate(s["id"], r.e.instrument_from("upi", {"vpa": "success@mini"}))
    r.flush()
    body, headers = next(c for c in captured if json.loads(c[0])["event"] == "subscription.charged")
    r.say(f"captured one real delivery: {headers['X-MiniPay-Event-Id']}, "
          f"X-MiniPay-Signature {headers['X-MiniPay-Signature'][:16]}...")
    r.say("attacker replays the exact same request")
    r.flush()
    r.app.handle("POST", "/demo/webhook", headers, body)
    r.say("attacker changes the amount in the body and keeps the old signature")
    r.app.handle("POST", "/demo/webhook", headers, body.replace(b'"amount":49900', b'"amount":100'))
    r.say("attacker signs a forged body with a guessed secret")
    forged = dict(headers, **{"X-MiniPay-Signature": "f" * 64})
    r.app.handle("POST", "/demo/webhook", forged, body)
    r.e.clock.advance(3 * DAY)
    r.say("3 days later the receiver restarts and forgets its seen ids; the same request is replayed")
    fresh = WebhookReceiver(config.DEMO_WEBHOOK_SECRET, now=r.e.now)
    status, reason = fresh.handle(body, headers)
    r.flush()
    r.lines.append(f"{fmt(r.e.now())}     webhook {'subscription.charged':<27} -> {status} {reason}")
    return r


def upgrade():
    r = Run()
    s = r.e.create_subscription(r.plan, 12, r.cust)
    r.e.authenticate(s["id"], r.e.instrument_from("card", {"card": {"number": "4111111111111111", "cvv": "123"}}))
    r.flush()
    r.advance(10)
    r.say("upgrade to Pro Plus Monthly Rs 999, schedule_change_at=now")
    out = r.e.update(s["id"], r.plus, schedule_change_at="now")
    r.flush()
    r.lines.append("   proration: " + json.dumps(out["proration"]))
    inv = r.e.store.list("invoice", subscription_id=s["id"])[-1]
    r.table("Upgrade invoice line items", [{"line": x["name"], "amount": rs(x["amount"])} for x in inv["line_items"]]
            + [{"line": "Total charged now (GST inclusive)", "amount": rs(inv["amount"])},
               {"line": f"of which GST at {inv['tax_rate']}%", "amount": rs(inv["tax_amount"])}], ["line", "amount"])
    r.advance(31)
    r.invoices(s["id"])
    return r


def coupon():
    r = Run()
    offer = r.e.create_offer("HALF2", "percent", 50, 2)
    r.say(f"offer {offer['id']}: 50% off for 2 cycles")
    s = r.e.create_subscription(r.plan, 12, r.cust, offer_id=offer["id"])
    r.e.authenticate(s["id"], r.e.instrument_from("upi", {"vpa": "success@mini"}))
    r.advance(62)
    r.invoices(s["id"])
    return r


def refund_settlement():
    r = Run()
    o = r.e.create_order(19900, receipt="ebook-1")
    r.say(f"order {o['id']} Rs 199 for an e-book, paid by card 4111 (auto capture)")
    p = r.e.checkout_pay({"order_id": o["id"]}, "card", {"card": {"number": "4111111111111111", "cvv": "123"}})
    s = r.e.create_subscription(r.plan, 12, r.cust)
    r.say("a Rs 499 subscription starts on success@mini")
    r.e.authenticate(s["id"], r.e.instrument_from("upi", {"vpa": "success@mini"}))
    r.advance(1)
    r.say(f"partial refund of Rs 50 on {p['id']}")
    r.e.refund(p["id"], 5000)
    r.advance(2)
    r.say(f"payment {p['id']}: status {r.e.get('payment', p['id'])['status']}, "
          f"refund_status {r.e.get('payment', p['id'])['refund_status']}")
    st = r.e.store.list("settlement")
    r.table("Settlements", [{"settlement": x["id"], "gross": rs(x["gross"]), "fee": rs(x["fees"]),
                             "GST on fee": rs(x["tax"]), "refunds": rs(x["refunds"]), "paid out": rs(x["amount"]),
                             "utr": x["utr"]} for x in st],
            ["settlement", "gross", "fee", "GST on fee", "refunds", "paid out", "utr"])
    return r


SCENARIOS = {"a": ("trial_converts", trial), "b": ("renewal_fails_halted", halted),
             "c": ("webhook_replay_rejected", replay), "d": ("upgrade_proration", upgrade),
             "e": ("coupon_half_two_cycles", coupon), "f": ("refund_and_settlement", refund_settlement)}

if __name__ == "__main__":
    wanted = sys.argv[1:] or list(SCENARIOS)
    out_dir = os.path.join(ROOT, "sim_output")
    os.makedirs(out_dir, exist_ok=True)
    for key in wanted:
        name, fn = SCENARIOS[key]
        run = fn()
        run.flush()
        text = f"=== scenario {key}: {name} (simulated clock, UTC) ===\n" + "\n".join(run.lines) + "\n"
        print(text)
        with open(os.path.join(out_dir, f"{key}_{name}.txt"), "w") as f:
            f.write(text)
