# Step 2, third part: audience rules and template approval (25 December 2026)

Asked for before the first practice run. No Sim Hours run was started.

## Audience rules

A rule about which companies may be written to is now a typed check in `policy.audience`, on industry, region or company
name. It runs before a message is drafted and again before it is sent, for first messages and for answers.

| What the CRM says | Result |
|---|---|
| The rule's own word, also as "Health Care & Life Sciences" | the rule's tier (`never`: not contacted) |
| Another name for it that the model suggested, such as "Hospitals" | waits for the owner |
| Nothing for this person, while it has the field for others | waits for the owner |
| No such field for anyone | not enforced in code; on the owner's list |
| Values, but none that match the rule | on the owner's list, with the CRM's values |

Limits: a rule that says "only sell to ..." is not a typed check yet; it stays in the instructions and on the owner's list.
The model has to recognise the rule as an audience rule; if it does not, the rule is listed as instructions only.

## Template approval

Before this change it did not work as wanted: a yes covered one message and the template stayed new.

- A yes to a message on a new template now also approves the template. The request says so and shows its text.
- The approval is tied to the exact text, slots and promises. Any change needs a new yes.
- Later messages on it still pass every other check (tested with a discount and with another prospect's name).
- While no first template is approved, one first message goes to the owner and the others wait for that answer.
- The approval counts for one run. A new run asks once again.

## Tested

166 tests passed, on a made-up market with scripted model answers. 11 new safety lines were broken one at a time; all
11 were caught.

## Open

- The changed instructions have not been tried on the real models (`scripts/try_models.py`).
- Whether the market's CRM gives an industry is only known from a run.
