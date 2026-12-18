## Context

- `scripts/dump-tool-schemas.py` writes the MCP schema fixtures and `src/evermatter/tool_surface_contract.json`, whose `sha256` is the tool-surface fingerprint.
- `deploy/chatgpt/personal-plugin-contract.json` attests what the ChatGPT Personal Plugin was last verified against. `registered_tool_surface_sha256` is the verified digest. `pending_tool_surface_sha256` and `records_pending_acceptance.pending_tool_surface_sha256` name the surface awaiting a refresh.
- `tests/test_connector_guardrails.py` requires, when the registered digest differs from the fingerprint, `refresh_required` true and both pending fields equal to the fingerprint.
- The generator's docstring kept the attestation out of the script entirely, so the pending copy was manual even when the file already said a refresh was due.
- The plugin bundles under `plugins/cloud/generated/` and `src/evermatter/_plugins/` are binary and conflict on most merges of `main`. `scripts/cloud-plugin.py build` rebuilds them; `scripts/cloud-plugin.py check` compares them with their sources in the working tree.
- All ten hand-authored scaffold skill files under `src/evermatter/_scaffold/` carry one shared `skill_contract` stamp on their fifth line. When both sides of a merge changed any skill, all ten files conflict on that line, which a generator overwrites anyway. Taking one side's whole file is then the obvious resolution, and it drops the other side's non-conflicting skill text. The generators copy the scaffold faithfully, so every check and CI test passes on the reduced text.
- The review rejections on this branch fall into three causes: a stale pending digest, a skill file taken whole from one side (twice, the second time after a written fix), and generated bundles kept from one side without a rebuild.

## Goals / Non-Goals

**Goals**
- Remove the hand copy of the pending digest.
- Keep the deliberate acknowledgement when a registered surface first changes.
- Make a merge of `main` into a branch that moves generated artefacts keep both sides.

**Non-Goals**
- Writing the registered digest, or any verification evidence. Only a verified connector refresh attests those.
- Changing the guardrail test, the attestation's fields or the tool surface.
- A new merge tool or Git merge driver.

## Decisions

### D1: The generator keeps an awaiting attestation's pending digest current

When `refresh_required` is true and the fingerprint differs from the registered digest, `dump-tool-schemas.py` sets both pending fields to the fingerprint it just wrote and serialises the file in its existing format (two-space indent, LF, trailing newline). The file then changes only when a field was stale.

When `refresh_required` is false, or the fingerprint equals the registered digest, the script writes nothing to the attestation. A surface change after a verified refresh still fails the guardrail test until someone records the rollout acknowledgement, which is the control that test exists for.

*Alternative rejected:* write the pending fields unconditionally. That would also flip a registered attestation to awaiting, silently acknowledging a rollout nobody planned.

*Alternative rejected:* derive the pending digest in the test instead of storing it. The deploy step reads the stored file, so the copy must stay in the file.

### D2: The merge procedure lives where agents read before a Git mutation

`docs/agent-guidance/worktrees.md`, which `AGENTS.md` sends every agent to before a Git mutation, gains a section for merging `main` into a task branch:

1. Resolve a wholly generated file to either side; the generators overwrite it.
2. Resolve every hand-authored file hunk by hunk, never by taking one side's whole file.
3. Run every generator.
4. Stage every file the generators changed, then commit.
5. With `git status --porcelain` empty, run the generator checks and the connector guardrail tests.
6. Read `git show --remerge-diff` for the merge over the hand-authored paths, and confirm each removed line was meant to go.

Step 5 catches bundles kept from one side, because a check reads the working tree. Step 6 is the check for dropped skill text: it shows a line removed outside a conflict region as a removal. On the merge that dropped the media skill's sections it shows exactly those lines.

*Alternative rejected:* a custom Git merge driver that regenerates. It would run generators inside `git merge`, which needs the project environment on every clone.

*Deferred:* a CI step that fails when a pull request's merge commit removes lines outside a conflict region in hand-authored paths, and moving the shared stamp out of the hand-authored skill files. Either would enforce what step 6 only instructs; each is its own change to the skill packaging or CI contract.

## Risks / Trade-offs

- [The attestation's format changes] → D1 reads and writes with `json`; a format drift shows as a whole-file diff in review.
- [D2 is text only, and a written fix for dropped skill text has already failed once on this branch] → CI still fails a stale pending digest (`tests/test_connector_guardrails.py` is a guard module) and stale bundles (`scripts/cloud-plugin.py check` runs in CI). Nothing in CI catches dropped skill text; step 6 is the only check, and it now sits in the file agents read before merging rather than in this design, which archiving moves out of reach. The deferred CI step would enforce it.
