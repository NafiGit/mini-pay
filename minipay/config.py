"""Every number mini-pay uses, in one place, so you can see and change them.

These are teaching defaults, not Razorpay's real values. Where a number is
meant to mirror a real rule, the comment says so and says it must be checked
against the primary source before you rely on it.
"""

import os

# API keys. Test mode only. A key id that starts with "mp_live_" is refused,
# because mini-pay never moves real money. These are dev only demo values.
KEY_ID = os.environ.get("MINIPAY_KEY_ID", "mp_test_demo0000000001")
KEY_SECRET = os.environ.get("MINIPAY_KEY_SECRET", "demo_secret_change_me")
LIVE_MODE_ENABLED = False

# Secret the demo merchant uses for its own webhook endpoint (/demo/webhook).
DEMO_WEBHOOK_SECRET = os.environ.get("MINIPAY_WEBHOOK_SECRET", "demo_webhook_secret")

# The simulated clock starts here (UTC). Nothing reads the real time.
CLOCK_START = "2027-01-01T00:00:00Z"

# Per-debit limit for an automatic mandate debit. A debit above this needs the
# customer to authenticate again. 1500000 paise is Rs 15,000, the limit without
# additional factor of authentication (AFA) in RBI's Digital Payments
# E-mandate Framework, 2026 (April 21, 2026), para 8(a). Para 8(b) allows
# Rs 1,00,000 for insurance premiums, mutual funds and credit card bills;
# mini-pay does not model merchant categories.
# https://www.rbi.org.in/Scripts/BS_ViewMasDirections.aspx?id=13374
AFA_LIMIT_PAISE = 1500000

# Default upper limit the customer approves when they set up a mandate.
MANDATE_DEFAULT_MAX_PAISE = AFA_LIMIT_PAISE

# The customer must be told about an auto-debit at least 24 hours before it
# (same RBI framework, para 6(a); NPCI UPI AutoPay "Pre-Debit Notification").
PRE_DEBIT_NOTICE_SECONDS = 24 * 3600

# Dunning: a renewal fails at T, then is retried at T+1, T+2 and T+3 days.
# Four failures in a row and the subscription is halted. This matches
# Razorpay's card retry docs (https://razorpay.com/docs/us/payments/subscriptions/payment-retries)
# and its test mode page (https://razorpay.com/docs/payments/subscriptions/test).
# Values are seconds after the first failure (T).
DUNNING_RETRY_OFFSETS = [1 * 86400, 2 * 86400, 3 * 86400]

# A trial (future start_at) is authorised with a Rs 5 charge that is refunded
# right away; an immediate start is authorised with the plan amount.
# https://razorpay.com/docs/payments/subscriptions/workflow
TRIAL_AUTH_AMOUNT_PAISE = 500

# GST on invoices. A simple flat rate for teaching. Real GST (place of supply,
# CGST plus SGST or IGST, HSN or SAC codes, exemptions) needs a CA.
GST_RATE_PERCENT = 18
GST_INCLUSIVE = True  # True: the plan price already includes GST

# Settlement: the gateway keeps a fee, then pays the rest T+N days later.
# The fee and N here are placeholders, not Razorpay's pricing.
FEE_PERCENT = 2.0
FEE_GST_PERCENT = 18  # GST charged on the gateway fee
SETTLEMENT_DAYS = 2   # T+2 on the simulated clock

# Webhook delivery: any non-2xx, or no answer within 5 seconds, is a failure.
# Retries back off exponentially (first wait below, doubling each time) for
# 24 hours after the event was created; then the webhook is disabled.
# https://razorpay.com/docs/webhooks and https://razorpay.com/docs/webhooks/best-practices
# The first wait (60 s) is mini-pay's own choice; Razorpay does not publish it.
WEBHOOK_TIMEOUT_SECONDS = 5
WEBHOOK_FIRST_RETRY_SECONDS = 60
WEBHOOK_RETRY_WINDOW_SECONDS = 24 * 3600

# The receiver remembers event ids for this long and refuses anything older.
# It must be longer than the whole webhook retry window above.
RECEIVER_WINDOW_SECONDS = 2 * 86400
