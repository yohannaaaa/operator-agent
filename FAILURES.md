# What broke, and what changed

Newest first. The reports in `docs/reports/` have the details.

| Seen in | What broke | Cause | Now |
|---|---|---|---|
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
| Practice run 3 | An order carried a start date that the owner wants checked with colleagues | Only the message was careful about the date, not the order | The date is a commitment: asked first, else the order says "to be confirmed"; not yet seen in a live run |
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
| Practice run 2 | No product of the market was loaded | The loader refused a product without "for whom" | Fixed in part B; not yet seen in a live run |
| Practice run 2 | Our own products stayed on offer | They were paused only when a market product was loaded | Fixed in part B; not yet seen in a live run |
| Practice run 2 | A prospect was handed over and got no answer | The agent could do one or the other | Fixed in part B; not yet seen in a live run |
| Practice run 2 | An event was answered before the CRM was written | The report ran after the event was marked done | The CRM comes first; if it fails, the event is not handled |
| Practice run 2 | The owner got a post for every loading matter | Each matter was one post | One digest per tick; prospect matters go separately |
| Practice run 2 | Two of the owner's rules were read as against floor rules they agree with | A model's word was taken for it | Fixed in part B; not yet seen in a live run |
| Practice runs 1 and 2 | Nothing was sent to anyone | No bindings in run 1; no product in run 2 | Practice run 3 sent a first message and placed an order |
