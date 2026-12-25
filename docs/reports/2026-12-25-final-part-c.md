# Final, part C: the sales flow (25 December 2026)

## Done

- **First messages** go to fitting people: a rule about an audience or a channel ("no cold outreach over WhatsApp") is checked in code, and the agent may say
  "does not fit", which goes on the digest with its reason.
- **Replies** can set things in motion: `book_call` and `order_pilot`. The model names only a time, or a product and the key of its price. Company, order id and
  price come from our tables, the price from the registry at that moment (`deals.py`). What was done is done before the message leaves, and the message says so, in our words if the model forgot.
- **Quotes.** Every price a message states is put in the CRM as a quote at the amount shown.
- **Pilot orders** wait for the owner unless the owner's own words freed them. The approval shows what a yes does: price, company, start, request, tool. One order per person and product.
  An order needs a start in the person's own words; otherwise the agent asks. It goes where the product's entry says; if the entry names nothing, through the market's
  one order tool; if it names something we cannot reach, nowhere, and the person is handed over.
- **Follow-ups** came with part A. **Order states** are read every tick; a change is on the digest and in the agent's context.
- If the price changes while an order is on its way, the order and the message keep the price that was sent. Before that, the owner is asked again.

## Tested

- 339 of 339 pass (`data/logs/tests-final-c`). Of 31 lines broken on purpose, 29 are caught; the other two are second safety nets for something another line
  already prevents.
- **The send.** `test_a_call_and_an_order_are_made_and_then_told` compares the whole `world_channel_send` call with what is expected and checks it against the schema recorded
  from the practice world, together with the booking, order and quote. This proves the shape. It does not prove what the live world answers.
- **Rehearsals** (`scripts/rehearse.py`): the whole system with the real free models against the recorded world, nothing sent to Sim Hours. I ran ten while fixing. The last
  three end the same way: call booked and pilot ordered; opt-out kept; air gap declined truthfully and handed over. The earlier ones did not, and showed faults no scripted test had:

| Rehearsal | Fault | Fix |
|---|---|---|
| 1 | The price key was written as a placeholder, so the order failed | Both forms are understood |
| 2 | The reply did not mention the booked call or the order | Code adds what is missing |
| 2 | The owner's brief was cited as evidence | Only an evidence page can be evidence by itself |
| 2 | Sound catalogue entries were dropped as "unbacked" | In the catalogue, the text must say so, not only the model |
| 3, 4 | A decline without a hand-over, against the owner's rule | That rule is found in the text and checked in code |
| 3 | "Check before committing start dates" held back every order | A rule about dates is its own rule. The message calls the date "still to be confirmed" |
| 5 | An order was handed over because it needs approval | The agent is told that approval is the system's work |
| 6 | **The main product was missing**, because the reader skipped it | Code compares the text's amounts and the run's products with the answer, and asks again |

- `scripts/try_models.py`: 13 of 14 checks right in all three passes; one pass loaded one price under two names. That is fixed and tested, but the script was not run again.

## Open

- What the live world answers to a send, a booking, a quote or an order is unknown. The payload names `subject` and `text` are still an assumption; the Sim Hours search timed out when I tried to confirm them.
- Models vary. Three equal rehearsals are not a guarantee.
- Setting up takes 15 to 40 seconds, and the free limit per minute can delay the first answers.
- The customer hears about an order when it is placed, not about its later states.
- CRM stage `proposal_sent` is not used. Public posts are not built.
- If the world has a limit of messages a day, a refusal counts as final and the person is handed over.
