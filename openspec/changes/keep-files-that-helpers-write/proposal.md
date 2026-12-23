## Why

Incident date: 2026-12-23. An assistant can give research to helper agents and workflow runs, which write their reports as files. The main conversation reads them and saves its conclusions. The report files themselves can stay unsaved, and nobody is told.

The same happens without helpers. A person pastes an article with its address and discusses it. The assistant saves a note that names the address, and sometimes never keeps the article as a Source.

Three rules cause the loss of files together:

- The Stop hook counts a file only when the main conversation wrote it with Claude's `Write` tool and its reply names it. A file from a helper, a workflow run or a shell command never counts.
- A turn that saved anything ends the check. So a turn that saves the conclusions silences the question about the files behind them.
- The adoption rule keeps a file that the agent hands to the user. A report that a helper hands to the main agent is not covered.

For an article, no reply tells the agent that a note cites an address without a Source.

A person who lets an assistant do research expects the reports that the work rests on to be there later.

## What Changes

The change has two halves that ship apart. The hook half covers files on Claude Code. The server half covers cited addresses on every client.

### Hook half

- **A file check at the end of a turn.** On Claude Code, the existing Stop hook reads the last message of each helper that finished since its last look, and the reply itself. Files that they name, and files of the same type beside them, count when they changed during that work.
- **One reminder that names them.** It gives the folders, counts and first file names, says how to keep them, and asks the agent to say which file could not be kept. It names each file once. It also covers an outside page or paper that a conclusion cites.
- **It runs when the turn already saved.** The file check does not depend on the capture reminder's landing, save and cooldown gates, which stay as they are.
- **The person's setting decides.** At the levels `off` and `light` the check is silent. At `balanced` and `maximal` the reminder points at `saving_without_asking`, so the agent saves or offers as that setting says.
- **The adoption rule covers a helper's report** that the work rests on. One sentence in the skill says so, for clients without this hook.

### Server half

- **The reply to a saved note names cited addresses that no Source holds**, at most three, and says how to keep the text. Nothing is refused or blocked. An address is not named twice for a page, and a host whose addresses never become Sources goes quiet.

This half changes a reply text. It merges only after 2026-12-31. The hook half can merge before.

Not in this change: a new hook registration, a new server operation, a new upload route, and any other client's hook.

## Overlap with active changes

- `one-quiet-capture-check` owns the capture reminder's text and channel. This change uses that channel, adds its own text, and leaves the reminder and its requirement unchanged.
- `return-upload-values-not-commands` and `keep-a-sandbox-file-in-one-step` own how a file is sent. This change only names the call.
- `capture-what-files-and-decisions-say` owns what a kept file is called and what facts come out of it. It does not decide which files are kept.
- `import-notes-and-mail-exports` and the other import changes own a folder that a person hands over. This change names the import route for a large set of reports.
- `acquire-sources-from-links` owns saving a page by its address and the lookup of an address. This change asks for the one and reuses the other.

## Impact

- Specs: `agent-bootstrap-contract` (five added requirements), `generated-artifact-adoption` (one) and `durable-source-capture` (two). No requirement that another active change modifies is touched.
- Code, hook half: `src/evermatter/_hooks/evermatter_capture_nudge.py`, a few lines in `src/evermatter/_hooks/evermatter_retrieve_nudge.py`, one sentence in the skill's `references/engagement.md`, and the generated plugin copies.
- Code, server half: a new `src/evermatter/cited_addresses.py`, the step after a commit in `src/evermatter/semantic_writes.py`, and the reply projection in `src/evermatter/mutation_terminal.py`.
- Estimate for the hook half: about 180 added lines of hook code and 250 lines of tests and cases. For the server half: about 110 lines of code and 150 lines of tests and cases.
