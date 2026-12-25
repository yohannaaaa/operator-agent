# Final, part A: never lose a prospect (25 December 2026)

Everyone who wrote last now ends with a reply, a hand-over with its reason, or "no reply needed" with its reason. The new table
`outcomes` holds that; `pipeline.unanswered()` lists whoever has none, no open task and no approval at the owner.

## Done

1. **A bad answer is a failure.** `models.py` reads the finish reason before the text: `length` and `MAX_TOKENS` are cut off, even when the
   half answer is valid JSON. "Send" without a text and "no reply" without a reason are now malformed. The second call always changes something: more
   room after a cut-off, the fault named after a malformed answer. Then the backup route, then the task is parked: it stays queued, is on the owner's
   list, and the next tick takes it up. The fault is described in the schema's words, never the answer's, because those may be a prospect's.
2. **Done means saved.** An event is marked done, and answered "handled", only after its outcome is stored and the CRM has it.
3. **Heartbeat.** Every tick frees parked tasks, reads open approvals, reopens whoever was dropped, continues messages left half-way, and sends
   first messages and due follow-ups in virtual time, within R02 and R03.
4. **Isolation.** Each prospect has a lane with one thread. A slow or failing one holds only that thread. In a tick a failing person or part is noted and the
   others go on; the tick is then not called handled, and its retry does only what is left.

Found on the way and fixed:

- The answer schema refused a whole brief over a hyphen in an id. Code now puts names in our form instead.
- Two owner changes could load in the wrong order after a retry. They now load in the order they came.
- An owner's message with nothing in it for us counted as a failure and would have held back every message. It is now read and settled.
- An answer the world refused for good was dropped in silence. It is now a hand-over.

## Tested

Full suite: 267 of 267 pass (`data/logs/tests-final-a`). To see that the tests notice breakage, 17 lines were broken one at a time: 15 were caught at
first; two tests were too weak, were sharpened, and now all 17 are caught. The test models now refuse to give an answer a real model could not have given.

## Open

- All of this ran against made-up and recorded worlds, not a live one.
- If all free routes are down, prospects are kept and shown to the owner, but they are not answered until a tick after the routes return.
- A long wait for a yes is an open task, however long it lasts. Nothing reminds the owner.
- An owner change that cannot be loaded at all still holds back every message, on purpose: we would not know which price is in force.
