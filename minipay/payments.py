"""One time payments: orders, payments, capture, refunds, payment links,
UPI intent (QR) and settlements.

A payment moves through these statuses (Razorpay names):
  created -> authorized -> captured -> refunded (when fully refunded)
  created -> failed
An order is created, becomes attempted after the first try, paid on capture.
With payment_capture=1 (the default here) capture happens straight after
authorisation; with 0 the merchant calls POST /v1/payments/{id}/capture.
"""

from . import config, network
from .clock import fmt
from .store import new_id


def _err(*a, **k):
    from .engine import ApiError
    return ApiError(*a, **k)


class Payments:
    def create_order(self, amount, currency="INR", receipt=None, payment_capture=1, notes=None):
        if int(amount) < 100:
            raise _err("amount must be at least 100 paise", field="amount")
        return self.new("order", "order", amount=int(amount), amount_paid=0, amount_due=int(amount),
                        currency=currency, receipt=receipt, status="created", attempts=0,
                        payment_capture=int(payment_capture), notes=notes or {})

    def create_payment_link(self, amount, description="", customer=None, expire_by=None):
        link = self.new("payment_link", "plink", amount=int(amount), currency="INR", description=description,
                        customer=customer or {}, expire_by=expire_by, status="created", payment_id=None)
        link["short_url"] = "/pl/" + link["id"]
        return self.save(link)

    # the checkout widget calls these

    def instrument_from(self, method, details):
        """Turn widget input into a test instrument, or raise the test mode error."""
        if method == "card":
            inst, err = network.check_card(details.get("card") or {})
        elif method == "upi":
            inst, err = network.check_vpa(details.get("vpa"))
        elif method == "netbanking":
            bank = details.get("bank")
            inst, err = ({"method": "netbanking", "bank": bank}, None) if bank in network.TEST_BANKS \
                else (None, "Test mode: pick a test bank")
        else:
            inst, err = None, "Unknown method"
        if err:
            raise _err(err, field=method)
        return inst

    def checkout_pay(self, target, method, details):
        """One payment attempt from the widget. target is {"order_id": ...},
        {"payment_link_id": ...} or {"subscription_id": ...}."""
        inst = self.instrument_from(method, details)
        if target.get("subscription_id"):
            if method == "netbanking":
                raise _err("Netbanking mandates (eNACH) are not simulated; use card or UPI")
            sub = self.get("subscription", target["subscription_id"])
            if sub["status"] in ("pending", "halted"):
                return self.pay_open_invoice(sub["id"], inst)
            return self.authenticate(sub["id"], inst)
        if target.get("order_id"):
            order = self.get("order", target["order_id"])
            if order["status"] == "paid":
                raise _err("Order is already paid")
            amount, capture = order["amount"], order["payment_capture"]
        else:
            link = self.get("payment_link", target["payment_link_id"])
            if link["status"] != "created":
                raise _err("Payment link is " + link["status"])
            amount, capture = link["amount"], 1
        pay = self.new("payment", "pay", amount=amount, currency="INR", status="created", method=method,
                       order_id=target.get("order_id"), payment_link_id=target.get("payment_link_id"),
                       subscription_id=None, invoice_id=None, recurring=False, description=None,
                       amount_refunded=0, refund_status=None, captured=False, captured_at=None,
                       settlement_id=None, error_code=None, error_description=None, **self._public(inst))
        if target.get("order_id"):
            order.update(status="attempted" if order["status"] == "created" else order["status"],
                         attempts=order["attempts"] + 1)
            self.save(order)
        fail = self.network.debit(inst, amount, bank_choice=details.get("bank_choice"))
        if fail:
            return self._fail_payment(pay, fail)
        pay["status"] = "authorized"
        self.save(pay)
        self.emit("payment.authorized", payment=pay)
        return self._capture(pay) if capture else pay

    def create_upi_intent(self, target):
        """UPI intent / QR: the widget shows a QR; a phone app would scan it.
        Here a 'Simulate scan and pay' button calls simulate_scan()."""
        intent = self.new("upi_intent", "qr", target=target, status="pending", payment_id=None)
        intent["qr_string"] = f"upi://pay?pa=merchant@mini&pn=MiniPay%20Demo&tr={intent['id']}&mode=test"
        return self.save(intent)

    def simulate_scan(self, intent_id, outcome="success"):
        intent = self.get("upi_intent", intent_id)
        if intent["status"] != "pending":
            raise _err("QR already used")
        vpa = "success@mini" if outcome == "success" else "failure@mini"
        pay = self.checkout_pay(intent["target"], "upi", {"vpa": vpa})
        intent.update(status="paid" if pay["status"] in ("captured", "authorized") else "failed",
                      payment_id=pay["id"])
        self.save(intent)
        return pay

    # merchant side

    def capture(self, payment_id, amount):
        pay = self.get("payment", payment_id)
        if pay["status"] != "authorized":
            raise _err("Only an authorized payment can be captured; this one is " + pay["status"])
        if int(amount) != pay["amount"]:
            raise _err("Capture amount must equal the authorized amount", field="amount")
        return self._capture(pay)

    def refund(self, payment_id, amount=None, notes=None):
        pay = self.get("payment", payment_id)
        left = pay["amount"] - pay["amount_refunded"]
        amount = left if amount is None else int(amount)
        if pay["status"] not in ("captured", "refunded") or left <= 0:
            raise _err("Payment is not captured or is already fully refunded")
        if not 0 < amount <= left:
            raise _err(f"Refund amount must be between 1 and {left} paise", field="amount")
        rfnd = self.new("refund", "rfnd", payment_id=payment_id, amount=amount, currency="INR",
                        status="processed", speed_processed="normal", settlement_id=None, notes=notes or {})
        pay["amount_refunded"] += amount
        full = pay["amount_refunded"] == pay["amount"]
        pay.update(refund_status="full" if full else "partial", status="refunded" if full else pay["status"])
        self.save(pay)
        self.log("refund", f"refund Rs {amount / 100:.2f} on {payment_id} ({pay['refund_status']})",
                 payment_id=payment_id)
        self.emit("refund.processed", refund=rfnd, payment=pay)
        return rfnd

    # shared by billing and payments

    def _capture(self, pay):
        pay.update(status="captured", captured=True, captured_at=self.now())
        self.save(pay)
        self.emit("payment.captured", payment=pay)
        if pay.get("order_id"):
            order = self.get("order", pay["order_id"])
            order.update(status="paid", amount_paid=order["amount"], amount_due=0)
            self.save(order)
            self.emit("order.paid", order=order, payment=pay)
        if pay.get("payment_link_id"):
            link = self.get("payment_link", pay["payment_link_id"])
            link.update(status="paid", payment_id=pay["id"])
            self.save(link)
            self.emit("payment_link.paid", payment_link=link, payment=pay)
        return pay

    def _fail_payment(self, pay, code):
        pay.update(status="failed", error_code=code, error_description=network.ERRORS.get(code, code))
        self.save(pay)
        self.log("payment", f"payment {pay['id']} failed: {code}", payment_id=pay["id"])
        self.emit("payment.failed", payment=pay)
        return pay

    # settlements and link expiry

    def settlement_jobs(self):
        jobs = []
        unsettled = [p for p in self.store.list("payment") if p["captured_at"] is not None
                     and p["settlement_id"] is None]
        if unsettled:
            due = min(p["captured_at"] for p in unsettled) + config.SETTLEMENT_DAYS * 86400
            jobs.append((due, "settle", self.settle))
        for link in self.store.list("payment_link", status="created"):
            if link["expire_by"]:
                jobs.append((link["expire_by"], "expire link", lambda link=link: self._expire_link(link)))
        return jobs

    def settle(self):
        """Pay out every payment captured at least SETTLEMENT_DAYS ago, minus
        the gateway fee, GST on the fee and refunds not yet deducted."""
        cutoff = self.now() - config.SETTLEMENT_DAYS * 86400
        pays = [p for p in self.store.list("payment") if p["captured_at"] is not None
                and p["settlement_id"] is None and p["captured_at"] <= cutoff]
        if not pays:
            return None
        refunds = [r for r in self.store.list("refund") if r["settlement_id"] is None]
        gross = sum(p["amount"] for p in pays)
        fees = sum(round(p["amount"] * config.FEE_PERCENT / 100) for p in pays)
        tax = round(fees * config.FEE_GST_PERCENT / 100)
        refunded = sum(r["amount"] for r in refunds)
        carried = self.store.meta_get("settlement_carry", 0)
        amount = gross - fees - tax - refunded - carried
        # A batch can come out negative (refunds bigger than new sales). Real
        # gateways recover that from later settlements; here we carry it over.
        self.store.meta_set("settlement_carry", max(0, -amount))
        setl = self.new("settlement", "setl", gross=gross, fees=fees, tax=tax, refunds=refunded,
                        carried_in=carried, carried_out=max(0, -amount), amount=max(0, amount),
                        status="processed",
                        utr="SIMUTR" + new_id("x")[2:12].upper(),
                        payment_ids=[p["id"] for p in pays], refund_ids=[r["id"] for r in refunds])
        for obj in pays + refunds:
            obj["settlement_id"] = setl["id"]
            self.save(obj)
        self.log("settlement", f"settlement {setl['id']} on {fmt(self.now())}: gross Rs {gross / 100:.2f} "
                 f"- fee Rs {fees / 100:.2f} - GST on fee Rs {tax / 100:.2f} - refunds Rs {refunded / 100:.2f}"
                 f"{f' - carried Rs {carried / 100:.2f}' if carried else ''} = Rs {setl['amount'] / 100:.2f}"
                 f"{f' (Rs {-amount / 100:.2f} carried to the next one)' if amount < 0 else ''}")
        self.emit("settlement.processed", settlement=setl)
        return setl

    def _expire_link(self, link):
        link = self.get("payment_link", link["id"])
        if link["status"] == "created":
            link["status"] = "expired"
            self.save(link)
