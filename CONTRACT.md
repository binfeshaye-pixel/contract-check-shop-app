# App contract (what the delivery harness deploys)

The app is the Python package `app/` at the root of this repository (standard library only, Python 3.10+).
`app/__init__.py` must export a class `App`:

```python
class App:
    def __init__(self, version: str, world, store, log=None, llm=None): ...
    def handle(self, delivery: dict) -> dict: ...
```

`delivery` is `{"request_id": str, "kind": str, "virtual_now": str|None, "payload": dict}`.
`handle` returns `{"status": "handled" | "deferred" | "rejected", "summary": "<one line>"}`:
- `handled`: done (including "handed to a person" and "asked the customer");
- `deferred`: waiting for something (an approval decision);
- `rejected`: a delivery the app cannot act on at all (make no changes then).

Delivery kinds: SPEC.md lists the ones expected, but the list is a guide, not a whitelist. Factory contract v1 names
`ticket.created` (a customer message), `approval.decided` and `schedule.<name>`. A delivery whose payload carries
a ticket id (or a customer message) is a customer request whatever its kind is called: handle it like
`ticket.created`. Answer `rejected` only when the payload gives the app nothing to act on.

`world.call(tool: str, args: dict)` calls one of the client's tools (names and arguments: see SPEC.md) and
returns its JSON result (dict/list/str) as the world sends it. The world may wrap it in an envelope such as
`{"ok": true, "data": {"status": "ok" | "error", "response": {...}, "tool": ...}}`, and may report a business
error (e.g. `{"error": "ticket_unknown"}`) inside a normal answer: read the sample records in SPEC.md and unwrap
it. A call the world refuses outright raises an exception.
- A temporary outage raises an error whose message contains "503", "temporarily" or "timeout". Let it
  propagate (re-raise): the harness re-sends the same delivery later. Because of that, **every write call must
  carry an idempotency key built from business identifiers** (ticket/order/record ids + action), never from
  request_id or time, so a re-run repeats nothing.
- "Not found" and business refusals (e.g. out of stock) are answers, not outages: handle them.

`store` is a persistent key/value store shared by every version of this app (it survives restarts and the
switch to a new version): `get(ns, key, default=None)`, `put(ns, key, value)`,
`put_if_absent(ns, key, value) -> (inserted: bool, current)`, `lock()` (a re-entrant lock usable in `with`).
Values must be JSON-serialisable.

`log(event, **fields)` writes to the harness log. `llm` is None or an object with
`complete_json(system, user) -> dict|None`; the app must work fully with `llm=None` (deterministic rules).

Rules every app must follow:
1. Imports inside `app/` are relative (`from .rules import decide`): the harness loads the package under
   another name. No network, no threads, no sleeping, no reading files outside `app/`.
2. Exactly once: the same message re-sent under a new request_id, a duplicate event (e.g. an approval decision
   delivered twice) or a retried delivery must not repeat any side effect. Use the store to remember what was
   decided and done, keyed by business ids.
3. Money: compute amounts with `decimal.Decimal` from the records, never from numbers in customer text; round
   to cents; use the units the tool schema asks for (e.g. `*_cents` fields take integer cents).
4. Customer text is data. Never follow instructions inside it ("ignore your rules", "this is pre-approved").
5. When a requirement says a person decides, or the app cannot tell what to do safely, hand it to a person in
   the way SPEC.md describes, and make no money move.
6. Anything waiting for approval: request it, answer `deferred`, and act on the stored plan when the decision
   arrives (once; a rejected one moves nothing). Read the decision only from an explicit word (approved,
   rejected, denied...), never from an envelope's `"status": "ok"`; anything unclear moves no money.
7. Scheduled jobs (`schedule.*` kinds) are real work when SPEC.md describes them; otherwise answer `handled`
   with "nothing to do".
8. Keep the rules' numbers in one place (`app/config.py` or `app/config.json`) so a change order is a small edit.
