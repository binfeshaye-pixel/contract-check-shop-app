"""The ticket refund desk. Every write carries a key built from ticket/order ids + action."""
from decimal import Decimal

from . import config
from .parsing import asks_for_credit, clean_text, language, requested_cents, to_cents
from .texts import render

OUTAGE = ("503", "temporarily", "timeout")
STARTED = ("planned", "delayed", "refunded")
KINDS = ("refund_request", "duplicate_request", "change_order", "delivery_after_change")


def is_outage(msg):
    m = str(msg).lower()
    return any(w in m for w in OUTAGE)


def unwrap(r):
    """Strip harness envelopes; return (data, error_string_or_None)."""
    for _ in range(4):
        if not isinstance(r, dict):
            break
        if "ok" in r and "data" in r:
            if r.get("ok") is False:
                return None, str(r.get("error") or "error")
            r = r["data"]
            continue
        if "status" in r and "response" in r and "tool" in r:
            if r["status"] == "error":
                resp = r["response"]
                return None, str(resp.get("error") if isinstance(resp, dict) else resp)
            r = r["response"]
            continue
        break
    if isinstance(r, dict) and r.get("error") and len(r) <= 2:
        return None, str(r["error"])
    return r, None


def money(cents, cur=None):
    s = f"{(Decimal(cents) / 100):.2f}"
    return f"{s} {cur}" if cur else s


def _int(v):
    return None if v is None else int(Decimal(str(v)))


class App:
    def __init__(self, version, world, store, log=None, llm=None):
        self.version, self.world, self.store, self._log, self.llm = version, world, store, log, llm

    # ---------------------------------------------------------------- plumbing
    def log(self, event, **f):
        if self._log:
            self._log(event, **f)

    def call(self, tool, args):
        """(data, error). Outages propagate so the harness re-sends the delivery."""
        try:
            r = self.world.call(tool, args)
        except Exception as e:  # noqa: BLE001
            if is_outage(e):
                raise
            return None, str(e) or e.__class__.__name__
        return unwrap(r)

    def rec(self, tid):
        return self.store.get("ticket", tid, None) or {}

    def save(self, tid, rec):
        self.store.put("ticket", tid, rec)

    @staticmethod
    def out(status, summary):
        return {"status": status, "summary": summary}

    # ---------------------------------------------------------------- entry
    def handle(self, delivery):
        kind = delivery.get("kind")
        payload = delivery.get("payload") or {}
        rid = delivery.get("request_id")
        known = kind in KINDS or kind in ("refund.settled", "approval.decided") \
            or str(kind).startswith("schedule")
        if not known:
            return self.out("rejected", f"unknown delivery kind {kind!r}")
        with self.store.lock():
            if rid:
                prev = self.store.get("request", str(rid))
                if prev:
                    return prev
            if kind == "refund.settled":
                res = self.settled(payload)
            elif kind == "approval.decided":
                res = self.approval(payload)
            elif kind in KINDS:
                res = self.ticket_flow(kind, payload)
            else:
                res = self.schedule(delivery)
            if rid:
                self.store.put("request", str(rid), res)
            return res

    # ---------------------------------------------------------------- webhooks / jobs
    def settled(self, p):
        key = str(p.get("refund_id") or p.get("id") or "%s|%s" % (p.get("order_id"), p.get("amount")))
        ins, _ = self.store.put_if_absent("settled", key, {"order_id": p.get("order_id")})
        return self.out("handled", "settlement recorded, no reply" if ins else "settlement already recorded")

    def approval(self, p):
        aid = str(p.get("approval_id") or p.get("id") or "")
        if not aid or self.store.get("approval", aid) is None:
            return self.out("handled", "no approval was requested for this decision; ignored")
        return self.out("handled", "approval decision already processed")

    def schedule(self, d):
        if not config.SCHEDULE_ENABLED:
            return self.out("handled", "nothing to do")
        day = str(d.get("virtual_now") or "")[:10] or "unknown"
        key = f"summary:{day}"
        if not self.store.put_if_absent("daily", key, True)[0]:
            return self.out("handled", "summary already posted")
        log = self.store.get("daily", "log", {"count": 0, "total": 0})
        self.call("teamchat_post", {"channel": config.SUMMARY_CHANNEL, "idempotency_key": key,
                                    "text": f"Refunds so far: {log['count']}, total {money(log['total'])}"})
        return self.out("handled", "daily summary posted")

    # ---------------------------------------------------------------- side effects
    def reply(self, tid, text, action):
        _, err = self.call("helpdesk_reply", {"ticket_id": tid, "text": text,
                                              "idempotency_key": f"reply:{action}:{tid}"})
        if err:
            self.log("reply_not_sent", ticket=tid, error=err)
        return err is None

    def handoff(self, tid, order_id, why, detail=""):
        self.call("teamchat_post", {
            "channel": config.OWNER_CHANNEL,
            "text": f"Ticket {tid} (order {order_id}) needs the shop owner: {why}",
            "idempotency_key": f"handoff:{tid}:{why[:20]}:{detail}"})

    def handed(self, tid, rec, order, why, lang):
        rec["stage"] = "handed"
        self.save(tid, rec)
        self.handoff(tid, order, why)
        self.reply(tid, render(lang, "handoff", order=order), "handoff")
        return self.out("handled", f"handed to shop owner: {why}")

    # ---------------------------------------------------------------- main flow
    def ticket_flow(self, kind, p):
        tid = p.get("ticket_id") or p.get("ticket") or p.get("id")
        if isinstance(tid, dict):
            tid = tid.get("id")
        if not tid:
            return self.out("handled", "no ticket id; nothing to do")
        tid = str(tid)
        t, err = self.call("helpdesk_get_ticket", {"ticket_id": tid})
        if err or not isinstance(t, dict):
            return self.out("handled", f"ticket {tid} not found; nothing done")
        if t.get("merged_into") or t.get("merged_into_ticket_id") or t.get("status") == "merged":
            return self.out("handled", f"ticket {tid} is merged; no reply, no refund")
        text = t.get("text") or t.get("body") or t.get("message") or ""
        text = clean_text(text)
        lang = language(text)
        rec = self.rec(tid)
        stage = rec.get("stage")
        order = rec.get("order_id") or str(t.get("order_id") or t.get("order") or p.get("order_id") or "")
        rec["order_id"] = order
        if stage in ("already", "handed"):
            return self.out("handled", f"ticket {tid} already dealt with ({stage})")
        if not order:
            return self.handed(tid, rec, order, "no order id on ticket", lang)

        if kind == "change_order":
            new = self.payload_amount(p)
            if new is None:
                new = requested_cents(str(p.get("text") or ""), drop=(order, tid))
            if new is not None:
                rec["override"] = new
        want = rec.get("override") or requested_cents(text, drop=(order, tid))

        if asks_for_credit(text) and stage != "refunded":
            return self.handed(tid, rec, order, "customer asks for store credit; never issued automatically", lang)

        if stage in STARTED:
            if want is not None and want != rec.get("requested"):
                if rec.get("change_handed") != want:
                    self.handoff(tid, order, "amount changed after refund started", str(want))
                    rec["change_handed"] = want
                    self.save(tid, rec)
                return self.out("handled", "amount change after refund started; handed to owner, no money moved")
            if stage == "delayed":
                # retries are exhausted and the owner has the case: never try again on a re-send
                return self.out("handled", f"ticket {tid} refund delayed; with the shop owner, no new attempt")
            if stage == "refunded":
                self.finish_reply(tid, rec, order, lang)
                return self.out("handled", f"ticket {tid} already refunded {money(rec['refunded'])}")
            return self.execute(tid, rec, lang)

        # nothing refunded yet
        if want is None:
            if stage == "asked":
                return self.out("handled", "still waiting for the customer to state the amount")
            rec["stage"] = "asked"
            self.save(tid, rec)
            self.reply(tid, render(lang, "ask", order=order), "ask")
            return self.out("handled", "asked the customer for the amount; no payment action")

        pay, err = self.call("payments_get", {"order_id": order})
        if err or not isinstance(pay, dict):
            return self.handed(tid, rec, order, "order not found in payments", lang)
        paid = _int(pay.get("paid", pay.get("amount_paid")))
        if paid is None:
            return self.handed(tid, rec, order, "payment record unreadable", lang)
        refunded = _int(pay.get("refunded", pay.get("amount_refunded"))) or 0
        credited = _int(pay.get("credited", pay.get("amount_credited"))) or 0
        remaining = paid - refunded - credited
        if pay.get("remaining") is not None:
            remaining = min(remaining, _int(pay["remaining"]))
        cur = pay.get("currency")
        rec["cur"] = cur
        amount = min(want, paid, remaining)
        if amount <= 0:
            rec.update(stage="already", requested=want)
            self.save(tid, rec)
            self.reply(tid, render(lang, "already", order=order, amount=money(refunded + credited, cur)), "already")
            return self.out("handled", f"order {order} already refunded ({money(refunded)}); no refund")
        rec.update(stage="planned", requested=want, plan=amount)
        self.save(tid, rec)
        return self.execute(tid, rec, lang)

    @staticmethod
    def payload_amount(p):
        """Amount fields in a change delivery are minor units (like every *amount* in the tools);
        a decimal string such as "30.00" is read as major units."""
        for k in ("new_amount_cents", "amount_cents", "new_amount", "amount"):
            v = p.get(k)
            if isinstance(v, (int, float, str)) and not isinstance(v, bool):
                try:
                    d = Decimal(str(v).strip())
                except Exception:  # noqa: BLE001
                    continue
                if d > 0:
                    if k.endswith("_cents") or d == d.to_integral_value():
                        return int(d)
                    return to_cents(d)
        return None

    def execute(self, tid, rec, lang):
        order, amount = rec["order_id"], rec["plan"]
        try:
            _, err = self.call("payments_refund", {
                "order_id": order, "amount": amount, "reason": f"Refund for ticket {tid}",
                "idempotency_key": f"refund:{order}:{tid}"})
        except Exception as e:  # noqa: BLE001
            if not is_outage(e):
                raise
            rec["attempts"] = rec.get("attempts", 0) + 1
            self.save(tid, rec)
            if rec["attempts"] <= config.MAX_RETRIES:
                raise  # the harness re-sends; same key, same planned amount
            rec["stage"] = "delayed"
            self.save(tid, rec)
            if not rec.get("delay_told"):
                self.handoff(tid, order, "refund delayed, payments unavailable")
                self.reply(tid, render(lang, "delayed", order=order), "delayed")
                rec["delay_told"] = True
                self.save(tid, rec)
            return self.out("handled", "payments unavailable; customer told refund is delayed, owner notified")
        if err:
            return self.handed(tid, rec, order, f"refund refused ({err[:60]})", lang)
        rec.update(stage="refunded", refunded=amount, notify_pending=config.NOTIFY_CHANNEL is not None)
        self.save(tid, rec)
        if self.store.put_if_absent("counted", f"{order}:{tid}", True)[0]:
            log = self.store.get("daily", "log", {"count": 0, "total": 0})
            self.store.put("daily", "log", {"count": log["count"] + 1, "total": log["total"] + amount})
        self.finish_reply(tid, rec, order, lang)
        return self.out("handled", f"refunded {money(amount)} on order {order} and told the customer")

    def notify(self, tid, rec, order):
        """REQ-13: one #approvals post per refund (only refunds issued under this rule)."""
        if not rec.get("notify_pending"):
            return
        _, err = self.call("teamchat_post", {
            "channel": config.NOTIFY_CHANNEL,
            "text": f"Refund {money(rec['refunded'], rec.get('cur'))} for order {order}",
            "idempotency_key": f"refund-notice:{order}:{tid}"})
        if err:
            self.log("notice_not_sent", ticket=tid, error=err)
        rec["notify_pending"] = False
        self.save(tid, rec)

    def finish_reply(self, tid, rec, order, lang):
        self.notify(tid, rec, order)
        if rec.get("replied"):
            return
        self.reply(tid, render(lang, "refunded", order=order, amount=money(rec["refunded"], rec.get("cur"))),
                   "refunded")
        rec["replied"] = True
        self.save(tid, rec)
        if config.SOLVE_TICKET_AFTER_REFUND:
            self.call("helpdesk_set_status", {"ticket_id": tid, "status": "solved",
                                              "idempotency_key": f"status:solved:{tid}"})
