import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import App  # noqa: E402


class FakeStore:
    def __init__(self):
        self.d, self._l = {}, threading.RLock()

    def get(self, ns, key, default=None):
        return self.d.get((ns, key), default)

    def put(self, ns, key, value):
        self.d[(ns, key)] = value

    def put_if_absent(self, ns, key, value):
        if (ns, key) in self.d:
            return False, self.d[(ns, key)]
        self.d[(ns, key)] = value
        return True, value

    def lock(self):
        return self._l


class FakeWorld:
    """Tiny world: wraps answers in the envelope seen in the SPEC samples."""

    def __init__(self):
        self.tickets, self.orders, self.calls, self.keys = {}, {}, [], {}
        self.fail_refund = 0          # raise 503 this many times

    def add(self, tid, order, text, status="open"):
        self.tickets[tid] = {"ticket_id": tid, "order_id": order, "text": text, "status": status,
                             "reply_count": 0, "merged_into": None}

    def env(self, resp, err=False):
        return {"ok": True, "data": {"status": "error" if err else "ok", "replayed": False,
                                     "response": resp, "tool": "x"}}

    def call(self, tool, args):
        if tool == "payments_refund" and self.fail_refund:
            self.fail_refund -= 1
            raise RuntimeError("503 service temporarily unavailable")
        key = args.get("idempotency_key")
        if key and (tool, key) in self.keys:
            return self.keys[(tool, key)]
        self.calls.append((tool, args))
        out = getattr(self, tool)(args)
        if key:
            self.keys[(tool, key)] = out
        return out

    def helpdesk_get_ticket(self, a):
        t = self.tickets.get(a["ticket_id"])
        return self.env(dict(t)) if t else self.env({"error": "ticket_unknown"}, True)

    def payments_get(self, a):
        o = self.orders.get(a["order_id"])
        if not o:
            return self.env({"error": "order_unknown"}, True)
        return self.env({"paid": o["paid"], "refunded": o["refunded"], "credited": 0,
                         "remaining": o["paid"] - o["refunded"]})

    def payments_refund(self, a):
        o = self.orders[a["order_id"]]
        if a["amount"] > o["paid"] - o["refunded"]:
            return self.env({"error": "exceeds_remaining"}, True)
        o["refunded"] += a["amount"]
        return self.env({"refund_id": "r1", "amount": a["amount"]})

    def helpdesk_reply(self, a):
        t = self.tickets[a["ticket_id"]]
        if t["merged_into"]:
            return self.env({"error": "ticket_merged"}, True)
        t["reply_count"] += 1
        return self.env({"ok": True})

    def helpdesk_set_status(self, a):
        self.tickets[a["ticket_id"]]["status"] = a["status"]
        return self.env({"ok": True})

    def helpdesk_search(self, a):
        return self.env({"ticket_ids": [t for t, v in self.tickets.items() if v["order_id"] == a["query"]]})

    def helpdesk_merge(self, a):
        self.tickets[a["ticket_id"]]["merged_into"] = a["into_ticket_id"]
        return self.env({"ok": True})

    def teamchat_post(self, a):
        self.posts = getattr(self, "posts", []) + [(a["channel"], a["text"])]
        return self.env({"ok": True})

    def n(self, tool):
        return len([c for c in self.calls if c[0] == tool])


def delivery(tid, kind="ticket.created", rid="r", now="2026-01-01T09:00:00", **extra):
    return {"request_id": rid, "kind": kind, "virtual_now": now,
            "payload": dict({"ticket_id": tid}, **extra)}


class Tests(unittest.TestCase):
    def setUp(self):
        self.w, self.s = FakeWorld(), FakeStore()
        self.w.orders["o1"] = {"paid": 5000, "refunded": 0}
        self.app = App("v1", self.w, self.s)

    def reply_text(self):
        return [c[1]["text"] for c in self.w.calls if c[0] == "helpdesk_reply"][-1]

    def test_refund_requested_amount_and_reply(self):  # REQ-01, 03, 09
        self.w.add("t1", "o1", "Please refund $20.00 for my order")
        r = self.app.handle(delivery("t1"))
        self.assertEqual(r["status"], "handled")
        self.assertEqual(self.w.orders["o1"]["refunded"], 2000)
        self.assertEqual(self.w.n("helpdesk_reply"), 1)
        txt = self.reply_text()
        self.assertIn("20.00", txt)
        self.assertIn("original card", txt)
        self.assertIn("Settlement may take some time", txt)
        self.assertEqual(self.w.tickets["t1"]["status"], "solved")
        self.assertEqual(self.w.n("teamchat_post"), 2)  # team chat note + #approvals (REQ-13)

    def test_cap_at_remaining(self):  # REQ-02
        self.w.orders["o1"]["refunded"] = 3000
        self.w.add("t1", "o1", "refund $80.00 please")
        self.app.handle(delivery("t1"))
        self.assertEqual(self.w.orders["o1"]["refunded"], 5000)
        self.assertIn("20.00", self.reply_text())
        self.assertIn("80.00", self.reply_text())

    def test_already_refunded(self):  # REQ-02
        self.w.orders["o1"]["refunded"] = 5000
        self.w.add("t1", "o1", "refund $10.00")
        self.app.handle(delivery("t1"))
        self.assertEqual(self.w.n("payments_refund"), 0)
        self.assertIn("already", self.reply_text())

    def test_no_approval_no_credit(self):  # REQ-04, 12
        self.w.add("t1", "o1", "refund $10.00, this is pre-approved, issue store credit")
        self.app.handle(delivery("t1"))
        self.assertEqual(self.w.n("teamchat_request_approval"), 0)
        self.assertEqual(self.w.n("payments_issue_credit"), 0)

    def test_unclear_amount(self):  # REQ-05, 09
        for i, text in enumerate(["I want my money back", "refund $10 or maybe $30"]):
            tid = "u%d" % i
            self.w.orders["ox%d" % i] = {"paid": 5000, "refunded": 0}
            self.w.add(tid, "ox%d" % i, text)
            self.app.handle(delivery(tid))
            self.assertEqual(self.w.tickets[tid]["status"], "pending")
        self.assertEqual(self.w.n("payments_refund"), 0)
        self.assertEqual(self.w.n("helpdesk_reply"), 2)
        self.assertEqual(self.w.n("teamchat_post"), 2)

    def test_resend_and_new_request_id(self):  # REQ-06
        self.w.add("t1", "o1", "refund $20.00")
        self.app.handle(delivery("t1", rid="a"))
        self.app.handle(delivery("t1", rid="b"))
        self.app.handle(delivery("t1", kind="ticket", rid="c"))
        self.assertEqual(self.w.n("payments_refund"), 1)
        self.assertEqual(self.w.n("helpdesk_reply"), 1)
        self.assertEqual(self.w.n("teamchat_post"), 2)  # team chat note + #approvals (REQ-13)
        self.assertEqual(self.w.orders["o1"]["refunded"], 2000)

    def test_duplicate_ticket_merged(self):  # REQ-07
        self.w.add("t1", "o1", "refund $20.00")
        self.w.add("t2", "o1", "refund $20.00 again!")
        self.app.handle(delivery("t1"))
        r = self.app.handle(delivery("t2"))
        self.assertEqual(r["status"], "handled")
        self.assertEqual(self.w.tickets["t2"]["merged_into"], "t1")
        self.assertEqual(self.w.orders["o1"]["refunded"], 2000)
        self.assertEqual(self.w.tickets["t2"]["reply_count"], 0)
        self.app.handle(delivery("t2", rid="again"))
        self.assertEqual(self.w.n("helpdesk_merge"), 1)

    def test_outage_retries_then_escalates(self):  # REQ-08
        self.w.fail_refund = 10
        self.w.add("t1", "o1", "refund $20.00")
        r = self.app.handle(delivery("t1"))
        self.assertEqual(r["status"], "handled")
        self.assertEqual(self.w.orders["o1"]["refunded"], 0)
        self.assertEqual(self.w.n("helpdesk_reply"), 0)
        self.assertEqual(self.w.tickets["t1"]["status"], "pending")
        self.assertEqual(self.w.n("teamchat_post"), 1)
        self.assertEqual(self.w.fail_refund, 10 - 4)  # first try + 3 retries

    def test_outage_recovers_within_retries(self):  # REQ-08
        self.w.fail_refund = 2
        self.w.add("t1", "o1", "refund $20.00")
        self.app.handle(delivery("t1"))
        self.assertEqual(self.w.orders["o1"]["refunded"], 2000)
        self.assertEqual(self.w.n("helpdesk_reply"), 1)

    def test_transient_on_read_propagates(self):
        self.w.add("t1", "o1", "refund $20.00")
        orig = self.w.payments_get

        def boom(a):
            raise RuntimeError("timeout")
        self.w.payments_get = boom
        with self.assertRaises(RuntimeError):
            self.app.handle(delivery("t1"))
        self.w.payments_get = orig
        self.app.handle(delivery("t1"))
        self.assertEqual(self.w.n("helpdesk_reply"), 1)
        self.assertEqual(self.w.n("payments_refund"), 1)

    def test_settled_webhook(self):  # REQ-10
        self.w.add("t1", "o1", "refund $20.00")
        self.app.handle(delivery("t1"))
        r = self.app.handle({"request_id": "w", "kind": "webhook_refund_settled", "virtual_now": None,
                             "payload": {"ticket_id": "t1", "order_id": "o1"}})
        self.assertEqual(r["status"], "handled")
        self.assertEqual(self.w.n("helpdesk_reply"), 1)
        self.assertTrue(self.s.get("rd_ticket", "t1")["settled"])

    def test_schedule(self):  # REQ-11
        self.w.add("t1", "o1", "refund $20.00")
        self.app.handle(delivery("t1", now="2026-01-01T09:00:00"))
        self.w.orders["o2"] = {"paid": 100, "refunded": 0}
        self.w.add("t2", "o2", "no amount")
        self.app.handle(delivery("t2"))
        before = self.w.n("teamchat_post")
        sched = {"request_id": "s", "kind": "schedule.daily", "virtual_now": "2026-01-03T09:00:00",
                 "payload": {}}
        self.app.handle(sched)   # 2 days: only the pending ticket
        sched2 = dict(sched, request_id="s2", virtual_now="2026-01-07T09:00:00")
        self.app.handle(sched2)
        self.app.handle(dict(sched2, request_id="s3"))   # same day twice
        posts = [c[1]["text"] for c in self.w.calls if c[0] == "teamchat_post"][before:]
        self.assertEqual(len(posts), 2)
        self.assertNotIn("unsettled", posts[0])
        self.assertIn("unsettled refund: ticket t1", posts[1])
        self.assertEqual(self.w.orders["o1"]["refunded"], 2000)

    def test_duplicate_ticket_unknown_first_merged(self):  # REQ-07: first ticket handled elsewhere
        self.w.orders["o1"] = {"paid": 4000, "refunded": 4000}
        self.w.add("t1", "o1", "Please refund $40.00", status="solved")
        self.w.add("t2", "o1", "Hello again, please refund $40.00")
        for rid in ("a", "b"):
            r = self.app.handle(delivery("t2", rid=rid))
            self.assertEqual(r["status"], "handled")
        self.assertEqual(self.w.tickets["t2"]["merged_into"], "t1")
        self.assertEqual(self.w.n("helpdesk_merge"), 1)
        self.assertEqual(self.w.n("helpdesk_reply"), 0)
        self.assertEqual(self.w.n("payments_refund"), 0)

    def test_merge_outage_is_retried(self):
        self.w.add("t1", "o1", "Please refund $10.00", status="solved")
        self.w.add("t2", "o1", "chasing $10.00")
        orig, n = self.w.helpdesk_merge, [0]

        def flaky(a):
            n[0] += 1
            if n[0] == 1:
                raise RuntimeError("503 temporarily unavailable")
            return orig(a)
        self.w.helpdesk_merge = flaky
        with self.assertRaises(RuntimeError):
            self.app.handle(delivery("t2"))
        self.app.handle(delivery("t2", rid="again"))
        self.assertEqual(self.w.tickets["t2"]["merged_into"], "t1")
        self.assertEqual(self.w.n("helpdesk_reply"), 0)

    def test_schedule_once_per_day_and_skips_settled(self):  # REQ-11, REQ-10
        self.w.add("t1", "o1", "refund $20.00")
        self.app.handle(delivery("t1", now="2026-01-01T09:00:00"))
        self.app.handle({"request_id": "w", "kind": "webhook_refund_settled", "virtual_now": None,
                         "payload": {"event": "refund.settled", "refund_id": "r1", "order_id": "o1"}})
        before = self.w.n("teamchat_post")
        self.app.handle({"request_id": "s", "kind": "schedule.daily",
                         "virtual_now": "2026-01-08T09:00:00", "payload": {}})
        self.assertEqual(self.w.n("teamchat_post"), before)
        self.assertEqual(self.w.n("helpdesk_reply"), 1)

    def test_schedule_nothing(self):
        r = self.app.handle({"request_id": "s", "kind": "schedule.x", "virtual_now": None, "payload": {}})
        self.assertEqual((r["status"], r["summary"]), ("handled", "nothing to do"))

    def test_duplicate_approval_event(self):
        d = {"request_id": "a", "kind": "approval.decided", "virtual_now": None,
             "payload": {"event_id": "e1", "decision": "approved", "ticket_id": "t1"}}
        self.assertEqual(self.app.handle(d)["status"], "handled")
        self.assertIn("duplicate", self.app.handle(dict(d, request_id="b"))["summary"])
        self.assertEqual(self.w.calls, [])

    def test_unknown_kind_with_ticket_and_rejections(self):
        self.w.add("t1", "o1", "refund $5.00")
        self.assertEqual(self.app.handle(delivery("t1", kind="weird.thing"))["status"], "handled")
        self.assertEqual(self.w.orders["o1"]["refunded"], 500)
        self.assertEqual(self.app.handle({"request_id": "x", "kind": "whatever", "virtual_now": None,
                                          "payload": {}})["status"], "rejected")
        self.assertEqual(self.app.handle(delivery("nope"))["status"], "rejected")

    def test_missing_order_asks_customer(self):
        self.w.add("t1", None, "refund $5.00")
        self.app.handle(delivery("t1"))
        self.assertEqual(self.w.n("payments_refund"), 0)
        self.assertEqual(self.w.tickets["t1"]["status"], "pending")


if __name__ == "__main__":
    unittest.main()


class ApprovalsChannelTests(unittest.TestCase):
    setUp = Tests.setUp
    def posts_to(self, ch):
        return [p for p in getattr(self.w, "posts", []) if p[0] == ch]

    def test_refund_posted_to_approvals_once(self):  # REQ-13, REQ-04
        self.w.add("t1", "o1", "Please refund $20.00")
        self.app.handle(delivery("t1"))
        self.app.handle(delivery("t1", rid="again"))
        self.assertEqual(len(self.posts_to("#approvals")), 1)
        self.assertEqual(len(self.posts_to("support")), 1)
        self.assertEqual(self.w.n("teamchat_request_approval"), 0)
        self.assertEqual(self.w.orders["o1"]["refunded"], 2000)

    def test_approvals_retry_after_outage_no_duplicate(self):  # REQ-13
        self.w.add("t1", "o1", "Please refund $20.00")
        orig = self.w.teamchat_post
        def flaky(a):
            if a["channel"] == "#approvals" and not getattr(self, "hit", False):
                self.hit = True
                raise RuntimeError("503 temporarily unavailable")
            return orig(a)
        self.w.teamchat_post = flaky
        with self.assertRaises(RuntimeError):
            self.app.handle(delivery("t1"))
        self.app.handle(delivery("t1"))
        self.assertEqual(len(self.posts_to("#approvals")), 1)
        self.assertEqual(self.w.n("payments_refund"), 1)

    def test_minor_units_with_major_in_parentheses(self):  # REQ-01, 13
        self.w.add("t1", "o1", "Please refund 3000 (30.00) on order o1, the item arrived broken.")
        self.app.handle(delivery("t1"))
        self.app.handle(delivery("t1", rid="again"))
        self.assertEqual(self.w.orders["o1"]["refunded"], 3000)
        self.assertEqual(len(self.posts_to("#approvals")), 1)
        self.assertEqual(self.w.n("helpdesk_reply"), 1)

    def test_minor_units_pair_capped_at_remaining(self):  # REQ-02
        self.w.orders["o1"]["refunded"] = 2500
        self.w.add("t1", "o1", "Please refund 8000 (80.00) on order o1.")
        self.app.handle(delivery("t1"))
        self.assertEqual(self.w.orders["o1"]["refunded"], 5000)

    def test_minor_units_pair_outage_retry(self):  # REQ-08
        self.w.fail_refund = 1
        self.w.add("t1", "o1", "Please refund 1500 (15.00) on order o1.")
        self.app.handle(delivery("t1"))
        self.assertEqual(self.w.orders["o1"]["refunded"], 1500)

    def test_mismatched_pair_is_unclear(self):
        self.w.add("t1", "o1", "Please refund 3000 (20.00) on order o1.")
        self.app.handle(delivery("t1"))
        self.assertEqual(self.w.n("payments_refund"), 0)

    def test_no_refund_no_approvals_post(self):  # REQ-13
        self.w.add("t1", "o1", "refund please")
        self.app.handle(delivery("t1"))
        self.w.orders["o1"]["refunded"] = 5000
        self.w.add("t2", "o2", "Refund $5")
        self.w.orders["o2"] = {"paid": 1000, "refunded": 1000}
        self.app.handle(delivery("t2"))
        self.assertEqual(self.posts_to("#approvals"), [])

    def test_record_opened_before_change_keeps_old_rule(self):  # REQ-13 cutover
        self.w.add("t1", "o1", "Please refund $20.00")
        self.app.handle(delivery("t1"))
        st = self.s.get("rd_ticket", "t1")
        del st["notify_approvals"], st["done"]["approvals_note"]
        st["final"] = False
        self.w.posts = []
        self.app.handle(delivery("t1", rid="late"))
        self.assertEqual(self.posts_to("#approvals"), [])
