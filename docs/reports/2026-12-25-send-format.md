# The send payload, before practice run 3 (25 December 2026)

## Checked

- Every recorded `mail.received` event has `subject` and `body`. None has `text`. Our binding said `text`: my assumption, and wrong by this evidence.
- The Sim Hours search (`ask_search`) timed out again, twice. The tool's own schema allows any payload, the recorded channel list shows no payload schema,
  and the public `channel-kind.v1` schema only says that a format may have one. So `body` is well supported, not confirmed.

## Changed

- `world_channel_send` gets `{"subject", "body"}`.
- **The first message is a trial** (`send_check.py`, `gateway.send`). It goes out alone; others wait. Its answer is recorded in `send_checks` and the log.
  If it reports an error or an empty body, nothing more is sent in that format, the owner is told, and whoever wrote to us is handed over with the reason.
  No call is booked and no order placed for a message that cannot go. Later, an empty body stops sending too; an ordinary refusal then concerns one person.
  A temporary fault (busy, time-out) is tried again and does not count. A corrected binding gets a new trial.
- `evidence_refs` has the catalogue ids of the claims a message uses, and of any it names in its text, in lower case as the tool requires.
- `boost_cents` is always 0, set by the gateway whatever a binding says.
- The database is now version 8 (one new table). Upgrading a copy of the real one worked.

## Tested

- 367 of 367 tests pass (`data/logs/tests-send-format`); the new ones are in `tests/test_first_send.py`. One compares our payload fields with every recorded mail event.
- Of 13 lines broken on purpose, 12 are caught. The other one is a second safety net: another check already prevents the same thing.
- One rehearsal with the real models against the recorded world (`data/logs/rehearse-11.txt`): all four messages went out with `subject`, `body`, and `boost_cents` 0,
  the two first messages with the entry they cite. The recorded world's answer to a send is our own stand-in, so this proves our side only.

## Open

- The live answer itself. If the world ignores an unknown field silently, we do not notice.
- If the very first refusal is about that one person, such as an opt-out we do not know of, all sending stops until the binding changes. That is the cautious reading of the instruction.
