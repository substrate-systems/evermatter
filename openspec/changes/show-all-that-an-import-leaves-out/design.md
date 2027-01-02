## Context

A limit in an import stops a runaway reply or a runaway file. This change moves the places where a limit cut something that a person asked for. Three of them need a decision that the requirements alone do not explain.

## Decisions

### D1. A very long mail or note stays a page with text

The import reads a file as text up to a fixed size. A longer file is kept as an opaque file, named by its stem, with no text to search. A converted mail or note can pass that size now that its markup is read to the end. So its transcript stays within the size: the title, the headers and the list of attachments stay, the end of the body gives way, and the text ends with the words that say where all of it is. A transcript within the size keeps its bytes, because a repeated import finds its Source by them.

The closest existing option is the part pages that hold a long extraction (`extraction_parts`). They hang on a stored original of their own, and the text is a derived copy of it. A chat or a mail has no original but the export that holds all of them, and a repeated import compares its one page. Part pages for it would need an identity across two exports and a rule for a chat that grew, so they are later work. Until then the limit is this: a text above 4 MiB keeps its start. Its page says at the end that the export holds all of it. It does not point to the single item that the page names as its path, which is cut too. The list of left-out files does not count it, because the page itself was filed.

### D2. A wide file fills several collections with one key

- **Parts of one file.** The import jobs say which collections belong together. Two collections are siblings when their jobs took the same rows, by the same key, from one same file, and each took columns of its own. Agreement of rows and columns is no evidence, because two people can keep lists from one app. A job's record stays for good. It names the collection by its id and the file by its hash, and it keeps the mapping as it was at the start. So a moved file, a new title, an edit of the saved import and a later refresh from another export change nothing: the first file that both read decides. Every earlier release wrote these records in the same shape.
- **A file kept twice.** Somebody who asks for a collection of their own can keep the same file a second time. A collection that repeats half or more of another's columns begins a second set. A smaller overlap is a column that an agent named for both. A collection that goes with two sets belongs to the newest of its time, because the draft of a further collection goes on from that one. To leave it out of both would be worse: the later parts of a whole copy, made after a narrow one, would keep old values, and their columns would be kept a third time.
- **A newer export.** One collection leads: the listed one whose rows agree best. The preview names its refresh and then those of its siblings. They come from the jobs, so neither the number of parts nor the time of the search cuts them, and no row of them is compared. One that was compared is listed also when the list is full. Another list with such rows is named as a list of its own. When it is a wide file too, all its parts are named and listed.
- **The cost of the jobs.** Jobs stay for good, so the search must not read them all. Two indexes find the jobs of a collection and the jobs that read a file, without their rows. The search looks at a collection's 1,000 oldest and 1,000 newest jobs, because parts begin with one file and are refreshed together. It reads at most 20,000 jobs of the files that these name. Of the files that two collections share it looks into the first four, and in each at the first job that took rows. A collection that is a part beyond these bounds is taken for a list of its own, which the reply counts and, among the first few, names, and it is not refreshed unasked. The file is the one that the job named: for an export that was imported by its members, the export. The indexes come without a new schema version, as the one of held rows does, so an earlier release opens the store.
- **Two bounds on the search for the lead.** A preview compares the rows of the 12 collections that hold the most ids. It reads the first rows and searches for half a second. Both keep one reply short. A sibling that they leave out is known from the jobs. Any other collection that they leave out can hold the file's new columns. Then `next` offers no extension, says why, and names the call in the list for a person who knows better. Collections beyond the 12 do not hold back the draft of a new collection, but an unfinished search does.
- **New columns.** A column that a sibling maps is not new. The extension that a preview offers, and the revise that it drafts, leave it out and name the collection that keeps it. When neither the lead nor a sibling has room, the preview offers one more collection with the same key, not a revise that adds nothing. A column of mixed types fits no field. It is named with the reason, and no call is offered for it.
- **The further collections.** The draft of a further collection leaves out what the newest set of this file keeps, and what its siblings keep. An import that has started counts before its first row is written.
- **The daily limit.** Further collections count against the limit of 10 automatic creations in 24 hours. The draft of each says how many collections are missing when the limit refuses one, and that the person's yes or the next day goes on.
- **Rows keyed by ids.** A file with an id or a date as the name of each column has no end of columns. A draft lists the first 200 of each kind with the count, and gives the call that reads the paths of the sampled rows. When the columns would fill more than 8 collections, the draft offers no further one. It says what such a file mostly is and how to import it, and how to go on if the columns are real.

### D3. Runaway titles, captions and status rows

A chat that is cut says how many messages it has. A repeated import knows a chat by its text, so without the number a chat that went on behind the cut would count as the one already kept.

A whole title or a caption above 65,536 characters is cut, and ends with the words that say where all of it is.

Many clients refuse a very large reply. The agent then never sees `next_offset`, and the rows after the large one are lost to it. So a row above 64 KiB has its long texts and lists cut, and the page names the fields.

## Rollout

No stored format changes, and no data is rewritten. An installation that goes back to an earlier release keeps its rows, and they can be read, searched and saved as before.

There are these exceptions:

- **A large saved import.** An earlier release refuses a saved import of more than 64 fields, or of more than 16 KiB, such as one of 60 columns with long questions as headers. It names the saved import in the refusal. It refuses a preview of a file into that collection, a start with a saved import of it and a revise of it, and a preview without a collection of a file whose ids it holds.
- **A job that has not ended.** A running import of more than 64 fields ends as failed in its next batch, and a paused one when it is resumed. The rows that it wrote stay.
- **A derived collection.** A rebuild of a derived collection with such a mapping stops with `DERIVED_REBUILD_MISMATCH`.
- **A repeated import.** An earlier release that imports a mailbox or a notebook again files each long mail or note again, as another Source that is cut short. It files a chat longer than the import reads again as a file without text.

Other files and collections are not touched. The way back to an import in such a collection is the newer release.
