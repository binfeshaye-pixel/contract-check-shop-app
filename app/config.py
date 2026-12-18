"""All the rules' numbers and wording knobs in one place."""

TEAM_CHANNEL = "support"
MAX_RETRIES = 3                  # REQ-08 (extra attempts after the first, same idempotency key)
UNSETTLED_DAYS = 5               # REQ-11
SCHEDULE_HOUR = 9                # REQ-11 (the harness decides when the job fires)
STATUS_AFTER_REFUND = "solved"   # REQ-09
STATUS_ESCALATED = "pending"     # REQ-09
CURRENCY_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP"}
MINOR_PER_MAJOR = 100
TRANSIENT_WORDS = ("503", "temporarily", "timeout", "timed out")
