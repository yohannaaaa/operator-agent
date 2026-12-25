# Final, part B: the faults of practice run 2, fixed in general (25 December 2026)

| Run 2 fault | Now |
|---|---|
| 1. A product without "for whom" was dropped | What a text leaves out becomes "not stated"; the product and its prices load. The owner hears once what is missing. A price needs no unit. Its currency is taken from the text (sign, code or word, or the one currency in use); a currency only the model names is not used |
| 2. Our own products stayed on offer | Only what the market's texts name is on offer. Nothing loaded means nothing offered: no first messages, no follow-ups, and the agent is told so. Prices of other products cannot be rendered |
| 3. A hand-over left the person without an answer | A new choice, `send_and_hand_to_owner`, does both. If the agent hands over in silence, it is asked once more for a truthful answer |
| 4. The event was answered before the CRM was written | Done in part A |
| 6. A post for every loading matter | One digest per tick. A prospect matter is its own post, at once, with the person's name and the reason |
| 7. Rules that agree with a floor rule were read as against it | The reader is asked again with the floor rule's text beside the sentence. Only a clash seen twice counts. The floor itself holds in code either way |

## Tested

282 of 282 pass. All 12 lines broken on purpose were caught. The recorded-world tests now use answers as incomplete as the real models gave.
One gap was found by an older test: "450 euros" names a currency in words, which the first version missed.

## Open

- The changed instructions (brief reader v9, conversation v2) have not yet been tried with the real models. That comes at the end of part C.
- The digest holds as much as fits in one post. What does not fit comes with the next tick.
