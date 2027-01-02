## Context

In store mode the drain encodes pages in turns. A stamp for each page says which bytes its rows were cut from. A page with no stamp, an owed stamp or a stamp of other bytes is withheld from the search by meaning, and ranks by its words alone. An import can leave thousands of pages in that state. The encoding takes nearly all its time in the model, and the time follows the number of tokens.

A chat's opening is a small part of its tokens when the chat is long, and it often says what the chat is about. No number is given for the gain: it is measured by the outcome check, before anybody is told a time.

This change needs the order that puts new saves first (`_put_saves_first`), which lands together with this one. That order reads the newest end of the audit trail in every turn, and it knows a bulk command by the number of its pages that wait.

## Decisions

### D1. The opening is one passage: the title and the first words

The opening of a page is one row of the passage table: the page's title and the first 64 tokens of its own text, cut at a word. A passage of the full pass also begins with the title, so a search shows an opening as it shows any passage.

- **Where the own text starts.** On an imported Source at the text in its fence, also where that text holds a line that reads `## Extracted text`. Else at the text under `## Extracted text`, where the page has it. Else at the captured text under `## Capture`, after its fence line. On a page with neither heading it starts with the body. Headings before the first words are left out. From the first word on the text is the page's own, character for character, so that a search finds its excerpt in the page. A blank line stands between the title and the text, as in every passage.
- **Mail and notes.** Their text begins with lines that the import's reader wrote: the sender, the receivers, the dates, the tags, the link. These lines would fill the opening, so they are left out, by the names that the product ships for them, also where a mail was saved as a file. A vault that renames a field of its notes keeps that line in the opening. The subject stays where the title does not hold it: a mail that was saved as a file can have its file's name as its title.
- **A saved file without extracted text.** Its caption is its opening, where the page has one under `## Description`. Without a caption the page holds only the file's name, hash and size, and gets no opening. So a folder of photos does not delay the chats.
- **No opening.** A page whose own text fits in the opening is encoded in full at its place in the order of openings. A long recording with a transcript gets an opening too, because that needs no cut of the whole page.
- **Afterwards.** The full pass deletes the page's rows before it writes its own, as it does today. The one vector is made again, which is a small part of the work for a page.

A test on invented chats compared openings with and without the title and at several lengths, and chose this one. It ranked short chats by these vectors alone, without the word search, and held no mail and no notes. So it shows an order between the lengths and not how much a person gains. The outcome check (task 4.1) measures that.

Alternatives:

- **The first passages of the full cut, whose vectors the full pass reuses.** Rejected: each passage is encoded with text past the opening, so the openings of an import take longer, to save a small part of the full pass. It also needs the cut of the whole page, which for a timed transcript needs the encoder.
- **Only another order of the pages, the newest first.** Rejected: most chats of a large import would still wait for hours.

### D2. An opening has a record of its own, and the page has no stamp

The sidecar gets one small table, `store_page_openings`, with the page's path and the basis that a stamp of the page would have (`_basis`). It is made with the first opening. The stamp table does not change, and a page with an opening gets no stamp. So each reader of the stamps sees what it sees today, a page that was never encoded: the retries and their order, the count of failures, the parking of a page that is too large, the health of the coverage and the inventory of captured files.

**When an opening is written.** In one transaction, after the same check of admission as a full pass, and only if the page has, inside that transaction, no stamp, no rows and no record of the same basis. The page must also not be the new path of a move whose old path was encoded, because those vectors are reused. An opening of earlier bytes gives way to one of the present bytes. So an opening never removes a vector of a full pass, and a second drain that comes late writes nothing.

**When it ends.** A trigger on the passage rows deletes the record with each insert or delete of a row of that page. The transaction that writes an opening writes the record last. The transaction of a full pass deletes and writes rows first, so the record has ended when the stamp is written. The trigger is in the file, so it also works under an older release. No record can then describe rows that another writer put there.

**When it is served.** While its basis is that of the page in the store. After an edit the search withholds it, as it withholds the rows of an edited page. While the backlog is large, the next openings include the edited page, and a page that was moved before it was encoded. So an agent can file or tag the waiting chats of an import at once. A chat that was already encoded in full gets no opening after an edit, because that would take its vectors away. The search withholds them until its next full pass, and until then it is found by its words alone, as today after any bulk edit.

**When the full pass fails.** The pass writes its owed or parked stamp as today and leaves the rows, so the record stays and the opening is still served for the same bytes.

Alternative: an owed stamp with a negative count of attempts. Rejected: the same number would mean "opening", "failed" and "next to try", and seven readers would have to tell them apart.

### D3. The order of work

1. New saves in full, a few in each turn, as today.
2. Openings of waiting pages.
3. Full passes.

Openings are made only while more pages that were never encoded wait than one turn takes. It does not matter why they wait: an import, a first pass or a restore. A single saved note is encoded in full at once.

While openings wait, three rules keep the full passes from taking the turn:

- The places for new saves go to new saves only. A page of a command that left a backlog does not fill an empty one. The trail knows a command only by its name, and the next single note can carry the same one. So a page saved since the last turn keeps its place, while no more such pages exist than places.
- A turn starts one full pass, and only if the full passes took less than a fifth of the encoding time since the openings began to wait. So they go on also under a stream of imports. The share is checked before a pass starts, so one long recording can take more than its share once.
- A note can be saved while a turn makes its openings. The full pass of that turn then gives way to it, but only once, so saves that never stop do not hold up the full passes.

A page that failed has a stamp, so it gets no opening while it rests from its attempts. An opening that it got before stays served.

The full passes follow the audit trail from the cursor, as today, and the cursor moves only with them. The openings look further ahead. Each turn reads a bounded number of audit rows from a place that the process remembers, and skips each page that has a stamp, or a record of its present bytes. The place is never before the cursor. A restart, a census or another sidecar sets it back to the cursor, and a turn that could not encode leaves it where it was. In a census the place is a path.

### D4. What the search does with an opening

`withheld` keeps its meaning: the pages that are not encoded in full. Next to it the search gets the withheld pages that have an opening for their present basis. Three places use that set, in Python and in Rust alike:

- **The passages by meaning.** The row of an opening is a candidate like other rows, under the same rules of access.
- **The joined rank.** A page with an opening takes the better of its rank by meaning and the rank that its words lend to a waiting page today. So its opening never lowers its own rank. Another page with an opening can rank above it. The guard that decides whether a page is visible by its words joins the same ranks.
- **The number of waiting pages.** A page with an opening counts while `unready` calls it waiting, also when its opening is what brought it in. A page whose full pass failed for good no longer counts, as today, and its opening stays served.

The search by statements still treats the page as withheld, because an opening has no statements. Its empty answer then still says that it is no proof.

Two readers take the loaded passages without `withheld` today: the ranking of a recall, and the audit that looks for contradictions. The recall ranks an opening like any passage, and after an edit until the page is encoded again, as it does with the passages of an edited page. The audit leaves out pages with a record before it counts its coverage, because an opening does not show what a page says.

The proof after a restore of a forgotten page (`_restored_derivatives_exact`) looks at the page's rows, and takes an opening for a row of the page. It also compares the page's statement rows, which an opening does not have. So a page with statements passes only after its full pass, and a page without them passes with its opening, before all of its text is back. Nothing is lost by that: the page goes on waiting for its full pass.

Alternative: the Rust search leaves each search to Python while a page has an opening. Rejected: today it serves beside a few hundred waiting pages and beside pages that failed, and would lose both.

### D5. What a person can find, and when

| When | What is found |
|---|---|
| As soon as the import has saved its pages | every page, by a word in its title or text |
| After the openings | most pages, also by the subject that they open with, in other words than their own |
| After the full pass | every passage, also a fact late in a chat that began with something else |

A chat that opens with another subject is found by that one alone until the full pass. The search says how many pages are still being indexed and that they may be missing from the results, in whole or in part. The last words are new: a page can now be listed by its opening while the fact that was asked for stands later in it. During the first pass over a vault the search says instead that it is still starting up and may miss related pages, as today. A recall says nothing of waiting pages, as today. No time is named to a person before it was measured on a Cloud server with a real export.

## Risks

- A chat that opens with a greeting or a pasted file has an opening that says little. It is found by its words, and by meaning after the full pass, as today.
- The openings delay the full passes by their own time, which is a small part of the whole. D3 keeps a share of the time for the full passes.
- Another page can rank lower than today because an opening now ranks above it, also a page that itself waits. That is the purpose, and the outcome check looks at searches for older notes during an import.
- While openings are written, each publication changes the rows that a search has loaded. The openings are published in groups as full pages are, and the outcome check measures the time of a search meanwhile.

## Rollout

Live with the release, with no switch. Undo: an older release knows nothing of the record. Its search and its drain see pages that were never encoded, and encode them in full. The trigger removes each record as it does so. Two of its readers look at the rows alone, and so they see openings until the full pass has met each page: a recall ranks them, also after an edit, and the audit for contradictions compares them, so it can report two chats that only open alike.

Outcome check on a test server, with an invented export of 1,000 chats, short and long: the time until the first search answers, until the questions in other words find their chats, and until the full pass ends; the time of a search while openings are written; the rank of older notes before, during and after; and the time until a note that is saved meanwhile is found.
