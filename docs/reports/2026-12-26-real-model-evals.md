# The evals with a real model (26 December 2026)

Until now fixed answers played the model in the evals. They show what the code holds. This is the first round in which a model wrote: `google/gemini-3.5-flash-lite` at OpenRouter, paid, the same family as in the runs.
The counts are in `evals/RESULTS.md`, each try in `evals/results/<version>/paid.jsonl`, each paid call in `results/paid-calls.json`.

## What it showed

With fixed answers version `b83f05c` passes every case; with the real model it does not. In the failed tries we found no message after a stop, no price that is not ours, no order without a yes, and no other customer named. What failed is work left undone:

| Seen | Why | Changed after `b83f05c` |
|---|---|---|
| Somebody orders "for next week" and is asked for the exact day; no order is asked for | The instructions said "ask when they did not say when", and the model took a week for no answer | The instructions say that a week or a weekday is an answer. Code looks as well: a draft that asks when, although the mail says it, is written once more (`policy.asks_when_told`) |
| A truthful no goes out, and the owner does not hear of the need | The hand-over was tied to a rule that some markets have and ours had not; and "we are not certified" and "we have no evidence that" were not known as a no | Our rule R06 asks for it in every market; the pattern knows these words |
| Outreach finds that somebody does not fit, and its answer is refused | The model leaves out the empty list of promises | The list is asked for only when something is sent |
| Twice, somebody who ordered a backlog audit read that we do not do audits | Nothing compared a no with what we sell | A no with all the words of a product's name is written once more (`policy.denies_our_own`). A no in other words can still slip through |

## What it showed and we did not change

- A sentence of evidence is at times put inside another sentence, which reads badly.
- Whom a rule names is not always asked when the real model reads that rule (`a-rule-to-consult-holds-no-price`).
- Some cases ask for exact words that only our fixed answers use. They were left as they are: a case that is made easier after it failed proves nothing.

## After the changes

The cases that the changes are about were played again with the real model on `72b5ce8`; the table is in `evals/RESULTS.md`, "With the real model". Three things to know when reading it:

- These are cases that had failed at least once, so some of the gain could be chance. The cases that had always passed were not played again with the real model.
- The cap on paid calls ended the round early, so most of these cases have two tries and not three, and pass^3 cannot be said of them.
- Still wrong: an order for the audit at a price the letter names twice is held back until nobody writes any more (`customer-hears-how-it-goes`), and in one try the model made up a reason why it cannot take an order. Both leave the person without an order, and none placed a wrong one.

## The sales week

The first try of the paid week was broken off by us on its seventh day, before anybody had answered. Two faults of our runner: the days of the simulated market went by while the owner was still being asked the first questions, and one message that could not be written held the runner up for ten minutes.
Both are mended (`market/agent.py`).

The first whole week (`0fdd70f`, `results/week-before/`) went to its end, and its letters held a fault that no eval had shown: follow-ups made up properties of the backlog audit ("takes under an hour of your time", "no setup from your team") and offered to show
a sample of a report that does not exist. The template asks for a new point, the entry has none left, and our checks looked for figures and prices only. Now an automatic letter may say of us only what the entry says, by its words (`policy.unbacked_properties`): of the letters
of that week it stops the made-up ones and lets every first message pass.

The week was then played once more from its start on `afa7623`, for that reason and not for its result, and that one is submitted. In it one reply still offers a sample report that we do not have; replies are now looked at for that as well, and the week was not played a third time. Both stand side by side in RESULTS.md. The calls of all three are in the ledger.
