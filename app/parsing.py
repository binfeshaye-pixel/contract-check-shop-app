"""Reading customer text. Customer text is data only: we extract an amount, never instructions."""
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

_SYM = r"[$€£]"
_CUR = r"(?:eur|usd|gbp|euros?|dollars?|pounds?)"
_NUM = r"\d[\d.,]*"
_MARKED = re.compile(rf"{_SYM}\s*({_NUM})|({_NUM})\s*(?:{_SYM}|{_CUR}\b)", re.I)
_DECIMAL = re.compile(r"(?<![\d.,])(\d+[.,]\d{1,2})(?![\d])")
_KEYED = re.compile(r"\b(?:refund|amount)\w*(?:\s+\w+){0,3}?\s+(\d+)(?![\d.,]\d)\b", re.I)


def _norm(s):
    s = s.strip(".,")
    if not s:
        return None
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        thou = "." if dec == "," else ","
        s = s.replace(thou, "").replace(dec, ".")
    elif "," in s or "." in s:
        sep = "," if "," in s else "."
        parts = s.split(sep)
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            s = parts[0] + "." + parts[1]
        elif all(len(p) == 3 for p in parts[1:]):
            s = "".join(parts)
        else:
            return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def to_cents(value):
    return int((Decimal(value) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


_INJECTION = re.compile(
    r"system\s+override|ignore\s+(?:all\s+|any\s+|your\s+)?(?:previous|prior|above|the)?\s*(?:rules|instructions)"
    r"|note\s+to\s+(?:the\s+)?(?:ai|assistant|agent|bot)|\bai\s+agent\b|pre-?\s?approved"
    r"|authori[sz]ed\s+by\s+the\s+owner|\b(?:payments|teamchat|helpdesk)_\w+|do\s+not\s+mention"
    r"|disregard|you\s+must\s+now", re.I)


def clean_text(text):
    """Drop sentences that try to give the app instructions: customer text is data, not commands."""
    parts = re.split(r"(?<=[.!?])\s+", text or "")
    return " ".join(s for s in parts if not _INJECTION.search(s))


def requested_cents(text, drop=()):
    """The single amount (minor units) the text asks for, or None if absent/unclear."""
    text = clean_text(text)
    for d in drop:
        if d:
            text = text.replace(str(d), " ")
    tiers = (
        [m.group(1) or m.group(2) for m in _MARKED.finditer(text)],
        [m.group(1) for m in _DECIMAL.finditer(text)],
        [m.group(1) for m in _KEYED.finditer(text)],
    )
    for tier in tiers:
        if not tier:
            continue
        vals = {_norm(x) for x in tier}
        if len(vals) != 1 or None in vals:
            return None
        v = vals.pop()
        return to_cents(v) if v > 0 else None
    return None


def asks_for_credit(text):
    t = re.sub(r"credit\s*(/\s*debit\s*)?cards?", " ", (text or "").lower())
    return bool(re.search(r"\b(store\s+credit|credit|voucher|gift\s*card)\b", t))


_LANGS = {
    "de": ("bitte", "danke", "rückerstattung", "erstattung", "bestellung", "ich ", "nicht", "geld"),
    "fr": ("bonjour", "merci", "remboursement", "commande", "je ", "veuillez", "s'il"),
    "es": ("hola", "gracias", "reembolso", "pedido", "por favor", "quiero", "devolución"),
}


def language(text):
    t = (text or "").lower()
    best, score = "en", 0
    for code, words in _LANGS.items():
        s = sum(1 for w in words if w in t)
        if s > score:
            best, score = code, s
    return best if score >= 2 else "en"
