# CRM stages from what really happened (25 December 2026)

## Changed

- **The live enum decides.** When a session opens, the stages in `crm_upsert_lead.stage` are read from `tools/list` and every stage we can send is checked
  against them. A stage the CRM does not know is mapped by the binding (`values_in`). Without a mapping it is never sent and the owner is told. If an earlier
  stage is also true, such as `qualified` under `proposal_sent`, that one is recorded.
- **A stage is read from our records** (`crm.happened`), not from an internal state:

| Stage | Recorded when |
|---|---|
| `contacted` | a message of ours has left |
| `qualified` | they said they are interested, or asked for a call, a price, a discount or a pilot. A plain question is not enough; a mail that tries to steer us never counts |
| `call_booked` | the calendar took the booking |
| `proposal_sent` | a message with a price has left; a draft or a price waiting for approval is none |
| `pilot_ordered` | the order was placed |
| `handed_to_owner`, `declined`, `opted_out` | it was handed over, they said no, they asked us to stop |

- `new` and `closed_lost` are never sent: we have no fact that shows either.
- Someone who said no and comes back with interest is no longer `declined`.
- A CRM write that does not fit the tool is now on the owner's list, as a refused one already was.

## Tested

- 396 of 396 tests pass (`data/logs/tests-crm`). All 14 lines broken on purpose are caught.
- `tests/test_crm.py` reads the world, not our tables. For opt-out, booking, order, hand-over, decline, quote, interest and a plain question it checks that the CRM stage,
  opt-out list, orders, calendar, quotes, owner's messages and mail are right **at the moment we answer "handled"**. Each is tested again with the first
  answer of every write lost: the result is the same, with nothing twice. A general check compares the whole world with our tables in both directions.
- One rehearsal with the real models (`data/logs/rehearse-12.txt`): p1 `qualified` while the order waited, then `pilot_ordered`; p2 `opted_out`; p3 `handed_to_owner`.

## Open

- The world in these tests is a stand-in that keeps what it is told. The live one is not proven until run 3.
- One company has one stage. With a price sent and a call booked, it is `proposal_sent`, as in the CRM's own order; the reason names the call.
- A booked call or an order is not overwritten by a later hand-over or "no". The owner is told of a hand-over in the team chat.
