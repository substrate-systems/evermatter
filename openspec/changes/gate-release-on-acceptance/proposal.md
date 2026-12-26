## Why

A release can ship while an agent fails a whole task on it. The release gate reads Full CI evidence, and Full runs no agent. The skills journey plays a multi-session task with a real agent, but nothing runs it for a release, and the outcome panel that a release records is evidence that never gates.

## What Changes

- A new workflow, `acceptance.yml`, plays the acceptance journeys on one release candidate commit. A journey case opts in with `acceptance: true`. The actor is Claude Code with Evermatter's MCP tools only. One Claude subscription token signs in the actor and the blind judge.
- A run plays each journey once. One play of a real agent can miss, so the cut settles each journey over every run on its own cut branch, whatever their order. A trial run on `main` decides nothing. A run plays every journey again, so a journey that passed can still fail while another one is not settled.
- A release cut starts a run on its cut branch beside Full. While a journey is not settled it starts another, at most three for one source.

| A journey, over the runs of the source | The cut | Settled |
|---|---|---|
| Passed at least once, and failed at most once | Proceeds; the page names a step that failed once | Yes |
| Failed in two runs | Stops and names the steps | Yes, also when a run passed |
| Failed once with no pass, ran out of time, could not be graded, or met the spend cap | Stops after three runs | No |
| Was never served by the model provider: an outage, a network fault or a usage limit | Proceeds after three runs; the page says that acceptance is unavailable | No |

- The repository variable `RELEASE_ACCEPTANCE` turns the gate on. Turned off, or for a source older than the gate, the cut proceeds and its page says so. A source with a failed journey still stops.
- The login sits in a GitHub environment that admits only `main` and the cut branches. A branch ruleset lets only the release App write a cut branch, so nobody else can open the environment from a branch of that name. The server and the other product processes that the runner starts do not get the login.
- The artifact and the log are public. They hold each step's verdict and checks, the model and each journey's status. They hold no cost, no session stream and no fault text, and they give a usage limit of the account the same name as an outage.
- The outcome panel stays evidence and does not gate.

## What it covers

Today one journey opts in: the skill lifecycle, on a vault in store mode. Further journeys join by the same key. A verified release says nothing about a capability that no listed journey plays, nor about ChatGPT or another client, because the actor is Claude Code.

## Cost

- The gate prevents a release whose journeys fail for a real agent.
- A wrong block stops every release, urgent fixes included, because one open cut holds the others back. Two further runs come first. After that, or when a journey misses twice by chance, the train waits until a maintainer clears the cut. Turning the variable off clears every stop except two failed plays. That one needs a later source that passed Full, also for an urgent fix. `docs/release.md` gives the steps for each cause.
- How often a journey misses by chance is not known yet. A journey that misses in one play of five stops about one cut in 25 wrongly, and more journeys add up. So the rollout measures the misses before the gate is turned on.
- An outage delays a release by two further runs. A journey ends at its first session that the provider did not serve, so those runs are short. A provider that hangs without an error reads as a timeout and stops the cut.
- Each run uses the subscription behind the token, not money. It stops at a notional 5 USD, and a session of unknown cost counts against that cap. The judge's calls come on top. A cut can start whenever Full passes on `main`, so the use grows with the number of cuts, at most three runs each.
- A token from a subscription in everyday use shares its quota with the releases. When that quota is empty, releases land without acceptance, and their pages name the provider. Use an account that has usage to spare, and check it when releases keep saying that acceptance is unavailable.
- The run starts beside Full. A cut that reuses earlier Full evidence waits for acceptance alone.
- Until a maintainer turns the gate on, every release page says that acceptance is unavailable.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `software-release`: a release cut requires acceptance evidence for its source, and its page states the result.
- `epistemic-utility-regression`: acceptance journeys run for a release cut under a cap; the outcome panel stays non-gating.

## Impact

- Code: `scripts/release_evidence.py` (trust and decision), `scripts/release_cuts.py` (start, wait, rerun, page statement), `benchmarks/membench/outcome/incidents/` (spend cap, fault classes, the acceptance run), `benchmarks/membench/outcome/faults.py` and `isolation.py`.
- Workflows: new `.github/workflows/acceptance.yml`; `release-evidence-automation.yml` passes the variable to the cut. The pull request tier is unchanged.
- Configuration: the environment `release-acceptance` with the secret `ACCEPTANCE_CLAUDE_CODE_OAUTH_TOKEN`, a branch ruleset on `release-cuts/*`, and the repository variable `RELEASE_ACCEPTANCE`.
