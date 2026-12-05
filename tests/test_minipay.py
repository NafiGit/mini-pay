"""Unit tests. Run with:  python3 -m unittest discover -s tests"""

import base64
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from examples.receiver import WebhookReceiver  # noqa: E402
from minipay import config, signatures  # noqa: E402
from minipay.api import App  # noqa: E402
from minipay.billing import gst, proration  # noqa: E402
from minipay.engine import ApiError, Engine  # noqa: E402

DAY = 86400
OK_UPI = {"method": "upi", "vpa": "success@mini"}
LOW_UPI = {"method": "upi", "vpa": "low_balance@mini"}


class Base(unittest.TestCase):
    def setUp(self):
        self.sent = []  # (url, body, headers) of every webhook delivery
        self.reply = 200
        self.e = Engine(deliver=self._deliver)
        self.e.create_webhook("https://merchant.example/hook", "whsec", ["*"])
        self.plan = self.e.create_plan("monthly", 1, {"name": "Pro", "amount": 49900})
        self.cust = self.e.create_customer("Test Customer", "customer@example.com")

    def _deliver(self, url, body, headers):
        self.sent.append((url, body, headers))
        return self.reply

    def events(self):
        return [json.loads(b)["event"] for _, b, _ in self.sent]

    def sub(self, **kw):
        kw.setdefault("total_count", 12)
        return self.e.create_subscription(self.plan["id"], customer_id=self.cust["id"], **kw)

    def reload(self, s):
        return self.e.get("subscription", s["id"])

    def active_sub(self, inst=OK_UPI, **kw):
        s = self.sub(**kw)
        self.e.authenticate(s["id"], inst)
        return self.reload(s)


class TestBasics(Base):
    def test_ids_are_prefixed_and_random(self):
        a, b = self.sub(), self.sub()
        self.assertTrue(a["id"].startswith("sub_") and len(a["id"]) == 18)
        self.assertNotEqual(a["id"], b["id"])
        self.assertTrue(self.plan["id"].startswith("plan_"))

    def test_plan_rules(self):
        with self.assertRaises(ApiError):
            self.e.create_plan("daily", 1, {"name": "x", "amount": 1000})  # daily needs interval >= 7
        with self.assertRaises(ApiError):
            self.e.create_plan("monthly", 1, {"name": "x", "amount": 99})
        self.e.create_plan("daily", 7, {"name": "weekly-ish", "amount": 1000})

    def test_gst_inclusive_split(self):
        self.assertEqual(gst(49900), 7612)  # 49900 - round(49900 / 1.18)


class TestStates(Base):
    def test_immediate_start_goes_active(self):
        s = self.active_sub()
        self.assertEqual((s["status"], s["paid_count"], s["remaining_count"]), ("active", 1, 11))
        ev = self.events()
        self.assertNotIn("subscription.authenticated", ev)
        self.assertLess(ev.index("subscription.activated"), ev.index("subscription.charged"))

    def test_trial_authenticated_then_active(self):
        s = self.sub(start_at=self.e.now() + 7 * DAY)
        pay = self.e.authenticate(s["id"], OK_UPI)
        self.assertEqual((pay["amount"], pay["status"]), (500, "refunded"))  # Rs 5 auth, refunded
        self.assertEqual(self.reload(s)["status"], "authenticated")
        self.e.advance(7 * DAY)
        s = self.reload(s)
        self.assertEqual((s["status"], s["paid_count"]), ("active", 1))
        self.e.advance(31 * DAY)
        self.assertEqual(self.reload(s)["paid_count"], 2)

    def test_pre_debit_notice_at_least_24h_before_every_auto_debit(self):
        s = self.sub(start_at=self.e.now() + 7 * DAY)
        self.e.authenticate(s["id"], OK_UPI)
        self.e.advance(100 * DAY)
        debits = [p for p in self.e.store.list("payment", subscription_id=s["id"]) if p["recurring"]]
        self.assertGreaterEqual(len(debits), 4)
        for p in debits:
            notes = [n for n in self.e.store.list("notice", subscription_id=s["id"])
                     if n["created_at"] <= p["captured_at"] - config.PRE_DEBIT_NOTICE_SECONDS]
            self.assertTrue(notes, "no notice 24h before " + p["id"])

    def test_failed_first_payment_stays_created(self):
        s = self.sub()
        pay = self.e.authenticate(s["id"], {"method": "upi", "vpa": "failure@mini"})
        self.assertEqual(pay["status"], "failed")
        self.assertEqual(self.reload(s)["status"], "created")

    def test_retries_then_halted(self):
        s = self.active_sub(LOW_UPI)            # Rs 600 balance: first Rs 499 works
        t0 = s["charge_at"]
        self.e.advance(40 * DAY)
        s = self.reload(s)
        self.assertEqual(s["status"], "halted")
        fails = [p for p in self.e.store.list("payment", subscription_id=s["id"]) if p["status"] == "failed"]
        self.assertEqual([p["created_at"] - t0 for p in fails], [0, DAY, 2 * DAY, 3 * DAY])
        ev = self.events()
        self.assertEqual(ev.count("subscription.pending"), 3)
        self.assertEqual(ev.count("subscription.halted"), 1)

    def test_pending_recovers_on_retry(self):
        s = self.active_sub(LOW_UPI)
        self.e.advance(31 * DAY + 3600)
        self.assertEqual(self.reload(s)["status"], "pending")
        self.e.store.meta_set("low_balance", 10 ** 6)  # customer tops up
        self.e.advance(DAY)
        s = self.reload(s)
        self.assertEqual((s["status"], s["paid_count"]), ("active", 2))
        self.assertEqual(self.events().count("subscription.activated"), 2)

    def test_halted_back_to_active_when_customer_pays(self):
        s = self.active_sub(LOW_UPI)
        self.e.advance(40 * DAY)
        pay = self.e.pay_open_invoice(s["id"], OK_UPI)
        self.assertEqual(pay["status"], "captured")
        self.assertEqual(self.reload(s)["status"], "active")

    def test_pause_and_resume(self):
        s = self.active_sub()
        with self.assertRaises(ApiError):
            self.e.resume(s["id"])
        self.e.pause(s["id"])
        self.e.advance(70 * DAY)
        s = self.reload(s)
        self.assertEqual((s["status"], s["paid_count"]), ("paused", 1))
        s = self.e.resume(s["id"])
        self.assertEqual(s["status"], "active")
        self.assertGreater(s["charge_at"], self.e.now())
        self.assertIn("subscription.resumed", self.events())

    def test_pause_rules(self):
        with self.assertRaises(ApiError):
            self.e.pause(self.sub()["id"])           # created
        s = self.sub(start_at=self.e.now() + DAY)
        self.e.authenticate(s["id"], OK_UPI)
        self.assertEqual(self.e.pause(s["id"])["status"], "cancelled")  # Razorpay's rule

    def test_cancel_now_and_at_cycle_end(self):
        a = self.active_sub()
        self.assertEqual(self.e.cancel(a["id"])["status"], "cancelled")
        with self.assertRaises(ApiError):
            self.e.cancel(a["id"])
        b = self.active_sub()
        self.e.cancel(b["id"], cancel_at_cycle_end=True)
        self.e.advance(31 * DAY + 1)
        b = self.reload(b)
        self.assertEqual((b["status"], b["paid_count"]), ("cancelled", 1))

    def test_cancel_at_cycle_end_not_allowed_before_a_cycle(self):
        s = self.sub(start_at=self.e.now() + DAY)
        self.e.authenticate(s["id"], OK_UPI)
        with self.assertRaises(ApiError):
            self.e.cancel(s["id"], cancel_at_cycle_end=True)

    def test_completed_after_total_count(self):
        s = self.active_sub(total_count=3)
        self.e.advance(70 * DAY)
        s = self.reload(s)
        self.assertEqual((s["status"], s["paid_count"], s["remaining_count"]), ("completed", 3, 0))
        self.assertIn("subscription.completed", self.events())

    def test_expired_when_not_authorised_in_time(self):
        s = self.sub(start_at=self.e.now() + 2 * DAY)
        self.e.advance(3 * DAY)
        self.assertEqual(self.reload(s)["status"], "expired")

    def test_debit_over_afa_limit_needs_customer(self):
        s = self.active_sub(quantity=40)  # 40 x 499 = Rs 19,960, over Rs 15,000
        self.e.advance(32 * DAY)
        s = self.reload(s)
        self.assertEqual((s["status"], s["retry_at"]), ("pending", None))
        last = self.e.store.list("payment", subscription_id=s["id"])[-1]
        self.assertEqual(last["error_code"], "authentication_required")
        self.e.pay_open_invoice(s["id"], OK_UPI)
        self.assertEqual(self.reload(s)["status"], "active")


class TestMoney(Base):
    def test_proration_matches_razorpay_docs_example(self):
        # Yearly Rs 10,950 to monthly Rs 21,900 on day 245 of a 365 day cycle -> Rs 18,270
        p = proration(1095000, 2190000, 0, 365 * DAY, 244 * DAY)
        self.assertEqual((p["change_day"], p["days_unused"], p["credit"], p["net"]), (245, 121, 363000, 1827000))

    def test_upgrade_now_charges_difference(self):
        s = self.active_sub()
        plus = self.e.create_plan("monthly", 1, {"name": "Plus", "amount": 99900})
        self.e.advance(10 * DAY)
        out = self.e.update(s["id"], plus["id"])
        self.assertEqual(out["proration"]["net"], 99900 - round(49900 * 21 / 31))
        s = self.reload(s)
        self.assertEqual((s["plan_id"], s["current_start"]), (plus["id"], self.e.now()))
        self.assertIn("subscription.updated", self.events())

    def test_upgrade_not_applied_if_charge_fails(self):
        s = self.active_sub({"method": "card", "network": "Visa", "last4": "9995",
                             "first": "success", "recurring": "insufficient_funds"})
        plus = self.e.create_plan("monthly", 1, {"name": "Plus", "amount": 99900})
        out = self.e.update(s["id"], plus["id"])
        self.assertEqual(out["error"], "insufficient_funds")
        self.assertEqual(self.reload(s)["plan_id"], self.plan["id"])

    def test_change_at_cycle_end(self):
        s = self.active_sub()
        plus = self.e.create_plan("monthly", 1, {"name": "Plus", "amount": 99900})
        self.e.update(s["id"], plus["id"], schedule_change_at="cycle_end")
        self.assertEqual(self.reload(s)["plan_id"], self.plan["id"])
        self.e.advance(31 * DAY)
        self.assertEqual(self.e.store.list("invoice", subscription_id=s["id"])[-1]["amount"], 99900)

    def test_addon_on_next_invoice_only(self):
        s = self.active_sub()
        self.e.create_addon(s["id"], {"name": "Setup", "amount": 10000})
        self.e.advance(62 * DAY)
        amounts = [i["amount"] for i in self.e.store.list("invoice", subscription_id=s["id"])]
        self.assertEqual(amounts, [49900, 59900, 49900])

    def test_coupon_half_off_for_two_cycles(self):
        offer = self.e.create_offer("HALF2", "percent", 50, 2)
        s = self.active_sub(offer_id=offer["id"])
        self.e.advance(62 * DAY)
        amounts = [i["amount"] for i in self.e.store.list("invoice", subscription_id=s["id"])]
        self.assertEqual(amounts, [24950, 24950, 49900])

    def test_order_auto_and_manual_capture(self):
        o = self.e.create_order(19900)
        p = self.e.checkout_pay({"order_id": o["id"]}, "upi", {"vpa": "success@mini"})
        self.assertEqual(p["status"], "captured")
        self.assertEqual(self.e.get("order", o["id"])["status"], "paid")
        o2 = self.e.create_order(19900, payment_capture=0)
        p2 = self.e.checkout_pay({"order_id": o2["id"]}, "netbanking", {"bank": "MINI_TEST", "bank_choice": "success"})
        self.assertEqual(p2["status"], "authorized")
        with self.assertRaises(ApiError):
            self.e.capture(p2["id"], 100)
        self.assertEqual(self.e.capture(p2["id"], 19900)["status"], "captured")

    def test_failed_payment_marks_order_attempted(self):
        o = self.e.create_order(19900)
        p = self.e.checkout_pay({"order_id": o["id"]}, "card", {"card": {"number": "4000000000000002", "cvv": "123"}})
        self.assertEqual((p["status"], p["error_code"]), ("failed", "declined"))
        self.assertEqual(self.e.get("order", o["id"])["status"], "attempted")

    def test_refund_partial_then_full(self):
        p = self.e.checkout_pay({"order_id": self.e.create_order(19900)["id"]}, "upi", {"vpa": "success@mini"})
        self.e.refund(p["id"], 5000)
        self.assertEqual(self.e.get("payment", p["id"])["refund_status"], "partial")
        with self.assertRaises(ApiError):
            self.e.refund(p["id"], 20000)
        self.e.refund(p["id"])
        p = self.e.get("payment", p["id"])
        self.assertEqual((p["status"], p["amount_refunded"]), ("refunded", 19900))
        self.assertIn("refund.processed", self.events())

    def test_settlement_t_plus_n_minus_fee_and_refunds(self):
        p = self.e.checkout_pay({"order_id": self.e.create_order(100000)["id"]}, "upi", {"vpa": "success@mini"})
        self.e.refund(p["id"], 10000)
        self.e.advance(config.SETTLEMENT_DAYS * DAY - 60)
        self.assertEqual(self.e.store.list("settlement"), [])
        self.e.advance(60)
        st = self.e.store.list("settlement")[0]
        fee = round(100000 * config.FEE_PERCENT / 100)
        tax = round(fee * config.FEE_GST_PERCENT / 100)
        self.assertEqual(st["amount"], 100000 - fee - tax - 10000)

    def test_payment_link_paid_and_expired(self):
        a = self.e.create_payment_link(50000, "Invoice 1")
        self.e.checkout_pay({"payment_link_id": a["id"]}, "upi", {"vpa": "success@mini"})
        self.assertEqual(self.e.get("payment_link", a["id"])["status"], "paid")
        b = self.e.create_payment_link(50000, "Invoice 2", expire_by=self.e.now() + DAY)
        self.e.advance(2 * DAY)
        self.assertEqual(self.e.get("payment_link", b["id"])["status"], "expired")

    def test_only_test_cards_and_no_full_number_stored(self):
        o = self.e.create_order(19900)
        for number in ("4242424242424241", "4012888888881881", "1234"):  # Luhn valid real-looking, and junk
            with self.assertRaises(ApiError) as cm:
                self.e.checkout_pay({"order_id": o["id"]}, "card", {"card": {"number": number, "cvv": "123"}})
            self.assertEqual(cm.exception.description, "Test mode: use a test card")
        self.e.checkout_pay({"order_id": o["id"]}, "card", {"card": {"number": "4111111111111111", "cvv": "123"}})
        dump = "\n".join(self.e.store.db.iterdump())
        self.assertNotIn("4111111111111111", dump)
        self.assertIn('"last4": "1111"', dump)


class TestWebhooks(Base):
    def test_signature_and_event_id_header(self):
        self.active_sub()
        url, body, headers = self.sent[0]
        self.assertTrue(signatures.verify(body, headers["X-MiniPay-Signature"], "whsec"))
        self.assertFalse(signatures.verify(body + b" ", headers["X-MiniPay-Signature"], "whsec"))
        self.assertTrue(headers["X-MiniPay-Event-Id"].startswith("evt_"))

    def test_receiver_good_bad_replay_stale(self):
        r = WebhookReceiver("whsec", now=self.e.now)
        self.active_sub()
        _, body, headers = self.sent[0]
        self.assertEqual(r.handle(body, headers), (200, "accepted"))
        status, reason = r.handle(body, headers)
        self.assertIn("duplicate", reason)
        self.assertEqual(r.handle(body.replace(b"49900", b"100"), headers)[0], 400)
        bad = dict(headers, **{"X-MiniPay-Signature": "00" * 32})
        self.assertIn("bad signature", r.handle(body, bad)[1])
        self.e.clock.advance(3 * DAY)
        fresh = WebhookReceiver("whsec", now=self.e.now)  # lost its memory, still safe
        self.assertIn("stale", fresh.handle(body, headers)[1])

    def test_delivery_retries_with_backoff_then_disables(self):
        self.reply = 500
        self.active_sub()
        first = self.e.store.list("delivery")[0]
        self.e.advance(2 * DAY)
        d = self.e.get("delivery", first["id"])
        gaps = [b["at"] - a["at"] for a, b in zip(d["attempts"], d["attempts"][1:])]
        self.assertEqual(gaps[:4], [60, 120, 240, 480])
        self.assertEqual(d["status"], "failed")
        self.assertLessEqual(d["attempts"][-1]["at"] - d["attempts"][0]["at"], DAY)
        self.assertFalse(self.e.store.list("webhook")[0]["active"])

    def test_checkout_signatures(self):
        sig = signatures.checkout_signature("sec", "pay_1", order_id="order_1")
        self.assertEqual(sig, signatures.sign("order_1|pay_1", "sec"))
        self.assertTrue(signatures.verify_checkout("sec", "pay_1", sig, order_id="order_1"))
        self.assertFalse(signatures.verify_checkout("sec", "pay_2", sig, order_id="order_1"))
        sub_sig = signatures.checkout_signature("sec", "pay_1", subscription_id="sub_1")
        self.assertEqual(sub_sig, signatures.sign("pay_1|sub_1", "sec"))


class TestHttp(unittest.TestCase):
    def setUp(self):
        self.app = App(Engine())
        tok = base64.b64encode(f"{config.KEY_ID}:{config.KEY_SECRET}".encode()).decode()
        self.auth = {"Authorization": "Basic " + tok}

    def call(self, method, path, body=None, headers=None):
        raw = json.dumps(body).encode() if body is not None else b""
        status, _, out = self.app.handle(method, path, headers if headers is not None else self.auth, raw)
        return status, json.loads(out) if out.startswith(b"{") else out

    def test_auth_and_live_mode(self):
        self.assertEqual(self.call("GET", "/v1/plans", headers={})[0], 401)
        live = base64.b64encode(b"mp_live_x:y").decode()
        status, body = self.call("GET", "/v1/plans", headers={"Authorization": "Basic " + live})
        self.assertEqual(status, 400)
        self.assertIn("Live mode is disabled", body["error"]["description"])
        status, body = self.call("GET", "/v1/plans")
        self.assertEqual((status, body["entity"], body["count"]), (200, "collection", 2))

    def test_widget_order_flow_and_demo_verify(self):
        o = self.call("POST", "/demo/create_order", {})[1]
        status, res = self.call("POST", "/checkout/api/pay", {"key_id": o["key_id"], "order_id": o["order_id"],
                                                              "method": "card", "card": {"number": "4111111111111111", "cvv": "123"}}, {})
        self.assertEqual(status, 200)
        self.assertEqual(self.call("POST", "/demo/verify", res, {})[1]["verified"], True)
        res["minipay_signature"] = "0" * 64
        self.assertEqual(self.call("POST", "/demo/verify", res, {})[0], 400)

    def test_upi_qr_and_trial_via_widget_api(self):
        t = self.call("POST", "/demo/start_trial", {}, {})[1]
        qr = self.call("POST", "/checkout/api/upi_intent", {"key_id": t["key_id"], "subscription_id": t["subscription_id"]}, {})[1]
        self.assertTrue(qr["qr_string"].startswith("upi://pay?"))
        res = self.call("POST", "/checkout/api/simulate_scan", {"key_id": t["key_id"], "intent_id": qr["id"]}, {})[1]
        self.assertIn("minipay_subscription_id", res)
        state = self.call("GET", "/demo/state?subscription_id=" + t["subscription_id"], None, {})[1]
        self.assertEqual(state["status"], "authenticated")
        log = self.call("GET", "/demo/webhook_log", None, {})[1]["log"]
        self.assertIn("subscription.authenticated", [x["event"] for x in log])
        self.assertTrue(all(x["reason"] == "accepted" for x in log))

    def test_sim_advance_endpoint(self):
        before = self.call("GET", "/v1/_sim/clock")[1]["now"]
        after = self.call("POST", "/v1/_sim/advance", {"days": 1})[1]["now"]
        self.assertEqual(after - before, DAY)


if __name__ == "__main__":
    unittest.main()
