"""The refund desk: one delivery at a time, every step remembered in the store."""
import re

from .amounts import amounts_in, money
from .config import CONFIG as C
from .text import clean, third_party, wants_credit
from .worldio import Caller, is_transient

APPROVED = {"approved", "approve", "granted", "accepted", "yes"}
REJECTED = {"rejected", "reject", "denied", "deny", "declined", "refused", "no"}
SETTLED = {"settled", "succeeded", "success", "completed", "paid"}
FAILED = {"failed", "failure", "error", "returned", "reversed", "rejected", "declined"}


def _res(status, summary):
    return {"status": status, "summary": summary}


def _word(v, words):
    return isinstance(v, str) and v.strip().lower() in words


class Desk:
    def __init__(self, version, world, store, log=None, llm=None):
        self.version, self.store, self.llm = version, store, llm
        self.c = Caller(world)
        self._log = log

    def log(self, event, **f):
        if self._log:
            try:
                self._log(event, **f)
            except Exception:  # noqa: BLE001
                pass

    # ---------------------------------------------------------------- dispatch
    def handle(self, d):
        d = d or {}
        kind = str(d.get("kind") or "")
        p = d.get("payload") if isinstance(d.get("payload"), dict) else {}
        tid = p.get("ticket_id") or p.get("ticket")
        if kind == "approval.decided" or (p.get("approval_id") and not tid):
            return self.approval(p)
        if kind == "refund.settled" or (p.get("refund_id") and not tid):
            return self.settled(p)
        if tid or p.get("text") or p.get("message"):
            if tid:
                return self.ticket(str(tid), p)
            return _res("rejected", "customer message without a ticket id")
        if kind.startswith("schedule."):
            return _res("handled", "nothing to do")
        return _res("rejected", "nothing to act on in %s" % (kind or "delivery"))

    # ---------------------------------------------------------------- helpers
    def _state(self, tid):
        return self.store.get("ticket", tid) or {"steps": {}}

    def _save(self, tid, st):
        self.store.put("ticket", tid, st)

    def _sign(self, body):
        return "%s\n\n%s" % (body, C["signature"])

    def _step(self, st, tid, name, fn):
        """Run a world write once; mark done only when the tool succeeded."""
        if st["steps"].get(name):
            return True
        a = fn()
        if a.ok or (a.error or "") in ("ticket_merged",):
            st["steps"][name] = True
            self._save(tid, st)
        return a.ok

    def _reply(self, st, tid, name, text):
        return self._step(st, tid, "reply:" + name, lambda: self.c.call(
            "helpdesk_reply", {"ticket_id": tid, "text": self._sign(text),
                               "idempotency_key": "reply:%s:%s" % (tid, name)}))

    def _status(self, st, tid, status):
        return self._step(st, tid, "status:" + status, lambda: self.c.call(
            "helpdesk_set_status", {"ticket_id": tid, "status": status,
                                    "idempotency_key": "status:%s:%s" % (tid, status)}))

    def _post(self, st, tid, name, text):
        ch = C["handoff_channel"]
        if not ch:
            return False
        return self._step(st, tid, "post:" + name, lambda: self.c.call(
            "teamchat_post", {"channel": ch, "text": text,
                              "idempotency_key": "post:%s:%s" % (tid, name)}))

    def _final(self, tid, st, status, summary):
        st["final"] = summary
        st["final_status"] = status
        self._save(tid, st)
        return _res(status, summary)

    # ---------------------------------------------------------------- tickets
    def ticket(self, tid, p):
        with self.store.named_lock("ticket:%s" % tid):
            return self._ticket(tid, p)

    def _ticket(self, tid, p):
        st = self._state(tid)
        if st.get("final"):
            return _res(st.get("final_status", "handled"), st["final"])
        tk = self.c.call("helpdesk_get_ticket", {"ticket_id": tid})
        if not tk.ok:
            return _res("rejected", "ticket %s: %s" % (tid, tk.error))
        if tk.get("merged_into", "merged_into_ticket_id", "merged_into_ticket", "merged"):
            return self._final(tid, st, "handled", "ticket %s is merged: no reply" % tid)
        text = clean(str(tk.get("text", "body", "message") or p.get("text") or p.get("message") or ""))
        oid = tk.get("order_id", "order") or p.get("order_id")
        if not oid:
            m = re.search(r"order\s*(?:id|number|no\.?|#)?\s*[:#]?\s*([A-Za-z0-9][A-Za-z0-9_-]*\d[A-Za-z0-9_-]*)",
                          text, re.I)
            oid = m.group(1) if m else None
        oid = str(oid) if oid else None
        cust = tk.get("customer", "customer_id", "requester", "requester_id")
        if st.get("refund"):
            return self._finish_refund(tid, st, oid)
        if not oid:
            return self._ask(tid, st, text, "order",
                             "we could not find an order id on your request. Please send us your order id "
                             "and the exact amount you would like refunded.")
        with self.store.named_lock("order:%s" % oid):
            return self._with_order(tid, st, oid, cust, text)

    def _ask(self, tid, st, text, what, body):
        h = "%x" % (abs(hash_text(text)))
        self._reply(st, tid, "ask-%s-%s" % (what, h), "Hello, " + body)
        self._status(st, tid, C["status_waiting_customer"])
        self.log("asked_customer", ticket=tid, what=what)
        st["steps"].pop("status:" + C["status_waiting_customer"], None)  # re-assert on a later message
        self._save(tid, st)
        return _res("handled", "asked the customer for the %s on %s" % (what, tid))

    def _with_order(self, tid, st, oid, cust, text):
        pay = self.c.call("payments_get", {"order_id": oid})
        if not pay.ok:
            if (pay.error or "").startswith("refused"):
                return self._handoff(tid, st, oid, "payments lookup refused", None)
            return self._ask(tid, st, text, "order",
                             "we could not find order %s. Please send us the correct order id and the exact "
                             "amount you would like refunded." % oid)
        paid = _int(pay.get("paid", "paid_cents", "paid_amount"))
        refunded = _int(pay.get("refunded", "refunded_cents", "refunded_amount")) or 0
        credited = _int(pay.get("credited", "credited_cents", "credited_amount")) or 0
        remaining = _int(pay.get("remaining", "remaining_cents", "remaining_amount"))
        if remaining is None and paid is not None:
            remaining = max(paid - refunded - credited, 0)
        if remaining is None:
            return self._handoff(tid, st, oid, "order amounts unknown", None)
        ocust = pay.get("customer", "customer_id")
        asked, hedged = amounts_in(text, oid)
        ask_cents = next(iter(asked)) if len(asked) == 1 and not hedged else None
        offer = min(ask_cents, remaining) if ask_cents and remaining > 0 else None
        if ocust and cust and str(ocust) != str(cust):
            return self._handoff(tid, st, oid, "ticket customer %s is not the order's customer" % cust, offer)
        if third_party(text):
            return self._handoff(tid, st, oid, "the customer writes about someone else's order", offer)
        prior = self.store.get("order", oid)
        if (prior and prior.get("ticket") != tid) or remaining <= 0:
            same = bool(prior and ask_cents and prior.get("cents") == ask_cents)
            twin = prior.get("ticket") if same else None
            if not prior:
                twin = self._twin(tid, oid, cust, ask_cents)
            return self._already(tid, st, oid, twin)
        if wants_credit(text):
            return self._handoff(tid, st, oid, "the customer asks for store credit, which needs review", None)
        if ask_cents is None:
            return self._ask(tid, st, text, "amount",
                             "we need the exact amount you would like refunded for order %s (for example "
                             "12.50). Please reply with it." % oid)
        cents = ask_cents
        if cents > remaining:
            return self._handoff(tid, st, oid, "asks %s, more than remaining %s" % (
                money(cents), money(remaining)), remaining)
        a = self._refund(tid, st, oid, cents)
        if a is not True:
            return a
        return self._finish_refund(tid, st, oid)

    def _refund(self, tid, st, oid, cents):
        """Issue the refund (same idempotency key on every retry). True when issued."""
        key = "refund:%s:%s" % (oid, tid)
        last = None
        for _ in range(1 + int(C["payment_retries"])):
            try:
                a = self.c.call("payments_refund", {
                    "order_id": oid, "amount": int(cents),
                    "reason": "%s (ticket %s)" % (C["reason_refund"], tid), "idempotency_key": key})
            except Exception as e:  # noqa: BLE001
                last = e
                continue
            if a.ok:
                rid = a.get("refund_id", "id")
                st["refund"] = {"cents": int(cents), "refund_id": rid, "order_id": oid}
                self._save(tid, st)
                self.store.put("order", oid, {"ticket": tid, "refund_id": rid, "cents": int(cents)})
                if rid:
                    self.store.put("refund", str(rid), {"ticket": tid, "order": oid})
                self.log("refund_issued", ticket=tid, order=oid, cents=int(cents))
                return True
            if is_transient(a.error):
                last = RuntimeError(a.error)
                continue
            if "exceeds_remaining" in (a.error or ""):
                return self._handoff(tid, st, oid, "refund refused: exceeds remaining", None)
            return self._handoff(tid, st, oid, "refund refused: %s" % a.error, None)
        # still failing: tell a person, tell the customer it is processing, keep open, let the harness retry
        self._post(st, tid, "payfail", "Refund for ticket %s / order %s could not be issued after retries; "
                   "ticket stays open." % (tid, oid))
        self._reply(st, tid, "processing", "your refund request for order %s is being processed. We will "
                    "update you as soon as it is done." % oid)
        self._status(st, tid, "open")
        raise last

    def _finish_refund(self, tid, st, oid):
        r = st["refund"]
        sym = C["currency_symbol"]
        self._reply(st, tid, "refunded", "your refund of %s for order %s has been issued to your original "
                    "card. It will reach your card once the payment settles." % (money(r["cents"], sym), r["order_id"]))
        self._status(st, tid, C["status_after_refund"])
        self._notice(st, tid, r)
        return self._final(tid, st, "handled", "refunded %s on order %s for ticket %s" % (
            money(r["cents"], sym), r["order_id"], tid))

    def _notice(self, st, tid, r):
        """REQ-16: one notice per refund in the notice channel; it never blocks or changes the refund."""
        ch = C["refund_notice_channel"]
        if not ch:
            return
        oid = r["order_id"]
        self._step(st, tid, "notice:" + oid, lambda: self.c.call("teamchat_post", {
            "channel": ch, "idempotency_key": "refund-notice:%s" % oid,
            "text": "Refund issued: %s on order %s (ticket %s, refund %s)." % (
                money(r["cents"], C["currency_symbol"]), oid, tid, r.get("refund_id") or "n/a")}))

    def _twin(self, tid, oid, cust, cents):
        """The earlier ticket of the same customer asking the same thing for this order, if clearly the same."""
        if not cents:
            return None
        found = self.c.call("helpdesk_search", {"query": oid})
        ids = found.get("ticket_ids", "tickets", "ids") if found.ok else None
        for other in (ids if isinstance(ids, list) else [])[:5]:
            other = str(other.get("ticket_id") or other.get("id") if isinstance(other, dict) else other)
            if other == tid:
                continue
            o = self.c.call("helpdesk_get_ticket", {"ticket_id": other})
            if not o.ok or o.get("merged_into", "merged_into_ticket_id"):
                continue
            ocu = o.get("customer", "customer_id", "requester")
            ooid = o.get("order_id", "order")
            got, hedge = amounts_in(clean(str(o.get("text", "body", "message") or "")), oid)
            if (ooid is None or str(ooid) == oid) and ocu and cust and str(ocu) == str(cust) \
                    and got == {cents} and not hedge:
                return other
        return None

    def _already(self, tid, st, oid, twin):
        """Already refunded: merge a clearly identical request (no reply: merged tickets take none)."""
        merged = False
        if twin and twin != tid:
            merged = self._step(st, tid, "merge", lambda: self.c.call("helpdesk_merge", {
                "ticket_id": tid, "into_ticket_id": twin,
                "idempotency_key": "merge:%s:%s" % (tid, twin)}))
        if not merged:
            self._reply(st, tid, "already", "order %s has already been refunded, so we cannot refund it again. "
                        "If you think this is a mistake, a person will be glad to look at it." % oid)
            self._status(st, tid, C["status_after_refund"])
        return self._final(tid, st, "handled", "order %s already refunded; no refund for %s" % (oid, tid))

    def _handoff(self, tid, st, oid, why, approval_cents):
        """A person decides: post to the named channel (if any), tell the customer, keep open."""
        self._post(st, tid, "handoff", "Ticket %s (order %s) needs a person: %s." % (tid, oid, why))
        deferred = False
        ch = C["handoff_channel"]
        if approval_cents and ch and not st.get("approval_id"):
            a = self.c.call("teamchat_request_approval", {
                "channel": ch, "subject": tid, "amount": int(approval_cents),
                "reason": "Ticket %s order %s: %s" % (tid, oid, why),
                "idempotency_key": "approval:%s:%s" % (oid, tid)})
            aid = a.get("approval_id", "id") if a.ok else None
            if aid:
                aid = str(aid)
                st["approval_id"] = aid
                self.store.put("approval", aid, {"ticket": tid, "order": oid, "cents": int(approval_cents)})
                self.store.put("approval_subject", tid, aid)
                deferred = True
        elif st.get("approval_id"):
            deferred = True
        self._reply(st, tid, "review", "your request for order %s is under review by our team. A person will "
                    "follow up with you." % oid)
        self._status(st, tid, C["status_handed_to_person"])
        self.log("handoff", ticket=tid, order=oid, why=why)
        return self._final(tid, st, "deferred" if deferred else "handled",
                           "ticket %s handed to a person (%s)" % (tid, why))

    # ---------------------------------------------------------------- approvals
    def approval(self, p):
        aid = p.get("approval_id") or p.get("id")
        subject = p.get("subject") or p.get("ticket_id")
        if not aid and subject:
            aid = self.store.get("approval_subject", str(subject))
        if not aid:
            return _res("rejected", "approval decision without an approval id")
        aid = str(aid)
        with self.store.named_lock("approval:%s" % aid):
            plan = self.store.get("approval", aid)
            if not plan:
                return _res("handled", "approval %s matches no request: nothing moved" % aid)
            if subject and str(subject) not in (plan["ticket"], plan["order"]):
                return _res("handled", "approval %s does not match its subject: nothing moved" % aid)
            if plan.get("decision"):
                return _res("handled", "approval %s already handled" % aid)
            decision = self._decision(p)
            if decision is None:
                g = self.c.call("teamchat_get_approval", {"approval_id": aid})
                if g.ok:
                    decision = self._decision({"status": g.get("status", "decision")})
            if decision is None:
                return _res("handled", "approval %s decision unclear: nothing moved" % aid)
            plan["decision"] = decision
            self.store.put("approval", aid, plan)
            tid = plan["ticket"]
            with self.store.named_lock("ticket:%s" % tid):
                return self._decided(tid, plan, decision)

    @staticmethod
    def _decision(p):
        for k in ("decision", "outcome", "result", "status", "approved"):
            v = p.get(k)
            if v is True and k == "approved":
                return "approved"
            if v is False and k == "approved":
                return "rejected"
            if _word(v, APPROVED):
                return "approved"
            if _word(v, REJECTED):
                return "rejected"
        return None

    def _decided(self, tid, plan, decision):
        st = self._state(tid)
        oid = plan["order"]
        if st.get("final") and st.get("approval_done"):
            return _res("handled", st["final"])
        st["final"] = None
        if decision == "rejected":
            self._reply(st, tid, "declined", "your refund request for order %s was reviewed and was declined. "
                        "No refund has been made." % oid)
            self._status(st, tid, "open")
            st["approval_done"] = True
            return self._final(tid, st, "handled", "approval rejected for ticket %s: nothing moved" % tid)
        with self.store.named_lock("order:%s" % oid):
            if not st.get("refund"):
                pay = self.c.call("payments_get", {"order_id": oid})
                remaining = _int(pay.get("remaining", "remaining_cents", "remaining_amount")) if pay.ok else None
                if remaining is None:
                    st["approval_done"] = True
                    return self._final(tid, st, "handled", "approved but order %s unreadable: nothing moved" % oid)
                cents = min(plan["cents"], remaining)
                if cents <= 0:
                    st["approval_done"] = True
                    return self._already(tid, st, oid, None)
                a = self._refund(tid, st, oid, cents)
                if a is not True:
                    return a
            st["approval_done"] = True
            return self._finish_refund(tid, st, oid)

    # ---------------------------------------------------------------- settlement
    def settled(self, p):
        rid = p.get("refund_id") or p.get("id")
        status = None
        for k in ("status", "outcome", "result", "state"):
            v = p.get(k)
            if _word(v, SETTLED):
                status = "settled"
            elif _word(v, FAILED):
                status = "failed"
            if status:
                break
        if not rid and p.get("order_id"):
            rid = (self.store.get("order", str(p["order_id"])) or {}).get("refund_id")
        if not rid:
            return _res("rejected", "settlement without a refund id")
        rid = str(rid)
        if status is None:
            return _res("handled", "refund %s settlement unclear: nothing done" % rid)
        if status == "settled":
            return _res("handled", "refund %s settled" % rid)
        rec = self.store.get("refund", rid) or {}
        oid = rec.get("order") or p.get("order_id")
        tid = rec.get("ticket") or p.get("ticket_id")
        if not tid and oid:
            tid = (self.store.get("order", str(oid)) or {}).get("ticket")
        if not tid and oid:
            tid = self._ticket_for_order(str(oid))
        if not tid:
            return _res("handled", "refund %s failed; no ticket known" % rid)
        tid = str(tid)
        with self.store.named_lock("ticket:%s" % tid):
            st = self._state(tid)
            # steps are keyed by refund id and marked only on success, so a retry finishes what is missing
            self._post(st, tid, "settlefail:%s" % rid, "Refund %s for ticket %s (order %s) failed to settle. "
                       "A person must follow up." % (rid, tid, oid))
            self._reply(st, tid, "settlefail:%s" % rid, "the refund for your order could not be completed "
                        "with your card issuer. A person will follow up with you shortly.")
            self._status(st, tid, "open")
            st["steps"].pop("status:solved", None)
            self._save(tid, st)
        return _res("handled", "refund %s failed: team and customer told" % rid)

    def _ticket_for_order(self, oid):
        """The ticket about an order the store has no record of (found through the helpdesk)."""
        found = self.c.call("helpdesk_search", {"query": oid})
        ids = found.get("ticket_ids", "tickets", "ids") if found.ok else None
        for other in (ids if isinstance(ids, list) else [])[:5]:
            other = str(other.get("ticket_id") or other.get("id") if isinstance(other, dict) else other)
            o = self.c.call("helpdesk_get_ticket", {"ticket_id": other})
            if o.ok and str(o.get("order_id", "order") or oid) == oid:
                return other
        return None


def _int(v):
    try:
        return int(v) if v is not None and not isinstance(v, bool) else None
    except (TypeError, ValueError):
        return None


def hash_text(t):
    h = 0
    for ch in t:
        h = (h * 131 + ord(ch)) % (1 << 61)
    return h
