"""All the rules' numbers and wording in one place (change orders edit this file only)."""

CONFIG = {
    # REQ-01/02: refund what was asked, capped at the order's remaining amount, no approval threshold.
    "approval_threshold_cents": None,   # REQ-02: null (no limit below the remaining amount)
    "refund_window_days": None,         # REQ-14: null (no age limit)
    "auto_credit": False,               # REQ-04: never issue store credit
    "scheduled_report": False,          # REQ-15: no report
    # REQ-07: retries with the same idempotency key before telling a person
    "payment_retries": 2,
    # Team chat channel for hand-offs/approvals. SPEC.md names none ("Sam never named one") but REQ-03/05
    # require hand-offs "via team chat": the generic name below is a placeholder to replace with the
    # client's real channel. If the world refuses it (channel_unknown) the customer is still answered.
    "handoff_channel": "team-chat",
    # REQ-16 (change order check-change-1): every issued refund is also announced here (notice only).
    "refund_notice_channel": "#approvals",
    "currency_symbol": "$",
    "signature": "Contract check shop",
    "reason_refund": "Customer refund request",
    # REQ-10/11 say "keep the ticket open"; REQ-13 says waiting-on-customer is pending. The specific
    # requirements win: asking the customer leaves the ticket open.
    "status_after_refund": "solved",
    "status_waiting_customer": "open",
    "status_handed_to_person": "open",
}
