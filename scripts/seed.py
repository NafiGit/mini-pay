"""Create minipay.db with demo data: two plans, a webhook to /demo/webhook,
a customer, an offer, one subscription waiting for checkout and an order.

    python3 scripts/seed.py        then   python3 -m minipay.server
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from minipay import config  # noqa: E402
from minipay.api import App  # noqa: E402
from minipay.engine import Engine  # noqa: E402
from minipay.store import SqliteStore  # noqa: E402

path = os.environ.get("MINIPAY_DB", "minipay.db")
if os.path.exists(path):
    os.remove(path)
app = App(Engine(SqliteStore(path)))
e = app.engine
seed = e.store.meta_get("demo")
cust = e.create_customer("Demo Customer", "customer@example.com", "+910000000000")
offer = e.create_offer("WELCOME50", "percent", 50, 2)
sub = e.create_subscription(seed["plan_id"], 12, cust["id"], start_at=e.now() + 7 * 86400)
order = e.create_order(19900, receipt="ebook-seed")
print(f"database      {path}")
print(f"key id        {config.KEY_ID}   (test mode, dev only secret in minipay/config.py)")
print(f"plans         {seed['plan_id']} (Rs 499/mo), {seed['plus_plan_id']} (Rs 999/mo)")
print(f"customer      {cust['id']}")
print(f"offer         {offer['id']} (50% off, 2 cycles)")
print(f"subscription  {sub['id']} -> open http://127.0.0.1:8090{sub['short_url']}")
print(f"order         {order['id']} (Rs 199)")
