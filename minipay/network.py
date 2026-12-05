"""A pretend payment network. It decides if a payment works, nothing else.

Real gateways talk to card networks, NPCI for UPI and banks. Here the
outcome is fixed by the test card number, test UPI id or test bank you pick.
Only documented test values are accepted. Any other card number, even a
valid looking one, is refused, so a real card can never end up in here.
Full card numbers are never stored or logged: only the last four digits.
"""

TEST_MODE_CARD = "Test mode: use a test card"
TEST_MODE_VPA = "Test mode: use a test UPI id"

# number -> (network, what happens on the first payment, on later auto-debits)
TEST_CARDS = {
    "4111111111111111": ("Visa", "success", "success"),
    "5555555555554444": ("MasterCard", "success", "success"),
    "4000000000000002": ("Visa", "declined", "declined"),
    "4000000000009995": ("Visa", "success", "insufficient_funds"),
}

# UPI id -> behaviour. low_balance@mini has a small balance that runs out.
TEST_VPAS = {"success@mini": "success", "failure@mini": "declined", "low_balance@mini": "balance"}
LOW_BALANCE_START = 60000  # Rs 600 in paise

TEST_BANKS = {"MINI_TEST": "Mini Test Bank", "MINI_COOP": "Mini Co-operative Bank",
              "MINI_DOWN": "Mini Bank (always down)"}

ERRORS = {
    "declined": "Payment declined by the issuer (simulated)",
    "insufficient_funds": "Insufficient balance (simulated)",
    "bank_down": "Bank is not responding (simulated)",
    "cancelled": "Customer cancelled on the bank page (simulated)",
}


def luhn_ok(number):
    digits = [int(c) for c in number][::-1]
    total = sum(d if i % 2 == 0 else (d * 2 - 9 if d * 2 > 9 else d * 2) for i, d in enumerate(digits))
    return total % 10 == 0


def check_card(card):
    """Return (instrument, None) for a test card, or (None, error message).
    The instrument keeps only what later debits need, never the full number."""
    number = "".join(c for c in str(card.get("number", "")) if c.isdigit())
    if number not in TEST_CARDS:
        return None, TEST_MODE_CARD  # covers random, Luhn valid and real numbers alike
    cvv = str(card.get("cvv", ""))
    if not (cvv.isdigit() and len(cvv) in (3, 4)):
        return None, "Invalid CVV"
    network, first, recurring = TEST_CARDS[number]
    return {"method": "card", "network": network, "last4": number[-4:],
            "first": first, "recurring": recurring}, None


def check_vpa(vpa):
    vpa = str(vpa or "").strip().lower()
    if vpa not in TEST_VPAS:
        return None, TEST_MODE_VPA
    return {"method": "upi", "vpa": vpa}, None


class Network:
    """Runs a debit against an instrument. Keeps the low balance wallet in the store."""

    def __init__(self, store):
        self.store = store

    def debit(self, instrument, amount, recurring=False, bank_choice=None):
        """Return None on success or an error code from ERRORS."""
        m = instrument["method"]
        if m == "card":
            outcome = instrument["recurring" if recurring else "first"]
            return None if outcome == "success" else outcome
        if m == "upi":
            kind = TEST_VPAS[instrument["vpa"]]
            if kind == "declined":
                return "declined"
            if kind == "balance":
                bal = self.store.meta_get("low_balance", LOW_BALANCE_START)
                if bal < amount:
                    return "insufficient_funds"
                self.store.meta_set("low_balance", bal - amount)
            return None
        if m == "netbanking":
            if instrument["bank"] == "MINI_DOWN":
                return "bank_down"
            return None if bank_choice == "success" else "cancelled"
        return "declined"
