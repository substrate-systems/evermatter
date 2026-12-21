<!-- authority:non-specification -->

# Lifecycle checkpoints on a real client

This report covers OpenSpec task 6.26 of `close-memory-loop`. It records what the native checkpoint
controller does on a real Claude Code client and which lifecycle points each client covers. The
maintainers keep each run's results in their eval records. Task 6.26 is complete on Claude Code. The
items under "Still open" remain.

## How the cases run

`benchmarks/epistemic/journeys/lifecycle_checkpoint_replay.py` runs each case in
`lifecycle_checkpoints/cases.yaml` in a fresh `claude -p` session. Each case gets its own synthetic
vault and working folder. Each case runs in one or both arms:

- `controller`: the hooks are installed with `--refresh-mcp-binding exomem`.
- `baseline`: the same install without the binding.

Before the client starts, the driver prepares memory as a running install holds it:

1. It records each case episode through `save_episode`, at the time the case gives.
2. It builds the link graph, the working-set index, the catalogue and the keyword index.
3. It starts the memory server without the benchmark lexical profile, which no install sets.

A hand-written episode file, a cold index or that profile each leaves recall's leads empty in both arms.

A tap records the native input and output of every hook beside the session stream. The driver marks a
session as blocked, and never scores it, in these conditions:

- the session runs on an API key;
- the memory server did not connect;
- the model or the client version changed between sessions;
- the session did not finish.

A blind lane wrote the answer keys (`lifecycle_checkpoints/keys.yaml`) before any run. A blind
judge scored each answer without knowing its arm. `lifecycle_checkpoints/AMENDMENTS.md` lists each
change made to a case after a run.

## Host facts observed on Claude Code

- Hook input carries `prompt_id` on prompt, tool, stop and session-end events. Tool events also
  carry `tool_use_id`, and memory tool events carry `mcp_server` as an object.
- One `claude -p` process keeps one `prompt_id`, even across several stream-json messages. Each human
  turn in a case therefore runs in its own process. Only the resumed case uses `--resume`.
- Hook input carries no input-origin field. `input_origin` stays `unavailable`.
- `--resume` fires `SessionStart` with source `resume`. The hook then reports `association_cleared`
  and records a `continuation_restore` boundary. The next prompt opens a new scope, which offers the
  restore declaration.
- The cases never compact, so compaction is read from the host contract, not observed. After an
  automatic compaction, the hook expects the same turn to continue and offers the declaration at once.
  After a manual `/compact`, the next prompt offers it.

## Defects the real-client runs found, now fixed

1. The binding replaced the prompt hook, so the prompt lost its session context and capture policy.
   The bound prompt hook now serves the same context as the plain one, plus the controller block.
2. Every tool event repeated the unchanged capabilities, the controller command and the gap
   guidance. Tool events now carry only what changed. The guidance appears once per turn.
3. The agent could not declare a checkpoint. The injected block named the declare command but not the
   declaration, and a refusal gave a generic reason. The hook now offers a ready declaration in
   `controller.declare_input`, and each refusal names the field to change.
4. A long prompt lost its session context once the binding was on, because the bound entry read at
   most 64 KiB of input. The bound now applies to tool and lifecycle events only.
5. A restore offer landed on the scope from before the restore, so a declaration made from it
   bounded no read. The turn after a restore now carries the restore boundary and offers it.
6. After a resume or a manual `/compact`, `SessionStart` still offered a declaration for the scope that
   had ended. It now says the next prompt offers it.
7. Every chat-only turn after a resume was offered a restore declaration until one was used. Only the
   first turn after the restore is offered one now.

## Host coverage per client

| Lifecycle point | Claude Code, controller | Claude Code, baseline | Codex | Tool-only client |
|---|---|---|---|---|
| New external evidence | Native event: `PostToolUse` reports `evidence_observed` | Skill guidance only | Native event in the host contract; not run on a real client | Best effort from the skill |
| Before consequential output | Skill guidance only; no host event exists | Skill guidance only | Skill guidance only | Best effort from the skill |
| After continuation restore | Native event: `SessionStart` resume reports the restore boundary | Skill guidance only | Native event in the host contract; not run on a real client | Best effort from the skill |
| Bound and exhaustion | Native: allowance per scope, `PreToolUse` deny when exhausted | None | Native in the host contract; not run on a real client | None |
| Input origin | Unavailable: the host sends no origin field | Unavailable | Unavailable | Unavailable |

## Still open

- Show a usefulness gain from the controller with the driver's cases, in both arms.
- Native input origin and mixed-read accounting. The host provides neither.
- A Codex real-client pass with the same driver.
- Scope pruning within a session. The controller keeps at most 16 scopes per session and prunes none
  while the session lives, so from the 17th human turn it reports `accounting_unavailable`.
