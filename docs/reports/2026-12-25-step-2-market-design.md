# Step 2, second part: design for the market worlds (25 December 2026)

Decisions and their source: `docs/MARKET_WORLD.md`. No Sim Hours run was started.

## Done

- **Channels (R20, new).** One `send_message` intent for every channel. A person listed twice (same address, or same
  name and company) is one prospect. Policy and gateway both keep the conversation on one channel until the person
  moves it. An opt-out ends every channel, and one from an unknown address counts for everyone of that name.
- **Claims (R06, version 2).** In a run a claim needs its quote and a catalogue entry near it, and the message shows the
  entry. A claim the text calls withdrawn or unproven is not loaded. Our own evidence, prices and claims are not
  carried into a product that the run describes.
- **Orders.** The delivery channel comes from the run's text. When it is not named, it stays `not_named`.
- **Owner's people.** Five questions go to each of them once, before the first event is worked on. Answers become `L..`
  rules with `person:<id>` as the source. They can add a rule or make one stricter, never loosen one or change the offer.
- **Public channels (R21, new).** Any message on YouTube, X or Instagram waits for the owner.
- **Bindings during a run.** Bindings written while a run is open are used after a server restart.

## Tested

- 142 tests passed, including an upgrade of a step 2 database.
- 16 new safety lines were broken one at a time. 14 were caught at once; the other 2 after a test was added for each.
- All of this ran against a made-up market with scripted model answers.

## Open

- The prompts have not run on a real model (`scripts/try_models.py`).
- No bindings to a real world: the tool names are only visible in a run.
- A rule from the brief or a colleague that is not about a phrase or a known action is followed through the agents'
  instructions only. That lowers the risk of a breach; it does not prevent one. Each is put on the owner's list.
- If replies on a channel do not arrive as events, reading that channel's inbox has to be added.
- Nothing writes public posts or uses the media ROI numbers. No post can be published, because there is no intent for it.
- Step 4: pilot orders (R08), follow-ups, booked calls, `owner.changed`.
