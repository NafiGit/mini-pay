/* mini-pay checkout widget. A teaching copy of the idea behind checkout.js.
 *
 *   <script src="https://YOUR-MINIPAY/static/checkout.js"></script>
 *   new MiniPay({
 *     key: "mp_test_...", order_id: "order_...",   // or subscription_id / payment_link_id
 *     name: "Shop", description: "E-book", prefill: {email: "..."},
 *     handler: function (resp) { send resp to your backend and verify the signature },
 *     modal: { ondismiss: function () {} }
 *   }).open();
 *
 * TEST MODE ONLY. Only the documented test cards are accepted; any other
 * number, even a valid looking one, is refused here in the browser, so it
 * never reaches the server. Card numbers are never stored or logged.
 */
(function () {
  var SCRIPT = document.currentScript;
  var BASE = SCRIPT ? new URL(SCRIPT.src).origin : "";
  var TEST_CARDS = ["4111111111111111", "5555555555554444", "4000000000000002", "4000000000009995"];
  var CSS = [
    ".mp-back{position:fixed;inset:0;background:rgba(5,6,10,.72);display:flex;align-items:center;justify-content:center;z-index:99999;font:14px/1.4 system-ui,sans-serif}",
    ".mp-box{width:min(380px,94vw);max-height:94vh;overflow:auto;background:#fff;color:#14161c;border-radius:12px;box-shadow:0 20px 60px rgba(0,0,0,.5)}",
    ".mp-test{background:#FFD60A;color:#07080c;font-weight:800;text-align:center;padding:6px;letter-spacing:.08em}",
    ".mp-head{background:#07080c;color:#fff;padding:14px 44px 14px 16px;position:relative}.mp-head b{display:block;font-size:16px}",
    ".mp-head .mp-amt{font-size:22px;font-weight:700;color:#FFD60A;margin-top:4px}",
    ".mp-x{position:absolute;right:12px;top:10px;background:none;border:0;color:#aaa;font-size:22px;cursor:pointer}",
    ".mp-tabs{display:flex;border-bottom:1px solid #e4e4ea}.mp-tabs button{flex:1;padding:10px;border:0;background:none;cursor:pointer;font-weight:600;color:#555}",
    ".mp-tabs button.on{color:#07080c;border-bottom:3px solid #FFD60A}.mp-tabs button:disabled{color:#bbb;cursor:not-allowed}",
    ".mp-body{padding:16px}.mp-body label{display:block;font-size:12px;color:#555;margin:8px 0 4px}",
    ".mp-body input,.mp-body select{width:100%;box-sizing:border-box;padding:9px;border:1px solid #ccd;border-radius:6px;font-size:14px}",
    ".mp-row{display:flex;gap:8px}.mp-row>div{flex:1}",
    ".mp-pay{width:100%;margin-top:14px;padding:11px;border:0;border-radius:6px;background:#07080c;color:#FFD60A;font-weight:700;font-size:15px;cursor:pointer}",
    ".mp-alt{background:#eee;color:#14161c}.mp-err{color:#b00020;margin-top:10px;font-weight:600}",
    ".mp-hint{font-size:12px;color:#666;margin-top:8px}.mp-ok{text-align:center;padding:30px 16px;font-size:16px;font-weight:700;color:#0a7a3b}",
    ".mp-qr{display:grid;grid-template-columns:repeat(21,1fr);width:168px;height:168px;margin:10px auto;border:6px solid #fff;outline:1px solid #ddd}",
    ".mp-qr i{background:#fff}.mp-qr i.k{background:#07080c}",
    ".mp-bank{border:2px dashed #999;border-radius:8px;padding:14px;text-align:center}"
  ].join("");

  function el(tag, attrs, html) {
    var e = document.createElement(tag);
    for (var k in attrs || {}) e.setAttribute(k, attrs[k]);
    if (html !== undefined) e.innerHTML = html;
    return e;
  }
  function rupees(p) { return "Rs " + (p / 100).toFixed(2); }
  function post(path, body) {
    return fetch(BASE + path, {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify(body)}).then(function (r) {
      return r.json().then(function (j) { if (!r.ok) throw j.error || j; return j; });
    });
  }

  function MiniPay(opts) {
    if (!(this instanceof MiniPay)) return new MiniPay(opts);
    this.o = opts || {};
    this.listeners = {};
  }
  MiniPay.prototype.on = function (name, fn) { this.listeners[name] = fn; return this; };

  MiniPay.prototype.target = function () {
    var o = this.o;
    if (o.order_id) return {order_id: o.order_id};
    if (o.subscription_id) return {subscription_id: o.subscription_id};
    return {payment_link_id: o.payment_link_id};
  };

  MiniPay.prototype.open = function () {
    var self = this, t = this.target(), q = new URLSearchParams(Object.assign({key_id: this.o.key}, t));
    if (!document.getElementById("mp-css")) document.head.appendChild(el("style", {id: "mp-css"}, CSS));
    fetch(BASE + "/checkout/api/session?" + q).then(function (r) { return r.json(); }).then(function (s) {
      if (s.error) { alert("mini-pay: " + s.error.description); return; }
      self.session = s;
      self.render();
    });
    return this;
  };

  MiniPay.prototype.close = function (dismissed) {
    if (this.back) this.back.remove();
    this.back = null;
    if (dismissed && this.o.modal && this.o.modal.ondismiss) this.o.modal.ondismiss();
  };

  MiniPay.prototype.render = function () {
    var self = this, s = this.session, sub = !!this.o.subscription_id;
    var sub_text = sub ? (s.trial ? "Free until " + s.start_at_utc + " UTC, then " + rupees(s.plan_amount) + " / " +
      s.period.replace("ly", "") + ". Now: " + rupees(s.amount) + " authorisation, refunded."
      : rupees(s.plan_amount) + " / " + s.period.replace("ly", "") + " AutoPay") : (this.o.description || s.label);
    this.back = el("div", {"class": "mp-back", "data-mp": "modal"});
    var box = el("div", {"class": "mp-box", role: "dialog"});
    box.innerHTML = '<div class="mp-test">TEST MODE - no real money moves</div>' +
      '<div class="mp-head"><button class="mp-x" aria-label="close">&times;</button><b>' +
      (this.o.name || "mini-pay") + '</b><span>' + sub_text + '</span><div class="mp-amt">' +
      rupees(s.amount) + '</div></div>' +
      '<div class="mp-tabs"><button data-tab="card">Card</button><button data-tab="upi">UPI</button>' +
      '<button data-tab="netbanking"' + (sub ? ' disabled title="Netbanking mandates are not simulated"' : "") +
      '>Netbanking</button></div><div class="mp-body"></div>';
    this.back.appendChild(box);
    document.body.appendChild(this.back);
    this.bodyEl = box.querySelector(".mp-body");
    box.querySelector(".mp-x").onclick = function () { self.close(true); };
    box.querySelectorAll(".mp-tabs button").forEach(function (b) {
      b.onclick = function () { self.tab(b.getAttribute("data-tab")); };
    });
    this.tab("card");
  };

  MiniPay.prototype.tab = function (name) {
    this.back.querySelectorAll(".mp-tabs button").forEach(function (b) {
      b.className = b.getAttribute("data-tab") === name ? "on" : "";
    });
    var verb = this.o.subscription_id ? "Approve mandate" : "Pay " + rupees(this.session.amount);
    this.verb = verb;
    this["tab_" + name]();
  };

  MiniPay.prototype.tab_card = function () {
    var self = this;
    this.bodyEl.innerHTML = '<label>Card number</label><input name="number" inputmode="numeric" autocomplete="off" placeholder="4111 1111 1111 1111">' +
      '<div class="mp-row"><div><label>Expiry</label><input name="expiry" placeholder="12/30"></div>' +
      '<div><label>CVV</label><input name="cvv" type="password" maxlength="4" placeholder="123"></div></div>' +
      '<button class="mp-pay">' + this.verb + '</button><div class="mp-err"></div>' +
      '<div class="mp-hint">Test cards: 4111 1111 1111 1111 (works), 4000 0000 0000 0002 (declined), ' +
      '4000 0000 0000 9995 (approves, renewals fail). Any expiry, any 3 digit CVV.</div>';
    this.bodyEl.oninput = function () { self.bodyEl.querySelector(".mp-err").textContent = ""; };
    this.bodyEl.querySelector(".mp-pay").onclick = function () {
      var f = self.bodyEl, num = f.querySelector("[name=number]").value.replace(/\D/g, "");
      if (TEST_CARDS.indexOf(num) < 0) return self.fail("Test mode: use a test card");
      var card = {number: num, expiry: f.querySelector("[name=expiry]").value, cvv: f.querySelector("[name=cvv]").value};
      f.querySelector("[name=number]").value = "";  // do not keep it around in the page
      self.pay("card", {card: card});
    };
  };

  MiniPay.prototype.tab_upi = function () {
    var self = this;
    this.bodyEl.innerHTML = '<label>UPI ID (collect request)</label><input name="vpa" placeholder="success@mini">' +
      '<button class="mp-pay" data-act="collect">' + this.verb + '</button>' +
      '<div class="mp-hint">Test UPI ids: success@mini, failure@mini, low_balance@mini</div>' +
      '<button class="mp-pay mp-alt" data-act="qr">Pay with QR / UPI app instead</button>' +
      '<div class="mp-qrbox"></div><div class="mp-err"></div>';
    this.bodyEl.querySelector("[data-act=collect]").onclick = function () {
      self.pay("upi", {vpa: self.bodyEl.querySelector("[name=vpa]").value});
    };
    this.bodyEl.querySelector("[data-act=qr]").onclick = function () { self.showQr(); };
  };

  MiniPay.prototype.showQr = function () {
    var self = this, box = this.bodyEl.querySelector(".mp-qrbox");
    post("/checkout/api/upi_intent", Object.assign({key_id: this.o.key}, this.target())).then(function (intent) {
      var cells = "", h = 0, s = intent.qr_string;
      for (var i = 0; i < 441; i++) {  // a fake QR: a pattern seeded by the intent id
        h = (h * 31 + s.charCodeAt(i % s.length) + i) % 9973;
        var x = i % 21, y = Math.floor(i / 21), fx = x > 13 ? x - 14 : x, fy = y > 13 ? y - 14 : y;
        var finder = fx < 7 && fy < 7 && !(x > 13 && y > 13);  // the three corner squares
        var on = finder ? (fx === 0 || fx === 6 || fy === 0 || fy === 6 || (fx > 1 && fx < 5 && fy > 1 && fy < 5))
          : (x > 7 || y > 7) && h % 3 === 0;
        cells += '<i class="' + (on ? "k" : "") + '"></i>';
      }
      box.innerHTML = '<div class="mp-qr" data-mp="qr">' + cells + '</div>' +
        '<div class="mp-hint" style="text-align:center">Simulated QR for ' + intent.id + '. No real UPI app can pay it.</div>' +
        '<button class="mp-pay" data-act="scan">Simulate scan &amp; pay</button>' +
        '<button class="mp-pay mp-alt" data-act="scanfail">Simulate failed payment</button>';
      box.querySelector("[data-act=scan]").onclick = function () { self.scan(intent.id, "success"); };
      box.querySelector("[data-act=scanfail]").onclick = function () { self.scan(intent.id, "failure"); };
    }, function (e) { self.fail(e.description); });
  };

  MiniPay.prototype.scan = function (id, outcome) {
    var self = this;
    post("/checkout/api/simulate_scan", {key_id: this.o.key, intent_id: id, outcome: outcome})
      .then(function (r) { self.done(r); }, function (e) { self.fail(e.description, e); });
  };

  MiniPay.prototype.tab_netbanking = function () {
    var self = this, opts = "";
    for (var code in this.session.banks) opts += '<option value="' + code + '">' + this.session.banks[code] + "</option>";
    this.bodyEl.innerHTML = '<label>Bank</label><select name="bank">' + opts + '</select>' +
      '<button class="mp-pay">Continue to bank</button><div class="mp-err"></div>';
    this.bodyEl.querySelector(".mp-pay").onclick = function () {
      var bank = self.bodyEl.querySelector("[name=bank]").value;
      self.bodyEl.innerHTML = '<div class="mp-bank"><b>' + self.session.banks[bank] + '</b><br>Simulated bank login page<br>' +
        'Amount ' + rupees(self.session.amount) + '</div><button class="mp-pay" data-act="ok">Success</button>' +
        '<button class="mp-pay mp-alt" data-act="no">Failure</button><div class="mp-err"></div>';
      self.bodyEl.querySelector("[data-act=ok]").onclick = function () { self.pay("netbanking", {bank: bank, bank_choice: "success"}); };
      self.bodyEl.querySelector("[data-act=no]").onclick = function () { self.pay("netbanking", {bank: bank, bank_choice: "failure"}); };
    };
  };

  MiniPay.prototype.pay = function (method, details) {
    var self = this, btns = this.bodyEl.querySelectorAll("button");
    btns.forEach(function (b) { b.disabled = true; });
    post("/checkout/api/pay", Object.assign({key_id: this.o.key, method: method}, this.target(), details))
      .then(function (r) { self.done(r); }, function (e) {
        btns.forEach(function (b) { b.disabled = false; });
        self.fail(e.description, e);
      });
  };

  MiniPay.prototype.fail = function (msg, err) {
    var box = this.bodyEl.querySelector(".mp-err");
    if (box) box.textContent = msg;
    if (err && err.code === "PAYMENT_FAILED" && this.listeners["payment.failed"])
      this.listeners["payment.failed"]({error: {description: msg, metadata: {payment_id: err.field}}});
  };

  MiniPay.prototype.done = function (resp) {
    var self = this;
    this.bodyEl.innerHTML = '<div class="mp-ok" data-mp="ok">' +
      (this.o.subscription_id ? "Mandate approved" : "Payment successful") + '<br><small>' + resp.minipay_payment_id + '</small></div>';
    setTimeout(function () {
      self.close(false);
      if (self.o.handler) self.o.handler(resp);
    }, 900);
  };

  window.MiniPay = MiniPay;
})();
