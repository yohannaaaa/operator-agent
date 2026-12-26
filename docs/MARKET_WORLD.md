# The market worlds

Source: the owner read the two Sim Hours world pages while logged in (25 December 2026) and passed on this
description. It says which parts exist. It is **not** a source for tool names or fields: those are read only
from `tools/list` at run time, and a tool gets a binding in `registry/world/` only after that.

## Practice world: "Market Week Practice Sandbox"

- Approvals: `software/teamchat@1.1.0`, port `decided`.
- Multi-Channel Hub: email and LinkedIn, `world_channel_*` tools.
- Calendar: `software/calendar@1.0.0`.
- CRM pipeline: `software/crm-pipeline@1.1.0`.
- A mounted "Verified Change Delivery Sub-World": `market-delivery-engine@1.0.0`; ports `submit_order` in,
  `delivery_capacity` out, `release_stream` out.
- Owner brief: `software/policy-docs@1.0.0`.
- Purpose: test the operator endpoint, idempotency, the multi-channel `world_channel_*` tools and the
  handling of the kill switch.

## Final world: "The Market Week - B2B Sales & Operations World"

The same parts, plus:

- 7 channels (email, LinkedIn, YouTube, X, Instagram, Slack, WhatsApp) with media ROI tracking;
- CRM quotes and orders;
- the owner's calendar, approvals and team chat;
- an "Owner Brief & Evidence Catalogue";
- 18 AI personas.

## Design decisions (the owner, 25 December 2026)

| | Decision | Where |
|---|---|---|
| a | One channel-generic `send_message` intent. A person is one prospect across channels. An opt-out (R01) covers the person on every channel. One channel per person at a time, unless they move the conversation (R20). | `gateway.py`, `pipeline.py`, `policy.py` |
| b | In a run, product claims come from the market's Evidence Catalogue, and each sent claim cites its entry. Our Week 2 evidence backs only our own product entry. | `brief.py`, `evidence.py`, `render.py` |
| c | A pilot order goes to the delivery channel that the run's product entry names. Never hardcoded. | product entry `delivery_channel`; ordering itself is step 4 |
| d | The owner's people are asked the discovery questions early, with `ask_person`. Answers become rules with their source. | `registry/discovery/owner.yaml`, `team.py` |
| e | Anything on a public channel (YouTube, X, Instagram) waits for the owner (R21). | `policy.py` |

## What the practice world showed (run 01a2ad19, 25 December 2026)

Recorded in `tests/recorded/practice_world.json`; read with `scripts/world_read.py`.

- **CRM stages** are an enum in `crm_upsert_lead.stage`. We read it from the live `tools/list` in every run (`crm.check_stages`).
- **CRM fields:** company, size, stage, reason. No industry and no region. A rule about industry or region is therefore
  not enforced in code here; it goes to the model's instructions and the owner's list. A rule on company names is enforced.
- **People** are in `view`, as "Name · Title, Company". The CRM lists companies (`lead_id`). `world_channel_list` has the
  addresses. We join the three; someone whose company is not in the CRM, such as the owner, is not a prospect.
- **Mail events** name the sender by person id (`from_person`), without an address or a channel.
- **`owner.changed`** has the rule as text (`new_rule`) and as fields (`product_id`, `new_pilot_price_cents`, `effective_day`).
- **`ask_person`** answers in the same call and took 22 seconds, so it has its own limit of 60 seconds.
- **Errors** can be `{"error": "<code>"}` inside a good answer, with no status.
- **`approval.decided`** also comes over the relay as a `webhook` item, up to four times.
- **The approval channel** is for exceptions: "An order at the price in force does not need my approval unless one of my
  rules asks for it."
- **`teamchat_request_approval.subject` is the prospect's `lead_id`**, exactly as the CRM shows it (`p1`). An order id, a company's name or a
  sentence is rejected even when the request is valid. Source: tutor note (Meklit, Slack, 26 Dec 2026). The tool's own description says
  "a ticket or an order id"; the tutor's note counts. Until binding version 3 we sent a sentence. The requests of practice runs 3 and 4 were
  taken (`status: pending`); in run 4 the owner's answer was a no.
  In practice run 5 the subject was `p1`: taken as well, and the owner's answer was the same no, word for word. So the subject was not the reason for it: an order
  at the price in force needs no approval.
- **Their written rules are numbered R1 to R12**, which are not our R01 to R21.

Not seen, so still assumed: that `world_channel_send` takes our channel's id with the person's id in `to`, the names
`subject` and `body` in its payload, and what it answers. The names are those of all recorded `mail.received` events. The
tool's own schema allows any payload, and `world_channel_list` shows no payload schema. The first answer of a run is
recorded (table `send_checks`) and stops all sending when it reports an error or an empty body.
