# mini-pay

A tiny, readable copy of the parts of Razorpay that make subscriptions work,
written in Python standard library code plus a small JavaScript widget. You
can run it on a laptop, read it in an evening, and break it on purpose.

It does:

* plans, customers and subscriptions with Razorpay's states: created,
  authenticated, active, pending, halted, cancelled, completed, expired and
  paused (resume goes back to active)
* free trials as a future `start_at`, authorised with a Rs 5 charge that is
  refunded straight away
* a mandate step on a hosted checkout page (fake UPI AutoPay or card), a
  pre-debit notice at least 24 hours before every automatic debit, and a
  per-debit limit above which the customer has to authenticate again
* a billing engine on a simulated clock: invoices per cycle, retries at
  T+1, T+2 and T+3 days, then halted
* plan changes with proration, add-ons, coupons for N cycles, a GST line
* one time payments: orders, authorise then capture, refunds, payment links
* settlements: captured money minus a fee, paid out T+N days later
* signed webhooks with retries, plus a receiver that rejects bad signatures,
  replays and stale events
* a drop-in checkout widget (`static/checkout.js`) with Card, UPI (collect
  and QR) and Netbanking tabs, and a demo shop page that uses it

**It is test mode only.** No real money, no real cards, no calls to any
payment provider. Only the test cards and test UPI ids listed below are
accepted. Any other card number, even one that looks valid, is refused in the
browser before it is sent. Card numbers are never stored or logged, only the
last four digits.

This repo goes with the BlogLLM series
[How Subscriptions Work](https://blogllm.com/series/how-subscriptions-work), part 8:
[Build your own Razorpay subscriptions clone](https://blogllm.com/p/build-your-own-razorpay-subscriptions-clone).

## Live demo

* Demo shop (one time purchase and a 7 day free trial): https://mini-pay-blogllm.vercel.app/
* Dashboard (subscriptions, invoices, payments, settlements, webhooks): https://mini-pay-blogllm.vercel.app/dashboard

The demo runs on a Vercel Python function with SQLite in `/tmp`, so its data
resets whenever the function cold starts, and every visitor shares the same
simulated clock. Test mode only: use the test cards and UPI ids below.

## The series

1. [Follow one subscription from free trial to settlement](https://blogllm.com/p/follow-one-subscription-from-free-trial-to-settlement)
2. [How UPI AutoPay and card mandates charge you every month](https://blogllm.com/p/how-upi-autopay-and-card-mandates-charge-you-every-month)
3. [The subscription state machine from created to halted](https://blogllm.com/p/the-subscription-state-machine-from-created-to-halted)
4. [How payment webhooks prove they are real](https://blogllm.com/p/how-payment-webhooks-prove-they-are-real)
5. [What happens when a renewal payment fails](https://blogllm.com/p/what-happens-when-a-renewal-payment-fails)
6. [Invoices, upgrades, add-ons and coupons](https://blogllm.com/p/invoices-upgrades-add-ons-and-coupons-in-subscription-billing)
7. [How an open source billing engine works inside](https://blogllm.com/p/how-an-open-source-billing-engine-works-inside)
8. [Build your own Razorpay subscriptions clone](https://blogllm.com/p/build-your-own-razorpay-subscriptions-clone)

## Architecture

```mermaid
flowchart LR
    Shop[Merchant page with checkout.js] ==>|POST /checkout/api/pay| API[api.py router]
    Backend[Merchant backend] ==>|/v1/... with key id and secret| API
    API ==> E[engine.py]
    E ==> B[billing.py: subscriptions, invoices, dunning]
    E ==> P[payments.py: orders, refunds, settlements]
    E ==> W[webhooks.py: signed events, retries]
    B ==> N[network.py: test cards and UPI ids]
    P ==> N
    E ==> C[clock.py: simulated time]
    E ==> S[(store.py: SQLite)]
    W ==>|X-MiniPay-Signature| R[Receiver: examples/receiver.py]
    API --> L[server.py locally]
    API --> V[api/index.py on Vercel]
```

| File | Job |
|:-|:-|
| `minipay/config.py` | every limit, rate and schedule in one place, with sources |
| `minipay/clock.py` | the simulated clock and month arithmetic |
| `minipay/store.py` | storage behind five methods: get, put, list, meta_get, meta_set |
| `minipay/network.py` | the pretend payment network: test cards, test UPI ids, test banks |
| `minipay/signatures.py` | HMAC SHA256 for webhooks and checkout signatures |
| `minipay/billing.py` | plans, subscriptions, mandates, invoices, proration, coupons, dunning |
| `minipay/payments.py` | orders, capture, refunds, payment links, UPI QR, settlements |
| `minipay/webhooks.py` | events, signed deliveries, retries with backoff |
| `minipay/engine.py` | ties it together; `advance()` runs whatever falls due |
| `minipay/api.py` | HTTP routing with no framework, used by both entry points |
| `minipay/server.py` | local server: `python3 -m minipay.server` |
| `api/index.py`, `vercel.json` | the same handler as a Vercel Python function |
| `examples/receiver.py` | a webhook receiver you can copy into your own backend |
| `static/checkout.js` | the checkout widget |
| `static/checkout.html` | hosted checkout page for `/checkout/{sub_id}` and `/pl/{id}` |
| `static/merchant-demo.html` | a fake shop: one time purchase and a free trial |
| `static/dashboard.html` | tables of subscriptions, invoices, payments, settlements, webhooks |
| `scripts/seed.py` | creates `minipay.db` with demo data |
| `scripts/scenarios.py` | the six part 8 scenarios, output saved in `sim_output/` |
| `scripts/demo_curl.sh` | walks through the API with curl |
| `tests/test_minipay.py` | unit tests, standard library only |
| `tests/e2e_browser.py` | optional browser test with Playwright |

## Quick start

Needs Python 3.9 or newer. No packages to install.

```sh
python3 scripts/seed.py              # creates minipay.db with demo data
python3 -m minipay.server            # http://127.0.0.1:8090
```

Then open:

* http://127.0.0.1:8090/ for the demo shop (buy an e-book, start a trial)
* http://127.0.0.1:8090/dashboard for the dashboard

In another terminal:

```sh
sh scripts/demo_curl.sh              # the API, step by step
python3 scripts/scenarios.py         # six scenarios on the simulated clock
python3 -m unittest discover -s tests
```

Settings come from environment variables:

| Variable | Default | Meaning |
|:-|:-|:-|
| `MINIPAY_PORT` | `8090` | HTTP port |
| `MINIPAY_DB` | `minipay.db` | SQLite file |
| `MINIPAY_KEY_ID` | `mp_test_demo0000000001` | API key id. A key starting `mp_live_` is always refused. |
| `MINIPAY_KEY_SECRET` | a dev only value in `config.py` | API key secret, also signs checkout responses |
| `MINIPAY_WEBHOOK_SECRET` | a dev only value in `config.py` | secret of the demo shop's webhook |
| `MINIPAY_QUIET` | unset | `1` turns off request logs |

The server logs request lines only, never request bodies.

## Test values

| Kind | Value | What happens |
|:-|:-|:-|
| Card | `4111 1111 1111 1111` | works, renewals work |
| Card | `5555 5555 5555 4444` | works, renewals work |
| Card | `4000 0000 0000 0002` | declined |
| Card | `4000 0000 0000 9995` | first payment works, renewals fail with insufficient funds |
| UPI | `success@mini` | works |
| UPI | `failure@mini` | declined |
| UPI | `low_balance@mini` | has Rs 600, then runs dry |
| Netbanking | any test bank | a pretend bank page with Success and Failure buttons |

Any expiry and any 3 digit CVV work with the test cards. These numbers are
mini-pay's own, not Razorpay's test cards.

## API

All `/v1` routes use HTTP basic auth with the key id and secret, like
Razorpay. Amounts are in paise. Lists come back as
`{"entity": "collection", "count": n, "items": [...]}`, errors as
`{"error": {"code", "description", "field"}}`.

| Method and path | What it does |
|:-|:-|
| `GET, POST /v1/plans` | `period` (daily, weekly, monthly, quarterly, yearly), `interval`, `item.amount` |
| `GET, POST /v1/customers` | `name`, `email`, `contact` |
| `GET, POST /v1/subscriptions` | `plan_id`, `total_count`, `customer_id`, `quantity`, `start_at`, `expire_by`, `offer_id`. Returns a `short_url` to the hosted checkout. |
| `GET, PATCH /v1/subscriptions/{id}` | PATCH changes `plan_id` or `quantity` with `schedule_change_at` `now` or `cycle_end` |
| `POST /v1/subscriptions/{id}/cancel` | `cancel_at_cycle_end` 0 or 1 |
| `POST /v1/subscriptions/{id}/pause`, `/resume` | pause an active one, resume a paused one |
| `POST /v1/subscriptions/{id}/addons` | one time charge on the next invoice |
| `GET, POST /v1/offers` | coupon: `type` flat or percent, `value`, `cycles` (mini-pay only; Razorpay makes offers in its Dashboard) |
| `GET /v1/invoices?subscription_id=` | invoices with line items and GST |
| `GET, POST /v1/orders` | `amount`, `receipt`, `payment_capture` 1 or 0 |
| `GET /v1/payments/{id}` | one payment |
| `POST /v1/payments/{id}/capture` | capture an authorised payment, `amount` must match |
| `POST /v1/payments/{id}/refund` | full, or partial with `amount` |
| `GET /v1/refunds`, `/v1/settlements`, `/v1/mandates` | lists |
| `GET, POST /v1/payment_links` | one time link with `short_url` `/pl/{id}` |
| `GET, POST /v1/webhooks` | `url`, `secret`, `events` (or `["*"]`) |
| `GET /v1/webhooks/deliveries` | delivery log with every attempt |
| `GET /v1/_sim/clock`, `POST /v1/_sim/advance` | read or move the simulated clock (`seconds` or `days`) |

The checkout widget talks to `/checkout/api/*` with the public key id only,
and the demo shop's backend lives under `/demo/*`.

### The widget

```html
<script src="http://127.0.0.1:8090/static/checkout.js"></script>
<script>
  new MiniPay({
    key: "mp_test_demo0000000001",
    order_id: "order_...",            // or subscription_id, or payment_link_id
    name: "Demo shop",
    description: "E-book",
    handler: function (resp) {
      // resp has minipay_payment_id, minipay_order_id (or _subscription_id)
      // and minipay_signature. Send it to your server and verify it there.
    },
    modal: { ondismiss: function () {} }
  }).open();
</script>
```

The signature is the hex HMAC SHA256 of `order_id|payment_id` (or
`payment_id|subscription_id`) keyed with your key secret, the same recipe
Razorpay documents. Never mark an order paid from the browser callback alone.

### Webhooks

Each delivery carries `X-MiniPay-Signature`, the hex HMAC SHA256 of the raw
body keyed with the webhook secret, and `X-MiniPay-Event-Id`, the same on
every retry. They play the part of Razorpay's `X-Razorpay-Signature` and
`x-razorpay-event-id`. A non-2xx answer, or none within 5 seconds, is a
failure. Retries wait 1, 2, 4, 8 minutes and so on, for 24 hours from the
event, then the webhook is disabled. The 24 hours, the 5 seconds and the
exponential backoff follow Razorpay's docs; the first wait of one minute is
mini-pay's own choice.

`examples/receiver.py` checks the signature on the raw bytes, ignores an
event id it has already seen, and refuses events older than two days, which
is longer than the retry window. That last rule is what stops an old event
being replayed after the receiver has forgotten its id.

## How the billing engine works

Time only moves when you call `advance()`. It asks every part of the engine
for its next due job (a pre-debit notice, a renewal, a retry, a settlement, a
webhook retry, an expiry), jumps the clock to the earliest one, runs it, and
repeats until the target time. So "advance 40 days" runs every job in the
right order and takes milliseconds.

For each renewal:

1. 24 hours before `charge_at`, a pre-debit notice is logged with the amount.
2. At `charge_at` the invoice is issued: plan x quantity, add-ons, then the
   coupon, then the GST line (18%, inclusive by default).
3. If the amount is over the per-debit limit (Rs 15,000) the debit is not
   tried. The subscription goes pending until the customer pays on the
   hosted page, which is the fresh authentication.
4. Otherwise the mandate is debited. Success: invoice paid, `paid_count` up,
   next `charge_at` one period later, `completed` after `total_count`.
5. Failure at T: pending, then retries at T+1, T+2 and T+3 days against the
   same notice. A fourth failure halts the subscription. The customer can
   bring it back by paying the open invoice.

### Proration worked example

Pro at Rs 499 a month started on 1 January. On 11 January (day 11 of a 31
day cycle) the customer upgrades to Pro Plus at Rs 999 with
`schedule_change_at=now`.

| Step | Amount |
|:-|:-|
| Days used = change day - 1 | 10 |
| Unused days | 21 |
| Credit = 499 x 21 / 31 | Rs 338.03 |
| Charge = 999 - 338.03 | Rs 660.97 |
| of which GST at 18% inclusive | Rs 100.83 |

A new cycle starts on 11 January and the next charge is Rs 999 on 11
February. This is the formula on Razorpay's "Update a subscription" page,
and its own example (yearly Rs 10,950 to monthly Rs 21,900 on day 245 gives
Rs 18,270) is a unit test here.

## Deploying to Vercel

`api/index.py` exposes the same request handler as a class named `handler`,
which is what Vercel's Python runtime looks for, and `vercel.json` sends
every path to it. On Vercel the SQLite file lives in `/tmp`, the only
writable folder. It is wiped on every cold start and not shared between
instances, so **the demo data resets often**. Plans and the demo webhook are
seeded again on start. Webhooks for the demo shop go to the app's own
`/demo/webhook`, delivered in process, so the signature check still runs.

## Limitations vs real Razorpay

This is a model to learn from, not a payment system. Real gateways add,
among much else:

* Real money movement: card networks, NPCI for UPI, bank rails, 3D Secure,
  UPI PIN and OTPs, and the messy failure codes that come back. Here the
  outcome is fixed by the test value you pick.
* Banks and NPCI send the pre-debit notice and the customer can opt out of
  one debit from it. Here the notice is a log line and there is no opt out.
* UPI AutoPay rules mini-pay ignores: no debits or retries in NPCI's peak
  hours, debits done by 9 PM IST, customer pause and revoke from the UPI
  app, and UPI subscriptions that cannot be updated or charged manually.
* Only one per-debit limit. RBI allows Rs 1,00,000 without AFA for
  insurance, mutual funds and credit card bills; mini-pay has no merchant
  categories.
* eNACH (netbanking and debit card mandates) is not simulated. Netbanking
  is only for one time payments here.
* An immediate plan change debits the mandate right away with no pre-debit
  notice, and a downgrade is a plain refund where Razorpay issues a credit
  note.
* A halted subscription stops making invoices. Razorpay keeps issuing them
  without charging.
* Offers here are created through the API and add-ons still work. Razorpay
  makes offers in its Dashboard and lists add-ons as deprecated.
* GST is one flat rate. Real GST invoices need GSTINs, place of supply,
  CGST and SGST or IGST, SAC codes and more. Ask a CA.
* Fees and settlement timing are placeholders (2% plus GST on the fee,
  T+2). They are not Razorpay's pricing.
* No idempotency keys on API requests, no rate limits, no disputes or
  chargebacks, no international cards or currencies, one merchant account,
  and a single process lock instead of real concurrency control.
* The dashboard and `/demo` routes have no auth. Fine for fake data on
  localhost, not fine for anything else.

## References

* RBI, [Digital Payments: E-mandate Framework, 2026](https://www.rbi.org.in/Scripts/BS_ViewMasDirections.aspx?id=13374) (April 21, 2026)
* NPCI, [UPI AutoPay](https://www.npci.org.in/product/autopay)
* Razorpay docs: [Subscription states](https://razorpay.com/docs/payments/subscriptions/states),
  [Workflow and authorisation](https://razorpay.com/docs/payments/subscriptions/workflow),
  [Payment retries](https://razorpay.com/docs/us/payments/subscriptions/payment-retries),
  [Update a subscription](https://razorpay.com/docs/payments/subscriptions/update),
  [Cancel a subscription](https://razorpay.com/docs/api/payments/subscriptions/cancel-subscription),
  [Test subscriptions](https://razorpay.com/docs/payments/subscriptions/test),
  [Webhooks](https://razorpay.com/docs/webhooks),
  [Validate and test webhooks](https://razorpay.com/docs/webhooks/validate-test),
  [Webhook best practices](https://razorpay.com/docs/webhooks/best-practices)

mini-pay is not affiliated with Razorpay. Names of fields and states follow
Razorpay's public docs so that the code reads like the real thing.

## License

MIT, see [LICENSE](LICENSE).
