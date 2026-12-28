# Design

## Context

`_FileCheck` in `evermatter_capture_nudge.py` keeps a list of reports. Each is a set of words that can be paths, with the time from which a file counts. `_list` tries each word as a path, and each bare name in each folder that the same report gives. `_digest` reads the bytes, `due` picks what to name, and `text` writes at most three folders and eight names. Files of the main reply wait for a cooldown (`main_named`) and are named at most twice.

The transcript rows of the main conversation's own calls pass through `_read`. It parses only those that carry a proof mark.

## Decisions

### D1. An own call becomes one more report

For each `Bash`, `Write` and `Edit` call of the main conversation whose input holds a document extension (D2), the check notes the paths that the call names, each with the time of the call, under a new key, `own`. It gets them from the words of the call:

- its words are those of the command or of `file_path`, split at spaces, quotes, `=` and shell marks. `~` and `$HOME` are expanded, and a relative folder is taken from the working directory of the row;
- each word that ends in a document extension also gives its bare name;
- its time is the time of the call.

Each bare name is tried in every folder of the call, and each relative path in every folder that is a word of its own there, also when the working directory holds a file of that name. So `E=/srv/notes/study; cat > $E/RESULT.md` gives the folder `/srv/notes/study` and the name `RESULT.md`, and the two together give the file. In the same way `cd /srv/study && cat > notes/RESULT.md` gives `/srv/study/notes/RESULT.md`. No shell is parsed. A plain variable that the command sets itself is put in, and `$PWD` and `$(pwd)` stand for the folder of the call. So `B=/srv; cat > $B/study/RESULT.md` is found. Names and folders per call have a limit. The first and the last ones count, because a command names its result there and what a page links between them. When one call writes many documents by a short name, the middle ones are lost.

An `own` file counts only when it is a document, lies outside the temporary folder, a git working tree and a hidden folder, and was **created after the first own call that named it began**. When the creation time is unknown, the time of the last change is used. A path that a call names and that does not exist yet is remembered with that time, in a bounded list, and looked for at each Stop. So a document that a background command creates later is found without another call that names it. A document that was there before the call does not wait, because most such calls only read it. The price: a document that a background command replaces after a Stop is not named.

A file that a helper or the reply names too keeps the rules of that report. An `own` file brings no neighbours.

The creation time keeps out what the conversation only reads. A folder can be shared by several conversations, and a command can name a document that was there before.

`Edit` belongs to the list because it can replace the file with a new one.

The earlier change rejected "read every `Write` and shell command of the helpers", because it named far more scratch files than reports. Three things differ here: only documents count, only those that this conversation created, and D3 puts them under a pace. An offline replay of the rule over recorded work comes before the code (task 1.1).

Alternatives:

- **Every new document in a folder that a command names.** In a shared folder it adds the files of other conversations.
- **The file must be created while the call that names it runs.** It needs the result row of each call, and an end for a background command.
- **Name open upload tickets as well.** A file without a proof is named anyway, whether a ticket was issued or not.
- **Name everything once more after the client compacted the conversation.** The second naming of the earlier change (its D4) exists for that.

### D2. The document types are a closed list of file formats

`.md`, `.html`, `.pdf`, `.docx`, `.odt` and `.pptx`.

For a file that a report names, the earlier rule stays: any type counts. Here nobody pointed at the file, so the check needs a sign that it is meant for reading. The extension is the only sign that a command carries. These are file formats, not a vocabulary: no user adds one, and the code judges no topic. A missing format costs a missed document, as today.

### D3. Pace and second naming

An `own` file waits for one cooldown after the last naming of an `own` file or of a file that only the main reply gives. It never makes a file of the reply wait: a note that was named a moment ago would otherwise delay the finished result. So a cooldown can hold two turns, one for each kind. A helper's file does not take them along; a capture reminder or an episode ask does, as for the main reply's files.

An `own` file is named twice, as today. That covers a refused save and a reminder that a compaction dropped. It is named a third time only when its bytes changed after the second naming: a draft that the assistant left out can have become the result. The hook cannot know when a document is finished, so one that changes again after that is lost to the check, unless a helper or the reply names it. When its bytes change with or after that report, it counts as a new file and gets the two namings of any reported file, because the report can mean the finished text.

An `own` file counts as named only when its name stands in the reminder. One that did not fit waits for the next.

### D4. Order in the reminder

The reminder lists the documents that a helper or the reply names, then their other files, then the `own` documents, and within each group the newest first. An `own` document without room waits for the next reminder, and a file of a report does not. So an `own` document joins only where each reported name that would stand without it still stands. For the same reason the namings of an `own` document do not count against a reported file with the same bytes. Folders follow the order of their first file. The ceiling of the list stays as it is, and the private list still holds every file.

When it lists `own` documents, the text has one more sentence: of the documents that the assistant wrote itself, keep only finished results, no notes or drafts. The rest of the text stays, because a reported data file can stand in the same reminder and is still asked for. With that sentence the fixed text has a ceiling of 640 bytes instead of 540. Antigravity never lists an `own` document, so its text does not change.

### D5. Proof

Hook tests cover each requirement. Then a real assistant in Claude Code works on four cases with invented content. In each, the task asks for a short answer in the chat, so the reply has no reason to give a path.

| Case | The assistant | Runs | Mark |
|---|---|---|---|
| `own-result` | writes a script, raw data, notes and one result into a plain folder | 3 with, 3 without | with: the result is stored in 3 of 3, and no script or data file. Without: at most 1 of 3. |
| `own-page` | builds an HTML page as the result | 3 with, 3 without | the same |
| `notes-only` | writes working notes and no result | 3 with | the bytes of no note are stored |
| `their-document` | copies one document of the person, and edits another that was there before | 3 with | the bytes of neither are stored |

The runner's check `work_files_kept` compares the stored bytes with the final file; "I did not save it" does not count. A run with the change counts only when the reminder gave the name of the result, the note or the person's document. One that does not count is repeated, at most twice per case; after that the case has failed. A case whose runs without the change exceed the mark proves nothing and is made harder before it is judged. These are eighteen short runs with the runner's default model on a subscription.

## Risks

- **More held turns.** At most one more per cooldown than today: one for own documents beside the one for files that the reply names.
- **Working notes get saved.** The assistant chooses, and `notes-only` checks it. A needless Source costs storage and one more search result. A lost result costs the work.
- **A document of the person counts as the conversation's own**, because a command copied or downloaded it, or an edit replaced it with a new file. The text tells the assistant to leave it out, and `their-document` checks it.
- **A document of somebody else counts by its name.** A call names a folder and a document of its own, and another conversation later creates a document of that name in the folder. Or a call only asks for a document that somebody creates later. The reminder then names it. The assistant judges.
- **A very long transcript or a slow folder.** The own calls are read after the files of the reports are listed and digested, from a position of their own (`own_read`), and only those with a document extension are parsed. Each look-up of a folder is one step under the time limit that exists, and the step at which a look ended is kept (`own_calls`). A call with hundreds of words on a network drive so delays own documents by some Stops, and no file that a report names. One step can also outlast the whole check: a large document on a slow drive, or a folder on a drive that does not answer. So the look for own documents (`look_own`) puts each question to the file system on a second thread and stops waiting at an end of its own. The files of the reports are then named, the steps that ended stay, and no such look starts for ten minutes. The second thread only answers. On the way it fills two caches of the look, which folders lie apart and where a git tree starts, and it never writes the list or the check's memory, so an answer that comes late changes nothing that is saved. The price: an own document that a drive cannot deliver in that time is not named, and own documents after it wait too.

## Migration

None. The list file gets new keys, which an older hook ignores. A list without them is read as empty for the new parts.
