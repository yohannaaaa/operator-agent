# The tutors' notes 4 to 7, before practice run 4 (26 Dec)

No Sim Hours run and no push was made.

| Note | What was there | What changed |
|---|---|---|
| 4. No decimal number in a reply | None of the five tools sent one | Tests over all five tools. Where replies leave (`relay.py`), a decimal number is turned into an integer or a string, so that none can leave |
| 5. People only from the world's list | Only an id written in the rule was matched | `people.py`: matched by id, name or role in the world's list of people; the owner is asked for anyone who is not in it. No id is ever made up, and a prospect is never taken for staff |
| 6. A rule that wants a written yes | A refusal led to a new draft and a second request | One request with the rule quoted. "Not needed unless one of my rules asks for it" frees nothing. The order waits, the customer is told so in fixed words, the owner gets the person with the reason, and every heartbeat looks at the same request. A yes, or the rule taken back, carries it out once |
| 7. "roi below target" | R23 stops only new first messages and follow-ups | No change; a test holds that R23 never blocks a reply |

A rule about sums ("orders above $5,000 need my approval") holds only those. With a second condition or an unclear sum it holds every order.
When they ask for the same again, they hear again that it waits, and no request is made. When they write something else before the yes comes, the owner decides.

## Tested

- The full suite: 624 of 624 (`data/logs/tests-tutor-notes`). 14 deliberate breaks: 12 were caught at first; the other two got tests of their own.
- The upgrade of the database (version 8 to 11) on a copy: no rows lost.
- One rehearsal with the real free models on recorded answers (`data/logs/rehearse-17.txt`): all five practice events handled, 16 calls in our ledger. It had no rule that wants a written yes, so note 6 is tested with scripted answers only.

## Open

None of this has been in a live run. The limits are in CLAIMS.md, known gaps.
