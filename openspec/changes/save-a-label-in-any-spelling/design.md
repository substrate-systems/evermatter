# Design: one reading of a label, two engines that save

## The problem that the reviews found

A save can be made by Python or by the compiled save engine. This change taught Python to read more: another spelling of a label, a new kind, a source without a kind, a project key that is sent twice. Each review found one more place that still held the older rule, in the engine or in a test of it. The places were found one at a time, because nobody had run every test that could hold the older rule.

## Decision

**Python is the reader of labels. The engine takes a call only when it reads every label in it exactly as Python does, and gives back every other call.** Python then reads the label, saves, and says in the reply what it understood.

A new reading rule goes into Python. The engine changes only when Python's answer changes for a word that the engine takes already. This change had two such cases:

- A project key that one call repeats counts once, where it came first. The engine now does the same.
- A status in a field edit, and a privacy class of a row, that is not spelled as the registry has it, and a class that a row names twice. Python stores the registry's spelling, once. The engine now gives these back.

This text lists no other label, because such a list goes out of date. The tests hold what is known. Many native suites state case by case whether the engine made the save or why it gave the call back. `native/test_served_saves.py` states only the reasons that a command may have. So a call can change sides there unseen, while its stored result is still compared. A new reading rule therefore brings its own engine case. The save audit (`save_audit*.py`) is a third reader: it works out from the request what the engine should have stored, and a command whose save it faults is turned off. Where it holds a rule of its own, it follows the new one in the same change, with a case in its tests. This change adds cases for a note type and a project key in another spelling, which nothing held before.

## The known difference

A new note's reply can name a next step. Python spells that call as the caller's door does. The engine spells it as the public tools do. So over REST and for the short tool list the engine would name the call in a form that the caller does not have, also when the stored reply answers a retry. The note itself is the same.

No release turns the engine on for new notes. A person who operates an installation can, for that command alone. They then get this difference, and it is accepted for this change. The change that turns the command on in a release has to hand the engine that sentence and prove it with a case for each door.

## Alternatives

- **Every reading in the engine.** Two copies of each rule, in two languages, over words that the owner changes. Each of the faults above is a small case of that.
- **No reading in the engine.** Ordinary notes whose labels differ only in capitals would then go to Python, which is the work that the engine exists to take over.
- **No engine for a save with labels.** Nearly every save has labels, so the engine would make almost none.

## How this is proven

Steps 1 and 3 run before a push. CI runs step 2 on the pushed commit, because its twelve parts then run side by side. Nothing is approved or merged before all twelve pass on exactly that commit.

1. The engine's lint step and its own unit tests (`bash native/lint.sh`, then `cargo test` in `native/read-engine`). CI starts no engine suite before both pass.
2. The suites of all twelve parts of the `engine saves` check in `ci.yml`. They send each kind of call through both engines and compare what each one stored and answered. The engine is built from the commit under test, and `EVERMATTER_READ_ENGINE_BINARY` names it. Without it many suites skip, and a skipped suite counts as not run.
3. The tests of the save audit (`tests/test_save_audit*.py` and `tests/test_save_check*.py`), and the unchanged tests that save a source, a row or a note, because a rule that this change removes can still be expected there.

What a run finds is either a stale expectation, which is corrected, or a difference between the engines, which the decision above settles.
