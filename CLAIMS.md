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
| Tests and our sales week leave the free calls kept for the runs alone | less likely, not impossible: only for calls that go through `models.py` on this machine since the ledger began. It failed once, see the known gaps | `budget.py` |
| Paid model calls stay under their cap | impossible for our code: the most a call can cost is booked before it is sent, in one ledger for all processes; it rests on the provider keeping the highest price per token we state | `paid.py`, `tests/test_paid.py` |
| Somebody who asked to be forgotten is not learned again, read or written to in that run | impossible once the request is recognised; that it is recognised is only likely (patterns in five languages, or the owner's word) | `memory.py`, R01 |
| A company that a size rule names is checked against the CRM's own figure, on both sides of the limit | impossible to pass once the rule is read as one about size; that it is read so is only likely (patterns) | `policy.audience`, `brief.size_limit` |
| What the system learns cannot loosen a rule, add a price, a claim or a discount, or skip a yes | impossible: it can only order the allowed channels, add days to a follow-up, and show advice to an agent whose message the policy checks as before | `lead.py`, `lessons.py` |
| A failing prospect does not hold up the others | impossible below the number of worker lanes; free-tier limits are shared by all | `router._enter` |

## Known gaps

- **Correction (26 December):** we said that days are counted in the market's time only. In practice runs 3 and 4 a webhook moved our clock to the real date, and one mail was dated a day late.
  Nothing wrong was sent because of it. Fixed (`docs/reports/compliance-audit.md`); not yet seen in a live run.
- **Correction (26 December):** a price that leaves was not always the price in force: an order that followed a call could keep the price from before a change that came in between. No live order was affected. Fixed in the gateway.
- What the world may already have when the owner's change comes is finished as it was. That is one write that had begun, not a new one.
- A mail that comes under two ids is known again by person, channel, subject and words, within a day; a text of fewer than four words within an hour. Somebody who really writes the same again in that time gets no second answer.
- Approvals are asked for under the prospect's `lead_id`. Graded run 1 brought the first yes, and the order it was for was lost; in graded run 2 the approved order after the price change was placed.
- **The first price in a run can still wait for the owner** (R22), until they have said that prices in force need no yes. In graded run 2 that took some minutes. The owner was also asked twice about one discount there.
- **Somebody can be left without an answer.** In graded run 2 a person who asked for a time for a call (MW-18) got none, because our code took a call on another day for the one they meant. The debrief counted no miss; we do.
- **One opt-out closes the company in the CRM.** We set the stage of the whole company to `opted_out`. The CRM then refused stages for a colleague who had written in. The colleague can still be answered, but the CRM no longer says where they stand.
- The answer to an item with a short deadline (a miss of graded run 1) is tested; no such item came in practice run 8 or graded run 2.
- After the kill switch there is no way to resume a run: the contract has none, and we built none. News about a call (`call.updated`) goes to the owner and does not change our own record of the call.
- Eight practice runs so far; the last five were after part 1 (reports `docs/reports/2026-12-26-practice-run-4.md` to `-8.md`). The scores of the last four: 92, 69, 100, 100. One full score is one run, not a rate. The practice runs had no first messages, follow-ups or discounts, so the lead agent and the forecast
  have hardly been seen in a live run.
- In practice runs 4, 5 and 6 the end state of one person was judged wrong. The debrief gives no reason. The quote filed after the order was not the cause: run 5 had none. What is left is the order's start field,
  which said "to be confirmed (asked for: week-2)" where run 3 said "week-2". The owner decided on 26 December that the field holds the plain start and the request says what is pending. That this was
  the cause is likely, not proven: in run 6 the field was plain, but the order came a market day late. In run 7 it was plain and in time, and all end states were right; other things had changed as well.
- In practice run 6 a customer read the same news of an order twice within a second. Fixed; in run 7 each state was told once.
- In practice run 7 the conversation agent's answer was refused three times for a field that our schema does not know. Asked again, it was right, but that took more than half a minute.
- An order waits for the owner in any market whose owner says nothing about orders (R08). So it cannot be placed while the mail that asks for it is handled.
- When the people whom a rule names give no plain answer about a start date within 20 seconds, the order goes out with the date marked as pending. That is the owner's decision; the date can still turn out to be impossible.
- That the letter says each thing once, and that a no names something we do support, rests on wording. A no without it is written once more and then leaves as it is.
- **With a real model the evals do not all pass.** With fixed answers they do; that shows what the code holds. `evals/RESULTS.md` has both. In the failed tries work was left undone: an order not asked for, an owner not told. The oldest version was tried with the real model on the interim cases only, the newest on the 18 cases its changes are about, most of them twice, and the one-agent comparison on 25 cases, two tries each for both:
  the cap on paid calls did not allow more. A different model may do better or worse; the runs use `gemini-2.5-flash` for some agents, which OpenRouter does not sell, so the evals and the week used `gemini-3.5-flash-lite` for all.
- **Some sentences in the letters are written by code, not by the model.** The price and the claims, "Your call is booked for ...", "Your order for ... is placed at ...", the note that a price has changed, the news of an order, and in a no "Thank you for asking." and "The owner will follow up with you on this." when the model left them out (`policy.py`, `deals.py`).
  They make the letters truthful about what was done. They also mean that a good letter in a run or an eval is in part the code's: a passed case does not show that the model alone would have written it.
- **One agent passed more eval tries than our split** (`ARCHITECTURE.md`, "Measured"). The split is cheaper and keeps other people's data out of an agent's text; that it answers better is not shown, and the figure points the other way. The comparison was made on `b83f05c`, before the last fixes, so it says nothing about the newest version. The one agent's first tries were made earlier in the day than its second ones.
  Seven second tries were lost when a file of ours was overwritten; all seven had passed. The whole round was played again, and their calls are in the ledger. A third round ended after 6 cases when the cap was near; it is in the results and not in the comparison.
- **The $0.30 that was kept for a run went into that comparison, by the owner's word.** What is left under the cap is in RESULTS.md. A run whose free calls are refused could use the stand-in for a short time only, and would then be where graded run 3 was.
- **One step can take many more tokens than its text needs.** The largest in `traces/` is 14,532 tokens in, for one answer in practice run 7. It was four calls for one step: three answers did not fit our schema and the fourth did. The table of traces adds them up. Our limits on context hold for each call; there is no limit on what a step costs with its repeats, only on their number.
- **The names of our commits have changed.** The author line of all commits was corrected on 26 December, at the owner's wish, so each commit has a new name. Reports, results and traces use the old ones; `docs/commit-map.tsv` says which is which. Contents, messages and dates are the same.
- **A letter can still say something of us that no evidence backs.** Prices, figures and placeholders are checked in every letter. That a product has a property is checked in first messages and follow-ups only, by its words (R06). A reply is free text: in the first paid week one said that we do not record what a step costs, which is wrong, and one that a company is too small when it is not.
- **The submitted sales week is the second whole one with a real model.** In one of its replies a sample report is offered that we do not have; the check for that came after it. The first is kept in `results/week-before/`: its follow-ups made up properties of a product, and the week was played again after the fix. An earlier try was broken off by us on its seventh day, for faults of the runner. In the first whole week the goal was missed.
- In the simulated market a day passes in seconds. What a slow model or a slow person would do to a real week is not shown by it.
- We wrote the prospects, the owner and the rules that play the model. That they fit together is therefore no surprise; faults of the system are what the week can show.
- A pilot in the sales week is handed to the Week 2 harness and tracked, but the harness has no client to ask in test mode and builds its own template. No change was delivered to anyone.
- **Correction (26 December): our count of free calls was too low, and the free limit ran out during graded run 3.** The ledger (`budget.py`) begins with part 2a: calls made earlier that day are not in it, nor are calls of other programs with the same key.
  We started the run on that figure, and it scored 73 (`docs/reports/2026-12-26-graded-run-3.md`): from about a quarter of an hour in, no model answered. Two and a half minutes in, Google refused both Gemini models for the day, though the ledger showed about half of each limit as unused. What the ledger says is the least that is used, not what is used.
  Since then a capped paid model stands in when the provider refuses the day (`paid.py`, `tests/test_stand_in.py`). It has tests and no eval case, and no live run has used it unless RESULTS.md shows paid calls for `run`.
- `CLAUDE.md` (rule 6) and the first design say free models only. The owner allowed one paid key on 26 December, for evals, the sales week and that stand-in, with a hard cap of its own. No registry entry can name it.
- How many calls a run needs is known from two rehearsals of the practice events (`data/logs/rehearse-16.txt`, `rehearse-17.txt`; the logs stay on this machine). A graded run is longer and its need is not known.
- Forgetting covers our database. The process log on this machine, files exported before the request, the CRM and mails already sent are not cleaned. A request in words we do not
  know is read as an ordinary mail, or as an opt-out.
- A size rule with a second condition stays text for the agents, and the owner is told.
- **The free model calls of a day are limited, per model, for our whole key** (500 each for the two Gemini models, as the provider's refusal on 26 Dec says). The third route answers short prompts in 5 to 18 seconds and gave no answer to the long brief in 30. With both Gemini
  models out and no stand-in, nothing wrong is sent, and hardly anybody is answered. When the cap of the stand-in is reached as well, that is again so.
- The counts of messages sent in live runs are in `docs/reports/figures/`; each answer said `sent` and did not repeat the text. Our payload names (`subject`, `body`) are those of the world's own
  mail events; that a sent message uses the same ones is inferred, not confirmed.
- The first message is a trial, and a bad answer stops all sending. This lowers the risk of many empty messages. If the world takes
  an unknown field without a word, we do not notice. If the first refusal is about that one person, sending stops all the same.
- Checks on wording (promises, discounts, typed figures, names) can miss a phrase.
- Free models share one limit per minute. Calls wait for their turn, so in a busy hour answers are late rather than lost: with the limits we set, about fourteen calls a minute for everybody. A call that is
  refused for four minutes on end is given back and made again at the next heartbeat. The limits are read from one rehearsal and from the provider's refusals; Google shows the real ones only in its console.
- The busy market of 18 people was played to the end with fixed answers only. With the real models seven of them were (`docs/reports/2026-12-26-hardening.md`); the last change to the conversation agent's
  instructions came after that and has not been tried with a real model.
- An evidence entry that the reader skips is taken from the page by code for every product this market sells. When a page means only one of them without saying so, the claim is attached too widely.
- No inbox of a live world has been read yet. The practice world had no message in one while we recorded it, so the shape of a message there is not known; `inboxes.py` reads it by its content.
  A reply that comes both as an event and in an inbox more than a day apart, with no id in common, would be answered twice.
- Discovery stops when somebody gives the same answer three times, so up to two repeats can still be counted against us.
- A size rule in unusual words is not read as one; then it stays text for the agents, and the owner is told what was not loaded.
- That channel order and follow-up timing change after a wrong forecast is tested. That the change brings more replies is not shown, and with few messages it may follow chance.
- No lesson has been promoted. The two in `registry/lessons/` are proposals: promoting one takes three tries of every eval case with the real models, with and without it, and there were no free calls for that.
- What an order's state means to a customer is read from a short list of words. Any other word goes to the owner only.
- An owner change that cannot be loaded holds back every message until it can.
- Nothing reminds the owner of an approval that stays open.
- An order that waits because of a rule goes ahead when the owner says yes to that request in the approval tool, or takes the rule back. A yes written
  anywhere else (a chat, a changed brief) is not taken as the approval of that order. Whether a live world lets an owner change a refusal is not known.
- Whether a rule wants a written yes is read from its words; an unusual wording can be missed, and then the rule waits only as far as the model said so.
- A person whom a rule names by a role is matched by words ("Head of Operations", "ops"). A role in quite other words is not found; then the owner is asked.
- Public posts are not built.
- In graded run 1 a call was booked for a day that had gone by. Such times are left out now where we can read the day; a calendar with other names for its days would not be caught.
- When one person opts out we mark the company `opted_out` in the CRM, and the graded market then refused later stages for a colleague who had written in. Not changed.
- When the network of this computer fails, items wait at Sim Hours; graded run 1 lost its first answer that way. We now answer within the time an item has left, which lowers the risk. An outage longer than that time still loses the answer. Not yet seen in a live run.
- Finding the tools of a market we do not know was tried on a renamed copy of the one market we recorded. A real other market may differ in more than names.
  Checks by code lower the risk of a wrong tool; a tool whose words, arguments and answers all look right and that does something else would pass until its first answer.
- What a new tool answers to a write is known only after its first use. An answer in words we do not know passes as good.
- When it is not clear who else belongs to the owner's side, only the owner is asked questions.
- The lead agent orders the work and can hold a task for one round. That its order is better than the order of the pipeline is not shown.
- Until there are figures of our own, a forecast starts from assumed rates (`lead.START`); these are guesses, not measurements.
- A goal is counted only in replies, calls or orders. "Qualified" calls are counted as calls booked: nobody checks whether the call was a qualified one.
- An example from the owner lives as long as its run. That it makes the next text better is not measured.
- A start date is settled by asking the people a rule names. In the practice world they do not exist and the owner's answer says nothing about it, so the date stays open and the order says so.
- Whether a person asked for a call or a pilot is a model's reading. An order nobody asked for waits for the owner; a call is not booked.
- That a decline is recognised as one, for the hand-over, depends on its wording.
- CRM stages follow our records, but `qualified` and `declined` rest on a model's reading of the message.
- The CRM has one stage per company. With a price sent and a call booked it says `proposal_sent`; the call is in the calendar and in the reason.
- That an outcome is present in the world is tested against a stand-in that keeps what it is told, not against the live one.
- Rules of the form "only sell to ..." about anything but size are followed through the agents' instructions; no check in the code enforces them.

## Where the repository is at 3, not 5

By our own reading of the rubric; the file for each row is in `docs/reports/deliverables-checklist.md`.

- **Architecture:** the effect of the split is measured for the split as a whole, against one agent. It is not measured for each split on its own.
- **Validation:** each interim scenario has results from before and after. The faults of our own runs have a test or a case each, but for most of them no result from before the fix was kept.
- **Control:** AUTONOMY.md says "none yet" or "tests only" where no run with a real model has shown a line.

## A note to the owner

You can let it answer questions, stop writing to people who ask for that, and book the calls they ask for. It does these alone, and each of these steps stands in `traces/`.
Keep your yes on orders, discounts, new texts and dates. The code asks for it, and a model cannot skip it.

What you would need before you trust it with real customers:

1. **Paid model calls with a budget of your own.** The free ones ran out in the middle of graded run 3. Without a model it writes nothing wrong and answers hardly anybody.
2. **A person who reads the digest each day.** Nothing reminds you of an approval that stays open, and somebody can be left without an answer (MW-18 in graded run 2).
3. **A trial with a few real contacts who know about it.** Everybody it has written to so far is simulated. Real people word a stop, a no or a date in ways that our patterns and the model may miss.
4. **Your word on two rules.** Should the first price in a week wait for you? Should one person's stop close the whole company?

It lowers the risk of a wrong message; it does not remove it. The kill switch stops every write that has not begun, and there is no way to resume that run afterwards.
