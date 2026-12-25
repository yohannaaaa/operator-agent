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
| d | The owner's people are asked the discovery questions early, over team chat. Answers become rules with their source. | `registry/discovery/owner.yaml`, `team.py` |
| e | Anything on a public channel (YouTube, X, Instagram) waits for the owner (R21). | `policy.py` |
