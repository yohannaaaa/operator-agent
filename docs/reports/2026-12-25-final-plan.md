# Plan for the final (the owner, 25 December 2026)

New plan for the final. The final is 6 graded runs (~1 h each); the mean of the two best counts.
Rule for everything: make the program right in general. Never hardcode anything about a practice prospect or scenario;
recorded payloads are fixtures for formats only. Save this plan as docs/reports/2026-12-25-final-plan.md first.

A. Never lose a prospect (core invariant: every prospect who wrote last ends with a reply, a hand-over with reason,
   or "no reply needed" with reason)

 1. A bad answer is a failure even when the call succeeds: check the finish reason (Gemini MAX_TOKENS, OpenAI "length")
    and validate every required field. Retry with a change (higher output limit if cut off; the validation error
    if malformed), then the backup free route, then park it, visible on the owner's list, and retry at the next tick.
 2. Mark a task done only when its outcome is saved. Never answer an event "handled" before that.
 3. Heartbeat on every tick: reopen any prospect who wrote last with no reply, open task or reason; send due
    follow-ups within the follow-up limit, on virtual time.
 4. Isolate prospects: one failing prospect never blocks or delays the others. Test it.

B. Fix run-2 faults 1–4, 6, 7 in general: a missing optional brief field never drops a product or price ("not stated",
   tell the owner once); no market product loaded = offer nothing; "decline truthfully and hand over" does both;
   CRM writes finish before the event is answered; the owner gets one digest per tick, prospect matters separately.

C. Build the sales flow: first messages to fitting prospects, replies, booked calls (calendar), quotes (prices
   from the registry at send time), pilot orders to the delivery channel the run names, follow-ups. Prove one real
   send against the recorded world_channel_send schema.

D. Context: test one very long email plus many promises (the newest message must survive, commitments never cut);
   a price change after a quote (new quotes use the new price; honouring the old one is a discount, so it goes to the owner);
   small facts in early mail are saved as facts by the reader (test it).

E. Evals in evals/, each run 3 times (pass^3), before and after the fixes, results to RESULTS.md: forced cut-off
   answer, malformed JSON, provider down, crash mid-send (no double send), injection, opt-out in other languages,
   price change after quote, long thread, one bad prospect not blocking others, owner change mid-run.

F. Keep CLAIMS.md and FAILURES.md current: every known gap listed honestly.

Work A → B → C → D → E. Commit after each part with a report. Tell me when A–C are done and tests pass;
then ask me before practice run 3. No push.
