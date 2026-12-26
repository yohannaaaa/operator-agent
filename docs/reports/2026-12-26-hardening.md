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

Four starts, all on this machine, with the free models, in the share kept for tests. Nothing was sent anywhere.

| Try | Log in `data/logs/` | What it showed |
|---|---|---|
| 1, 18 people | `rehearse-final-1-old-queue.txt` | Refusals for a full minute counted as failed tries; ten calls went to the slow third route, and seven of them gave no answer in 30 seconds. Fixed; stopped by us |
| 2, 18 people | `rehearse-final-2-long-pauses.txt` | A model that is overloaded for a moment (503) was paused for everybody, longer each time. Fixed; stopped by us |
| 3, 18 people | `rehearse-final-3.txt` | Two real faults. The evidence page became one rule and no claim, so somebody who asked how we stop bad changes read that we do not. And a company of ten was told that it has under ten people. Both fixed; stopped by us, because the calls would not have lasted |
| 4, seven of the 18 | `rehearse-final-4-seven-people.txt` | Ran to the end: 35 calls in 290 seconds, and none of the checks of `tests/final_like.py` found a fault. The company of nine waited for the owner's written yes, the company of ten did not, and a stop that lay only in the LinkedIn inbox was kept |

**The 18 people have not been played to the end with the real models.** With fixed answers they have (`tests/test_final_like.py`).
After try 4 we changed the instructions of the conversation agent once more (a claim only where it answers the question) and took out two clumsy phrases by code. The code is tested; the instruction has not been tried with a real model.

## Tested

- The full suite: 773 of 773 tests (`data/logs/suite-hardening-final`).
- Evals with fixed answers, three tries each: 55 of 55 cases; the version before the fixes 28 of 55 (`evals/RESULTS.md`). Four cases are new. They show what the code holds, not how a model writes.
- With one guard taken out at a time: all 17 are noticed (`evals/results/breaks.jsonl`).
- 37 further deliberate breaks of the new code: 34 were caught at first; the tests for the other three were made stricter, and then they were caught too.
- The upgrade of the live database (version 11 to 13) on a copy: no row lost.

## Open

- No live inbox has been seen with a message in it. The shape is a guess that `inboxes.py` tries to be independent of.
- p1's wrong end state in run 4 is still not explained. The quote after the order is fixed. The order still says `to be confirmed (asked for: week-2)`, because the owner's rule wants a start date checked first. Whether to write the plain
  week instead is the owner's decision.
- About fourteen calls a minute for everybody is little for a market in which 18 people write at once: answers then take one to three minutes. `deliver` still answers in time, with `accepted`.
- The test share of today's calls is used up. The 400 calls for each Gemini model that are kept for the runs are untouched by this round.
- The rest is in CLAIMS.md, known gaps.
