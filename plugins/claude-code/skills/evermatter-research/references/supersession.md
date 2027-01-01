# Supersession

Use supersession when a new page should replace an old page as the current answer. The active
engagement policy supplies the authority for that replacement; supersession is a restructure.

## Correct, supersede or archive

Read the affected claims and their evidence before you choose the writer.

- **Correct in place** when the page's subject and retrieval question still fit. Fix a slip that changes
  no claim, such as a misspelt name, with `edit_note`, or add a corrective unit with `add_observation`
  ([writing](writing.md#correcting-existing-knowledge)). Guarded edits keep the earlier text:
  `read_page(page="<page>", part="history")` shows it. Never write a replacement page only to keep
  old wording.
- **Supersede one claim** when a single claim is stale and the page still fits (see below).
- **Supersede the page** when another page should become the current answer.
- **Archive** when the page is no longer relevant and nothing replaces it: the topic was dropped or
  the project pivoted.

Of two notes that say the same, keep one and replace the other by it. First add to the kept note what
only the other holds: `supersede_note` moves no text, so that would drop out of the current answer.
If the other has `sensitivity` classes that the kept note lacks, add them to the kept note before its text moves.
When the call says that this pair cannot replace one another, as for two entity pages or a kept note
that is a draft, point the links at the kept page, link the other to it, and
[archive the other](#archive-a-page). After any other refusal, do what it says and repeat the call.

Refutation and contradiction do not imply supersession, and they do not lower a claim's rank. A
hypothesis or finding that a test refuted keeps its verdict (`assess_observation`), and what was found
instead stands beside it. A plain fact that the person corrects is replaced, also when it was never true
([one claim](#supersede-one-claim)).

## A standing choice

A decision, rule or plan that the person replaces is superseded: write the new one with
`add_observation` and `replaces` on the earlier unit's page ([one claim](#supersede-one-claim)),
so recall serves the new one and shows what it replaced.

A save that records a standing choice (a decision or rule that holds until replaced) returns
`possible_supersedes`: the earlier choices still in force on the same subject, each with its
ref, line and page. A committed reply, a `preview` and a queued receipt carry it alike, so save
the choice and read the list from its reply. When the new choice replaces a listed one, supersede
that one on its own page; the note you saved keeps its copy. Name a candidate to the person when
you are unsure that it is replaced or its page is not writable. A reply whose warning says the
subject was not checked, or only partly, means you search the subject before you decide.

## Supersede a page

Call `supersede_note(note="<old page>", title="<new title>", content="<body>", why="<why>", sources=["<source>"])`.
Pass `preview=true` first to see the draft without writing either page. One call writes the new
page, marks the old one superseded and links the two. The old page stays in place, unchanged in its
body, and links to it still resolve. Readers follow the chain to the new answer. A superseded page
takes no further edit: change the current page instead.

- Every entry in `sources` must resolve to a governed Source or Evidence page, even when the old page
  cited something unresolved. Capture the original first, or pass an honest empty list. Never
  promote a derivative into the missing original.
- Sources and Evidence cannot be superseded. Correct a Source through its correction route
  ([mutation results](mutation-results.md#files)).
- Never delete a page that a newer page replaces. The old page keeps the causal history and keeps
  citations from other pages working.

### By a page that exists

When the note with the newer answer exists already, name it in `by` and send no title or content:
`supersede_note(note="<old page>", by="<newer page>", why="<why>")`. Both texts stay as they are.
Give `by` a path, a memory reference or a short id: a title is refused.
Repeat the call for each further old page that the same note replaces. The newer note must be
current; when it was itself replaced, the refusal names the note to send.

If you swapped the two, undo it with `edit_note(action="set_fields")`, one field per call, and then
send the right call:

1. On the page that was marked by mistake, set `superseded_by` to `[]`, then `status` to what it was.
2. On the other page, set `supersedes` to what it was, or to `[]`. If that was its only link, add
   `unlinked_reason`.

## Supersede one claim

A stale claim inside a page, an entity page included, supersedes at unit level without a new page.

1. Read the unit ids with `read_page(page="<page>", part="units")`.
2. Call `add_observation(note="<page>", category="<category>", text="<replacement>", replaces="<unit id>", why="<why>")`.
   For a claim that is still plain list text, pass its exact text in `replaces`.
3. Expect one new unit that supersedes the old one. The old unit's text stays, and recall, search
   and the graph follow the link.

The new line replaces the whole item, so it repeats what stays true of it.

When the person says that a saved line is wrong and what holds now, their words are the confirmation.
With `saving_without_asking` at `silent`, replace it at once and say so in one line; at `advisory`, offer it
in one line; at `off`, do it when asked. Ask first:

- when you conclude it yourself, from a source or a comparison. A new decision of the person that plainly
  replaces a saved one is their word, not your conclusion;
- when what they say fits more than one saved line;
- when they report what another person says and do not say that they agree.

Replace nothing when they doubt ("I am not sure that is still right") or suppose ("what if it opened at
ten"); a doubt is saved as a doubt. When they say only that a line no longer holds, record that with
`assess_observation`. A correction of what you said in this chat changes your answer, and a saved line only
when one says the same.

Name only a line that says what the person is talking about. They can report on something that no
line holds, such as "your suggestion worked" when nobody saved the suggestion. Then save the report
in their words with no `replaces`, or ask what they mean. Never attach the report to the nearest
older line: that records something they did not say.

Two actions on the same claim keep its text. `action="assess_observation"` records a `verdict`, with
an optional `check_by` date and evidence `links`. `action="link_observation"` adds typed `links`;
it never removes one.

## Downstream pages

After a supersession, the pages that cited the old answer may need attention. List them with
`inspect_memory(operation="connections.inbound_links", arguments={"target": "<old page>"})`.
Propose updates to the ones whose claims depend on the old answer, and let the user decide whether
to supersede them too. Never cascade a supersession on your own.

## Archive a page

1. Move the page into an `_archive` folder beside it with `files.move` ([tools](tools.md)).
2. Set its status to archived with `edit_note(note="<page>", action="set_fields", fields={"status": "archived"}, why="<why>")`.

An archived page carries no `superseded_by`. Search and audit checks such as orphan detection
skip the `_archive` folder. Recall can still name an archived hub or entity, ranked lower. `read_page` still
opens the page.
