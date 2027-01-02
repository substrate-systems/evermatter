# Design: what set-up does with a folder

## Context

A save refuses a folder that is no vault at the moment, so that no second vault starts beside one whose drive is away. That rule needs an answer to a second question: who may start a vault, and where? A person who made an empty `Knowledge Base` folder by hand could finish the set-up, which skipped the folder, and every save in it was then refused.

The first repairs each answered one case and opened the next, because each looked at `Knowledge Base` alone and only after set-up had begun to write. This page sets one check for the whole path.

## Decision

`evermatter setup` is a person's own act, so it may start a vault. A save and a start of the service never may. Before set-up writes anything, also before it makes a missing folder, it asks one question of the path: **does anything show that a vault is or was here?**

These show one:

- a state record of this machine for the path, in any state, as the file that it is and without reading it;
- in the folder, `.exomem/` or `_Schema/`;
- in `Knowledge Base`, any file or link, hidden ones too, except the files that a system puts in every folder (`.DS_Store`, `desktop.ini`, `Thumbs.db`);
- a `Knowledge Base` link whose target is away.

Folders alone show nothing. Together with one more question, whether a page is there, this gives every state one row:

| Does anything show a vault? | Is a page there? | Set-up |
|---|---|---|
| No | No | Starts a vault: a missing folder, a folder with the person's own files, an empty `Knowledge Base` |
| Yes | No | Writes nothing and ends as failed. Names the drive, the sync and the whole command that starts anew |
| Yes | Yes, and at least one list | As before: refreshes the shipped files; the next save builds a missing list |
| Yes | Yes, and no list | As before, and says that a source cannot be saved yet, and how to go on |

"No" with a page cannot happen, because a page in `Knowledge Base` is a file. A vault in the single store skips the check: the store holds its pages. A state record that cannot be read never reaches the table: every command refuses it first and names `evermatter doctor`.

Consequences:

1. **No file of the person is replaced.** Set-up starts a vault only where no file is in the managed folder, and `init_vault` without `force` leaves a file that is there. A linked folder inside `Knowledge Base` shows a vault, so set-up writes through no link.
2. **The started vault is a whole one.** It gets its state and its storage as any new vault does, so the first save works without another command. It keeps the layout that the folder already shows.
3. **A page means what a save means by it**: a Markdown file outside hidden folders and `_Schema/`.

`evermatter init` and the text interface stay as they are. `init` is the explicit command that starts a vault at a path, and it still refuses an existing `Knowledge Base` folder without `--force`.

## Alternatives

- **Ask only about `Knowledge Base`, or only for a completed record.** Rejected: an empty vault folder, a link to a drive that is away and an unfinished record pass, and a second vault starts.
- **Overlay with `init_vault(force=True)`.** Rejected: it replaces pages, also behind a linked folder.
- **Let a save start the vault.** Rejected: a save cannot tell a new folder from a drive that is away, and the person is not there to ask.
- **Ask the person in set-up.** Rejected for now: `--yes` has to stop anyway, and the answer "start anew" is one command, which set-up names. A yes given in a hurry would start the second vault that the rule prevents.
- **Add the lists to a folder that has pages and none of them.** Rejected: an unfinished sync looks the same, and two sets of lists would then meet.

## Risks

- A person who puts a photo in a hand-made `Knowledge Base` folder, or who removed a vault on purpose, gets one stop with the command that goes on. The same holds for a hand-made folder that an older set-up already filled with its files.
- On a second computer set-up used to register the clients while the sync was still bringing the vault. It now has to run again when the first page is there.
- A computer with no record for a path, where the drive or the sync has brought nothing at all, gets a new vault, as before. Nothing at the path can tell it from a new folder.
- `evermatter init` at an emptied path of a known vault starts a new one, as before.
