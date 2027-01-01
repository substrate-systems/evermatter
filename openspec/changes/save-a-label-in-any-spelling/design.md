# Design: one reading of a label, two engines that save

## The problem that the reviews found

A save can be made by Python or by the compiled save engine. This change taught Python to read more: another spelling of a label, a new kind, a source without a kind, a project key that is sent twice. Each review found one more place that still held the older rule, in the engine or in a test of it. The places were found one at a time, because nothing listed them.

## Decision

**Python reads labels. The engine reads none.** The engine takes a save only when each label in it is already a key that the vault's registries hold, letter for letter. Any other call goes back to Python, which reads the label, saves, and says in the reply what it understood. So a new rule for reading a label never needs a second copy in the engine.

What the engine still decides by itself, and has to decide as Python does:

| Input | Python | Engine |
|---|---|---|
| A project key that the call repeats, in a list | counts once, where it came first | the same |
| More than 64 project keys | counts them after repeats are dropped | counts them before, and gives a longer call back |
| A source without a kind, or with a kind that means "not chosen" | saves it and asks for the kind | gives it back |
| A kind, domain, form, project, privacy class of a row or status in another spelling, or a new one | reads it as `proposal.md` says | gives it back |
| A privacy class that a row names twice | stores it once | gives it back |
| The next step that a new note's reply names | spells the call as the door of the caller does | spells it as the public tools do |

The last row is a known difference for a call over REST and for the short tool list. No release lets the engine make a new note. The state that Python hands to the engine must carry that sentence before one does.

## Alternatives

- **The same reading in the engine.** Two copies of each rule, in two languages, over words that the owner changes. Each of the faults above is a small case of that.
- **No engine for a save with labels.** Every save has labels, so the engine would make none.

## How this is proven before it is published again

1. The write conformance cases run each kind of call through both engines and compare what each one stored. A call that only Python takes is listed with the reason (`PYTHON_KEEPS`), so a call that changes sides fails the test until the list says so. The cases now hold a source without a kind, one with an unchosen kind, a status and a privacy class in capitals, and a class that is named twice.
2. The tests of this change run, and so do the unchanged tests that save a source, a row, or a note with a project: a rule that this change removes can still be expected there. Both happen on a copy, before the branch is pushed.
3. The engine's own unit tests run before the push as well.

Nothing else is added to this change. What a run finds is either a stale expectation, which is corrected, or a difference between the engines, which is settled by the decision above.
