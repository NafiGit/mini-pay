"""Plans, customers, subscriptions, mandates, invoices and dunning.

Subscription states, as Razorpay names them
(https://razorpay.com/docs/payments/subscriptions/states):

  created --mandate approved, future start_at (trial)--> authenticated
  created --first charge right away------------------------> active
  authenticated --first charge at start_at------------------> active
  active --renewal fails--> pending --a retry works--> active
                            pending --4th failure in a row--> halted
  halted --customer pays the open invoice--> active
  active --pause--> paused --resume--> active
  active --last cycle paid--> completed
  any live state --cancel--> cancelled (authenticated + pause also cancels)
  created --not approved by expire_by or start_at--> expired
"""

from . import config
from .clock import add_period, fmt

PERIODS = ("daily", "weekly", "monthly", "quarterly", "yearly")
LIVE = ("created", "authenticated", "active", "pending", "halted", "paused")


def _err(*a, **k):
    from .engine import ApiError
    return ApiError(*a, **k)


def next_cycle(ts, plan):
    if plan["period"] == "quarterly":
        return add_period(ts, "monthly", 3 * plan["interval"])
    return add_period(ts, plan["period"], plan["interval"])


class Billing:
    # plans, customers, offers, add-ons

    def create_plan(self, period, interval, item, notes=None):
        if period not in PERIODS:
            raise _err("period must be one of " + ", ".join(PERIODS), field="period")
        # Razorpay: daily plans need interval >= 7; amount at least 100 paise.
        if int(interval) < (7 if period == "daily" else 1):
            raise _err("interval too small (daily plans need at least 7)", field="interval")
        if int(item.get("amount", 0)) < 100:
            raise _err("amount must be at least 100 paise", field="amount")
        return self.new("plan", "plan", period=period, interval=int(interval),
                        item={"name": item.get("name", "Plan"), "amount": int(item["amount"]),
                              "currency": item.get("currency", "INR"),
                              "description": item.get("description", "")},
                        notes=notes or {})

    def create_customer(self, name, email="", contact="", notes=None):
        return self.new("customer", "cust", name=name, email=email, contact=contact, notes=notes or {})

    def create_offer(self, name, type, value, cycles):
        """A coupon. 'flat' takes value in paise, 'percent' a whole percent, taken
        off the plan line of the first `cycles` paid invoices. (Razorpay creates
        offers in its Dashboard only; this API is mini-pay's own.)"""
        if type not in ("flat", "percent"):
            raise _err("type must be flat or percent", field="type")
        return self.new("offer", "offer", name=name, type=type, value=int(value), cycles=int(cycles))

    def create_addon(self, sub_id, item, quantity=1):
        """A one time charge that rides on the subscription's next invoice.
        (Razorpay's FAQ now lists add-ons as deprecated; kept here to teach.)"""
        sub = self.get("subscription", sub_id)
        if sub["status"] not in LIVE:
            raise _err("Subscription is not live")
        return self.new("addon", "ao", subscription_id=sub_id, quantity=int(quantity), invoice_id=None,
                        item={"name": item["name"], "amount": int(item["amount"]), "currency": "INR"})

    # subscriptions

    def create_subscription(self, plan_id, total_count, customer_id=None, quantity=1,
                            start_at=None, expire_by=None, offer_id=None, notes=None):
        self.get("plan", plan_id)
        offer = self.get("offer", offer_id) if offer_id else None
        if start_at is not None and int(start_at) <= self.now():
            raise _err("start_at cannot be in the past", field="start_at")
        sub = self.new("subscription", "sub", plan_id=plan_id, customer_id=customer_id,
                       status="created", quantity=int(quantity), total_count=int(total_count),
                       paid_count=0, remaining_count=int(total_count),
                       start_at=int(start_at) if start_at else None,
                       expire_by=int(expire_by) if expire_by else None,
                       charge_at=None, current_start=None, current_end=None, ended_at=None,
                       cancel_at_cycle_end=False, offer_id=offer_id,
                       offer_cycles_left=offer["cycles"] if offer else 0,
                       pending_update=None, mandate_id=None, failed_attempts=0,
                       first_failed_at=None, retry_at=None, auth_attempts=0, notes=notes or {})
        sub["short_url"] = "/checkout/" + sub["id"]
        return self.save(sub)

    def authenticate(self, sub_id, instrument):
        """The customer approved a mandate at checkout, with full authentication
        (OTP or UPI PIN in real life). A trial (future start_at) is authorised
        with a Rs 5 charge, refunded at once. An immediate start charges the
        first cycle now, and that charge is the authorisation."""
        sub = self.get("subscription", sub_id)
        if sub["status"] != "created":
            raise _err("Subscription is " + sub["status"] + ", not created")
        sub["auth_attempts"] += 1
        self.save(sub)
        plan = self.get("plan", sub["plan_id"])
        trial = sub["start_at"] is not None
        if trial:
            inv = {"id": None, "amount": config.TRIAL_AUTH_AMOUNT_PAISE}
            pay = self._debit(sub, inv, instrument, recurring=False, description="authorisation, refunded")
            if pay["status"] != "captured":
                return pay
            self.refund(pay["id"], notes={"reason": "trial authorisation"})
        mandate = self.new("mandate", "mandate", subscription_id=sub_id, customer_id=sub["customer_id"],
                           method=instrument["method"], max_amount=config.MANDATE_DEFAULT_MAX_PAISE,
                           frequency=plan["period"], status="active", instrument=instrument,
                           **self._public(instrument))
        if trial:
            sub.update(status="authenticated", charge_at=sub["start_at"], mandate_id=mandate["id"])
            self.save(sub)
            self.log("sub", f"mandate approved ({instrument['method']}); free until {fmt(sub['start_at'])}",
                     subscription_id=sub_id)
            self.emit("subscription.authenticated", subscription=sub)
            return self.get("payment", pay["id"])
        sub.update(charge_at=self.now(), mandate_id=mandate["id"])
        inv = self._open_invoice(sub)
        pay = self._debit(sub, inv, instrument, recurring=False)
        if pay["status"] != "captured":  # stays created; the customer can try again
            mandate["status"] = "cancelled"
            self.save(mandate)
            sub.update(mandate_id=None)
            self.save(sub)
            return pay
        self._cycle_paid(sub, inv, pay)
        return pay

    def cancel(self, sub_id, cancel_at_cycle_end=False):
        sub = self.get("subscription", sub_id)
        if sub["status"] not in LIVE:
            raise _err("Subscription is already " + sub["status"])
        if cancel_at_cycle_end:
            # Razorpay refuses this when no cycle is running or in the final cycle.
            if sub["status"] in ("created", "authenticated") or sub["remaining_count"] <= 1:
                raise _err("cancel_at_cycle_end needs a running cycle that is not the last one")
            sub["cancel_at_cycle_end"] = True
            self.log("sub", "will cancel at cycle end " + fmt(sub["current_end"]), subscription_id=sub_id)
            return self.save(sub)
        return self._end(sub, "cancelled", "subscription.cancelled")

    def pause(self, sub_id):
        sub = self.get("subscription", sub_id)
        if sub["status"] == "authenticated":  # documented Razorpay behaviour
            return self._end(sub, "cancelled", "subscription.cancelled")
        if sub["status"] != "active":
            raise _err("Only an active subscription can be paused")
        sub.update(status="paused", paused_at=self.now(), pause_initiated_by="self")
        self.save(sub)
        self.log("sub", "paused", subscription_id=sub_id)
        self.emit("subscription.paused", subscription=sub)
        return sub

    def resume(self, sub_id):
        """Back to active. Cycles that fell inside the pause are skipped, not billed."""
        sub = self.get("subscription", sub_id)
        if sub["status"] != "paused":
            raise _err("Only a paused subscription can be resumed")
        plan = self.get("plan", sub["plan_id"])
        while sub["charge_at"] < self.now():
            sub["charge_at"] = next_cycle(sub["charge_at"], plan)
        sub.update(status="active", paused_at=None)
        self.save(sub)
        self.log("sub", "resumed; next charge " + fmt(sub["charge_at"]), subscription_id=sub_id)
        self.emit("subscription.resumed", subscription=sub)
        return sub

    def update(self, sub_id, plan_id=None, quantity=None, schedule_change_at="now"):
        """Change plan or quantity, now or at cycle end.

        'now' follows Razorpay's documented proration
        (https://razorpay.com/docs/payments/subscriptions/update): per day
        amount = old amount / days in cycle, days used = change day - 1, the
        unused days are credited, and the new plan is charged against that
        credit right away. A new cycle starts today. If the charge fails the
        subscription is not changed. A negative difference is refunded.
        'cycle_end' switches at the next renewal with no adjustment."""
        sub = self.get("subscription", sub_id)
        if sub["status"] != "active":
            raise _err("Only an active subscription can be updated")
        new_plan = self.get("plan", plan_id or sub["plan_id"])
        qty = int(quantity or sub["quantity"])
        if schedule_change_at == "cycle_end":
            sub.update(pending_update={"plan_id": new_plan["id"], "quantity": qty},
                       has_scheduled_changes=True, change_scheduled_at=sub["current_end"])
            self.save(sub)
            self.log("sub", "plan change scheduled for " + fmt(sub["current_end"]), subscription_id=sub_id)
            return sub
        old_plan = self.get("plan", sub["plan_id"])
        p = proration(old_plan["item"]["amount"] * sub["quantity"], new_plan["item"]["amount"] * qty,
                      sub["current_start"], sub["current_end"], self.now())
        lines = [{"type": "plan", "name": new_plan["item"]["name"], "unit_amount": new_plan["item"]["amount"],
                  "quantity": qty, "amount": new_plan["item"]["amount"] * qty},
                 {"type": "proration", "name": f"Credit: {p['days_unused']} unused days of "
                  f"{old_plan['item']['name']}", "unit_amount": -p["credit"], "quantity": 1, "amount": -p["credit"]}]
        changed = dict(sub, plan_id=new_plan["id"], quantity=qty, charge_at=self.now())
        mandate = self.get("mandate", sub["mandate_id"])
        if p["net"] > 0:
            inv = self._save_invoice(changed, lines, self._totals(lines), self.now(), next_cycle(self.now(), new_plan))
            pay = self._debit(sub, inv, mandate["instrument"], recurring=True)
            if pay["status"] != "captured":
                inv["status"] = "expired"
                self.save(inv)
                self.log("sub", "plan change charge failed; subscription not updated", subscription_id=sub_id)
                return {**sub, "proration": p, "error": pay["error_code"]}
            inv.update(status="paid", paid_at=self.now(), amount_paid=inv["amount"], payment_id=pay["id"])
            self.save(inv)
            self.emit("invoice.paid", invoice=inv, payment=pay)
        elif p["net"] < 0:
            last = [x for x in self.store.list("payment", subscription_id=sub_id) if x["status"] == "captured"]
            if last:  # Razorpay issues a credit note; here a plain refund
                self.refund(last[-1]["id"], amount=min(-p["net"], last[-1]["amount"]))
        sub.update(plan_id=new_plan["id"], quantity=qty, current_start=self.now(),
                   current_end=next_cycle(self.now(), new_plan))
        sub["charge_at"] = sub["current_end"]
        self.save(sub)
        self.log("sub", f"plan changed to {new_plan['item']['name']}: credit Rs {p['credit'] / 100:.2f}, "
                 f"charged Rs {max(p['net'], 0) / 100:.2f}; next charge {fmt(sub['charge_at'])}",
                 subscription_id=sub_id)
        self.emit("subscription.updated", subscription=sub)
        return {**sub, "proration": p}

    def pay_open_invoice(self, sub_id, instrument):
        """The customer pays a pending or halted subscription's open invoice at
        checkout. This is also the fresh authentication for a debit over the
        AFA limit. Razorpay moves a halted subscription back to active this way."""
        sub = self.get("subscription", sub_id)
        inv = self._unpaid_invoice(sub_id)
        if sub["status"] not in ("pending", "halted") or not inv:
            raise _err("Nothing to pay on this subscription")
        pay = self._debit(sub, inv, instrument, recurring=False)
        if pay["status"] == "captured":
            self._cycle_paid(sub, inv, pay)
        return pay

    # scheduled work

    def billing_jobs(self):
        jobs = []
        for sub in self.store.list("subscription"):
            s = sub["status"]
            if s == "created":
                ends = [t for t in (sub["expire_by"], sub["start_at"]) if t]
                if ends:
                    jobs.append((min(ends), "expire", lambda sub=sub: self._end(sub, "expired", None)))
                continue
            if s == "active" and sub["cancel_at_cycle_end"]:
                jobs.append((sub["current_end"], "cancel",
                             lambda sub=sub: self._end(sub, "cancelled", "subscription.cancelled")))
                continue
            if s not in ("authenticated", "active", "pending") or (s == "pending" and not sub["retry_at"]):
                continue
            due = sub["retry_at"] if s == "pending" else sub["charge_at"]
            # One notice per cycle. NPCI allows up to 3 retries against one
            # pre-debit notification, so the retries reuse it.
            key = f"{sub['id']}@{sub['charge_at']}"
            notice = self.store.list("notice", key=key)
            if not notice:
                at = sub["charge_at"] - config.PRE_DEBIT_NOTICE_SECONDS
                jobs.append((at, "notice", lambda sub=sub, key=key: self._notify(sub, key)))
            else:
                at = max(due, notice[0]["created_at"] + config.PRE_DEBIT_NOTICE_SECONDS)
                jobs.append((at, "debit", lambda sub=sub: self._renew(sub)))
        return jobs

    def _notify(self, sub, key):
        amount = self._preview_amount(sub)
        at = max(sub["charge_at"], self.now() + config.PRE_DEBIT_NOTICE_SECONDS)
        self.new("notice", "notice", key=key, subscription_id=sub["id"], debit_at=at, amount=amount)
        self.log("notice", f"pre-debit notice: Rs {amount / 100:.2f} will be debited on {fmt(at)}",
                 subscription_id=sub["id"])

    def _renew(self, sub):
        sub = self.get("subscription", sub["id"])
        mandate = self.get("mandate", sub["mandate_id"])
        inv = self._unpaid_invoice(sub["id"]) or self._open_invoice(sub)
        too_big = ("authentication_required" if inv["amount"] > config.AFA_LIMIT_PAISE else
                   "mandate_max_exceeded" if inv["amount"] > mandate["max_amount"] else None)
        pay = self._debit(sub, inv, mandate["instrument"], recurring=True, force_error=too_big)
        if pay is None or pay["status"] == "captured":
            return self._cycle_paid(sub, inv, pay)
        self._dunning(sub, pay)

    def _dunning(self, sub, pay):
        sub["failed_attempts"] += 1
        n = sub["failed_attempts"]
        if n == 1:
            sub["first_failed_at"] = self.now()
        if pay["error_code"] == "authentication_required":
            sub.update(status="pending", retry_at=None)  # only the customer can fix this one
        elif n <= len(config.DUNNING_RETRY_OFFSETS):
            sub.update(status="pending", retry_at=sub["first_failed_at"] + config.DUNNING_RETRY_OFFSETS[n - 1])
        else:
            sub.update(status="halted", retry_at=None)
            self.save(sub)
            self.log("sub", f"attempt {n} failed ({pay['error_code']}): halted", subscription_id=sub["id"])
            return self.emit("subscription.halted", subscription=sub)
        self.save(sub)
        nxt = fmt(sub["retry_at"]) if sub["retry_at"] else "customer must authenticate"
        self.log("sub", f"attempt {n} failed ({pay['error_code']}): pending, next try {nxt}",
                 subscription_id=sub["id"])
        self.emit("subscription.pending", subscription=sub)  # Razorpay sends it on every failed try

    # invoices and money movement

    def _cycle_paid(self, sub, inv, pay):
        plan = self.get("plan", sub["plan_id"])
        was = sub["status"]
        start = inv["billing_start"]
        end = inv["billing_end"]
        inv.update(status="paid", paid_at=self.now(), amount_paid=inv["amount"],
                   payment_id=pay["id"] if pay else None)
        self.save(inv)
        if sub["offer_cycles_left"] and inv.get("discount"):
            sub["offer_cycles_left"] -= 1
        sub.update(status="active", paid_count=sub["paid_count"] + 1, current_start=start,
                   current_end=end, charge_at=end, failed_attempts=0, first_failed_at=None, retry_at=None)
        sub["remaining_count"] = sub["total_count"] - sub["paid_count"]
        self.save(sub)
        self.log("sub", f"cycle {sub['paid_count']}/{sub['total_count']} paid Rs {inv['amount'] / 100:.2f} "
                 f"({plan['item']['name']}); next charge {fmt(end)}", subscription_id=sub["id"])
        self.emit("invoice.paid", invoice=inv, payment=pay)
        if was != "active":  # from created, authenticated, pending or halted
            self.emit("subscription.activated", subscription=sub)
        self.emit("subscription.charged", subscription=sub, payment=pay)
        if sub["remaining_count"] == 0:
            sub.update(status="completed", ended_at=self.now(), charge_at=None)
            self.save(sub)
            self.log("sub", "all cycles paid: completed", subscription_id=sub["id"])
            self.emit("subscription.completed", subscription=sub)

    def _end(self, sub, status, event):
        sub = self.get("subscription", sub["id"])
        sub.update(status=status, ended_at=self.now(), charge_at=None, retry_at=None)
        if sub["mandate_id"]:
            m = self.get("mandate", sub["mandate_id"])
            m["status"] = "cancelled"
            self.save(m)
        inv = self._unpaid_invoice(sub["id"])
        if inv:
            inv["status"] = "expired"
            self.save(inv)
        self.save(sub)
        self.log("sub", status, subscription_id=sub["id"])
        if event:
            self.emit(event, subscription=sub)
        return sub

    def _unpaid_invoice(self, sub_id):
        open_ = [i for i in self.store.list("invoice", subscription_id=sub_id) if i["status"] == "issued"]
        return open_[-1] if open_ else None

    def _preview_amount(self, sub):
        inv = self._unpaid_invoice(sub["id"])
        return inv["amount"] if inv else self._totals(self._cycle_lines(sub)[0])["amount"]

    def _open_invoice(self, sub):
        """Issue the invoice for the cycle starting at charge_at."""
        if sub["pending_update"]:
            sub.update(plan_id=sub["pending_update"]["plan_id"], quantity=sub["pending_update"]["quantity"],
                       pending_update=None, has_scheduled_changes=False, change_scheduled_at=None)
            self.save(sub)
            self.emit("subscription.updated", subscription=sub)
        plan = self.get("plan", sub["plan_id"])
        lines, addons = self._cycle_lines(sub)
        inv = self._save_invoice(sub, lines, self._totals(lines), sub["charge_at"],
                                 next_cycle(sub["charge_at"], plan))
        for ao in addons:
            ao["invoice_id"] = inv["id"]
            self.save(ao)
        return inv

    def _save_invoice(self, sub, lines, totals, start, end):
        return self.new("invoice", "inv", type="invoice", subscription_id=sub["id"],
                        customer_id=sub["customer_id"], status="issued", currency="INR",
                        line_items=lines, billing_start=start, billing_end=end,
                        amount_paid=0, payment_id=None, paid_at=None, **totals)

    def _cycle_lines(self, sub):
        plan = self.get("plan", sub["plan_id"])
        unit = plan["item"]["amount"]
        lines = [{"type": "plan", "name": plan["item"]["name"], "unit_amount": unit,
                  "quantity": sub["quantity"], "amount": unit * sub["quantity"]}]
        addons = [a for a in self.store.list("addon", subscription_id=sub["id"]) if a["invoice_id"] is None]
        for a in addons:
            lines.append({"type": "addon", "name": a["item"]["name"], "unit_amount": a["item"]["amount"],
                          "quantity": a["quantity"], "amount": a["item"]["amount"] * a["quantity"]})
        if sub["offer_id"] and sub["offer_cycles_left"] > 0:
            offer = self.get("offer", sub["offer_id"])
            base = lines[0]["amount"]
            off = min(base, offer["value"] if offer["type"] == "flat" else round(base * offer["value"] / 100))
            lines.append({"type": "discount", "name": "Offer " + offer["name"], "unit_amount": -off,
                          "quantity": 1, "amount": -off})
        return lines, addons

    def _totals(self, lines):
        gross = max(0, sum(line["amount"] for line in lines))
        tax = gst(gross)
        amount = gross if config.GST_INCLUSIVE else gross + tax
        discount = -sum(line["amount"] for line in lines if line["type"] == "discount")
        return {"gross_amount": gross, "discount": discount, "tax_amount": tax,
                "taxable_amount": amount - tax, "tax_rate": config.GST_RATE_PERCENT,
                "tax_inclusive": config.GST_INCLUSIVE, "amount": amount}

    def _public(self, instrument):
        """The parts of an instrument that are safe to show: never a full card number."""
        return {k: instrument[k] for k in ("vpa", "last4", "network", "bank") if k in instrument}

    def _debit(self, sub, inv, instrument, recurring, description=None, force_error=None):
        """Charge an invoice through the network. Subscription charges are auto captured."""
        if inv["amount"] == 0:
            return None
        pay = self.new("payment", "pay", amount=inv["amount"], currency="INR", status="created",
                       method=instrument["method"], subscription_id=sub["id"], invoice_id=inv["id"],
                       order_id=None, recurring=recurring, description=description,
                       amount_refunded=0, refund_status=None, captured=False, captured_at=None,
                       settlement_id=None, error_code=None, error_description=None,
                       **self._public(instrument))
        fail = force_error or self.network.debit(instrument, inv["amount"], recurring=recurring)
        if fail:
            return self._fail_payment(pay, fail)
        return self._capture(pay)


def gst(amount):
    """GST inside an inclusive price, or on top of an exclusive one."""
    r = config.GST_RATE_PERCENT
    if config.GST_INCLUSIVE:
        return amount - round(amount * 100 / (100 + r))
    return round(amount * r / 100)


def proration(old_amount, new_amount, cycle_start, cycle_end, now):
    """Razorpay's documented formula: per day = old amount / days in cycle;
    days used = change day - 1 (so the change day itself is not used);
    credit = per day x unused days; charge = new amount - credit."""
    days = round((cycle_end - cycle_start) / 86400)
    change_day = (now - cycle_start) // 86400 + 1
    unused = days - (change_day - 1)
    credit = round(old_amount * unused / days)
    return {"days_in_cycle": days, "change_day": change_day, "days_unused": unused,
            "credit": credit, "new_amount": new_amount, "net": new_amount - credit}
