## Why

The request latency contract sets a one-second p95 bar for the core reads: `activation-live-warm` covers the activation leaf, and `programme-public-warm` covers every MCP operation. No instrument measures either bar on a served service, and no release check reads latency evidence.

The only recall bar that CI checks is `conversation-activation-ci`. Its test runs in process on a 2,000-note vault with no skills, no Records collections and no marked pages. A fuller vault reaches per-request work that this vault never exercises, so the CI bar can pass while a real recall misses it. The nightly paired series times `ask_memory` in process, and it runs the harness, profile and bars of the tree that it judges.

The product owner's goal: once a core read is under its bar, it stays there. A release that brings one back above its bar does not ship.

## What Changes

- A new nightly door series starts a served service and times six doors over HTTP:
  - `recall_context` over MCP with a turn;
  - the Claude Code hook's per-prompt session fetch, made by running the hook script as a client runs it;
  - `search_memory` over MCP;
  - `read_page` over MCP;
  - `bootstrap` over MCP;
  - `query_records` over MCP.

  A writer saves pages during the series, so reads after a write are measured. The reference vault gets skills, Records collections with rows, marked pages and domain profiles with repository goals through the public write commands.
- The harness imports nothing from `evermatter`. It talks to the service through HTTP, the CLI and the hook script only.
- A run can set the served service's read engine (`EVERMATTER_READ_ENGINE`: `off`, `shadow` or `on`), so both read engines are measured with one instrument. Each verdict records the setting.
- Each run interleaves two arms on one runner: the armed reference release and the candidate tree. Each door gets a verdict, `met`, `missed` or `unknown`, from a tail test: the share of each arm's calls above the reference arm's own p95.
- Each door arms on its own. When the installed service meets that door's live bar for a release, a maintainer workflow tags the release `recall-ratchet/<door>`. The tag fixes the harness, profile, cases and bars that judge every later cut for that door.
- An armed cut refuses a source whose verdict for an armed door is a confirmed `missed`. An `unknown` never refuses. It marks the release page, and three nights in a row open one issue.
- The owner can override one cut, re-arm a door, or re-arm the harness only. Each runs in an environment that requires the owner's approval, and the release page states it.
- The installed recall canary gains a daily summary of all six doors from the service's own calls and the hook's own outcomes. It reports and never gates.

## Capabilities

### New Capabilities

- `recall-door-latency`: the door series, the per-door ratchet, the overrides and the installed summary.

### Modified Capabilities

None. The ratchet adds one refusal to the release cut. It changes no existing `software-release` requirement.

## Impact

- Code:
  - a new door harness under `scripts/`, beside `scripts/recall_latency_gate.py`, whose release extraction it reuses;
  - `scripts/synth_vault.py` and the reference profile;
  - `src/evermatter/request_latency_contract.json`;
  - `scripts/release_cuts.py` (`qualify()`, `annotate_release`);
  - `src/evermatter/recall_canary.py`;
  - `tests/test_latency_gate.py`, whose hardcoded ceilings will read the contract.
- Workflows: `.github/workflows/latency-measurements.yml`, the release controller, and a new `recall-ratchet-arm.yml`.
- Repository settings: the "release tags" ruleset also protects `refs/tags/recall-ratchet/*`, and a new `latency-ratchet` environment requires the owner's approval.
- Docs: `AGENTS.md` and the workflow header comments, which today say that latency never gates a release.
- Rollback: delete the `recall-ratchet/*` tags through the arm workflow. The refusal then has nothing to enforce. No stored data changes.
