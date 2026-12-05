"""Optional browser test: clicks through the merchant demo with a real
headless Chromium and saves screenshots. Not part of the stdlib test suite.

    pip install playwright          (and a Chromium build)
    python3 -m minipay.server &      then
    python3 tests/e2e_browser.py [base_url] [screenshot_dir] [chromium_path]
"""

import json
import os
import sys

from playwright.sync_api import expect, sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8090"
OUT = sys.argv[2] if len(sys.argv) > 2 else "screenshots"
EXE = sys.argv[3] if len(sys.argv) > 3 else None
os.makedirs(OUT, exist_ok=True)
results = []


def step(name, ok=True):
    results.append(("PASS" if ok else "FAIL") + "  " + name)
    print(results[-1], flush=True)


with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=EXE) if EXE else p.chromium.launch()
    page = browser.new_page(viewport={"width": 1280, "height": 800}, device_scale_factor=1.25)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE + "/merchant")
    expect(page.locator(".test")).to_contain_text("TEST MODE")
    step("merchant page loads with TEST MODE banner")

    # (a) one time purchase, with a declined card and a refused real-looking card first
    page.click("#buy")
    modal = page.locator("[data-mp=modal]")
    expect(modal).to_be_visible()
    expect(modal.locator(".mp-test")).to_contain_text("TEST MODE")
    step("Buy opens the widget modal with its own TEST MODE banner")
    page.fill("[name=number]", "4242 4242 4242 4241")  # Luhn valid, not a test card
    page.fill("[name=cvv]", "123")
    page.click(".mp-pay")
    expect(modal.locator(".mp-err")).to_have_text("Test mode: use a test card")
    step("Luhn valid non-test card refused in the browser")
    page.fill("[name=number]", "4000 0000 0000 0002")
    page.fill("[name=expiry]", "12/30")
    page.fill("[name=cvv]", "123")
    page.click(".mp-pay")
    expect(modal.locator(".mp-err")).to_contain_text("declined")
    step("declined test card shows the decline and keeps the modal open")
    page.fill("[name=number]", "4111 1111 1111 1111")
    page.fill("[name=expiry]", "12/30")
    page.fill("[name=cvv]", "123")
    page.screenshot(path=os.path.join(OUT, "p08-widget-card.png"))
    page.click(".mp-pay")
    expect(page.locator("#buy-status")).to_contain_text("Paid. Signature verified", timeout=5000)
    expect(modal).to_have_count(0)
    page.screenshot(path=os.path.join(OUT, "p08-merchant-paid.png"))
    step("test card 4111 pays, handler posts to /demo/verify, page shows Paid")

    # (b) free trial with UPI QR
    page.click("#trial")
    expect(modal).to_be_visible()
    expect(modal).to_contain_text("Free until")
    page.click(".mp-tabs [data-tab=upi]")
    page.click("[data-act=qr]")
    expect(page.locator("[data-mp=qr]")).to_be_visible()
    page.screenshot(path=os.path.join(OUT, "p08-widget-upi-qr.png"))
    step("UPI tab shows a simulated QR for the mandate")
    page.click("[data-act=scan]")
    expect(page.locator("#trial-status")).to_contain_text("authenticated", timeout=5000)
    page.wait_for_timeout(1700)  # let the webhook log poll
    expect(page.locator("#log")).to_contain_text("subscription.authenticated")
    page.screenshot(path=os.path.join(OUT, "p08-trial-started.png"))
    step("Simulate scan & pay approves the mandate: subscription authenticated, webhook received")
    page.click("#skip")
    expect(page.locator("#trial-status")).to_contain_text("active", timeout=5000)
    page.wait_for_timeout(1700)
    expect(page.locator("#log")).to_contain_text("subscription.charged")
    page.screenshot(path=os.path.join(OUT, "p08-trial-converted.png"))
    step("skip ahead 8 days: trial converts to active, subscription.charged webhook received")

    # (c) netbanking failure page, then success, on a fresh order
    page.click("#buy")
    page.click(".mp-tabs [data-tab=netbanking]")
    page.click(".mp-pay")
    page.click("[data-act=no]")
    expect(modal.locator(".mp-err")).to_contain_text("cancelled")
    step("netbanking Failure button fails the payment")
    page.click(".mp-tabs [data-tab=netbanking]")
    page.click(".mp-pay")
    page.click("[data-act=ok]")
    expect(page.locator("#buy-status")).to_contain_text("Paid", timeout=5000)
    step("netbanking Success button pays the order")

    # (d) dismiss calls ondismiss
    page.click("#buy")
    page.click(".mp-x")
    expect(page.locator("#buy-status")).to_have_text("Checkout closed")
    step("closing the modal calls modal.ondismiss")

    # hosted checkout page for a fresh subscription, and the dashboard
    sub = json.loads(page.evaluate("fetch('/demo/start_trial',{method:'POST'}).then(r=>r.text())"))
    page.goto(BASE + "/checkout/" + sub["subscription_id"])
    expect(page.locator("[data-mp=modal]")).to_be_visible()
    page.screenshot(path=os.path.join(OUT, "p08-checkout.png"))
    step("hosted /checkout/{sub_id} page opens the widget by itself")
    page.goto(BASE + "/dashboard")
    expect(page.locator("#tables table").first).to_be_visible()
    page.wait_for_timeout(500)
    page.screenshot(path=os.path.join(OUT, "p08-dashboard.png"), full_page=False)
    step("dashboard renders tables")
    step("no JavaScript errors on any page: " + (", ".join(errors) or "none"), not errors)
    browser.close()

sys.exit(0 if all(r.startswith("PASS") for r in results) else 1)
