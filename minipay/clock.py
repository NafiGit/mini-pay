"""A simulated clock. Billing is all about time, so time is something you control.

The current time lives in the store, so every request and every process that
shares the store sees the same "now". Nothing in mini-pay reads the real clock.
"""

from datetime import datetime, timezone

from . import config


def parse(iso):
    return int(datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())


def fmt(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M")


class SimClock:
    def __init__(self, store):
        self.store = store
        if store.meta_get("clock") is None:
            store.meta_set("clock", parse(config.CLOCK_START))

    def now(self):
        return self.store.meta_get("clock")

    def set(self, ts):
        if ts < self.now():
            raise ValueError("the clock only moves forward")
        self.store.meta_set("clock", int(ts))

    def advance(self, seconds):
        """Move time forward without running anything. Engine.advance runs the
        billing work that falls due on the way; use that one normally."""
        self.set(self.now() + int(seconds))
        return self.now()


def add_period(ts, period, interval=1):
    """Next cycle boundary. Months keep the day of month, clamped (Jan 31 -> Feb 28)."""
    if period == "daily":
        return ts + 86400 * interval
    if period == "weekly":
        return ts + 7 * 86400 * interval
    d = datetime.fromtimestamp(ts, timezone.utc)
    months = interval * (12 if period == "yearly" else 1)
    y, m = divmod(d.month - 1 + months, 12)
    y, m = d.year + y, m + 1
    for day in (d.day, 30, 29, 28):
        try:
            return int(d.replace(year=y, month=m, day=day).timestamp())
        except ValueError:
            continue
    raise ValueError("bad date")
