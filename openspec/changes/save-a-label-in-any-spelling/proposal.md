## Why

A save could be refused for a label alone. A source sent as `articles` or `research_reports` was filed, yet one sent
as `artcile` was refused with the kind it meant named in the refusal. Note types, statuses, project keys, privacy
labels, kinds of a claim and the options of a record field each had their own rule, and most refused a plural or a
space. The agent then sent the same material twice, or lost it.

## What Changes

- One matcher decides which entry of a word list a caller means, for every field that takes a word.
- Another spelling of a vocabulary word is the same word: case, spaces, hyphens, underscores and a regular plural. The
  save says nothing.
- In a person's own lists, which are projects and the options of a record field, only case and the kind of separator are
  another spelling. `Ms` and `M`, `<10` and `>10`, or `william` and `williams` are two entries there.
- What can only be a slip of a word that Evermatter ships is read as that word, and the first line of the reply says so.
  An entry that a person added is never read from a slip.
- Any other near word of an open list is a new word. The first line names the near one, and for a source kind also the
  call that changes it.
- A word that no list entry explains does not stop a line that has its category or a new note that has its type: the
  line gets no kind, the note gets the first status of its type, and the reply says so. A new line sent with a word that
  is no verdict, such as `untested`, is saved as open.
- A save that waited in the queue says the same in its receipt.
- **BREAKING** for callers that waited for the near-miss refusal: `SOURCE_KIND_NEAR_MISS` and the near-miss
  refusal of a source kind are gone, and a save no longer answers `PROJECT_KEY_TYPO`.

## What stays a question

- `recipe` is two letters from `receipt`, and `contact` is one from `contract`. No rule tells a new word from a wrong
  one there, so the caller's word stands.
- An operation, a setting and a fixed option of a tool choose what the call does. They take another spelling, never a
  near word.
- A move of pages to a project that is nearly another one still asks, because one wrong word moves every page.
- A topic near a subject that has a folder of its own still asks for the vocabulary decision.
- A note type or an option of a record field that matches no entry is refused with the list: the type decides where
  the note goes, and the option is the fact that the row states.
- A privacy label that names no known class is refused, also a near one, because another class has other readers. A new
  source kind near one that carries a privacy label takes that label, so a slip never files private material as open.
- A rule that files a whole folder of an import still refuses a near word, because one wrong word moves every file.
- An edit of an existing line with a word that is no verdict is refused: the line is already kept.
- A date, a horizon or a verdict that the caller did not send is never filled in.

## Impact

`word_match` is new. `source_taxonomy`, `project_keys`, `note_types`, `sensitivity_classes`, `document_forms`,
`observe_memory`, `records`, `structured_filters`, `memory_settings` and the wire models call it. Stored data does not
change. The closest existing part was the edit-distance check of `project_keys`; it only refused, and only for two lists.
