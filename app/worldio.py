"""Unwrapping world answers and reading fields from records."""
import json

TRANSIENT = ("503", "temporarily", "timeout", "timed out")


def is_transient(exc_or_text):
    t = str(exc_or_text).lower()
    return any(w in t for w in TRANSIENT)


class Answer:
    def __init__(self, ok, error, layers):
        self.ok = ok
        self.error = error
        self.layers = layers

    def get(self, *names):
        for layer in self.layers:
            for n in names:
                v = layer.get(n)
                if v not in (None, "", [], {}):
                    if isinstance(v, dict):
                        for k in ("id", "customer_id", "ticket_id"):
                            if v.get(k) not in (None, ""):
                                return v[k]
                    return v
        return None


def _dict(x):
    if isinstance(x, str):
        try:
            x = json.loads(x)
        except ValueError:
            return {}
    return x if isinstance(x, dict) else {}


def parse(res):
    top = _dict(res)
    data = top
    if isinstance(top.get("data"), (dict, str)) and ("ok" in top or "data" in top):
        data = _dict(top["data"])
    resp = data.get("response") if "response" in data else data
    resp = _dict(resp)
    error = resp.get("error") or None
    if not error and data.get("status") == "error":
        error = data.get("error") or "error"
    if not error and top.get("ok") is False:
        error = top.get("error") or "error"
    if isinstance(error, dict):
        error = error.get("code") or error.get("message") or "error"
    layers = []
    for k in ("ticket", "order", "payment", "approval", "refund", "record"):
        if isinstance(resp.get(k), dict):
            layers.append(resp[k])
    layers += [resp, data]
    return Answer(error is None, str(error) if error else None, layers)


class Caller:
    """World calls: transient outages propagate, other refusals become error answers."""

    def __init__(self, world):
        self.world = world
        self.n = 0

    def call(self, tool, args):
        self.n += 1
        try:
            return parse(self.world.call(tool, args))
        except Exception as e:  # noqa: BLE001
            if is_transient(e):
                raise
            return Answer(False, "refused: %s" % e, [{}])
