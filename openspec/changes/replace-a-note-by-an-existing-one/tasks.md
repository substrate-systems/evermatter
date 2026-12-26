# Tasks

## 1. Tests first

- [x] 1.1 A replacement by an existing note, on a file vault and on a store vault: both links, both texts unchanged, no new page, one revision on the newer note and one log entry that names the older one (D5).
- [x] 1.2 Refused with both notes' bytes unchanged: a newer note that is replaced, archived, a draft, or live with an entry in `superseded_by`; an older note with a leftover entry; one note on both sides; an original or a profile on either side. Then the undo of a swapped call, and the right call after it (D2).
- [x] 1.3 A second older note turns `supersedes` into a list and a third extends it. The timeline from each older note and from the newer one holds them all, each with its own reason and the note that replaced it, also after an older note moved. A withheld successor is not named. Hand-written links in a loop end (D3).
- [x] 1.4 A repeat succeeds and changes no byte, also after the newer note was replaced. A new note and another `by` are still refused for a replaced note (D5).
- [x] 1.5 The refusal names the end of the chain to the owner, and does not when one page on the chain is withheld from the caller (D6).
- [x] 1.6 Each other field beside `by` is refused, and an empty one counts as not sent. A missing title and content are named together. A preview changes no page, log or history, and refuses what the call refuses. A caller who can read but not write the newer note is refused (D7).
- [x] 1.7 A reserved path, a bad name and a missing page in `by` are refused before queueing. A replay is refused when the newer note was replaced while the call waited (D8).

## 2. Build

- [x] 2.1 `replace`: point an older note at an existing one in one guarded batch, with the list form of `supersedes`.
- [x] 2.2 `evolution`: follow every entry, match each reason to its own older note, and name in each `transition` the note that replaced it. Correct the text of the tool, which tells the reader to compare consecutive versions, and the Studio line that shows the reason.
- [x] 2.3 The wire of `supersede_note`, the checks before queueing and the path role of `by`. Regenerate the tool digests.
- [x] 2.4 The supersession reference says when to use `by` and how to undo a swapped call. For two notes that say the same, the reference and the merge skill say to move over first what only one of them holds, and then to use `by`. Regenerate the plugin copies.
- [x] 2.5 Add the user note under `user-notes/`.

## 3. Proof and closure

- [x] 3.1 A blind trial in Claude Code: with two notes that hold an older and a newer answer, the assistant uses `by` and writes no third note. With two notes that say the same, it first adds to the kept note what only the other holds, then uses `by`. Every replaced note is marked and linked.
- [ ] 3.2 Merge this change only after the repair on `main` that lets a queued save keep the identity of each page that it names (`path`, `old_path` and `by`). Until then a waiting call looks `by` up by name at its replay, and could judge another note that has that name by then.
- [ ] 3.3 Archive this change after the release that holds it.
