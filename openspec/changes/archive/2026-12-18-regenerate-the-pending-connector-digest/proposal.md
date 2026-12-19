## Why

The ChatGPT Personal Plugin attestation (`deploy/chatgpt/personal-plugin-contract.json`) holds two copies of the pending tool-surface digest. No generator writes them. Every change that moves the tool surface, and every merge of `main` into a branch that moved it, must copy the new digest into both fields by hand. A missed copy fails the connector guardrail tests only after the branch is pushed and reviewed. On a long-lived branch the copy recurs at each merge, and on 2026-12-15 a merge left the stale value in place.

Merging `main` into such a branch also conflicts on the generated plugin bundles, and on every hand-authored scaffold skill file, because all of them carry one shared `skill_contract` stamp line. Taking one side's whole skill file drops the other side's skill text, and no check fails. The generator checks also pass on a working tree that holds rebuilt files the commit does not.

## What Changes

- `scripts/dump-tool-schemas.py` keeps both pending digest fields equal to the new tool-surface fingerprint while the attestation already awaits a refresh (`refresh_required` is true).
- When the attestation says registered, the script leaves it unchanged and prints the rollout acknowledgement to record, as before. The registered digest is never written by a script.
- `docs/agent-guidance/worktrees.md`, which agents read before any Git mutation, gains the merge procedure: resolve hand-authored files hunk by hunk, regenerate and stage every generated output, run the checks on a clean tree, and read `git show --remerge-diff` for dropped text.

## Capabilities

### Modified Capabilities

- `command-surface`: the tool-surface generator keeps an awaiting attestation's pending digest current.

## Impact

- `scripts/dump-tool-schemas.py` and `docs/agent-guidance/worktrees.md`.
- `deploy/chatgpt/personal-plugin-contract.json` changes only when its pending digest is stale.
- No runtime code, tool schema or client-visible behaviour changes.
