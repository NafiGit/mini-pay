"""The engine: one object that owns the store, the clock and the network.

The real work is split across three files, mixed into Engine here:
  billing.py   plans, customers, subscriptions, mandates, invoices, dunning
  payments.py  orders, payments, capture, refunds, payment links, settlements
  webhooks.py  events, signed deliveries, retries

Engine.advance(seconds) is the heartbeat. It moves the simulated clock forward
and, on the way, runs every job that falls due, in time order: pre-debit
notices, renewals, retries, settlements and webhook retries.
"""

from .billing import Billing
from .clock import SimClock
from .network import Network
from .payments import Payments
from .store import SqliteStore, new_id
from .webhooks import Webhooks


class ApiError(Exception):
    def __init__(self, description, status=400, code="BAD_REQUEST_ERROR", field=None):
        super().__init__(description)
        self.status, self.code, self.description, self.field = status, code, description, field

    def to_json(self):
        return {"error": {"code": self.code, "description": self.description, "field": self.field}}


class Engine(Billing, Payments, Webhooks):
    def __init__(self, store=None, deliver=None):
        self.store = store or SqliteStore()
        self.clock = SimClock(self.store)
        self.network = Network(self.store)
        self.deliver = deliver  # callable(url, body_bytes, headers) -> HTTP status

    def now(self):
        return self.clock.now()

    # shared helpers

    def new(self, entity, prefix, **fields):
        obj = {"id": new_id(prefix), "entity": entity, **fields, "created_at": self.now()}
        return self.store.put(obj)

    def get(self, entity, id):
        obj = self.store.get(entity, id)
        if not obj:
            raise ApiError("The id provided does not exist", 404, field="id")
        return obj

    def save(self, obj):
        return self.store.put(obj)

    def log(self, kind, text, **ids):
        """Human readable timeline, used by the scenarios and the dashboard."""
        self.new("log", "log", kind=kind, text=text, **ids)

    # the heartbeat

    def due_jobs(self):
        """Every (time, label, callable) that will need running at some point."""
        jobs = []
        jobs += self.billing_jobs()
        jobs += self.settlement_jobs()
        jobs += self.webhook_jobs()
        return jobs

    def run_due(self):
        """Run everything already due now. Loops because one job can make another."""
        for _ in range(1000):
            ready = sorted((j for j in self.due_jobs() if j[0] <= self.now()), key=lambda j: j[0])
            if not ready:
                return
            ready[0][2]()
        raise RuntimeError("run_due did not settle")

    def advance(self, seconds):
        target = self.now() + int(seconds)
        self.run_due()
        while True:
            upcoming = [j[0] for j in self.due_jobs() if j[0] <= target]
            if not upcoming:
                break
            self.clock.set(max(self.now(), min(upcoming)))
            self.run_due()
        self.clock.set(target)
        return {"now": self.now()}
