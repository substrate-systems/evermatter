# Design

"The older note" is the one in `note`. "The newer note" is the one in `by`.

## D1. A parameter of `supersede_note`

The intent is the same: another page becomes the current answer. An assistant that wants it already opens this tool. An `edit_note` action would name the same act twice.

`edit_note` can reach the same result today with `set_fields`, but that action changes one field per call. Three calls are not atomic: between them, or after a failure, a reader meets half a replacement.

## D2. Both notes are at the end of their chain

The newer note meets the rule for a new successor: a compiled note with a live status. An archived, draft or replaced note is refused.

The status alone does not prove that a note is current. `set_fields` can set a replaced note back to `active` while its `superseded_by` stays. So `superseded_by` must also be empty on the newer note. Then nothing follows it, and no loop of successors can arise.

The same check runs on the older note. Readers follow the first entry of `superseded_by`, so a leftover entry would lead them past the newer note. The refusal says to clear the field first. That costs the assistant one call when the entry was harmless.

An original (Source or Evidence) and a profile are refused on either side.

**Undo of a swapped call.** Three `edit_note` calls with `set_fields` undo it: set `superseded_by` to `[]` on the note that was marked by mistake, set its status back, and put back the former `supersedes` of the other (`[]` when it had none). An empty text would not do, because a later link cannot extend it. When that link was the only one of the note, the third call also needs `unlinked_reason`. The right call is then accepted. The supersession reference gives these steps.

## D3. One note can replace several

`supersedes` holds one link today. It stays so for the first older note, and becomes a list when a second arrives. When the field has a form that cannot be extended safely, the call is refused, as for `superseded_by` today.

`evolution` follows only the first entry today. It will follow every entry: a timeline lists the older notes in the order of the list, each after its own predecessors, each page once, and the newest last. A chain with one predecessor at each step reads as before.

It also takes the newest recorded reason for every older note. With several of them, it will match each one to the log entry that names it. A note may have moved since, and another note may stand at its former path. So the match reads the log from the newest entry back, and each recorded move of a page gives the path that the page had before it. Without a match it shows no reason, never that of another note.

Two neighbours in such a timeline need not have replaced each other: with A and B replaced by C, B follows A. So each replaced version names, in its `transition`, the note that replaced it. A successor that the caller may not see is not named: that version has no `transition`, as today.

## D4. Nothing is carried over

A new note that replaces an older one holds the same material, so it takes the older note's topics and sensitivity classes. An existing note was judged on its own when it was saved. Copying a class or a topic onto it would claim something that nobody said. The call changes no text and no class, so who may read either note stays the same, and the reply says nothing about classes.

Text that an assistant moves into the kept note takes that note's classes. When the other note has a stricter marking, its text would lose it. So the merge skill says to give the kept note those classes before the text moves.

Two notes that say the same take the same call, after one more step: the assistant first adds to the kept note what only the other holds. The merge skill used to archive the second note in four steps, because the tool always wrote a third note. That reason is gone. The order matters, because a replaced note takes no further edit, so the skill and the reference name the step that comes first.

The archive steps stay for a pair that cannot replace one another: two entity pages, or a kept note that is a draft. Every pair of equal pages so has one route that the texts name; copies of a Source or Evidence file keep their own.

For notes, the shorter route costs two things, and both are accepted. A page that links to the replaced note keeps that link, so it is not listed among the pages that link to the kept note. The replaced note still shows in a search, below the kept one, and names the note that replaced it.

## D5. One governed write, and a safe repeat

Both notes and the log change in one batch, each guarded by the bytes that were read. A change by another writer in between refuses the whole call. As after every edit, both notes get a new `updated` date. The other fields and both texts stay as they are.

The history of the newer note keeps one revision with `why`. The log keeps one entry under the newer note, which names the older one and `why`. Two cases differ. A vault without a log, or a caller who may not write it, adds no entry. When the newer note already lists the older one, its history gets no revision, because only its date changes, and the log alone holds `why`. The older note gets no revision of its own, as with a new note today: its link leads to the reason.

The checks run in this order:

1. The fields of the call (D7).
2. Both notes exist, and the caller may read and write them.
3. The repeat: the older note is already superseded and points to the newer one. The call succeeds and writes nothing.
4. The older note is superseded by another note. The call is refused, as today.
5. The state of both notes (D2).

The repeat comes before the state of the newer note, because that note may itself have been replaced after the first call landed.

## D6. A refusal names a successor only to a caller who may see it

When the newer note was itself replaced, the refusal names the current note at the end of its chain, so that the assistant can send that one. It does so only when the caller may be served every page on the chain, by the rule that recall already uses for a replaced lead. Otherwise it says only that the note is not current. The same holds for a leftover link on either note that the caller may not see. When that note's status is live, the caller can still guess that a link is hidden. The other choice, to accept the call, would store a wrong answer.

## D7. What may stand beside `by`

Only `note`, `why`, `preview` and `detail`. Every other field describes a new note, and the refusal names it, so that nothing a caller sends is dropped without a word. Null, blank text, `[]` and `{}` count as not sent, because a client may fill a declared parameter with one. An empty `by` is no `by`. `title` and `content` become optional in the schema. A call without `by` that lacks them is refused by the tool, which names every missing field at once.

A preview runs every check of the call, reports the two changes and writes nothing. It runs as a read, without the writer's lock, so the preview path must hold no write at all.

The call writes the newer note, so the caller must be able to write it as well as read it. A note that the caller may not see is answered as a missing one.

## D8. A call that waits

A call can wait three times: for the lock while it runs, in the queue, and as a refused save that is kept until somebody redeems it. If `by` were looked up by name after the wait, another note could have the name by then. The call would link the wrong note and report success.

So the dispatcher looks `by` up once, when the call arrives, and puts the note's memory reference in its place. The queue, the kept save and the repeat check all hold the reference. A note that moved or got another title is still found. A note that is gone refuses the call. One place serves every surface, because each of them sends its calls through this dispatcher. It stands before the queue, so a call with `by` keeps its turn behind an earlier edit of the same note.

The lookup uses the caller's own access. A name that is missing, ambiguous or withheld stays as it was sent, and gets the refusal that it gets without a lookup on arrival. The title index either matches the store's present revision or refuses to answer, so a store vault that saved another note a moment ago gives no old answer. An index that is still being built gets a second short wait.

When the lookup gives no certain answer on arrival, no later one may take its place. If the name means a note when the call runs, the call is refused, and the refusal gives the reference to send. For the same reason such a call does not wait in the queue: its replay could only fail. This also meets a note whose own save still waits in the queue. The caller sends the replacement again after that save.

A title can also mean one note now and another one soon, because an earlier save in the queue may write a note with that title or rename one. The caller can mean either note, and only it can tell which. So a call that has to queue names its newer note exactly: by path, reference or short id. A title or a file name is refused, and the refusal gives the reference of the note that has the name now. That costs one more call while the store is busy. Reading the waiting saves for the titles that they may give was tried and dropped: each kind of save gives a title in its own way, and a kind that is missed links the wrong note.

Neither refusal keeps the call for a redeem. The call holds no text that could be lost, and a redeem would link the note that the refusal just called uncertain.

Before a call is queued, `by` gets the checks that `note` gets: the reserved-path role, the check of the name, and the check for a missing or append-only page. The checks of a new note's fields do not run. At the replay both notes are judged again, as they then stand. A newer note that was replaced or archived while the call waited refuses it.

An override at a redeem names its note at that moment, so it is looked up then.

Two limits remain. A note without an id of its own, or with an id that a copy shares, is bound by its path. If another note without an id takes exactly that path before the call runs, it is linked. And after a replay or a redeem, the refusal of a note that is gone cannot give its title, because the row holds only the reference. It says "the note in `by`".

## Out of scope

- `notes.supersede` and the `supersede` step of a curation plan still always write a new note.
- `revert` of the newer note to before the call takes out only its own half of the link, as `revert` does with every link. Readers still follow the older note's half. D2 gives the full undo.
- The relation census counts a replacement as backwards when the newer note was created first. It is a count and refuses nothing.
- A replacement by a new note still adds its link after a leftover entry in `superseded_by`.

## Cost

The refusal of a missing title moves from the schema to the tool, so a client that checks the schema first sends one call more. The assistant pays for it. The tool surface grows by one parameter for every client.
