## Why

Incident date: 2026-12-23. An assistant can give research to helper agents and workflow runs, which write their reports as files. The main conversation reads them and saves its conclusions. The report files can stay unsaved, and nobody is told. A person who lets an assistant do research expects those reports to be there later.

Four rules cause this together:

- The Stop hook counts a file only when the main conversation wrote it with Claude's `Write` tool and its reply names it. A file from a helper, a workflow run or a shell command never counts.
- A turn that saved anything ends the check. So a turn that saves the conclusions silences the question about the files behind them.
- A reply that only issues an upload ticket counts as a save, although it says that the file is not kept yet.
- The adoption rule keeps a file that the agent hands to the user. A report that a helper hands to the main agent stays ephemeral.

## What Changes

- **A file check at the end of a turn.** On Claude Code, the Stop hook reads the last message of each helper that finished since its last look, and the reply itself. It decides after the older checks and in a fixed time, so it never holds them back. Files that they name count when they are new in this session and changed during that work. So do files of the same type beside those that a helper names.
- **One short reminder.** It gives folders, counts, a few names, and the path of a private file that lists them all. It says how to keep them, and it covers an outside page or paper that a conclusion cites.
- **Only proof silences a file.** A file whose storage no reply proves is named once more at a later Stop, then never again. An upload ticket is no longer a save, also for the existing capture reminder.
- **The person's setting decides.** At `off` and `light` the check is silent. At `balanced` and `maximal` the reminder points at `saving_without_asking`.
- **The adoption rule changes.** A helper's report that the work rests on is kept. Drafts and variants stay ephemeral.

### Limits of this version

- **A file inside a git working tree is never named**, tracked or not, because every coding helper creates files there. Research reports that helpers write into a repository are still lost to memory.
- A folder whose git directory lives elsewhere, such as a home folder with a dotfiles repository, does not look like a working tree. To detect it, the hook would have to run git. Hidden files and folders are left out, which covers most of such a tree.
- Only Claude Code has the check. This change alters no served skill or reply text. Other clients get the sentence in the skill with `name-cited-addresses-without-a-source`, after 2026-12-31.
- A path with spaces that stands in a report without quotes or backticks is not recognised. A file on a network path is never looked at.

Not in this change: a new hook registration, a new server operation and a new upload route.

## Overlap with active changes

- `name-cited-addresses-without-a-source` covers cited addresses on every client. Neither change needs the other.
- `one-quiet-capture-check` owns the capture reminder's text and channel. This change uses the channel and leaves the text alone.
- `return-upload-values-not-commands` and `keep-a-sandbox-file-in-one-step` own how a file is sent. This change only names the call.
- `capture-what-files-and-decisions-say` owns what a kept file is called and what facts come out of it, not which files are kept.
- `import-notes-and-mail-exports` owns a folder that a person hands over.

## Impact

- Specs: `agent-bootstrap-contract` (seven added requirements) and `generated-artifact-adoption` (one modified, one added).
- Code: `src/evermatter/_hooks/evermatter_capture_nudge.py`, a few lines in `evermatter_tool_result.py` and `evermatter_retrieve_nudge.py` beside it, and the generated plugin copies.
- Size: about 360 added lines of hook code, comments and blank lines included, and about 730 lines of tests and cases.
