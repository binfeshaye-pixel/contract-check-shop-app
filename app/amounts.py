"""Reading the amount a customer asks for (Decimal, cents)."""
import re
from decimal import Decimal, ROUND_HALF_UP

_NUM = re.compile(
    r"(?<![\w.#/-])(?P<cur>[$€£]\s*|usd\s*|eur\s*|gbp\s*)?"
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?![\w@/-])"
    r"(?P<tail>\s*(?:dollars?|usd|bucks|euros?|eur|pounds?|gbp|[$€£]))?",
    re.I)
_HEDGE = re.compile(r"(about|around|approx\w*|roughly|maybe|circa|~|somewhere)\s*$", re.I)
_CUE = re.compile(r"(refund|back|amount|of|for|total|pay|reimburse|return|want|need|is)\s*(of\s*)?$", re.I)


def amounts_in(text, order_id=None):
    """Return (set of cents asked, hedged flag)."""
    t = text or ""
    if order_id:
        t = re.sub(re.escape(str(order_id)), " ", t, flags=re.I)
    found, hedged = set(), False
    for m in _NUM.finditer(t):
        raw = m.group("num")
        explicit = bool(m.group("cur") or m.group("tail"))
        shaped = "." in raw or "," in raw
        before = t[:m.start()].rstrip()
        if not (explicit or shaped or _CUE.search(before)):
            continue
        if _HEDGE.search(t[:m.start()]):
            hedged = True
            continue
        d = Decimal(raw.replace(",", "")).quantize(Decimal("0.01"), ROUND_HALF_UP)
        if d > 0:
            found.add(int(d * 100))
    return found, hedged


def money(cents, sym="$"):
    return "%s%s.%02d" % (sym, cents // 100, cents % 100)
