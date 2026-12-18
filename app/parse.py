"""Pure helpers: unwrap world answers, read records, find the requested amount."""
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from . import config


def is_transient(text):
    t = str(text).lower()
    return any(w in t for w in config.TRANSIENT_WORDS)


def unwrap(res):
    """Return (response, error_string_or_None) from any envelope shape."""
    err = None
    cur = res
    for _ in range(4):
        if not isinstance(cur, dict):
            break
        if isinstance(cur.get("data"), dict) and ("response" in cur["data"] or "status" in cur["data"]):
            cur = cur["data"]
            continue
        if "response" in cur and ("tool" in cur or "status" in cur or "ok" in cur):
            inner = cur["response"]
            if cur.get("status") == "error" and not (isinstance(inner, dict) and inner.get("error")):
                err = err or "error"
            cur = inner
            continue
        break
    if isinstance(res, dict) and res.get("error") and not isinstance(res.get("error"), dict):
        err = err or str(res["error"])
    if isinstance(cur, dict) and cur.get("error"):
        e = cur["error"]
        err = str(e.get("message") or e.get("code") or e) if isinstance(e, dict) else str(e)
    if isinstance(cur, str):
        return {"text": cur}, err
    return cur, err


def pick(d, *names, default=None):
    if isinstance(d, dict):
        for n in names:
            if d.get(n) not in (None, ""):
                return d[n]
    return default


def to_minor(v):
    """Integer minor units from a record value (records are already minor units)."""
    try:
        return int(Decimal(str(v)).to_integral_value(rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError):
        return None


def remaining_of(order):
    r = pick(order, "remaining", "remaining_refundable", "remaining_cents", "remaining_minor")
    if r is not None:
        v = to_minor(r)
        return None if v is None else max(v, 0)
    paid = pick(order, "paid", "paid_cents")
    if paid is None:
        return None
    refunded = pick(order, "refunded", "refunded_cents", default=0)
    p, rf = to_minor(paid), to_minor(refunded)
    if p is None or rf is None:
        return None
    return max(p - rf, 0)


_NUM = r"(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)"
_SYM = "".join(re.escape(s) for s in config.CURRENCY_SYMBOLS)
_PATTERNS = [
    re.compile(rf"[{_SYM}]\s*{_NUM}"),
    re.compile(rf"{_NUM}\s*(?:usd|eur|gbp|dollars?|euros?|pounds?|bucks)\b", re.I),
    re.compile(rf"(?<![\w#.,/-]){_NUM}(?=\s*[{_SYM}])"),
    re.compile(rf"\b(?:refund(?:ed)?|reimburse(?:d|ment)?|amount)\s*(?:of\s*)?{_NUM}(?![\w.,%/-])", re.I),
    re.compile(r"(?<![\w#.,/-])(\d+\.\d{2})(?![\w.,/-])"),
]
_MINOR = re.compile(rf"{_NUM}\s*(?:cents?|pence|minor)\b", re.I)


_PAIR = re.compile(r"(?<![\w#.,/-])(\d+)\s*\(\s*(\d+\.\d{2})\s*\)")


def amount_from_text(text):
    """Return minor units (int) if the text names exactly one clear amount, else None."""
    if not isinstance(text, str):
        return None
    minor_vals = set()

    def _pair(m):  # "3000 (30.00)": minor units restated in major units
        n, major = Decimal(m.group(1)), Decimal(m.group(2))
        if n == major * config.MINOR_PER_MAJOR:
            minor_vals.add(n)
            return " "
        return m.group(0)

    text = _PAIR.sub(_pair, text)
    text2 = _MINOR.sub(" ", text)
    minor_vals |= {Decimal(m.group(1).replace(",", "")) for m in _MINOR.finditer(text)}
    major_vals = set()
    for pat in _PATTERNS:
        for m in pat.finditer(text2):
            major_vals.add((Decimal(m.group(1).replace(",", "")) * config.MINOR_PER_MAJOR))
    vals = {int(v.to_integral_value(rounding=ROUND_HALF_UP)) for v in minor_vals | major_vals}
    vals.discard(0)
    return vals.pop() if len(vals) == 1 else None


def requested_minor(ticket, payload):
    """Amount asked for, in minor units, or None when absent/unclear."""
    for src in (ticket, payload):
        v = pick(src, "amount_cents", "requested_amount_cents", "requested_minor")
        if v is not None:
            m = to_minor(v)
            if m and m > 0:
                return m
    for src in (ticket, payload):
        v = pick(src, "requested_amount", "amount")
        if v is not None:
            try:
                d = Decimal(str(v))
            except InvalidOperation:
                continue
            if d > 0:
                return int(d.to_integral_value(rounding=ROUND_HALF_UP))
    for src in (ticket, payload):
        t = pick(src, "text", "body", "message", "description", "content")
        if isinstance(t, str):
            return amount_from_text(t)
    return None


def money(minor, currency=None):
    d = (Decimal(minor) / config.MINOR_PER_MAJOR).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{d} {currency}" if currency else f"{d}"
