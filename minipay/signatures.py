"""HMAC SHA256 signatures, the same recipes Razorpay documents.

* Webhooks: hex HMAC of the raw request body, keyed with the webhook secret.
* Checkout: hex HMAC of "order_id|payment_id" (one time payment) or
  "payment_id|subscription_id" (subscription), keyed with the API key secret.
Always compare with hmac.compare_digest so timing does not leak the answer.
"""

import hashlib
import hmac


def sign(message, secret):
    if isinstance(message, str):
        message = message.encode()
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def verify(message, signature, secret):
    return hmac.compare_digest(sign(message, secret), str(signature or ""))


def checkout_message(payment_id, order_id=None, subscription_id=None, payment_link_id=None):
    if order_id:
        return order_id + "|" + payment_id
    if subscription_id:
        return payment_id + "|" + subscription_id
    return payment_link_id + "|" + payment_id


def checkout_signature(secret, payment_id, **target):
    return sign(checkout_message(payment_id, **target), secret)


def verify_checkout(secret, payment_id, signature, **target):
    return verify(checkout_message(payment_id, **target), signature, secret)
