## Why

A save could be refused for a label alone. A source sent as `articles` or `research_reports` was filed, yet one sent
as `artcile` was refused with the kind it meant named in the refusal. Note types, statuses, project keys, privacy
labels, kinds of a claim and the options of a record field each had their own rule, and most refused a plural or a
space. The agent then sent the same material twice, or lost it.

## What Changes

- One matcher decides which entry of a word list a caller means, for every field that takes a word.
- Another spelling of a vocabulary word is the same word: case, spaces, hyphens and underscores, and for a word that
  Evermatter ships also a regular plural. The save says nothing. The plural of a word that a person added is read too,
  but the first line of the reply says so, because `custom` and `customs` can be two words.
- In a person's own lists, which are projects and the options of a record field, only case and the kind of separator are
  another spelling. `Ms` and `M`, `<10` and `>10`, or `william` and `williams` are two entries there. So are two words of up to three
  letters that both have a capital, such as `Mb` and `MB`.
- What can only be a slip of a word that Evermatter ships is read as that word, and the first line of the reply says so.
  An entry that a person added is never read from a slip. A slip counts only in a long part of a word: six letters for
  two that are swapped or one typed twice, nine for one too few or too many. A shorter one matches nothing.
- Any other near word of an open list is a new word. The first line names the near one, and for a source kind also the
  call that changes it.
- A kind that names no kind of claim does not stop a line that has its category: the line gets no kind, and the reply
  says so. When the line also has a verdict or a day to check it, or a relation in a vault of files, which only a line
  of a named kind can hold, it is refused at once.
- A new line sent with a word that says that nobody knows yet, such as `untested`, is saved without a verdict. The
  shipped verdict vocabulary lists these words.
- A save that waited in the queue says the same in its receipt.
- **BREAKING** for callers that waited for the near-miss refusal: `SOURCE_KIND_NEAR_MISS` is gone. A save refuses a near
  source kind, or a near project with `PROJECT_KEY_TYPO`, only where an access rule tells the two apart.

## What stays a question

- `recipe` is two letters from `receipt`, and `contact` is one from `contract`. No rule tells a new word from a wrong
  one there, so the caller's word stands.
- An operation, a setting and a fixed option of a tool choose what the call does. They take another spelling, never a
  near word.
- A new project or source kind that is close to a known one still asks when an access rule tells the two apart, by the
  project or by the folder, also when an edit or a curation plan sets the project of a page. Without this a slip would take a private page
  out of its rule. Every folder that a project files is asked about, also that of a note type that the vault added, and
  a rule with a wildcard counts like one that is written out.
- The cost of that question: beside a project or kind under a rule, a new one within two letters is refused, so beside a
  closed `hr` the new keys `it` and `pr` are. The person sends one more word. Every near key was refused before.
- Still open, as before this change: a page written as a raw file and the header of a new collection keep the project
  that they carry, without a question. A subject near one with a closed folder is told and not asked.
- A move of pages to a project that is nearly another one still asks, because one wrong word moves every page.
- A topic near a subject that has a folder of its own still asks for the vocabulary decision.
- A note type, a status or an option of a record field that matches no entry is refused with the list: the type decides
  where the note goes, and the status and the option are facts. A note sent as `finished` must not be kept as `active`.
- A word that states a result and is no verdict, such as `disproved`, is refused with the list. Kept without it, the
  claim would read as open although the person said that it failed.
- A privacy label that names no known class is refused, also a near one, because another class has other readers. A new
  source kind takes the label of every private kind within two letters or digits of it, as far as the old refusal
  reached, so a slip never files private material as open.
- The plural of a privacy label that a person added is refused: `partner` and `partners` can be two labels.
- A rule that files a whole folder of an import still refuses a near word, because one wrong word moves every file.
- An edit of an existing line with any word that is no verdict is refused: the line is already kept.
- A date, a horizon or a verdict that the caller did not send is never filled in.

## Impact

`word_match` is new. `source_taxonomy`, `project_keys`, `note_types`, `sensitivity_classes`, `document_forms`,
`observe_memory`, `records`, `structured_filters`, `memory_settings` and the wire models call it. Stored data does not
change. The closest existing part was the edit-distance check of `project_keys`; it only refused, and only for two lists.
