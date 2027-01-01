## Why

An assistant can write a finished report into a file and never save it to memory. The person then has the file on one computer, and no later conversation knows of it.

The file check at the end of a turn (`keep-files-that-helpers-write`) names a file only when a finished helper or the reply names it. So it misses a file that the main conversation wrote itself with a command, unless the reply gives its name. An assistant that writes `RESULT.md` and then says "the study is finished" gets no reminder.

The reminder also shows files in the order in which they were found. With many files, a finished report can stand behind scripts and data and get no name in the text.

## What Changes

- **The check also counts documents that the main conversation's own calls name and create.** The reply does not have to name them. They have a pace of their own: one held turn per cooldown, beside the one that files of the reply can hold today.
- **Reported documents come first in the reminder.** Those that a helper or the reply names stand before its scripts and data. The conversation's own documents follow, and wait for the next reminder when there is no room.
- **The conversation's own document can be named a third time**, when its content changed after the second naming. A skipped draft is then asked about once more.

### Limits

- Claude Code only. Codex, Grok Build and Antigravity keep what they have.
- No reminder for a document inside a git working tree or below a hidden folder, as for a reported file today. An assistant that works in a repository writes its results there, so this is the largest gap. Nor is there one in a run of `claude -p`, or at the engagement levels `off` and `light`.
- Not seen: a file whose folder and name do not stand together in one call, for example when a program builds the name; a file that a tool other than `Bash`, `Write` or `Edit` writes; an older file that is written again in place, or that a background command replaces; of more than 20 documents that one call names without their full path, or more than 100 in all, the middle ones; a finished file that got its name by moving a draft; a whole folder copied from another computer.
- A plain text file (`.txt`) counts only when a reply or a helper names it, as today. Most of them hold raw output.
- A document in the temporary folder counts only when a reply or a helper names it, as today.
- A document that waits for the cooldown is not named when the conversation ends before. One that keeps changing after its third naming is not named again, unless a helper or the reply names it. Not named either: a document in a folder that a second `cd` of the same call enters, and one in a folder that is created only after the turn.
- A document that somebody else creates can be named, when a call of this conversation gave its folder and its name before.
- The hook asks. The assistant decides and saves.

## Impact

- Spec: `agent-bootstrap-contract` (three added requirements). Three sentences of the open change `keep-files-that-helpers-write` are narrowed to the files that a report names. Archive this change after that one.
- Code: `src/evermatter/_hooks/evermatter_capture_nudge.py` and the generated plugin copies.
- No server change, no new hook registration and no change to stored data.
