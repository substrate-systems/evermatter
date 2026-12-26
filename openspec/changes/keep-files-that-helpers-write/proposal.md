## Why

Incident date: 2026-12-23. An assistant can give research to helper agents and workflow runs, which write their reports as files. The main conversation reads them and saves its conclusions. The report files can stay unsaved, and nobody is told. A person who lets an assistant do research expects those reports to be there later.

Four rules cause this together:

- The Stop hook counts a file only when the main conversation wrote it with Claude's `Write` tool and its reply names it. A file from a helper, a workflow run or a shell command never counts.
- A turn that saved anything ends the check. So a turn that saves the conclusions silences the question about the files behind them.
- A reply that only issues an upload ticket counts as a save, although it says that the file is not kept yet.
- The adoption rule keeps a file that the agent hands to the user. A report that a helper hands to the main agent stays ephemeral.

## What Changes

- **A file check at the end of a turn.** On Claude Code, the Stop hook reads the last message of each helper that finished since its last look, and the reply itself. It decides after the older checks and in a fixed time, so it never holds them back. Files that they name count when they are new in this session and changed during that work. So do files of the same type beside a file that a helper names.
- **One short reminder.** It gives folders, counts, a few names, and the path of a private file that lists them all. It says how to keep them, and it covers an outside page or paper that a conclusion cites.
- **Files that only the reply names keep a pace.** They continue a turn at most once per cooldown of the capture reminder, which is 300 seconds at `balanced` and 60 at `maximal`. An assistant that writes and names a file in each short reply is not held each time. When each turn takes longer than the cooldown, each one is held.
- **Only proof silences a file.** A file whose storage no reply proves is named once more at a later Stop, then never again. An upload ticket is no longer a save, also for the existing capture reminder.
- **The engagement level decides whether the check runs, and `saving_without_asking` whether the agent saves.** At `off` and `light` the check is silent. The hook does not read `saving_without_asking`. At `balanced` or `maximal` with that setting off, the turn still continues once and the reminder points the agent at the setting.
- **The adoption rule changes.** A helper's report that the work rests on is kept. Drafts and variants stay ephemeral.

### Limits of this version

- **A file inside a git working tree is never named**, tracked or not, because every coding helper creates files there. Research reports that helpers write into a repository are still lost to memory.
- A folder whose git directory lives elsewhere, such as a home folder with a dotfiles repository, does not look like a working tree. To detect it, the hook would have to run git. Hidden files and folders are left out, which covers most of such a tree.
- This change gives the check to Claude Code only, and `give-antigravity-every-hook` gives Antigravity one of its own. This change alters no served skill or reply text. The changed adoption rule is meant for every client, but in the tests only the hook led to a save. So a client without the hook keeps no helper's report today, unless its agent thinks of it. Until the served skill and the served instructions say the rule, such a client is also told the old one, so task 4.6 keeps this change open. Other clients with hooks get the check in changes of their own (task 4.8). For a client with the connector alone, no way is proven yet.
- A run of `claude -p` has no file check, because `one-quiet-capture-check` lets no Stop continue its turn. Reports of its helpers are not mentioned there.
- A report that names only the folder of its files ("all three are in this folder") gives no reminder.
- A path with spaces that stands in a sentence without double quotes or backticks is not recognised, and neither are some paths with spaces in a code block (see the design). A file on a network path is never looked at.

Not in this change: a new hook registration, a new server operation and a new upload route.

## Overlap with active changes

- `one-quiet-capture-check` owns the capture reminder's text and channel. This change uses the channel and leaves the text alone.
- `return-upload-values-not-commands` and `keep-a-sandbox-file-in-one-step` own how a file is sent. This change only names the call.
- `capture-what-files-and-decisions-say` owns what a kept file is called and what facts come out of it, not which files are kept.
- `import-notes-and-mail-exports` owns a folder that a person hands over.

## Impact

- Specs: `agent-bootstrap-contract` (eight added requirements) and `generated-artifact-adoption` (one modified, one added).
- Code: `src/evermatter/_hooks/evermatter_capture_nudge.py`, a few lines in `evermatter_tool_result.py` and `evermatter_retrieve_nudge.py` beside it, and the generated plugin copies.
