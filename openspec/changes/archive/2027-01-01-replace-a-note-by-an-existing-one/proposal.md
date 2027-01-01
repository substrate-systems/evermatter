# Proposal

## Why

`supersede_note` always writes a new note. When the newer answer already has its own note, an assistant has two poor choices: a third note that repeats the newer one, or three separate field edits. A failure between those edits leaves half a replacement. Until one of the two is done, recall serves both answers as current.

## What Changes

- `supersede_note` takes an optional `by`: the note that already holds the newer answer, by path, reference or short id. A title is refused, with the reference to send. A call with `by` carries no title and no content, and writes no new note.
- The older note gets the status `superseded` and points to the newer one. The newer note lists the older one under `supersedes`. The text of both stays as it is.
- One note can now replace several. Its `supersedes` becomes a list when the second one arrives, and the `evolution` view shows each of them with its own reason.
- The call is refused, with nothing written, unless the note in `by` is a current note that the caller can read and write. An original and a profile are refused on either side.
- A repeat of a call that landed succeeds and writes nothing. Every other replacement of a replaced note is refused, as today.

## Capabilities

### Modified Capabilities

- `semantic-write-contract`: how a note is replaced by one that already exists.
- `supersession-atomicity`: the repeat of such a call succeeds.
- `thinking-evolution`: a timeline holds every note that one note replaced.
- `busy-write-intake`: a call whose `by` names no note on arrival is refused before it queues.

## Impact

- `replace` writes both notes. `evolution` follows every entry of `supersedes`.
- `commands` and `reserved_paths` hold the leaf of `supersede_note`, its checks before queueing and the path role of `by`. `public_tools` holds its wire and description.
- `writer_lease` refuses a title in `by` and puts the note's memory reference in place of a path or a short id when the call arrives, for every surface. The queue and a kept save hold that reference.
- The supersession reference says when to use `by`. The merge skill replaces one of two equal notes by the other, and keeps its archive steps for a pair that cannot replace one another.
- One optional parameter more on the tool surface. A call without `by` behaves as before, except that the tool refuses a missing title or content, and the schema no longer does.
- No stored note changes on upgrade. The release before this one reads the status, both links and a list under `supersedes`, so its recall and page reads are right. Its `evolution` view is not: from the newer note it follows only the first entry of the list, and it shows the newest recorded reason for every older note.
