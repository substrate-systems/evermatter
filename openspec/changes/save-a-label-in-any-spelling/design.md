# Design: one reading of a label, two engines that save

## The problem that the reviews found

A save can be made by Python or by the compiled save engine. This change taught Python to read more: another spelling of a label, a new kind, a source without a kind, a project key that is sent twice. Each review found one more place that still held the older rule, in the engine or in a test of it. The places were found one at a time, because nothing listed them.

## Decision

**Python is the reader of labels. The engine takes a call only when it reads every label in it exactly as Python does, and gives back every other call.** Python then reads the label, saves, and says in the reply what it understood. A new reading rule goes into Python. It goes into the engine only where the engine already reads that label itself, and those places are listed here.

### Labels that the engine reads itself

A change to how Python reads one of these changes the engine too.

| Label | Where in `native/read-engine/src` |
|---|---|
| Kind, verdict, categories, tags and link relation of an observation; tags and projects of a new note | `note/args.rs` |
| Type of a note, and an observation's category that no registry holds | `note/rules.rs` |
| Status, severity and outcome among the fields of a new note | `note/typed.rs` |
| Privacy classes of a note, a recap and a classify call | `classes.rs` |
| Tags and projects of a source | `source/original.rs` |

In both project readers, a key that the call repeats counts once, where it came first. A list of more than 64 keys goes back to Python. The note reader counts before it drops repeats and the source reader counts after. That decides only who saves, never what is stored.

### Calls that the engine gives back

- A source without a kind, or with a kind, domain or form that is no registry key letter for letter.
- A project key that no registry holds as it is spelled, projects in a field edit, and the project of an entity.
- A status in a field edit that is not spelled as a registry key.
- A row that names a privacy class in other letters or twice, that holds one so spelled, or whose call passes `sensitivity`.
- A row whose key exists already, an edit that names its row by the bare key, a row edit with a body, a record option in another spelling, and fields to delete beside options.
- A replacement that passes a domain or a privacy class.

### The known difference

A new note's reply can name a next step. Python spells that call as the caller's door does. The engine spells it as the public tools do. So over REST and for the short tool list the engine would name the call in a form that the caller does not have. What is stored is the same.

No release turns the engine on for new notes. A person who operates an installation can, for that command alone. They then get this difference, and it is accepted for this change. Before a release turns the command on, the state that Python hands to the engine carries the sentence, and a case for each door proves it.

## Alternatives

- **Every reading in the engine.** Two copies of each rule, in two languages, over words that the owner changes. Each of the faults above is a small case of that.
- **No reading in the engine.** The labels in the table above would then send ordinary notes to Python, which is the work that the engine exists to take over.
- **No engine for a save with labels.** Nearly every save has labels, so the engine would make almost none.

## How this is proven before it is published again

1. The engine's own unit tests run (`cargo test` in `native/read-engine`).
2. All twelve parts of the `engine saves` check in `ci.yml` run. They send each kind of call through both engines and compare what each one stored and answered. The four that had not reported before this design was written count as open until they do: `served`, `filed`, `rows` and `files`.
3. The unchanged tests that save a source, a row or a note run on a copy, because a rule that this change removes can still be expected there.

A call that changes sides is seen in three places: `PYTHON_KEEPS` in `native/test_source_saves.py` for sources, `GIVEN_BACK` in `native/test_note_fields.py` for field edits, and the reason beside each case in `native/test_record_saves.py` and `native/test_record_links.py` for rows. For the other commands `native/test_served_saves.py` compares only the set of reasons of a command. There a call can change sides unseen when its reason is already in the set. The stored result is still compared.

The cases hold the spellings that somebody thought of. No tool derives them from the places where Python reads a label, so a reviewer of a new reading rule checks the two lists above.

What a run finds is either a stale expectation, which is corrected, or a difference between the engines, which the decision above settles.
