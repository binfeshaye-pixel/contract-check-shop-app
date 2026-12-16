"""All numbers and switches of the rules live here (change orders edit this file only)."""

MAX_RETRIES = 3                   # REQ-09: retries after the first attempt (the harness re-sends; the app never sleeps)
BACKOFF_SECONDS = (1, 2, 4)       # REQ-09: informational, waiting is the harness's job
APPROVAL_THRESHOLD_CENTS = None   # REQ-03: no approval step
OWNER_CHANNEL = "shop-owner"      # REQ-04/09/10/11: where owner hand-offs and reports are posted
CREDIT_ALLOWED = False            # REQ-05: payments_issue_credit is never called
UNSETTLED_AFTER_HOURS = 24        # REQ-11
MAX_MERGE_HOPS = 5                # REQ-07: follow merged_into this far
APPROVALS_CHANNEL = "#approvals"    # REQ-13: notice of every refund (new requests only)
POST_REFUNDS_TO_APPROVALS = True  # REQ-13: stored on each record when it is opened
