"""All numbers and switches of the rules live here (change orders edit this file only)."""

MAX_RETRIES = 3                  # REQ-09: retries after the first attempt before telling the customer it is delayed
BACKOFF_SECONDS = (5, 30, 120)   # REQ-09: informational; the harness re-sends deliveries, the app never sleeps
APPROVAL_THRESHOLD_CENTS = None  # REQ-03: no approval step
SCHEDULE_ENABLED = False         # REQ-11: daily summary off by default
SUMMARY_CHANNEL = "teamchat"
OWNER_CHANNEL = "shop-owner"     # where hand-offs to the shop owner are posted
CREDIT_ALLOWED = False           # REQ-12
SOLVE_TICKET_AFTER_REFUND = True
NOTIFY_CHANNEL = "#approvals"      # REQ-13: post every refund here (notification only); None = off
