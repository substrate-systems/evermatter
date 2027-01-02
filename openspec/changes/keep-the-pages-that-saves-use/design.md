# Design: what set-up does with a folder

## Context

A save refuses a folder that is no vault at the moment, so that no second vault starts beside one whose drive is away. That rule needs an answer to a second question: who starts a vault in a folder that is there and has no pages? `init` starts one only in a folder that is no vault yet, and a folder that holds an empty `Knowledge Base` folder counts as one. So a person who made that folder by hand could finish the set-up, and every save was refused.

The first repairs each answered one case and opened the next. This page names every state of the folder once, and one rule for each.

## Decision

`evermatter setup` is a person's own act, so it may start a vault. A save and a start of the service never may. Set-up decides by what it finds:

| The folder | Set-up |
|---|---|
| No managed folder | Starts a vault, as before |
| A managed folder without a page, and no state record on this machine | Adds the files of a new vault that are not there |
| The same, with a completed state record | Writes nothing, stops, and names the drive, the sync and `evermatter init --force` |
| Pages, and none of the three lists | Adds no list, as before: a sync may still bring them |
| At least one of the lists | As before: refreshes the shipped files only; the next save builds a missing list |
| A vault in the single store | As before: the store holds the pages |

Three rules carry the table:

1. **Set-up replaces no file.** The files go through `init_vault(only_missing=True)`, which asks for each file whether it is there, at the moment of its write. It does not rest on the earlier search for pages, which does not enter a linked folder. Only the shipped instruction files are brought up to date, as set-up always does.
2. **The state record tells a new folder from an emptied one.** It is the same proof that a start of the service uses. A folder made by hand has none when set-up first reaches it.
3. **A page is a Markdown file outside hidden folders and `_Schema/`.** It is the same rule that a save uses, so set-up starts a vault exactly where a save would call the folder empty.

## Alternatives

- **Overlay with `init_vault(force=True)`.** Rejected: it replaces pages, and the search that should make that safe misses a linked folder.
- **Let a save start the vault.** Rejected: a save cannot tell a new folder from a drive that is away, and the person is not there to ask.
- **Only name `evermatter init --force` in the message of the refused save.** Rejected for a new folder: the person did what the guide says and would meet an error at the first save.
- **Count a folder with pages and no lists as new.** Rejected: an unfinished sync looks the same, and two sets of lists would then meet.

## Risks

- A person who empties a known vault on purpose and runs set-up again gets a stop with the command that starts anew.
- A machine that has no record for a vault whose drive is away, such as a second computer, gets a new vault in the empty folder. Set-up did this before for a path that is not there. A person who points set-up at a folder chooses that folder.
- A file that arrives between the check and the write of one file could still be replaced. The time is that of one copy, and the same holds for every new vault.
