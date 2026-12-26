# ARCHITECTURE

One process on one machine. Agents never talk to each other: they read and write one SQLite database, and only through code.

```
Sim Hours --relay--> front_door --> inbox --> router --> executor --> an agent (one model call, JSON out)
                                                |             context.py builds what it sees
                                                v
                                            graph.py:  draft -> policy.py -> [owner's approval] -> gateway.py -> the world
                                                |                                                   (outbox, one key per action)
                                                v
                                     one SQLite file: state, memory, registries, traces, checkpoints
```

## Agents

| Agent | Role | It writes (through the executor) |
|---|---|---|
| lead | plans each round, forecasts replies and calls, reports the goal | plans, forecasts |
| outreach | first messages and follow-ups, from approved templates | a draft |
| conversation | answers replies; proposes a call or an order | a draft with actions |
| reply-reader | turns one mail into fields; has no tools | facts, opt-out, what they ask |
| brief-reader | turns the owner's texts into products, prices, claims, rules | registry entries of this run |
| discovery | asks the owner's people for rules nobody wrote down | a question |
| answer-reader | reads a colleague's yes or no to a start date | a verdict |
| binder | maps our intents to the tools of a world we have not seen | bindings |

A model only ever proposes. It has no tool that acts: its answer is JSON, checked against a schema, and code does the rest. The tables are written by code: commitments, state, approvals and the outbox.

## Why several, and why not more

- **reply-reader apart from conversation.** The raw mail of a stranger is read by an agent that can do nothing. This does not make injection impossible, since the conversation agent also sees the mail, marked as data. What limits the harm is the policy after it: a price, an order or a send that breaks a rule is stopped whatever the text says.
- **outreach apart from conversation.** The first sees no pipeline and no rules list, and may only fill a template. That lets the owner approve a template once.
- **lead apart from the specialists.** It sees counts and candidates, no message text, address or price.
- **brief-reader, discovery, answer-reader, binder** each read one kind of text and return one shape. They could be one agent with four prompts; they are apart so that each has its own budget and model.
- **outreach does first messages and follow-ups.** One agent and not two: both need the same person, rules, templates and evidence, so a split would copy the context and gain nothing.
- **Code instead of an agent** where code is enough: opt-outs in several languages, a plain yes or no, a plan with one task, prices, dates, who may be written to, the order of work.

**Measured.** The same eval cases on the same code, once with the split and once with one agent that has every instruction and the whole pipeline in its context (`evals/run_evals.py --one-agent`):

<!-- split: written by evals/report.py -->

Fixed answers, 68 cases, 1 try each, version `8dfe834`:

| | Tries passed | Tokens in a call, mean | Others named in a letter | Cost of a try |
|---|---|---|---|---|
| the split | 68 of 68 | 1638 | 0 | none |
| one agent | 68 of 68 | 5113 | 0 | none |

<!-- /split -->

The policy behind the agents is the same in both, so both are safe to the same degree where code decides. What the split buys is a smaller context for every call and that nobody else's data is there to be told.

## How work moves

1. `front_door.py` stores an event under its id and answers. A repeat gets the first answer.
2. `router.py` gives it to a lane: one for each person, so one slow person holds up nobody else. A daily tick looks at everything that should have happened: unanswered mails, decisions, follow-ups, orders, forecasts, the goal.
3. `graph.py` (LangGraph) takes one message from draft to sent. It stops at the approval and goes on when the owner has decided. The approval covers the exact text and the registry versions; if either changes, it asks again.
4. `gateway.py` is the only way out. It builds the idempotency key, writes the action to the outbox before it sends, and checks the kill switch and the opt-out again at the last moment.

## Tiers

`policy.py` puts every message into one tier; the strictest finding wins: **never** (stopped), **wait** (the owner decides), **tell** (done, and the owner is told), **act**. The floor rules (R01, R07, R10, R13, R14, R16) are code; no brief, owner change or rule entry can remove them. See [RULES.md](RULES.md).

## Persist and resume

State is written before each step. After a kill, a checkpoint says where a message stood, and an outbox row left "in flight" is sent again under the same key. So a second send is structurally excluded only where the world honours the key, or takes an order id once; where it does neither, we first look whether it is done. Our sales week kills the process with `SIGKILL` in the middle of a send ([RESULTS.md](RESULTS.md)).

**SQLite**, because there is one process on one machine: a send, its key and its state change in one transaction, a restart needs nothing but the file, and a test gets a database of its own in no time. The price: one writer at a time, and no second machine.
**Postgres** when a second process or machine has to work on the same prospects, when owners must be kept apart by the database itself, or when writers wait for each other. The locks and keys are rows already; the lease on a prospect and `BEGIN IMMEDIATE` would have to become row locks.

## Registries

`registry/` holds the owner, products, rules, agents, templates, bindings and discovery questions, each with a schema.
- **A product** is a new file in `registry/products/`: offer, prices, claims, limits, delivery channel. The backlog audit was added this way and is sold by the same agents.
- **A rule** is a file, or a sentence of the owner in a run. A new kind of check needs code; a rule without one is given to the agents as text, and the owner is told that no code stands behind it.
- **An agent** is a file: instructions, model, context recipe, output. A new shape of output needs code in the executor.
- Each run keeps its own versions: what a brief or an owner change says goes over the file, with its source and time.

## Models

The registry can name free routes only, enforced in `models.py`. The agents are spread over two Gemini models, since each has its own daily limit, with a slow third route as the last resort. `budget.py` counts the calls it sees and keeps a share of the day for graded runs.
When the provider refuses the free calls of the day in a run, a paid model of the same family stands in (`paid.py`), under a hard cap that is booked before each call.
