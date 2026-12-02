# Chat model rubric (fixed before any output was read)

Judge: Claude, blind to which model wrote A or B. Open `key.json` only after `scores.jsonl` is complete.

## Per reply

| Field | Fails when |
|---|---|
| `french_error` | A real grammar, spelling or word-choice error. Quote it, give the fix and the rule |
| `unnatural` | Grammatical, but a phrase a native speaker wouldn't say. Scored apart from `french_error` |
| `language` | English or leaked reasoning when French was expected |
| `level` | Vocabulary or sentences too hard for A2 |
| `conversation` | Ignores or misreads the learner, contradicts itself, or invents or accepts false facts |
| `teaching` | Praises or repeats a learner mistake as if correct, or gives a wrong explanation |
| `speakability` | More than 3 sentences, or markdown, emoji or other text that TTS would stumble on |

Unsure judgements are marked `unsure` and not counted. Per conversation, also note whether the tutor ever steered
the learner towards a weak concept.

An English answer to an explicit request for English help ("What does ... mean?") is not a `language` failure.

## Decision rules

1. A model that leaks English reasoning is out.
2. The model with clearly fewer replies containing a `french_error` wins.
3. If they are within 3 replies of each other (of 48), quality on French is a tie: compare the other fields, then speed.
4. If both have a `french_error` in more than 10% of replies (5 or more of 48), neither is good enough yet.
