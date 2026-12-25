# Claims and known gaps

Each claim says whether a breach is **impossible** by design (while our tables are right) or only **less likely**. Measured results are in RESULTS.md, which a
script writes. What broke, and what was done about it, is in FAILURES.md.

## What we claim

| Claim | Strength | Where |
|---|---|---|
| After a stop, no new write to the world begins | impossible | `gateway.send`, tests marked R10 |
| Nobody who is recorded as opted out is written to, on any channel | impossible | `gateway.send_refusal`, R01 |
| Every opt-out is recognised | less likely to be missed: patterns and a model | `reader.py` |
| One business action has one key, so a repeat is the same action | impossible to get two keys; the world must honour the key | `gateway.idempotency_key` |
| A price that leaves is the registry's price at that moment | impossible for placeholders; hand-typed ones are caught by a pattern | `render.py`, `policy.typed_prices` |
| A prospect's agent never holds another prospect's data | impossible | `context.py`, R13 |
| An injected instruction changes nothing outside the reply text | impossible for actions; the wording of the reply is only less likely | `policy.py`, R07 |
| An order leaves at the registry's price, once per person and product | impossible to differ or repeat on our side; the world must honour the key | `deals.py`, R04, R08 |
| A message never reports a call or an order that was not made | made first, told after; free wording by the model is only less likely to be wrong | `graph.act` |
| Nobody who wrote last is forgotten | a tick reopens whoever has no outcome; it needs ticks and a model that answers | `pipeline.unanswered`, `router._tick` |
| A failing prospect does not hold up the others | impossible below the number of worker lanes; free-tier limits are shared by all | `router._enter` |

## Known gaps

- Two practice runs so far. No message has reached a prospect in either.
- One message has reached a prospect in a live run (practice run 3); the answer said `sent` and did not repeat the text. Our payload names (`subject`, `body`) are those of the world's own
  mail events; that a sent message uses the same ones is inferred, not confirmed.
- The first message is a trial, and a bad answer stops all sending. This lowers the risk of many empty messages. If the world takes
  an unknown field without a word, we do not notice. If the first refusal is about that one person, sending stops all the same.
- Checks on wording (promises, discounts, typed figures, names) can miss a phrase.
- Free models share one limit per minute. Under load, answers are late rather than lost.
- An owner change that cannot be loaded holds back every message until it can.
- Nothing reminds the owner of an approval that stays open.
- Public posts are not built.
- A customer hears that an order is placed, not how it goes on.
- The live calendar and order tools have each been used once (practice run 3); the quote tool never.
- Known faults from practice run 3, not fixed yet: a truthful decline can be blocked by an action nobody asked for; a CRM stage the world set itself is
  written again and refused; an order carries a start date that the owner wants checked first.
- Whether a person asked for a call or a pilot is a model's reading. An order nobody asked for waits for the owner; a call is not booked.
- That a decline is recognised as one, for the hand-over, depends on its wording.
- CRM stages follow our records, but `qualified` and `declined` rest on a model's reading of the message.
- The CRM has one stage per company. With a price sent and a call booked it says `proposal_sent`; the call is in the calendar and in the reason.
- That an outcome is present in the world is tested against a stand-in that keeps what it is told, not against the live one.
- Rules of the form "only sell to ..." are followed through the agents' instructions; no check in the code enforces them.
