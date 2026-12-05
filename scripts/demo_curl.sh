#!/bin/sh
# Walk through the main endpoints with curl against a running server.
# Usage: sh scripts/demo_curl.sh [base_url]
# The key id and secret are the dev only defaults from minipay/config.py.
BASE=${1:-http://127.0.0.1:8090}
AUTH="mp_test_demo0000000001:demo_secret_change_me"
j() { python3 -c "import sys, json; print(json.load(sys.stdin)$1)"; }
api() { curl -s -u "$AUTH" -H "Content-Type: application/json" "$@"; }

echo "== 1. no key: refused"
curl -s "$BASE/v1/plans"
echo
echo "== 2. a live key: refused, mini-pay is test mode only"
curl -s -u "mp_live_anything:x" "$BASE/v1/plans"
echo
echo "== 3. create a plan: Rs 499 every month (amounts are in paise)"
PLAN=$(api -X POST "$BASE/v1/plans" -d '{"period":"monthly","interval":1,"item":{"name":"Pro Monthly","amount":49900,"currency":"INR"}}')
echo "$PLAN"
PLAN_ID=$(echo "$PLAN" | j "['id']")

echo "== 4. create a customer"
CUST_ID=$(api -X POST "$BASE/v1/customers" -d '{"name":"Demo Customer","email":"customer@example.com"}' | j "['id']")
echo "$CUST_ID"

echo "== 5. subscription with a 7 day free trial (start_at = now + 7 days)"
NOW=$(api "$BASE/v1/_sim/clock" | j "['now']")
SUB=$(api -X POST "$BASE/v1/subscriptions" -d "{\"plan_id\":\"$PLAN_ID\",\"customer_id\":\"$CUST_ID\",\"total_count\":12,\"start_at\":$((NOW + 604800))}")
echo "$SUB"
SUB_ID=$(echo "$SUB" | j "['id']")

echo "== 6. what the checkout widget sees for this subscription"
curl -s "$BASE/checkout/api/session?key_id=mp_test_demo0000000001&subscription_id=$SUB_ID"
echo
echo "== 7. widget: a real looking card is refused in test mode"
curl -s -H "Content-Type: application/json" -X POST "$BASE/checkout/api/pay" \
  -d "{\"key_id\":\"mp_test_demo0000000001\",\"subscription_id\":\"$SUB_ID\",\"method\":\"card\",\"card\":{\"number\":\"4242424242424241\",\"cvv\":\"123\"}}"
echo
echo "== 8. widget: approve the UPI AutoPay mandate with success@mini"
RESP=$(curl -s -H "Content-Type: application/json" -X POST "$BASE/checkout/api/pay" \
  -d "{\"key_id\":\"mp_test_demo0000000001\",\"subscription_id\":\"$SUB_ID\",\"method\":\"upi\",\"vpa\":\"success@mini\"}")
echo "$RESP"
echo "== 9. merchant backend verifies the signature (payment_id|subscription_id)"
curl -s -H "Content-Type: application/json" -X POST "$BASE/demo/verify" -d "$RESP"
echo
echo "== 10. subscription is authenticated, first charge at start_at"
api "$BASE/v1/subscriptions/$SUB_ID" | python3 -c "import sys,json; s=json.load(sys.stdin); print({k: s[k] for k in ('status','charge_at','paid_count','remaining_count')})"

echo "== 11. move the simulated clock 8 days: pre-debit notice, then the first charge"
api -X POST "$BASE/v1/_sim/advance" -d '{"days":8}'
echo
api "$BASE/v1/subscriptions/$SUB_ID" | python3 -c "import sys,json; s=json.load(sys.stdin); print({k: s[k] for k in ('status','charge_at','paid_count','remaining_count')})"

echo "== 12. invoices for the subscription"
api "$BASE/v1/invoices?subscription_id=$SUB_ID" | python3 -c "import sys,json; [print(i['id'], i['status'], i['amount'], 'GST', i['tax_amount']) for i in json.load(sys.stdin)['items']]"

echo "== 13. one time order, paid by test card, manual capture"
ORDER_ID=$(api -X POST "$BASE/v1/orders" -d '{"amount":19900,"currency":"INR","receipt":"ebook-1","payment_capture":0}' | j "['id']")
PAY=$(curl -s -H "Content-Type: application/json" -X POST "$BASE/checkout/api/pay" \
  -d "{\"key_id\":\"mp_test_demo0000000001\",\"order_id\":\"$ORDER_ID\",\"method\":\"card\",\"card\":{\"number\":\"4111111111111111\",\"cvv\":\"123\"}}")
echo "$PAY"
PAY_ID=$(echo "$PAY" | j "['minipay_payment_id']")
api "$BASE/v1/payments/$PAY_ID" | j "['status']"
api -X POST "$BASE/v1/payments/$PAY_ID/capture" -d '{"amount":19900,"currency":"INR"}' | j "['status']"

echo "== 14. partial refund Rs 50"
api -X POST "$BASE/v1/payments/$PAY_ID/refund" -d '{"amount":5000}'
echo
echo "== 15. declined test card"
O2=$(api -X POST "$BASE/v1/orders" -d '{"amount":19900}' | j "['id']")
curl -s -H "Content-Type: application/json" -X POST "$BASE/checkout/api/pay" \
  -d "{\"key_id\":\"mp_test_demo0000000001\",\"order_id\":\"$O2\",\"method\":\"card\",\"card\":{\"number\":\"4000000000000002\",\"cvv\":\"123\"}}"
echo
echo "== 16. payment link"
api -X POST "$BASE/v1/payment_links" -d '{"amount":50000,"description":"Consulting call"}' | python3 -c "import sys,json; l=json.load(sys.stdin); print(l['id'], l['status'], l['short_url'])"

echo "== 17. three days later: settlements"
api -X POST "$BASE/v1/_sim/advance" -d '{"days":3}' > /dev/null
api "$BASE/v1/settlements" | python3 -c "import sys,json; [print(s['id'], 'gross', s['gross'], 'fees', s['fees'], 'tax', s['tax'], 'refunds', s['refunds'], 'paid out', s['amount']) for s in json.load(sys.stdin)['items']]"

echo "== 18. webhook deliveries (last 8)"
api "$BASE/v1/webhooks/deliveries" | python3 -c "import sys,json; [print(d['event'], d['status'], d['attempts']) for d in json.load(sys.stdin)['items'][-8:]]"

echo "== 19. what the merchant's receiver did with them (last 5)"
curl -s "$BASE/demo/webhook_log" | python3 -c "import sys,json; [print(x['status'], x['event'], x['reason']) for x in json.load(sys.stdin)['log'][-5:]]"
