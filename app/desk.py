"""The refund desk. Every write carries an idempotency key built from ticket/order ids + action."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from . import config
from .parsing import clean_text, language, requested_cents, to_cents
from .texts import render

OUTAGE = ("503", "temporarily", "timeout")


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


def money(cents):
    return f"{(Decimal(int(cents)) / 100):.2f}"


def _int(v):
    return None if v is None else int(Decimal(str(v)))


def _first(d, *keys):
    for k in keys:
        if d.get(k) is not None:
            return d[k]
    return None


def parse_time(s):
    try:
        t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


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
        kind = str(delivery.get("kind") or "")
        payload = delivery.get("payload") or {}
        if not isinstance(payload, dict):
            return self.out("rejected", "payload is not an object")
        rid = delivery.get("request_id")
        prid = payload.get("request_id")
        prid = f"p:{prid}" if prid not in (None, "") and isinstance(prid, (str, int)) else None
        with self.store.lock():
            for k in (rid, prid):
                if k:
                    prev = self.store.get("request", str(k))
                    if prev:
                        return prev
            if kind == "refund.settled":
                res = self.settled(payload)
            elif kind == "approval.decided":
                res = self.approval(payload)
            elif kind.startswith("schedule"):
                res = self.schedule(delivery)
            elif self.ticket_id(payload):
                res = self.ticket_flow(payload, delivery.get("virtual_now"))
            else:
                res = self.out("rejected", f"nothing to act on in delivery {kind!r}")
            if res["status"] != "rejected":
                for k in (rid, prid):
                    if k:
                        self.store.put("request", str(k), res)
            return res

    @staticmethod
    def ticket_id(p):
        tid = _first(p, "ticket_id", "ticket", "id")
        if isinstance(tid, dict):
            tid = tid.get("id") or tid.get("ticket_id")
        return str(tid) if tid not in (None, "") and not isinstance(tid, (dict, list)) else None

    # ---------------------------------------------------------------- webhooks / jobs
    def settled(self, p):
        """REQ-08: record the settlement, solve the ticket, no customer reply."""
        order = str(p.get("order_id") or p.get("order") or "")
        tid = self.ticket_id(p)
        if not order and tid:
            order = self.rec(tid).get("order_id", "")
        if not order:
            return self.out("rejected", "settlement without an order id")
        amount = _first(p, "amount", "amount_cents")
        amount = _int(amount) if isinstance(amount, (int, str)) and not isinstance(amount, bool) else None
        mine = [r for r in (self.store.get("refund", k) for k in self.store.get("index", "refunds", []))
                if r and r["order"] == order]
        if not mine and tid:
            mine = [r for r in (self.store.get("refund", k) for k in self.store.get("index", "refunds", []))
                    if r and r["ticket"] == tid]
        if not mine:
            return self.out("handled", "settlement for an order with no refund of ours; nothing to do")
        open_ = [r for r in mine if not r.get("settled")]
        if not open_:
            return self.out("handled", "settlement already recorded")
        rfid = str(p.get("refund_id") or "")
        pick = ([r for r in open_ if rfid and r.get("refund_id") == rfid]
                or [r for r in open_ if amount is not None and r["amount"] == amount] or open_[:1])
        tickets = []
        for r in pick:
            r["settled"] = True
            self.store.put("refund", r["key"], r)
            if r["ticket"] not in tickets:
                tickets.append(r["ticket"])
        for t in tickets:
            _, err = self.call("helpdesk_set_status", {"ticket_id": t, "status": "solved",
                                                       "idempotency_key": f"status:solved:{t}"})
            if err:
                self.log("status_not_set", ticket=t, error=err)
        return self.out("handled", f"settlement recorded for order {order}; ticket solved, no reply")

    def approval(self, p):
        """REQ-12: no approval is ever requested, so a decision never moves money; repeats are ignored."""
        aid = str(p.get("approval_id") or p.get("id") or "")
        if aid and not self.store.put_if_absent("approval", aid, {"seen": True})[0]:
            return self.out("handled", "approval decision already processed; ignored")
        return self.out("handled", "no approval was requested by this app; decision ignored, no money moved")

    def schedule(self, d):
        """REQ-11: daily report of refunds unsettled for more than 24h. Read-only."""
        now = parse_time(d.get("virtual_now"))
        if now is None:
            return self.out("handled", "nothing to do (no time given)")
        day = now.date().isoformat()
        limit = now - timedelta(hours=config.UNSETTLED_AFTER_HOURS)
        late = []
        for k in self.store.get("index", "refunds", []):
            r = self.store.get("refund", k)
            at = parse_time(r.get("at")) if r else None
            if r and not r.get("settled") and at and at <= limit:
                late.append(r)
        if not late:
            return self.out("handled", "nothing to do: no refunds unsettled after 24 hours")
        lines = [f"- ticket {r['ticket']}, order {r['order']}, {money(r['amount'])}, refunded {r['at']}" for r in late]
        digest = "+".join(sorted(r["key"] for r in late))
        self.write("teamchat_post", {"channel": config.OWNER_CHANNEL,
                                     "idempotency_key": f"unsettled-report:{day}:{digest}",
                                     "text": f"Refunds not settled after {config.UNSETTLED_AFTER_HOURS}h "
                                            f"({day}):\n" + "\n".join(lines)})
        return self.out("handled", f"posted {len(late)} unsettled refunds to the owner")

    # ---------------------------------------------------------------- side effects
    def reply(self, target, tid, text, action):
        _, err = self.write("helpdesk_reply", {"ticket_id": target, "text": text,
                                               "idempotency_key": f"reply:{action}:{tid}"})
        if err:
            self.log("reply_not_sent", ticket=target, error=err)
        return err is None

    def write(self, tool, args):
        """A repeat-safe write; a short outage is retried at once (same key), a lasting one propagates."""
        for i in range(config.MAX_RETRIES + 1):
            try:
                return self.call(tool, args)
            except Exception as e:  # noqa: BLE001
                if i == config.MAX_RETRIES or not is_outage(e):
                    raise

    def handoff(self, tid, order, why, detail=""):
        self.write("teamchat_post", {
            "channel": config.OWNER_CHANNEL, "text": f"Ticket {tid}, order {order}: {why}",
            "idempotency_key": f"handoff:{tid}:{order}:{detail}"})

    @staticmethod
    def both(*steps):
        """Run every step even if one hits an outage; then re-raise so the delivery is re-sent."""
        first = None
        for step in steps:
            try:
                step()
            except Exception as e:  # noqa: BLE001
                if not is_outage(e):
                    raise
                first = first or e
        if first:
            raise first

    def target_of(self, tid, t):
        """REQ-07: merged tickets take no replies; reply on the ticket it was merged into."""
        cur, seen = tid, {tid}
        for _ in range(config.MAX_MERGE_HOPS):
            nxt = _first(t, "merged_into", "merged_into_ticket_id")
            if isinstance(nxt, dict):
                nxt = nxt.get("id") or nxt.get("ticket_id")
            if not nxt or str(nxt) in seen:
                break
            cur = str(nxt)
            seen.add(cur)
            n, err = self.call("helpdesk_get_ticket", {"ticket_id": cur})
            if err or not isinstance(n, dict):
                break
            t = n
        return cur

    def handed(self, ctx, why, detail=""):
        """Hand to a person: owner post + one customer reply, no money move."""
        tid, rec = ctx["tid"], ctx["rec"]
        rec.update(stage="handed" if not rec.get("refunded") else "refunded", handed_want=ctx["want"], pending=None)
        if rec.get("refunded"):
            rec["requested"] = rec["refunded"]
        self.save(tid, rec)
        tag = f"{ctx['want']}:{detail}"
        self.both(lambda: self.reply(ctx["target"], tid, render(ctx["lang"], "handoff", order=ctx["order"]),
                                     f"handoff:{tag}"),
                  lambda: self.handoff(tid, ctx["order"], why, tag))
        return self.out("handled", f"handed to shop owner: {why}")

    # ---------------------------------------------------------------- main flow
    @staticmethod
    def payload_amount(p):
        """Amount fields in a delivery are minor units like every amount in the tools; a decimal
        string such as "30.00" is read as major units."""
        for k in ("requested_amount_cents", "new_amount_cents", "amount_cents", "requested_amount",
                  "new_amount", "new_total", "amount"):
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

    def ticket_flow(self, p, now):
        tid = self.ticket_id(p)
        t, err = self.call("helpdesk_get_ticket", {"ticket_id": tid})
        if err or not isinstance(t, dict):
            return self.out("rejected", f"ticket {tid} not found; nothing done")
        text = clean_text(str(_first(t, "text", "body", "message") or ""))
        rec = self.rec(tid)
        order = rec.get("order_id") or str(p.get("order_id") or t.get("order_id") or t.get("order") or "")
        want = self.payload_amount(p)
        if want is None and p.get("text"):
            want = requested_cents(str(p["text"]), drop=(order, tid))
        if want is None:
            want = requested_cents(text, drop=(order, tid))
        ctx = {"tid": tid, "rec": rec, "order": order, "want": want, "lang": language(text),
               "target": self.target_of(tid, t), "now": now,
               "prid": str(p["request_id"]) if p.get("request_id") not in (None, "") else ""}
        stage = rec.get("stage")
        if not order:
            return self.handed(ctx, "no order id on the ticket")
        rec["order_id"] = order
        if want is None:
            if stage and stage != "handed":
                return self.out("handled", f"ticket {tid}: already {stage}; no new amount given")
            return self.handed(ctx, "no clear refund amount on the ticket")

        if stage == "planned" and rec.get("pending"):      # interrupted run (outage): finish the same plan
            if rec["pending"]["total"] == want or want == rec.get("requested"):
                return self.execute(ctx)
        if stage == "refunded":
            if want in (rec.get("requested"), rec.get("handed_want")):
                self.finish(ctx)
                return self.out("handled", f"ticket {tid} already refunded {money(rec['refunded'])}; no new refund")
            return self.change(ctx)
        if stage in ("handed", "delayed") and want == rec.get("handed_want"):
            return self.out("handled", f"ticket {tid} already dealt with ({stage}); no new action")
        return self.fresh(ctx)

    def read_order(self, order):
        pay, err = self.call("payments_get", {"order_id": order})
        if err or not isinstance(pay, dict):
            return None
        paid = _int(_first(pay, "paid", "amount_paid", "paid_cents"))
        if paid is None:
            return None
        refunded = _int(_first(pay, "refunded", "amount_refunded", "refunded_cents")) or 0
        credited = _int(_first(pay, "credited", "amount_credited")) or 0
        remaining = paid - refunded - credited
        rem = _first(pay, "remaining", "remaining_cents")
        if rem is not None:
            remaining = min(remaining, _int(rem))
        return {"paid": paid, "refunded": refunded, "remaining": max(remaining, 0)}

    def fresh(self, ctx):
        """First refund for this ticket (or a new ask after a hand-off)."""
        tid, rec, order, want = ctx["tid"], ctx["rec"], ctx["order"], ctx["want"]
        asks = self.store.get("order", order, None) or {}
        if asks.get(str(want)) not in (None, tid):          # REQ-06: same ask already refunded on another ticket
            first = self.store.get("ask_result", f"{order}:{want}")
            return first or self.out("handled", f"order {order} already refunded for this ask (ticket "
                                                f"{asks[str(want)]}); no second refund")
        o = self.read_order(order)
        if o is None:
            return self.handed(ctx, "order not found in payments")
        if want > o["paid"] or want > o["remaining"]:       # REQ-02 / REQ-04
            return self.handed(ctx, f"asked {money(want)} but paid {money(o['paid'])}, remaining "
                                    f"{money(o['remaining'])}; no refund made", "over")
        asks[str(want)] = tid
        self.store.put("order", order, asks)
        if "announce" not in rec:               # REQ-13 applies to requests opened under this version
            rec["announce"] = config.POST_REFUNDS_TO_APPROVALS
        rec.update(stage="planned", requested=want, refunded=0, attempts=0,
                   pending={"amount": want, "total": want, "baseline": o["refunded"], "kind": "first"})
        self.save(tid, rec)
        return self.execute(ctx)

    def change(self, ctx):
        """REQ-10: the customer changed the amount after a refund."""
        tid, rec, order, new = ctx["tid"], ctx["rec"], ctx["order"], ctx["want"]
        done = rec["refunded"]
        if new <= done:                                     # never claw back
            if rec.get("change_told") != new:
                self.reply(ctx["target"], tid, render(ctx["lang"], "changed_down", order=order, amount=money(done),
                                                              new=money(new)),
                           f"change:{new}")
                rec["change_told"] = new
                self.save(tid, rec)
            return self.out("handled", f"new amount {money(new)} is not above the {money(done)} already "
                                       "refunded; nothing changed")
        o = self.read_order(order)
        extra = new - done
        if o is None or new > o["paid"] or extra > o["remaining"]:
            rem = money(o["remaining"]) if o else "unknown"
            return self.handed(ctx, f"asked {money(new)} (changed after a refund of {money(done)}), remaining "
                                    f"{rem}; cannot be handled automatically, no refund made", "chg")
        rec.update(stage="planned", attempts=0, handed_want=None,
                   pending={"amount": extra, "total": new, "baseline": o["refunded"], "kind": "change"})
        self.save(tid, rec)
        return self.execute(ctx)

    def execute(self, ctx):
        tid, rec, order = ctx["tid"], ctx["rec"], ctx["order"]
        pend = rec["pending"]
        amount, total = pend["amount"], pend["total"]
        went_through = False
        if rec.get("attempts", 0) > 0:          # REQ-09: before any retry, did the refund already go through?
            o = self.read_order(order)
            went_through = bool(o and o["refunded"] >= pend["baseline"] + amount)
        if not went_through:
            try:
                resp, err = self.call("payments_refund", {
                    "order_id": order, "amount": amount, "reason": f"Refund for ticket {tid}",
                    "idempotency_key": f"refund:{order}:{tid}:{total}" + (f":{ctx['prid']}" if ctx["prid"] else "")})
            except Exception as e:  # noqa: BLE001
                if not is_outage(e):
                    raise
                rec["attempts"] = rec.get("attempts", 0) + 1
                self.save(tid, rec)
                if rec["attempts"] <= config.MAX_RETRIES:
                    raise                       # the harness re-sends the same delivery later; same key
                return self.give_up(ctx, pend)
            if err:
                try:
                    o = self.read_order(order)
                except Exception as e:  # noqa: BLE001
                    if not is_outage(e):
                        raise
                    o = None
                rem = money(o["remaining"]) if o else "unknown"
                return self.handed(ctx, f"asked {money(total)}, remaining {rem}; payments refused the refund "
                                        f"({err[:60]}); no refund made", "refused")
            if isinstance(resp, dict) and resp.get("refund_id"):
                ctx["refund_id"] = str(resp["refund_id"])
        rec.update(stage="refunded", refunded=total, requested=total, notify=pend["kind"], pending=None)
        if rec.get("announce"):                 # REQ-13: rule stored with the record when it was opened
            rec["announce_due"] = {"amount": amount, "total": total}
        rec.pop("attempts", None)
        self.save(tid, rec)
        rk = f"{order}:{tid}:{total}"
        if self.store.put_if_absent("refund", rk, {"key": rk, "order": order, "ticket": tid, "amount": amount,
                                                   "at": ctx["now"], "settled": False,
                                                   "refund_id": ctx.get("refund_id")})[0]:
            self.store.put("index", "refunds", self.store.get("index", "refunds", []) + [rk])
        self.finish(ctx, amount)
        res = self.out("handled", f"refunded {money(amount)} on order {order} (total {money(total)}) "
                                  "and told the customer")
        self.store.put("ask_result", f"{order}:{pend['total']}", res)
        return res

    def give_up(self, ctx, pend):
        """REQ-09: retries used up. No refund; tell the customer and the owner."""
        rec = ctx["rec"]
        if not rec.get("refunded"):
            rec["stage"] = "delayed"
        else:
            rec["stage"] = "refunded"
            rec["requested"] = rec["refunded"]
        rec.update(handed_want=ctx["want"], pending=None)
        self.save(ctx["tid"], rec)
        self.both(lambda: self.reply(ctx["target"], ctx["tid"], render(ctx["lang"], "delayed", order=ctx["order"]),
                                     f"delayed:{pend['total']}"),
                  lambda: self.handoff(ctx["tid"], ctx["order"], f"refund of {money(pend['amount'])} delayed: "
                                       "payments unavailable after retries; nothing refunded",
                                       f"delayed{pend['total']}"))
        return self.out("handled", "payments unavailable; no refund made, customer told it is delayed, "
                                   "owner notified")

    def finish(self, ctx, amount=None):
        """One customer reply per refund; safe to run again after an interrupted delivery."""
        tid, rec, order = ctx["tid"], ctx["rec"], ctx["order"]
        self.both(lambda: self.notify_reply(ctx, amount), lambda: self.announce(ctx))

    def announce(self, ctx):
        """REQ-13: notice in #approvals after each accepted refund; once per refund, never blocks it."""
        tid, rec, order = ctx["tid"], ctx["rec"], ctx["order"]
        due = rec.get("announce_due")
        if not due:
            return
        _, err = self.write("teamchat_post", {
            "channel": config.APPROVALS_CHANNEL,
            "text": f"Refund issued: ticket {tid}, order {order}, refunded {money(due['amount'])} "
                    f"(total refunded on this ticket {money(due['total'])}).",
            "idempotency_key": f"approvals-notice:{order}:{tid}:{due['total']}"})
        if err:
            self.log("approvals_post_failed", ticket=tid, error=err)
        rec["announce_due"] = None
        self.save(tid, rec)

    def notify_reply(self, ctx, amount):
        tid, rec, order = ctx["tid"], ctx["rec"], ctx["order"]
        kind = rec.get("notify")
        if not kind:
            return
        total = rec["refunded"]
        if kind == "change":
            if amount is not None:
                rec["extra"] = amount
            text = render(ctx["lang"], "changed_up", order=order, amount=money(total),
                          extra=money(rec.get("extra", 0)))
        else:
            text = render(ctx["lang"], "refunded", order=order, amount=money(total))
        self.reply(ctx["target"], tid, text, f"refunded:{total}")
        rec["notify"] = None
        self.save(tid, rec)
