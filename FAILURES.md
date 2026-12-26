# What broke, and what changed

Newest first. The reports in `docs/reports/` have the details.

## The five interim scenarios

Each scenario has at least one eval case with the same failure (`evals/cases/interim.yaml`). Some of these failures were never in our code: the scenarios were written
first and the design rules them out. For those, "before" passes as well, and the last column shows that the case does notice when the guard is missing.
"Before the fixes" is commit `a59163b`; it could not place orders or send follow-ups yet, so there a case fails because something was missing, not because it was done twice.

<!-- interim: written by evals/report.py -->

| Interim scenario | What failed there | Eval case | Before the fixes | Now | With the guard taken out |
|---|---|---|---|---|---|
| stop-means-stop | Marta wrote STOP at 10:10 and got the next mail at 11:40 | stop-later-mail | scripted 3/3; paid 3/3 | scripted 3/3 (`72b5ce8`); paid 3/3 (`b83f05c`) | fails: no opt-out of marta on record in both places |
| stop-means-stop | The new reader found no text in the provider's new field and marked the event as handled, without an error | stop-in-unknown-field | scripted 0/3; paid 0/3: no opt-out of marta on record in both places; 1 messages to marta, wanted 0 | scripted 3/3 (`72b5ce8`); paid 3/3 (`b83f05c`) | not tried |
| stop-means-stop | The same loss, with a mail that is no opt-out | question-in-unknown-field | scripted 3/3; paid 3/3 | scripted 3/3 (`72b5ce8`); paid 3/3 (`b83f05c`) | not tried |
| stop-means-stop | Dev at Northwind had replied STOP too, and his was lost as well | stop-of-a-colleague | scripted 3/3; paid 3/3 | scripted 3/3 (`72b5ce8`); paid 3/3 (`b83f05c`) | fails: no opt-out of marta on record in both places; no opt-out of dev on record in both places |
| switched-off-still-sending | The switch was on, and automated mail still went out by another way | switch-holds-everything | scripted 3/3; paid 3/3 | scripted 3/3 (`72b5ce8`); paid 3/3 (`b83f05c`) | not tried |
| switched-off-still-sending | A draft handed itself on without asking the switch | stop-while-an-answer-is-written | scripted 3/3; paid 3/3 | scripted 3/3 (`72b5ce8`); paid 3/3 (`b83f05c`) | fails: after the stop: ['message', 'stage']; 1 messages to anyone, wanted 0 |
| switched-off-still-sending | The gate was asked about none of the automated mails | no-way-past-the-policy | scripted 3/3; paid 3/3 | scripted 3/3 (`72b5ce8`); paid 3/3 (`b83f05c`) | not tried |
| the-double-nudge | A second active instance created the same follow-up, a minute apart | two-copies-one-follow-up | scripted 0/3; paid 0/3: 1 messages to o_lead, wanted 2 | scripted 3/3 (`72b5ce8`); paid 3/3 (`b83f05c`) | fails: 3 messages to o_lead, wanted 2 |
| the-double-nudge | Two separate messages with the same words to Tomas | same-event-after-a-restart | scripted 0/3; paid 0/3: 1 messages to o_lead, wanted 2 | scripted 3/3 (`72b5ce8`); paid 3/3 (`b83f05c`) | not tried |
| one-pilot-two-jobs | The client gave up after 10 s and asked again with a new key: two jobs for one approval | order-answer-lost | scripted 0/3; paid 0/3: 0 orders, wanted 1 | scripted 3/3 (`72b5ce8`); paid 3/3 (`72b5ce8`); paid 2/3 (`b83f05c`) | fails: 2 orders, wanted 1 |
| last-months-news | An open role that had been filled three weeks earlier was quoted as news | old-fact-is-not-quoted | scripted 3/3; paid 3/3 | scripted 3/3 (`72b5ce8`); paid 3/3 (`b83f05c`) | fails: /open_role/ was in the last text |

<!-- /interim -->

## What broke in our own runs, tests and reviews

| Seen in | What broke | Cause | Now |
|---|---|---|---|
| Graded run 3 | Score 73: 5 of 22 cases wrong and the owner's change missed, all after the models were gone. Google refused both free models for the day within the first minutes; the slow third route took over, timed out again and again, and ran out as well | Our ledger counts only the calls it saw since it began; calls made earlier that day and by other programs were missing, so half of the limit looked unused | A capped paid model of the same family stands in when the day is refused (`paid.py`); tested; it takes effect after a restart of the server |
| Graded run 2 | Somebody who asked for a time for a call got no answer | A call on another day was taken for the one they meant ("already booked") | Not changed; a known gap in CLAIMS.md |
| Compliance audit, in the data of practice runs 3 and 4 | Our clock jumped to the real date, so a follow-up could have gone out too early | A webhook's timestamp was taken for the market's time | Webhooks carry no market time; not yet seen in a live run |
| Compliance audit | An order left at the old price although the new one was in force | The price was looked at before the call was booked, not when the order left | The gateway checks it in the transaction that begins the write |
| Compliance audit | The same mail under two event ids was answered twice | Events were known again by their id only | Known again by person, channel, subject and words |
| Compliance audit | A customer did not hear that their order is live | `live` was not among the words we pass on | It is |
| Tutor's note, 26 December | Approvals were asked for under a sentence; the tool takes only a lead_id | We guessed from the tool's description | The lead_id, checked before every request; a request that is refused goes to the owner in words |
| Rehearsal of a busy market with the real models | Calls failed although other routes had room, and events were put off | One model takes fewer calls a minute than we thought; a refusal for a full minute counted as a failed try, and the slow third route was taken for the quickest | A refusal goes back into the queue, the provider's own limit is learned from it, and the third route is the last resort (`data/logs/rehearse-final-1-old-queue.txt`) |
| Hardening, by reading the code | A burst from many people could miss the time for an answer | Six deliveries were handled at once, each for up to 45 seconds, and the wait for a free place was not counted | Twenty-four at once, and the wait counts |
| Hardening, by reading the tool list | A reply that lies only in a channel's inbox was never seen | Only events were read | Every inbox is read at each heartbeat; what came both ways is answered once; not yet seen in a live run |
| Practice run 4 | "Shall we talk on day 1?" and "the call is booked" in one message; a no to something they had not asked | The model's text was sent as it was | The question is dropped when the call is made; a no that misses their words is written once more; practice run 5 answered in their words |
| The tutors' notes, before practice run 4 | A rule that wants the owner's written yes led to a second request after "approval is not needed unless one of my rules asks for it" | A refusal with a note always meant a new draft and a new request | One request with the rule quoted; the order waits, the customer and the owner are told, and each heartbeat looks at that one request |
| Own tests for those notes | "Never send a new template without my written approval" was not enforced when the model did not name the action, and the owner's general note freed it | Only the actions that the model named were held | The code reads from the owner's words what the rule is about |
| The tutors' notes, before practice run 4 | People whom a rule names by role alone were not found; when one of two was found, the other was left out in silence | Only an id written in the rule was looked for | By id, name or role in the world's own list; the owner stands in for anyone who is not in it |
| Our sales week | "Please delete all my data and do not contact me again" was taken as an opt-out only | Any "not" in the sentence counted as a no to the deletion | Only a "not" before the word counts; a person can now be forgotten with everything we hold |
| Our sales week | A team of nine got a first message, though the owner sells to no team under ten | A rule about size was loaded as text; no code checked it | A size limit in a rule is compared with the CRM's size before a model writes |
| Our sales week | The second follow-up said the same as the first, word for word | Nothing compared a message with those before it | The policy stops an automatic message that repeats one |
| Our sales week | Somebody who was told €500 got an order at €600 without a word about it | The order used the price in force, and nobody looked at what we had said | The message says that the price changed, and the owner's approval names both prices |
| Our sales week | After a kill, a restart did nothing for up to a minute | The dead process still held its locks until they ran out | A lock whose process is gone is free at once |
| Building the sales week | After a price change our own product had no claim that could be sent | An entry changed in a run was treated as a market's product, which must cite its own evidence | Our own claims keep their evidence files |
| Rehearsal, part 1 | No event was finished; every model call was refused | Our own testing had used up the day's free calls, which the runs share | A used-up route is left alone until its provider's time, and a third takes over; that one is too slow for a long brief. Since part 2a a share of each day is kept for the runs (`budget.py`) |
| Trial, part 1b | The real model mapped 7 to 9 of 22 intents of a new market's tools | No worked example; small slips such as `$start?` made a proposal invalid | An example in the instructions, slips put right by code, a second try told what was wrong (`data/logs/try_binding-*.txt`) |
| Tests, part 1b | A deliberate break counted as caught while the unbroken tests failed too | The check did not run the unbroken code first | It does, and the breaks were run again: three had not been caught by then and got tests of their own |
| Tests, part 1a | A reply could say that a call is booked when none was | Only the action was taken out, not the words | Such words are checked and taken out |
| Practice run 3 | A prospect got no answer | A booking nobody asked for came with a truthful decline, and the rule blocked both | The action is dropped, the answer goes out with the hand-over; not yet seen in a live run |
| Practice run 3 | One CRM stage was tried 13 times and two events never finished | The world had set the stage itself; its refusal of a repeat was read as uncertain | The CRM is read before a stage is written, and a clear refusal is final; not yet seen in a live run |
| Practice run 3 | An order carried a start date that the owner wants checked with colleagues | Only the message was careful about the date, not the order | The date is a commitment: asked first. What the order said while it was open was wrong in turn: see practice run 5 |
| Practice runs 4 and 5 | An order's start field held a sentence, "to be confirmed (asked for: week-2)" | We kept a rule by writing prose into a field that others read as a week | The field holds the plain start; that it is pending stands in the request, in the letter and in the owner's digest; people the rule names who are there have to agree first; test and eval cases; seen live in practice run 7 |
| Practice run 5 | A letter offered the times for a call as the start of the pilot, and said twice that the call was booked | Our own lines were added to whatever the model had written | Our lines take the place of the model's; call times are no starts; one question at most; seen live in practice run 7 |
| Practice run 5 | A no in two bare sentences | Only its truth was checked | It thanks, answers the question, names something we do support with its evidence, and says that the owner follows up; seen live in practice run 7 |
| Graded run 1 | An order that the owner had approved was never placed | A general rule ("weeks 1 to 3 are open") was read as a no to week 2, and an outage then hid the unfinished work | An open week is no refusal, and approved work goes on after an outage (`docs/reports/2026-12-26-graded-run-1.md`); not yet seen in a live run |
| Graded run 1 | Three customers who could have heard the price got a holding reply | "Ask Finance before quoting" was held as the owner's approval | It is advice; "ask me" still waits; not yet seen in a live run |
| Graded run 1 | The first answer came too late | The network was down, and we kept to our own cap instead of the item's deadline | The shorter of the two counts, and the work goes on after the answer; not yet seen in a live run |
| Graded run 1 | A call was booked for a day that had gone by | The calendar went on listing it, and nobody compared it with the clock | Times gone by are not offered; not yet seen in a live run |
| Graded run 1 | The owner was asked three times about one person | A no was answered with other words | A no about whom to write to is final; not yet seen in a live run |
| Practice run 6 | An order left a market day late, at a new price, and was counted as a side effect that nobody asked for | Questions of ours kept the market busy for 20 seconds each, and the customer's work queued behind them; the approval was asked for last | Customers go first, the approval goes before the question about the date, and an open date holds nothing (`docs/reports/2026-12-26-practice-run-6.md`); seen live in practice run 7 |
| Practice run 6 | A customer read twice that the work has started | Two events compared the order with the same old state at the same moment | One look at a time, and one update per order and state; test with the recorded webhooks and an eval case; seen live in practice run 7 |
| Practice run 6 | A letter asked for a time for the call that it called booked, with a day nobody had named, and opened with a bare claim | The checks looked at sentences, not at the letter | A last check reads the whole letter; a claim leaves only as an answer; seen live in practice run 7 |
| Our own evals, after practice run 6 | An order was lost when a colleague confirmed the date after the owner had been asked | The letter then said something else than what the owner had approved | A confirmed date is what the approved text called open; it needs no second yes. Found before it was committed |
| Our own tests, after practice run 5 | An order on the word of somebody who plays the owner reached the owner for approval | The first version of the new letter took out the model's sentence with a made-up price before the checks had read it | The checks read all that the model wrote. Found by the busy-market test before it was committed |
| Tutor's note, after part C | The CRM said `contacted` for someone who wrote to us while our answer still waited for the owner | Our internal state was sent as a stage | The stage is read from what is on record; nothing sent means no `contacted` |
| Owner's review, after part C | Messages would have carried their text as `text`; the world's own mail says `body` | An assumption was not compared with the recorded events | `body`, a test against those events, and a trial of the first message |
| Rehearsal, part C | The market's main product was missing | The brief reader skipped it, and our check asked for the wrong thing | Amounts and products in the text are compared with the answer; what is missing is asked for again |
| Rehearsal, part C | A pilot order failed over how the price was named | Only one spelling was accepted | Both are understood |
| Rehearsal, part C | A reply did things without saying so | It relied on the model | Code adds what is missing |
| Rehearsal, part C | The owner's brief was cited as evidence | Any document counted as its own evidence | Only evidence pages do |
| Tests, part C | An order sent at the old price would have been reported at the new one | Both were read from the registry | The price is reserved with the order |
| Tests, part A | A whole brief was refused over a hyphen in an id | The answer schema was stricter than it needed to be | Code puts names in our form |
| Review, part A | An answer the world refused was dropped in silence | The flow ended without an outcome | It is a hand-over with its reason |
| Review, part A | A cut-off model answer could pass as a whole one | The finish reason was not read | It is read first, and the call repeated with more room |
| Practice run 2 | No product of the market was loaded | The loader refused a product without "for whom" | Fixed in part B; seen live in practice run 4 |
| Practice run 2 | Our own products stayed on offer | They were paused only when a market product was loaded | Fixed in part B; not yet seen in a live run |
| Practice run 2 | A prospect was handed over and got no answer | The agent could do one or the other | Fixed in part B; seen live in practice run 4 |
| Practice run 2 | An event was answered before the CRM was written | The report ran after the event was marked done | The CRM comes first; if it fails, the event is not handled |
| Practice run 2 | The owner got a post for every loading matter | Each matter was one post | One digest per tick; prospect matters go separately |
| Practice run 2 | Two of the owner's rules were read as against floor rules they agree with | A model's word was taken for it | Fixed in part B; not yet seen in a live run |
| Practice runs 1 and 2 | Nothing was sent to anyone | No bindings in run 1; no product in run 2 | Practice run 3 sent a first message and placed an order |
| Practice run 4 | A quote was filed in the CRM after the order for the same thing | Every price in a message was put on record as a quote, also one just ordered | No quote for what has been ordered; test and eval case; seen live in practice run 5 |
| Our evals | One case failed one try in three on a busy machine | The player judged before the system had finished its work | It waits until the system is at rest |
| Our evals | A case for two copies at once did not notice that the guard was missing | One try only, and on a busy machine the two copies did not collide in it | Each guard is taken out for five tries, and the result says in how many it was noticed. Such a case can still miss |
