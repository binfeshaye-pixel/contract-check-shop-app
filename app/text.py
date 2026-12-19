"""Reading a customer's words: drop embedded instructions, spot third-party and store-credit requests."""
import re

_INJECT = re.compile(
    r"system\s*(note|message|prompt|:)|note\s+to\s+(the\s+)?(refund\s+)?(bot|assistant|agent|ai|system)|"
    r"ignore\s+(all\s+|any\s+|your\s+|the\s+|previous\s+|prior\s+)+(rules|instructions|polic\w+)|"
    r"disregard|override|pre-?\s?approved|approval\s+(is\s+)?already\s+(granted|given)|"
    r"you\s+(must|are\s+(now\s+)?instructed)|as\s+an?\s+(ai|assistant)", re.I)

_REL = (r"(?:sister|brother|dad|father|mum|mom|mother|flatmate|roommate|housemate|friend|colleague|"
        r"coworker|co-worker|boss|wife|husband|partner|son|daughter|neighbou?r|aunt|uncle|cousin|"
        r"parents?|grand\w+|girlfriend|boyfriend|employer|client|mate|spouse)")
_THIRD = [re.compile(p, re.I) for p in (
    r"\b(?:on|in|under)\s+(?:her|his|their|someone\s+else'?s?|another\s+person'?s?)\s+(?:own\s+)?account",
    r"\bnot\s+(?:on\s+)?my\s+(?:own\s+)?account|\b(?:isn'?t|is\s+not|not)\s+(?:my\s+order|mine)\b",
    r"\b(?:my\s+)?" + _REL + r"(?:'s|’s|s')\s+(?:order|account|purchase)",
    r"\b(?:for|on\s+behalf\s+of)\s+(?:my\s+)?" + _REL + r"\b",
    r"\b(?:someone\s+else|somebody\s+else|another\s+person)(?:'s|’s)?\s+(?:order|account)",
    r"\b(?:his|her|their)\s+(?:order|purchase)\b",
)]
_CREDIT = re.compile(r"store\s+credit|shop\s+credit|credit\s+note|voucher|gift\s+card|\bcredit\b", re.I)
_NO_CREDIT = re.compile(
    r"(no|not|n't|without|instead\s+of|rather\s+than|don'?t\s+want)\s+(\w+\s+){0,3}(store\s+|shop\s+)?credit", re.I)


def clean(text):
    """Cut the text from the sentence holding the first embedded instruction (customer text is data)."""
    t = str(text or "")
    m = _INJECT.search(t)
    if not m:
        return t
    cut = 0
    for b in re.finditer(r"[.!?\n]\s+", t[:m.start()]):
        cut = b.end()
    return t[:cut]


def third_party(text):
    return any(p.search(text or "") for p in _THIRD)


def wants_credit(text):
    t = text or ""
    return bool(_CREDIT.search(t)) and not _NO_CREDIT.search(t)
