# What broke, and what changed

Newest first. The reports in `docs/reports/` have the details.

| Seen in | What broke | Cause | Now |
|---|---|---|---|
| Practice run 3 | A prospect got no answer | A booking nobody asked for came with a truthful decline, and the rule blocked both | Open |
| Practice run 3 | One CRM stage was tried 13 times and two events never finished | The world had set the stage itself; its refusal of a repeat was read as uncertain | Open |
| Practice run 3 | An order carried a start date that the owner wants checked with colleagues | Only the message was careful about the date, not the order | Open |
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
| Practice runs 1 and 2 | Nothing was sent to anyone | No bindings in run 1; no product in run 2 | Open until a third run shows it |
