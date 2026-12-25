# Step 3, second part: template review and what needs the owner's yes (25 December 2026)

No Sim Hours run was started for this part.

## Templates

The owner read first-touch v1 and follow-up v1 and approved their texts. The review is in each entry's lineage
(`reviewed_by`, `reviewed_at`, `reviewed_version`) and tied to a fingerprint of the text. A changed text fails a test in
the repository, and in a run its messages wait for the owner whatever the market's owner has said about new templates.

## What needs the owner's yes (R22)

One rule holds the routine actions that need no approval. It starts empty. A statement of the owner becomes a new version
of it, with the owner's words as its quote.

| Point | How it is enforced |
|---|---|
| Who counts as the owner | The one person whom the world marks as owner. If it marks nobody or several, nobody can loosen anything |
| Which texts count | The brief, the owner's brief document, an `owner.changed` event, the owner's own answer, and the owner's note beside a decision on their own approval channel |
| Mail and prospects | Never reach the code that loads rules |
| Colleagues | Can add a rule or make one stricter; a statement that frees something is refused and reported |
| Floor rules | Cannot be replaced by any source |
| No statement | A new template still waits |
| What can be freed | A new template, a price in force, an order at that price. Nothing else |
| Exceptions | Discounts, public posts and rules stated in the run still wait. A price not in force or an unbacked claim is blocked |

The code reads the owner's whole sentence, not only the part the model quotes. A sentence with a condition it cannot check
("if Ann agrees", "below $500") frees nothing and is put on the owner's list.

Limit: recognising such a sentence depends on its wording. Wording that is not recognised frees nothing, so a miss means
more waiting. A wrong reading in the other direction is less likely because of the checks above, but not impossible.

Pilot orders are not built yet, so freeing them has no effect so far.

## Real models

`scripts/try_models.py`, output in `data/logs/try_models.txt`. It was asked for once and was run four times, plus two
single diagnostic calls, because the first three runs showed faults that had to be fixed. All free routes.

| Run | Result | Cause and fix |
|---|---|---|
| 1 | no pass finished | The free tier's limit per minute. The new 30 s limit had dropped the waiting; a busy route is now tried again inside its 30 s |
| 2 | no pass finished | The models left out an empty field and the whole answer was refused; a missing list now counts as empty |
| 3 | 9 of 14 checks right in every pass | "Only exceptions" was overlooked, and a second try replaced the first answer and lost a price; both fixed in code |
| 4 | 14 of 14 checks right in every pass | |

Also fixed: a claim was put under a product that the brief does not sell.

## Tested

238 tests pass (`data/logs/tests-step-3b`). 13 new lines were broken one at a time: 9 were caught at first, 3 needed new
tests, and one check was itself faulty and was run again. All 13 are now caught.
