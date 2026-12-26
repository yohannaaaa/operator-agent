# Hardening before the graded runs (26 Dec)

No Sim Hours run and no push was made. Everything below is general: no person, text or id of the practice world is named in the code.

| Point | What was there | What changed | Tests |
|---|---|---|---|
| 1. Inboxes | Only events were read | Every inbox is read at each heartbeat, and after other events at most every 30 seconds. A message goes the same way as a mail: opt-out first, then the reader. What comes both ways is answered once | `test_inboxes.py` |
| 2. Discovery | Questions could repeat a known matter | All pages, the evidence and the people are read first. Then one short question at a time, only about what no rule states yet. Nobody is asked the same twice, and it ends after the same answer three times. No outreach before that | `test_discovery.py` |
| 3. Size rules | One wording | Many wordings, in both directions, for all or for one action; checked against the CRM's figure. An unclear size waits for the owner | `test_size_rules.py` |
| 4. Owner change | A yes was stale after any change | What waits is decided anew; only what the change touches is asked again. Changed pages are read again. An order after an old price names both and waits; honouring the old one is the owner's decision | `test_owner_change.py` |
| 5. A busy hour | Calls failed when a minute was full; six deliveries at once | Calls wait for their turn, on the model that is free first. Twenty-four deliveries at once; the wait counts against the time for an answer | `test_busy_hour.py`: 18 people at once |
| 6. Outbound | Built, never tried from start to end | First messages by email or LinkedIn only, within what a channel still takes that day, five kept for answers. Follow-ups within R02 and R03. Never paid | `test_outbound.py` |
| 7. Customers informed | Only the owner heard of an order's state | One short message in our own words for each change that we understand; any other state goes to the owner only | `test_order_updates.py` |
| 8. Small fixes | "Shall we talk?" and "booked" in one message | The question is dropped. A no that misses what they asked is written once more | `test_wording.py` |
| 9. Final-like market | None | 18 people, three direct and four public channels, inbox-only replies, a size rule only the owner tells, an injection, a false owner, pressure for a discount, a price change, repeats | `test_final_like.py` |
| 10. Learning | A forecast was scored and changed only the next forecast | See below | `test_adapting.py`, `test_lessons.py` |

## Learning

- **In a run.** A wrong forecast changes the order of the allowed channels for the next first messages, or adds two days (at most four) to the wait before a follow-up. Replies are counted by channel and kind of message.
  Each change is kept with the forecast and the outcome that caused it (table `adaptations`, and a trace `changed_plan`).
- **From the owner.** An edit, a refusal or a remark reaches the next first message to somebody else in the same run; now with a test.
- **Between runs.** `registry/lessons/` holds one-sentence lessons, each from at least two runs. `scripts/lessons.py promote` compares two files of evals with the real models: every case, three tries, none worse.
  Two lessons are proposed. **None is promoted**, because there were no free calls left for that comparison. An agent sees only promoted ones.
- **What it cannot do.** The order is a permutation of what R20 allows, the extra days are never below zero, and a lesson that speaks of money, numbers, claims or leaving out a yes is refused when the registry is loaded.

## The busy market with the real models

REHEARSAL

## Tested

TESTED

## Open

- No live inbox has been seen with a message in it. The shape is a guess that `inboxes.py` tries to be independent of.
- p1's wrong end state in run 4 is still not explained. The quote after the order is fixed. The order still says `to be confirmed (asked for: week-2)`, because the owner's rule wants a start date checked first. Whether to write the plain
  week instead is the owner's decision.
- The rest is in CLAIMS.md, known gaps.
