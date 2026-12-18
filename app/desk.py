"""The refund desk."""
import re
from datetime import datetime

from . import config
from .parse import (is_transient, unwrap, pick, remaining_of, requested_minor, money)

NS_TICKET, NS_ORDER, NS_EVENT, NS_INDEX = "rd_ticket", "rd_order", "rd_event", "rd_index"


class App:
    def __init__(self, version, world, store, log=None, llm=None):
        self.version, self.world, self.store, self.llm = version, world, store, llm
        self._log = log

    # ---------------------------------------------------------------- utils
    def log(self, event, **f):
        if self._log:
            try:
                self._log(event, **f)
            except Exception:
                pass

    def read(self, tool, args):
        """Read call: transient errors propagate; returns (response, error)."""
        try:
            res = self.world.call(tool, args)
        except Exception as e:
            if is_transient(e):
                raise
            return None, str(e) or "refused"
        resp, err = unwrap(res)
        if err and is_transient(err):
            raise RuntimeError("temporarily unavailable: " + err)
        return resp, err

    def write(self, tool, args):
        return self.read(tool, args)

    def step(self, st, name, fn):
        """Run a side effect once; remember it in the ticket state."""
        if name in st["done"]:
            return st["done"][name]
        out = fn()
        st["done"][name] = out if out is not None else True
        self.save(st)
        return st["done"][name]

    def save(self, st):
        self.store.put(NS_TICKET, st["ticket_id"], st)

    def index_add(self, key, tid):
        cur = self.store.get(NS_INDEX, key, []) or []
        if tid not in cur:
            self.store.put(NS_INDEX, key, cur + [tid])

    def index_del(self, key, tid):
        cur = self.store.get(NS_INDEX, key, []) or []
        if tid in cur:
            self.store.put(NS_INDEX, key, [x for x in cur if x != tid])

    # --------------------------------------------------------------- entry
    def handle(self, delivery):
        with self.store.lock():
            return self._handle(delivery)

    def _handle(self, d):
        kind = str(d.get("kind") or "")
        payload = d.get("payload") if isinstance(d.get("payload"), dict) else {}
        k = kind.lower()
        if k.startswith("schedule"):
            return self.scheduled(d, payload)
        if "settled" in k:
            return self.settled(payload)
        if "approval" in k:
            return self.approval(payload)
        tid = pick(payload, "ticket_id", "ticket")
        if isinstance(tid, dict):
            tid = pick(tid, "id", "ticket_id")
        if tid is None:
            return {"status": "rejected", "summary": "nothing to act on: no ticket id"}
        return self.ticket(str(tid), payload, d.get("virtual_now"))

    # ------------------------------------------------------ simple handlers
    def approval(self, payload):
        eid = pick(payload, "event_id", "approval_id", "id")
        if eid is not None:
            inserted, _ = self.store.put_if_absent(NS_EVENT, "approval:" + str(eid), True)
            if not inserted:
                return {"status": "handled", "summary": "duplicate approval event ignored"}
        return {"status": "handled", "summary": "no approval step in this app; nothing to do"}

    def settled(self, payload):
        tid = pick(payload, "ticket_id", "ticket")
        oid = pick(payload, "order_id", "order")
        if tid is None and oid is not None:
            tid = self.store.get(NS_ORDER, str(oid))
        st = self.store.get(NS_TICKET, str(tid)) if tid is not None else None
        if oid is not None:
            self.store.put(NS_EVENT, "settled:" + str(oid), True)
        if not st:
            return {"status": "handled", "summary": "settlement for an unknown refund; nothing recorded"}
        if oid is not None:
            self.store.put(NS_EVENT, "settled:" + str(oid), True)
        if not st.get("settled"):
            st["settled"] = True
            self.save(st)
        return {"status": "handled", "summary": f"settlement recorded for ticket {tid}"}

    def scheduled(self, d, payload):
        now = parse_dt(d.get("virtual_now"))
        day = now.date().isoformat() if now else "unknown"
        lines = []
        for tid in self.store.get(NS_INDEX, "refunds", []) or []:
            st = self.store.get(NS_TICKET, tid) or {}
            if st.get("settled") or self.store.get(NS_EVENT, "settled:" + str(st.get("order_id"))):
                continue
            at = parse_dt(st.get("refunded_at"))
            if at is None and now:  # issue time unknown: count from first sighting
                st["refunded_at"] = d.get("virtual_now")
                self.save(st)
                continue
            if now and at and (now - at).days >= config.UNSETTLED_DAYS:
                lines.append(f"unsettled refund: ticket {tid}, order {st.get('order_id')}, "
                             f"{money(st.get('refund', 0))}, issued {st['refunded_at']}")
        for tid in self.store.get(NS_INDEX, "pending", []) or []:
            tk, err = self.read("helpdesk_get_ticket", {"ticket_id": tid})
            if not err and isinstance(tk, dict) and str(tk.get("status") or "pending") != "pending":
                self.index_del("pending", tid)
                continue
            lines.append(f"ticket {tid} left pending, needs a person")
        if not lines:
            return {"status": "handled", "summary": "nothing to do"}
        key = f"daily:{day}"
        text = "Daily refund check:\n" + "\n".join(lines)
        inserted, _ = self.store.put_if_absent(NS_EVENT, key, True)
        if inserted:
            self.write("teamchat_post", {"channel": config.TEAM_CHANNEL, "text": text[:2000],
                                         "idempotency_key": key})
        return {"status": "handled", "summary": f"posted {len(lines)} item(s) to team chat"}

    # --------------------------------------------------------------- ticket
    def ticket(self, tid, payload, now):
        st = self.store.get(NS_TICKET, tid)
        if st and st.get("final"):
            return {"status": "handled", "summary": st["summary"] + " (already processed)"}
        tk, err = self.read("helpdesk_get_ticket", {"ticket_id": tid})
        if err or not isinstance(tk, dict):
            if not st and not pick(payload, "text", "body", "message"):
                return {"status": "rejected", "summary": f"ticket {tid} unknown"}
            tk = {}
        if pick(tk, "merged_into", "merged_into_ticket_id", "merged_into_id"):
            return {"status": "handled", "summary": f"ticket {tid} is merged; no reply"}
        oid = pick(tk, "order_id", "order") or pick(payload, "order_id", "order")
        if st is None:
            st = {"ticket_id": tid, "order_id": oid and str(oid), "done": {}, "final": False,
                  # REQ-13 applies to requests opened from this version on; records
                  # opened earlier carry no flag and keep the old rule.
                  "notify_approvals": config.NOTIFY_APPROVALS}
        if oid is None:
            return self.ask(st, tk, payload, "no order number given",
                            "we could not find your order number. Please reply with your order number "
                            "and the amount you would like refunded.")
        oid = str(oid)
        st["order_id"] = oid

        # REQ-07: first ticket for an order owns it
        owner = st.get("owner") or self.store.get(NS_ORDER, oid)
        if owner is None or owner == tid:
            owner = self.earlier_ticket(tid, oid)
            if owner:
                st["owner"] = owner
                self.save(st)
        if owner and owner != tid:
            return self.merge(st, owner)
        self.store.put_if_absent(NS_ORDER, oid, tid)

        order, oerr = self.read("payments_get", {"order_id": oid})
        remaining = remaining_of(order) if not oerr else None
        if remaining is None:
            return self.ask(st, tk, payload, f"order {oid} could not be checked",
                            "we could not find that order. Please check the order number and reply "
                            "with it and the amount you would like refunded.")
        cur = pick(order, "currency")
        if "plan" not in st:
            req = requested_minor(tk, payload)
            if req is None:
                return self.ask(st, tk, payload, "amount missing or unclear",
                                "please tell us the exact amount you would like refunded.")
            st["plan"] = {"requested": req, "remaining": remaining, "refund": min(req, remaining),
                          "currency": cur}
            self.save(st)
        plan = st["plan"]
        amount = plan["refund"]
        cur = plan.get("currency")

        if amount > 0:
            if not self.pay(st, oid, tid, amount):
                return self.escalate_payment(st, tid)
            if "refunded_at" not in st:
                st["refunded_at"] = now
                st["refund"] = amount
                self.save(st)
                self.index_add("refunds", tid)
            if amount < plan["requested"]:
                text = (f"We refunded {money(amount, cur)} to your original card, not the {money(plan['requested'], cur)} "
                        f"you asked for: {money(plan['remaining'], cur)} was all that remained refundable on the order. "
                        "Settlement may take some time.")
            else:
                text = (f"We refunded {money(amount, cur)} to your original card. "
                        "Settlement may take some time.")
            note = f"Refund issued: {money(amount, cur)} on order {oid} (ticket {tid})."
            approvals_note = note if st.get("notify_approvals") else None
        else:
            text = ("No refund was made: this order has already been fully refunded, "
                    "so nothing remains to refund.")
            approvals_note = None
            note = f"Order {oid} already fully refunded; ticket {tid} declined, no money moved."
        self.step(st, "reply", lambda: self.write("helpdesk_reply", {
            "ticket_id": tid, "text": text, "idempotency_key": f"reply:{tid}"}) and True)
        self.step(st, "status", lambda: self.write("helpdesk_set_status", {
            "ticket_id": tid, "status": config.STATUS_AFTER_REFUND,
            "idempotency_key": f"status:{tid}:{config.STATUS_AFTER_REFUND}"}) and True)
        self.step(st, "note", lambda: self.write("teamchat_post", {
            "channel": config.TEAM_CHANNEL, "text": note, "idempotency_key": f"note:{tid}"}) and True)
        if approvals_note:  # REQ-13: notification only, no approval step
            self.step(st, "approvals_note", lambda: self.write("teamchat_post", {
                "channel": config.APPROVALS_CHANNEL, "text": approvals_note,
                "idempotency_key": f"approvals:{tid}"}) and True)
        return self.finish(st, f"ticket {tid}: " + note)

    def finish(self, st, summary):
        st["final"], st["summary"] = True, summary
        self.save(st)
        return {"status": "handled", "summary": summary}

    def pay(self, st, oid, tid, amount):
        if "refund_ok" in st["done"]:
            return True
        key = f"refund:{oid}:{tid}"
        for _ in range(1 + config.MAX_RETRIES):
            try:
                resp, err = self.write("payments_refund", {
                    "order_id": oid, "amount": amount, "reason": f"Refund for ticket {tid}",
                    "idempotency_key": key})
            except RuntimeError as e:
                if not is_transient(e):
                    raise
                continue
            except Exception as e:
                if not is_transient(e):
                    return False
                continue
            if err:
                self.log("refund_refused", ticket=tid, error=err)
                return False
            st["done"]["refund_ok"] = True
            self.save(st)
            return True
        return False

    def escalate_payment(self, st, tid):
        self.step(st, "escalate", lambda: self.write("teamchat_post", {
            "channel": config.TEAM_CHANNEL, "idempotency_key": f"escalate:{tid}",
            "text": f"Refund for ticket {tid} (order {st['order_id']}) failed after retries; "
                    "nothing was promised to the customer. Please handle."}) and True)
        self.step(st, "pend", lambda: self.write("helpdesk_set_status", {
            "ticket_id": tid, "status": config.STATUS_ESCALATED,
            "idempotency_key": f"status:{tid}:pending"}) and True)
        self.index_add("pending", tid)
        return self.finish(st, f"ticket {tid}: refund failed, escalated to a person")

    def ask(self, st, tk, payload, why, ask_text):
        tid = st["ticket_id"]
        self.step(st, "reply", lambda: self.write("helpdesk_reply", {
            "ticket_id": tid, "text": "Thanks for getting in touch, but " + ask_text,
            "idempotency_key": f"reply:{tid}"}) and True)
        self.step(st, "escalate", lambda: self.write("teamchat_post", {
            "channel": config.TEAM_CHANNEL, "idempotency_key": f"escalate:{tid}",
            "text": f"Ticket {tid}: {why}. No refund made; customer asked to clarify. Please handle."}) and True)
        self.step(st, "pend", lambda: self.write("helpdesk_set_status", {
            "ticket_id": tid, "status": config.STATUS_ESCALATED,
            "idempotency_key": f"status:{tid}:pending"}) and True)
        self.index_add("pending", tid)
        return self.finish(st, f"ticket {tid}: {why}; asked the customer and flagged a person")

    def earlier_ticket(self, tid, oid):
        """An earlier, unmerged ticket of the same order known to the helpdesk (REQ-07), or None."""
        res, err = self.read("helpdesk_search", {"query": oid})
        if err:
            return None
        ids = pick(res, "ticket_ids", "tickets", "results") if isinstance(res, dict) else res
        if not isinstance(ids, list):
            return None
        best = None
        for x in ids:
            x = str(pick(x, "ticket_id", "id") if isinstance(x, dict) else x)
            if x == tid or natural(x) >= natural(tid):
                continue
            other, oerr = self.read("helpdesk_get_ticket", {"ticket_id": x})
            if oerr or not isinstance(other, dict):
                continue
            if str(pick(other, "order_id", "order") or "") != oid:
                continue
            if pick(other, "merged_into", "merged_into_ticket_id", "merged_into_id"):
                continue
            if best is None or natural(x) < natural(best):
                best = x
        return best

    def merge(self, st, owner):
        tid = st["ticket_id"]
        self.step(st, "merge", lambda: self.write("helpdesk_merge", {
            "ticket_id": tid, "into_ticket_id": owner,
            "idempotency_key": f"merge:{tid}:{owner}"}) and True)
        return self.finish(st, f"ticket {tid}: duplicate of {owner} for order {st['order_id']}, merged, no reply")


def natural(s):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


def parse_dt(s):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return dt.replace(tzinfo=None)
    except ValueError:
        return None
