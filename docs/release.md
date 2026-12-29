<!-- authority:non-specification -->

# Release checklist

Evermatter is source-first today: users can install from a checkout with `uv`.
Release Please manages version bumps, `CHANGELOG.md`, tags, and GitHub Releases.
When `PYPI_PUBLISH_ENABLED=true` is configured for the repository, release-created
workflows also publish the wheel/sdist to PyPI using trusted publishing.

## Versioning policy

The source of truth is `[project].version` in `pyproject.toml`, updated by
Release Please. Tags use `vX.Y.Z`.

While the project is pre-1.0 (`0.y.z`):

- Bump **minor** for new public CLI/MCP/REST behavior, vault-schema changes, or
  compatibility changes a user might need to notice.
- Bump **patch** for bug fixes, docs, packaging polish, CI, sample-vault updates,
  and implementation changes that do not alter the public surface.
- Call out breaking pre-1.0 changes in the release notes even when they are
  represented as a minor bump.

After `1.0.0`, use standard SemVer:

- **MAJOR** for incompatible changes to public CLI/MCP/REST behavior, stored
  vault conventions, or required environment semantics.
- **MINOR** for additive public behavior.
- **PATCH** for compatible fixes and docs.

## Pre-release checks

CI's Full tier runs the whole test suite. Run the rest from the repo root:

```bash
uv sync
uvx ruff check .
source infra/tool-versions.env && node scripts/openspec_strict_gate.mjs -- npm exec --yes @fission-ai/openspec@$OPENSPEC_VERSION --
uv run evermatter demo --json
uv run python scripts/generate-capabilities.py --check
uv build
```

After a release with GHCR publishing enabled, smoke the published image:

```bash
docker run --rm ghcr.io/substrate-systems/evermatter:latest demo --json
```

Optional host-specific checks:

```bash
uv run python -m evermatter doctor --profile hybrid
uv run python -m evermatter doctor --profile media
uv run python -m evermatter doctor --profile remote
```

Run the optional checks only on machines configured for those profiles. `media`
expects the media extra plus Tesseract; `remote` expects OAuth and public-url
environment variables.

## Rolling a release onto a running service

Use `scripts/deploy.ps1 -Version X.Y.Z` rather than upgrading by hand. It resolves the
service interpreter from NSSM instead of assuming the current checkout, gates on `doctor`,
and verifies the running server actually reports the requested version before claiming
success. See [deployment.md](deployment.md#deploying-a-new-version).

Two release-time hazards it exists to catch:

- **The checkout is not necessarily the deploy target.** A wheel-backed service venv can sit
  beside a checkout whose `uv sync` has no effect on what runs. `/health` now reports
  `install_source`, so this is visible rather than inferred.
- **The CUDA pin does not survive a PyPI upgrade.** `[tool.uv.sources]` is repo
  configuration and does not travel with the published wheel, so upgrading a PyPI-backed
  venv silently swaps the pinned `+cu132` torch for the default CPU wheel. The deploy fails
  on that regression; pass `-AllowCpuTorch` on hosts that are intentionally CPU-only.

### Managed Linux service: what to check after the handoff

On a managed Linux/WSL unit, `bash scripts/upgrade.sh` stages the release and
hands off through the standby sequence: the candidate warms beside the worker
that is still serving, and only then is ingress paused, drained and cut over.
The script prints the handoff record. Check three things in it:

- `standby=ready` — the candidate warmed. `discarded` names the component it was
  waiting on and means the upgrade fell back to a cold replacement; the endpoint
  was still served throughout, but the first writes afterwards will be slower.
- `migration=skipped(declared_none)` — the target declared no state migration, so
  the offline migrator did not run. `ran` is expected when the release changes
  the state descriptor set.
- `snapshot=current` — the checkpoint the standby proved was still the one on
  disk at promotion. `rebuild-after-promotion` means the re-proof failed and the
  coalesced rebuild path is repairing it; expect slower first writes.

A non-zero `adoption.residue` in `/health/ready`'s `cutover` block is normal for
an upgrade during traffic: the standby adopted the pages the outgoing worker
left deferred and queued them for incremental repair. Reads that require a
current projection keep refusing until that repair drains, which it does in the
background without a client call.

Then confirm `/health/ready` reports `status: ready` with `cutover.standby` false.
The budgets and the full sequence are in
[managed-service-upgrades.md](managed-service-upgrades.md#the-standby-sequence).

Record warm recall latency after readiness. This records the live state and
does not gate the release. Keep live queries outside the repository.
The [latency reference](../benchmarks/recall-latency/README.md) defines the case
file, count source, contention rule and content-free summary schema.

1. Prepare a private live case file with forty queries for each declared series; the file stays on the served host.
2. Run the gate's `--corpus-counts` mode against the served vault; it writes actual counts in buckets of 500.
3. Run `--served-url` with `--live-cases`, `--live-corpus` and `--output`; the summary records passed, failed, refused or not measured.
4. Run `--validate-summary` against the summary; validation rejects content fields before publication.
5. Upload the summary as `recall-latency-live-cell-YYYYMMDDTHHMMSSZ.json`; the latest attempt supplies the release's live state.
6. If the state failed or refused, open an issue naming the release, series and failed stage rows; follow-up blocks nothing.

Use the release's existing upload path, with `TAG` and `RECALL_SUMMARY` set to
the release tag and the validated summary file:

```bash
gh release upload "$TAG" "$RECALL_SUMMARY"
```

A release without an attached live summary remains not measured. Preserve a
refused attempt beside a later repeat. Never publish the live case file.

After a new tag, compare `benchmarks/recall-latency/accept.json` with that tag.
If the record names an older tag, remove it in a pull request unless the next
accept record replaces it first. An expired record excuses no paired regression.

### Semantic-authoring migration note

This release tightens new in-process writes of active compiled notes. New active
creates, replacement successors, and inactive-to-active transitions now need at
least one valid, non-empty compact or rich semantic unit. Inactive drafts remain
allowed, existing pages are grandfathered for unrelated edits, moves retain that
status, and direct-editor changes are preserved and reported as debt. Tier-2
create, overwrite, and append operations evaluate the complete resulting
Markdown under the same rule. Call the intended writer with `validate_only=true`
to receive `missing_semantic_unit` or `empty_rich_unit` remediation without
mutation. See [first-class semantic language](semantic-language.md) for the exact
versioned grammar, applicability predicate, exemptions, and remediation.

The richer heading parser now keeps deeper headings inside their parent rich
unit and excludes recognized blocks with no substantive body. Its parser/index
version bump invalidates stale derived rows; it does not rewrite Markdown. After
an upgrade, follow the [derived-state rebuild guidance](deployment.md#deploying-a-new-version).

### Lifecycle status registry: downgrading below this release

The release that adds the lifecycle status registry lets the activation manifest
record a page `status` and its `class_at_activation`. An older release accepts
only the four original page fields, so it refuses a manifest that records either.

Do not skip step 3. If you skip it on a vault whose manifest records a page
`status`, every write on the older release refuses with
`ACTIVATION_MANIFEST_INVALID` until you delete the file.

1. Downgrade the service to the older release.
2. Open `Knowledge Base/_Schema/semantic-activation.yaml` in the vault.
3. If a page entry in that file records `status`, delete the file.
4. Make one ordinary write.

The older release prepares its own manifest on the first write that needs one,
and writes stop refusing. The new manifest takes the corpus at that moment as
its activation baseline.

### Composite record references: downgrading below this release

The release that adds composite record references lets a collection manifest
hold `key` in a field's `references` declaration. An older release accepts only
`collection` there, so it refuses a manifest that holds `key`. Several readers
parse every manifest of the vault, so one such manifest affects page citations,
inspection and index seeding across the vault, not only the one collection.

Before you downgrade the service below this release:

1. Find each collection whose item schema has a field with `references` that holds `key`.
2. Revise each of those collections so that the field no longer holds `references`, or points at a target with one natural-key field and no `key`.
3. Downgrade the service to the older release.

The older release then reads every manifest. A collection that you revised
loses its composite reference, and its field keeps the text it held. After the
upgrade, declare the reference again.

### Parts in projected search: downgrading below this release

The release that adds the parts of a long Source to projected search refreshes
the governed catalog of an enrolled vault when the service starts. The refresh
writes the catalog rows at store version 3, which holds the part text. An older
release reads only store version 2 and cannot rebuild a catalog that it cannot
read. On an older release, an enrolled vault serves no projected search, and
every content write refuses with `GOVERNANCE_CATALOG_PUBLICATION_BLOCKED`.

Do not downgrade the service of an enrolled vault below this release. The same
failure occurs on a replica that runs an older release than the replica that
refreshed the catalog. If a service or a replica runs an older release:

1. Upgrade that service or replica to this release or a later one.
2. Make one ordinary write.

The write succeeds, and projected search answers again. The upgraded release
reads the refreshed catalog as it is, so no rebuild step is necessary. A vault
that is not enrolled in governance has no governed catalog, and a downgrade
does not affect it.

### Committed inbox items and finished items: downgrading below this release

This release saves two kinds of plan item that an older release refuses:

- a promise in the inbox: `horizon: inbox` and `commitment: committed`, without
  a parent;
- a finished item that keeps any commitment and horizon: `status: completed`
  with a commitment other than `committed`, or with `horizon: inbox`.

It accepts both from any caller, from its first day. An older release refuses
such an item when it reads it. Every query of that plan fails there, and so does
every edit of that item. In a plan kept as files, every other write of the plan
fails too. Other plans still work.

Do not downgrade the service below this release when a plan holds an item of
either kind. A plan in which somebody finished an inbox item usually does.
If an older release runs, upgrade the service to this release or a later one.
The plan then answers again. The stored items are unharmed, and nobody has to
change one.

### Shared original storage: downgrading below this release

The release that adds shared original storage starts each new archive in shared
storage at its first service start. A standalone server and a Cloud cell turn it
on themselves. A managed worker turns it on once its launcher supports the
format. A converted archive also uses shared storage. A release without shared
storage refuses such an archive, because the archive's state records the format.
A copy of the Knowledge Base without that state opens in an older release with
its shared originals missing. An existing archive keeps ordinary storage until
its owner converts it, so this floor does not apply to it.

Before you downgrade the service of an archive:

1. Look for `_Originals/format.json` in the archive's Knowledge Base.
2. If the file does not exist, downgrade as usual. This floor does not apply.
3. If the older release then refuses the archive, upgrade the service again.
   A start or a conversion that did not finish turning on shared storage left
   the format recorded.
4. If the file exists, do not downgrade the service. Fix forward instead.
5. If the archive must move to an older release, make a compatibility export
   ("Export for a release without shared storage" in `docs/deployment.md`).
6. Restore that export with the older release.

The older release serves the restored archive, with each original as an
ordinary file at its filing's path.

### Saves by the Rust core: downgrading below this release

The release that adds the switches of the save core can also rebuild the derived rows
that the core wrote. An older release cannot: it does not know that the core
saved anything, so what the core may have stored wrongly beside a page stays.

Before you downgrade the service below this release:

1. Run `evermatter status --vault <your vault>`. When no line begins with
   `save_core` or `save_rebuild`, downgrade as usual. This floor does not apply.
2. Run `evermatter save-core off`. Python makes every save from then on.
3. Keep the service running until the same status shows
   `save_rebuild store: completed`. If it names an error or a page that it left
   out, repair that first.
4. Downgrade the service.

If the service was downgraded without these steps, upgrade it again, run them,
and then downgrade. Notes keep their text in every case, and the switch does not
change the text of a note.

## Commit convention

Release Please reads Conventional Commit messages after the latest release tag:

- `fix: ...` -> patch release
- `feat: ...` -> minor release
- `feat!: ...` or a `BREAKING CHANGE:` footer -> major release

Use scopes when helpful, for example `feat(doctor): ...` or
`fix(media): ...`. `docs:`, `ci:`, and `chore:` are hidden from the public
changelog by default and do not drive releases unless they include a breaking
marker.

GitHub squash merges use the pull-request title as the resulting commit header,
so the `Conventional Commit title` PR check validates this exact shape:

```text
<lowercase-type>[optional scope][!]: <non-empty description>
```

For example, `fix(release): preserve parsed squash commits` and
`feat(api)!: replace the response contract` pass; `Fix the release pipeline`
does not. Any lowercase Conventional Commit type is parseable, but only the
non-breaking types configured in `release-please-config.json` drive a normal
version bump or receive a named changelog section. A breaking `!` on any
parseable type can drive the configured breaking-release bump.

The `main` branch ruleset must require the `Conventional Commit title` status
check. Without that repository setting, the workflow reports an invalid title
but GitHub does not block the merge. To check a title locally, run:

```bash
python scripts/check_pr_title.py "fix(release): preserve parsed squash commits"
```

## Release flow

Pull requests, draft or ready, run the partial tier without its core and harness
shards. A pull request runs the test modules that it adds or changes instead,
and the repository-wide guard modules that `tests/pr_guard_modules.txt` lists:
core modules on Python 3.11, the supported floor, and on 3.13, and harness
modules on 3.11. A pull request that changes `src/` also runs, on 3.11, the core
tests that `scripts/test_change.py` finds most likely to break. A module belongs in that list when it guards an invariant that
a change elsewhere can break, and it stays cheap. Docs-only pull requests narrow
the tier to the tests that read docs. Every push to main runs all core and
harness shards on Python 3.11. A failure that only those shards or the Full
tier catch is fixed forward on main. When the required gate fails on a push to
main, one open issue labelled `ci-main-failing` names the run and the commit,
and a later green push run closes it.
Full coverage runs only on schedule or dispatch, on main or on a source branch
on request. It covers Python 3.11 and 3.13, every specialized Full job, and the
latency gate. Paired recall uses four
raw case shards per series and one complete-series comparison. Each shard
retains the full corpus and both arms of every assigned case. Discovery pins
the release baseline once; aggregation refuses incomplete or mixed fragments.
The instrument check runs once before fan-out, and sampler elapsed records
remain distinct from complete-series verdicts. New CI timing remains unverified.
No workflow runs the MCP read latency comparison. Run it by hand with
`scripts/mcp_read_latency_gate.py`; a Full run ends when its required gate passes.
Release metadata keeps its targeted checks backed by source evidence.

One scope job selects the CI policy: Full runs only on schedule or dispatch.
After its required gate passes, a Full run retains `full-ci-evidence-RUN-ATTEMPT`
with the actual checkout commit and Git tree. The selector verifies repository,
workflow, issuer gate, full scope, and the tested commit. It compares that tested
tree with merged main. Release evidence is a Full run on main or on the release
cut, or a retained receipt from an earlier Full run on the pull request's head
whose tree equals the merged tree. Identical
trees reuse proof after squash; a changed tree, expired receipt, or incomplete
proof uses the Full fallback. Legacy receipt-free evidence remains eligible only
for a scheduled or dispatched Full run at its exact main commit. A feature
branch cannot dispatch Full (`release_evidence.py scope` refuses it), so new
evidence comes from main, the schedule or the release cut's own Full run.

A retry can inherit an earlier successful gate. The receipt keeps its issuing
attempt and names the latest successful attempt separately. Qualification does
not rerun Full solely because a retry copied the successful gate.

Releases start on their own. The `release schedule` workflow runs
`python3 scripts/release_cuts.py schedule` when a Full run on main passes (the evidence
callback in `release evidence automation` dispatches it), and four times a day as a backstop,
because GitHub drops most scheduled runs in this repository. It starts nothing while a controller
run is unfinished or an open cut's Full run is running. It resumes an open cut that no run
is working on. Otherwise it starts the cut controller from the `pick-source` commit when
that commit has reusable Full evidence and a commit since the last release's source would
appear in the changelog, as release-please's own parser reads it
(`scripts/release_changes.cjs`), and when the last release landed at least
`RELEASE_MIN_HOURS` ago (a repository variable, 10 by default, so about two releases a day;
0 turns the hold off). A held cut waits for the next trigger after that time.
Its run summary states the decision and the reason. To ship an urgent fix sooner:

1. Wait until the Full run on main that includes the fix succeeds.
2. Dispatch `release schedule` with `urgent` checked.
3. Check that the run summary's `source` is the fix's commit or a later one.

An urgent dispatch skips only the hold. It still cuts the newest commit with Full evidence,
so a dispatch before the fix's Full run passes releases an older commit without the fix. Set the repository variable `RELEASE_SCHEDULE` to
`off` to stop scheduled cuts.

A release is out when the `release-please` run on its tag succeeds: the GitHub release is
created earlier, before assets, PyPI and images. Read it with
`gh run list --workflow release-please.yml --branch <tag> --json conclusion` or check the
PyPI version. The manual steps below still start or resume a cut by hand.

Select one merged source commit. The controller creates `release-cuts/<source>`
at that commit and runs the pinned Release Please action against that branch.
Later main commits do not change the selected source. Main remains available
for normal merges and PR pushes.

1. In a checkout of this repository, pick the source; expect one full commit identity.

```bash
source_commit=$(GH_REPO="$(gh repo view --json nameWithOwner --jq .nameWithOwner)" python3 scripts/release_cuts.py pick-source | jq -er .source)
```

`pick-source` picks the newest main commit since the last release that has
successful Full evidence the cut can reuse. Its JSON names that evidence run.
When no such commit exists, it picks main's tip and prints `"evidence_run": null`,
and the cut runs its own Full fallback. Later main commits wait for the next
release. To release main's tip regardless, set `source_commit` to main's head.
The merge queue workflow keeps that evidence recent: after each landing on main
it dispatches Full on main when no Full run on main or on a cut is running or
has tested main's tip, no release-evidence run (such as an open cut's controller)
is in progress, and no Full run on main started within `FULL_EVIDENCE_HOURS` (a
repository variable, default 4; `0` turns it off) since the newest release
reconciliation. So the first landing after a cut finishes usually starts the
next Full.

2. Start or resume the cut; expect one controller run on main for that source.

```bash
gh workflow run release-evidence-automation.yml --ref main -f source="$source_commit"
```

3. Read the controller and publisher summaries; expect separate source, Python, image and consumer states.

This is one operation. The controller creates the proposal, regenerates packages,
retains the selected head, qualifies evidence, merges, tags, reconciles and dispatches
publication. It reads App credentials only from the main-scoped `release`
environment. `RELEASE_AUTO_MERGE=off` stops landing and native tag creation.

The controller reuses authentic Full evidence for the source or an identical
tested tree. It reuses an existing matching Full run before requesting one fallback
on the stable cut branch. A retained intent prevents duplicate fallbacks.
The intent stays on the cut PR and binds its source, checked head, check policy
and Full producer. A nightly run without a cut intent cannot merge or tag.

Cut branches inherit main's configured required check contexts and integration
identities. Missing checks remain pending. An empty policy, a failed policy read,
a failed check or another App's check cannot authorize a merge.
A checkpoint retains pointers; it supplies no accepted proof. Every unaccepted
retry derives the version and predecessor from immutable commits, authenticates the
exact Full producer, and reads current required contexts and App identities.
After squash, the guarded publisher uses Release Please 17.6.0's native release
operation. Its mutation boundary checks the actual candidate's tag, version and
squash against that authenticated identity. A conflicting tag stops without a rewrite.
Accepted main origins retain authority when temporary proof expires or policy changes.

The metadata tier checks the Cloud packages, committed Claude plugin content,
selected plugin version, lockfile and configured version updates. An allowed
JSON path permits only the maintained updater's version changes.

After the squash, the controller verifies its sole parent and checked tree before
Release Please creates the native tag. It then opens a main PR that patches current
metadata and regenerates packages from current main. The PR preserves intervening
product changes and dependency selections. The controller compares the prospective merge tree with regenerated outputs from
that same main revision. Unrelated main advancement needs no refreshed checks.
A conflict or different generated tree refreshes only reconciliation.
The controller checks the actual squash against its actual parent and repairs a
raced result before it declares reconciliation complete. It retains the source's
Full evidence throughout. A resumed older cut preserves a newer accepted version
and source boundary.

The reconciliation records `last-release-sha` as the selected source, not the later
metadata commit. The next source must contain this reconciliation and its published
manifest version. Before a new cut, authentic Full can supply the generated-package
proof only when its receipt names the current package-check contract. That contract
covers the lock, Cloud output and committed plugin content, manifest and selected version.
Otherwise, a local projection prevents an unfinished repair from starting another
Full run. A wrong rejection delays only that cut and costs one local package check.
The isolated release commit stays outside main ancestry so the
next native scan can reach that source boundary. Only cuts and reconciliation
serialize.

The write-once record at `.github/release-cuts/<tag>.json` binds the source,
reviewed head, squash, trees, version, Full producer, required checks and predecessor.
The publisher reads it from an explicitly fetched main revision before publishing.
It rejects changed, deleted or replaced records. Legacy releases retain their
main-ancestry path. Accepted records remain available after temporary Actions
artifacts expire; recovery still verifies original distributions and image evidence.

Retry the same source when a controller run stops. A retry after tagging keeps the
same version, tag, squash and Full producer. Changed cut content, tag conflicts and
conflicting immutable bytes stop that cut. Temporarily missing graph or check state
remains pending during bounded observation. A missing Full dispatch after an interrupted
request remains visible; investigate that request rather than dispatching another fallback.

Record the source-ready event, main advancement, exact Full producer, Python
qualification, all-image qualification and consumer verification separately.
Ready-to-artifacts time includes queueing and retries. Publication time cannot
replace a missing consumer timestamp.

### Turn acceptance on

1. Create the environment `release-acceptance` under Settings > Environments.
2. Limit its deployment branches to `main` and `release-cuts/*`. GitHub creates a missing environment without this limit, so do this before the first run.
3. Under Settings > Rules, create a branch ruleset for `release-cuts/*` that restricts creations, updates and deletions. Let only the release App bypass it, as the `release tags` ruleset does. Without it, anyone who can push could open the environment from a branch of that name.
4. Run `claude setup-token` on the subscription that pays for the runs.
5. Store the token in the environment as the secret `ACCEPTANCE_CLAUDE_CODE_OAUTH_TOKEN`.
6. Dispatch `acceptance.yml` on `main`, and read each journey's status in the artifact's `summary.json`.
7. Dispatch it on `main`, each time after the last run has ended, until ten runs have graded every journey. Runs on `main` never decide a release.
8. If a journey failed in more than two of the ten, fix the journey or the product before you go on.
9. Set the repository variable `RELEASE_ACCEPTANCE` to `on`.

Expected result: the next cut starts an acceptance run, and its release page states the result.

### When acceptance stops a cut

A cut starts the acceptance journeys (`.github/workflows/acceptance.yml`) beside Full and waits for their result.
While a journey is not settled it starts another run without you, up to three runs for one source. While a stopped cut
PR is open, no other source can be released. The controller's error names the journeys and the cause:

| The error says | Do this |
|---|---|
| `acceptance failed` | Choose another source (below). Two failed plays are final for this one. |
| `ran out of time` or `one failed play` | Treat it as a failure of the product until a local play of the journey shows otherwise. If one does, dispatch `acceptance.yml` once more on the cut branch. Otherwise choose another source. |
| `could not grade` | Read `journeys/` in the artifact. If no step of any journey was graded, play one journey locally with the same login. If the login fails there, renew the secret, dispatch `acceptance.yml` on the cut branch, and retry the same source. If some steps were graded, play the journey locally, fix the runner on `main`, and choose another source. |
| `not run` | Read the acceptance run's job log, which shows a failed install or a missing secret. Repair the secret and retry as above, or fix the workflow on `main` and choose another source. |
| `spend cap` | Change `BUDGET_USD` or the opted-in journeys on `main`. Choose another source. |
| `evidence is pending` | Retry the same source when the acceptance run ends. If no run is listed for the cut branch, dispatch `acceptance.yml` on it first. |
| `did not start the acceptance run` | Retry the same source. |

To choose another source:

1. Read the failed steps in `journeys/` in the run's artifact, and play the journey locally.
2. If the product or the check is wrong, land the fix on `main`.
3. Close the cut PR.
4. Select a later source once Full has passed on it. After a chance miss, any later source will do.

Expected result: the new cut starts its own acceptance run.

If releases keep saying that the model provider did not serve a journey, check the usage left on the token's account. An
empty account and an outage read the same in public.

To release without acceptance, set `RELEASE_ACCEPTANCE` to `off` and retry the cut. It then proceeds, and the release
page says that acceptance is unavailable and what its runs left unsettled. A source with a failed journey still stops.

### Migration and rollback

Deploy the controller between releases and close the stale main release proposal.
Main pushes then create neither release proposals nor releases; they retain artifact
recovery. Existing published tags and recovery evidence remain unchanged.

Set `RELEASE_AUTO_MERGE=off` to stop new landing. Finish or explicitly abandon an
unpublished cut before selecting another. Preserve every tag, accepted origin and
published byte after publication starts. Keep isolated-origin verification available
when disabling new cut creation. No repository-wide delivery hold is needed.

The publisher builds or recovers the wheel, sdist, and Cloud archives from the
tag. It publishes missing enabled artifacts. Python qualification runs after
`build-artifacts` and `publish-pypi`; it does not depend on image jobs or the
whole workflow conclusion. A skipped PyPI job can qualify when complete matching
distributions were already present.

The `release-notes` job publishes each release's user notes. Nothing waits for it: when it fails, the
job and the workflow run are red and no package, image or rollout stops. A red run counts toward the
plan's failed hand-off runs for its tag only when it is a dispatch run on that tag, which a push starts
only when the tag misses another artifact. A real run on main gives its notes to each release published since
the start of the previous UTC month that has no `release-notes.json`: it reads the release list 100 a page
until a page holds only releases published before that start (the list is in version order, not in publish
order), and builds only the releases that lack the file. One run handles at most 40 releases, to keep the
repository's shared GitHub token budget: the release a dispatch names first, then the oldest first. It says
how many wait, and the next run takes them. A `workflow_dispatch` run on main also takes its `tag` input,
whatever its age, which heals one named older release; the run says why when it leaves that release alone. When
a newer real run replaces the waiting one, the replaced run's named tag can be dropped, so the operator
dispatches again when the job shows cancelled. A real run on a release tag never sweeps: it serves its own tag
alone, and only when that tag lacks the file, because its code may be older than main's and the file and the page
section are permanent. For each
release the job reads the notes from the release tag's tree and writes the file with the code of the run
that heals it: a run on main has main's code and a run on the release tag has that tag's code, so a healed
file has the schema of that run's code, not always the newest. The file holds only that release's entry from
`scripts/user_notes.py generate`, in the notes file format of `src/evermatter/release_notes_format.py`, and an
empty `releases` list when the release has no notes. A missing file therefore means the notes are missing,
never that there are none. The job writes a "What's new" section at the top of the release page before it
uploads the file, so a release that has the file has its page. A marker comment makes the write happen
whenever the marker is absent. The upload is `release_recovery.py upload-file`, which adds the file when it
is missing and refuses to replace a published file with other bytes; that refusal fails this job and stops no other. A
run writes to GitHub only when the plan's `notes_publish` output is true: the run is not a dry run and
runs on main or on the release tag. A dispatch from any other ref builds the notes of its own tag and
writes nothing, as a dry run does, so code that no review has passed uploads no file. Runs that write
nothing and runs that write use separate concurrency groups. `released_on` is the date of the release tag; a consumer places a release in a month by
its GitHub publish time.

The read engine is a package of its own, `evermatter-core`, with the version of the main package and one wheel for
Linux on x86_64 and one on aarch64. The `build-engine`, `keep-engine` and `publish-engine` jobs start after the main
package is on PyPI, and no other job needs them. When one fails, the run stays green, the other platform keeps its
wheel, and a service without the engine uses Python as before. `keep-engine` puts each new wheel on the GitHub release,
and `publish-engine` sends PyPI the release's copies. A retry therefore publishes the wheels of the first build, and it
builds only a platform that has no wheel on the release. The plan summary has a `read engine` row. A push never starts
a publish run for the engine alone, so after a failure run
`gh workflow run release-please.yml --ref main -f tag=vX.Y.Z`.

The plan compares each file on PyPI with the release's copy. When one differs, the `engine-differs` job fails the run
and names the file, the engine is not published, and the other jobs go on.

#### The read engine of a service

On Linux, every install and every upgrade, an unattended one too, fetches the engine of the release that it installs
and puts it into a folder of that release. Nothing is to be done by hand after an upgrade. The step takes a wheel only
when PyPI names this repository's release workflow as its publisher. It compares the wheel's hash, builds nothing, and
checks that the program names the same release. It starts nothing and changes no setting. An engine that is there stays until
another one can take its place, unless it names another release. One step runs at a time.

When the step fails, the install or upgrade goes on, and Python answers every read. `read_engine` in the service status
then says `absent` with the reason:

| Reason | Meaning |
| --- | --- |
| `no_wheel` | PyPI has no wheel of this release for this processor. The wheels follow the main package, so an upgrade right after a release can come too early, and the service then tries again. |
| `index_unavailable` | PyPI could not be reached, or gave no usable answer, or the proxy's setting is no valid URL. |
| `publisher_unproven` | PyPI does not name this repository's release workflow as the publisher of the wheel. Find out who published it before you use it. |
| `install_failed` | uv could not fetch or unpack the wheel, or its hash differs. The output of the upgrade has uv's message. |
| `wrong_version` | The program does not start, or it names another release. |
| `not_installed` | The step did not run to its end. |

The wheels do not go to PyPI before the main package: a build that waits for a runner, or fails, would then hold up the
release. So a service that has the engine switched on, with its memory grant, and finds none tries again by itself:
15 minutes after the worker's start, and then three more times within a day. The launcher starts the engine as soon as
it is there. A service without the engine switched on tries at its next upgrade only. To try at once, set `python` to the interpreter of the running release, which is
`active.python` in the answer of `evermatter.service_upgrade --status` ([service upgrades](managed-service-upgrades.md)),
and run the step alone:

```bash
"$python" -I -m evermatter.read_engine_install
```

The engine runs only once the service's owner has switched it on. That takes two things, once:

- **The launcher's version.** The launcher starts the engine and the door, and an upgrade with a handoff replaces only
  the worker. `<launcher-python> -m evermatter --version` must name 0.259.0 or later for `shadow`, and 0.260.0 or
  later for `on`. The status of a launcher before 0.259.0 has no `read_engine` entry. With a launcher of 0.259.x, a
  worker of 0.260.0 or later and a command that is `on`, the worker answers every read, and the status says to refresh
  the launcher. Once the worker serves the release that you need, `bash scripts/upgrade.sh --refresh-launcher` gives the
  launcher the same one ([refresh the launcher](managed-service-upgrades.md#refresh-the-launcher-unattended)). An upgrade
  alone leaves the launcher one release behind.

  When both are of 0.259.x, nothing holds `on` back: the engine's replies are served, and nobody compares them. So before
  you roll the worker back to 0.259.x under such a launcher, set every command to `shadow` and restart the service.
- **The settings.** They belong in [the service environment file](managed-service-upgrades.md#the-service-environment-file):

  ```ini
  EVERMATTER_READ_ENGINE=shadow
  EVERMATTER_READ_ENGINE_MEMORY_MB=<the memory that the engine may use, in MiB>
  EVERMATTER_READ_DOOR_READ_MEMORY=shadow
  EVERMATTER_READ_DOOR_RECORD_MEMORY=shadow
  EVERMATTER_READ_DOOR_ASK_MEMORY=shadow
  EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT=shadow
  EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT_REST=shadow
  EVERMATTER_READ_DOOR_ASK_MEMORY_REST=shadow
  EVERMATTER_READ_DOOR_RECORD_MEMORY_REST=shadow
  ```

  The last seven are for page reads, records queries, searches and recalls, and then for recalls, searches and records
  queries over REST. A command without its line is off, and `ASK_MEMORY` does not switch the searches over REST. The
  launcher and the worker must both be of a release that has the command's setting.

  Over REST the door answers only the searches that the hook of a coding agent sends to `/api/search_memory`. It gets only the queries and title lookups of `record_memory`. A launcher of an earlier release offers
  it the saves too. The door passes them on, but one that hangs makes such a save wait. So refresh the launcher before you
  set `EVERMATTER_READ_DOOR_RECORD_MEMORY_REST=on`.

  Without the memory grant no engine starts, and the status gives the reason `no_memory_grant`.
  `EVERMATTER_READ_DOOR_MEMORY_MB` limits the door and has a default.

  For page reads and records queries alone a small grant is enough. For searches and recalls it has to hold the query
  encoder for text, the one for pictures if the service searches pictures, the vectors of all pages and pictures, the
  words of the pages, and 128 MiB for the requests themselves. The encoders take about the size of their model files.
  The vectors and the words grow with the vault. Leave room above that sum, because the service ends an engine that
  uses more than its grant (`memory`). `rss_bytes` in the engine's status says what it uses. The status names two
  reasons for searches and recalls that go back to Python:

  - `memory_grant`: a part that they need does not fit. Give the engine more memory and restart the service.
  - `warming`: that part is still loading. This ends by itself, normally soon after a start.

The launcher reads the settings only when it starts, so restart the service afterwards. Until then the status says
`decided_at_service_start`. After that, no restart is needed: the launcher starts an engine that comes later, and
changes to the one of the next release. A launcher of 0.259.x still looks for an engine only when it starts.

The service runs only the program in that folder and imports nothing from it. A folder that you only delete comes back
with the next try or upgrade.

**On, and back.** In `shadow` the engine answers nobody, and the status counts how its replies compare with Python's.
`blocks_a_switch` under `this_release` names what still forbids a switch. `if_on_ms` says how long callers would have
waited at most with the command `on`, for each of four time limits, and `worker` in it how long they did wait. The time
to write the receipt is not in it, because a copy writes none. The limit of this release is 2,000 ms (`budget_2000`) for
searches and recalls over MCP, 1,000 ms (`budget_1000`) for page reads, records queries and searches over REST
(`ask_memory_rest`), and 300 ms (`budget_300`) for the recalls over REST that the hook of a coding agent makes
(`activate_context_rest`). `means` names the limit of the
command, and no setting changes it. Switch a command on only when, in `if_on_ms` under `this_release`, the `p95` of its
limit is under one second, and neither it nor the `p50` is above that of `worker`. Design D10 of
`move-the-evermatter-core-to-rust` names what else to look at first, such as the memory of the door.

Use `this_release` for one command and the current `judge`. Wait for the ingress to send any
`not_yet_counted` losses with its next copy. A gap across a restart leaves that interval unproven.
Keep the canary separate. `answers` counts what the engine answered in shadow and every selected sample. A read
that it handed back is no answer, because Python answers its caller. The count says nothing about requests that
bypassed the door or served replies outside the sample.

Require at least 1,000 full comparisons of at least 100 different requests, with no blocking difference.
Check `same.count * 1000 >= (same.count + differs.count) * 999`. The share beside it, `not_wholly_compared.share`, is of the
`answers`. It includes lost samples, unproven titles and replies with even one unchecked part, and stays at or
under one in ten. Look at its reasons before a switch: nobody knows whether those answers were right. A
replay on a copy has them too, because saves run among its requests. A successful retry gives no extra
match and leaves the original timing in place.

When reading the store directly, select the same release, command and judge in both `reads` and
`judged_tallies`. Count original rows (`retry_of IS NULL`) and the tally counts where `class = ''`.
Exclude canaries, non-owner requests, non-reads and requests the worker never dispatched. Earlier rows and
the old `tallies` table remain readable. They give a new judge no credit. Keep a rare command with Python
until its evidence meets the rule.

*Evidence from a replay.* You need no shadow on the service that people use. The spec `core-command-cutover` of
`move-the-evermatter-core-to-rust` defines the proof, from *A read command needs three results to switch* on. To get it:

1. *Make the copy* by steps 1 to 14 of [Rehearse a release on a
   copy](managed-service-upgrades.md#rehearse-a-release-on-a-copy). `scripts/managed_install_rehearsal.py` makes the same
   copy, but it cannot yet take other settings or keep a copy that passed. Install the published package and engine that
   your service runs, and compare their hashes. Before the first start, delete `.read-door-shadow.sqlite` with its
   `-wal` and `-shm` files from the copied state, because it holds the counts of your service.
2. *Set it up.* Do not copy the live environment file. Add to the recipe's template, by name, each setting of your service
   that changes a reply, its time or its memory, and the settings above with the command in `shadow`. The template turns
   the search by pictures off (`EVERMATTER_DISABLE_CLIP=1`), so set that line as your service has it.
3. *Compare.* Send the requests and the saves, with the restarts among them. Every recall that you send is a written
   one, because the service keeps no turn. Repeat each save and the read after it until the pair is fully compared. No
   tool of the product does this yet, nor writes the replay's report. Then save the answer of
   `evermatter.service_upgrade --status` for the copy. This is the result file. The report decides, together with the
   rules above for `read_door.door.shadow.<command>.this_release` in that file. `too_many_not_compared` may stand there
   only when the report shows that the replay's own saves made those pairs incomparable.
4. *Serve.* Set the command to `on` on the copy, restart it, and run the session of the third result.
5. *Check what neither file decides*: the corpus result, each pair after a save that the report names as not compared,
   the memory of the door after the replay against its limit, each `governance` difference, also those that `undecided`
   counts, and each difference that a shadow on your service found in any release. Such a difference forbids the switch
   until it is explained and repaired, or shown by name not to be the engine's.

When the copy differs from your service, the result says nothing about your service, and you need another replay.

After the switch, the status of your service warns `not known yet` until its samples reach the numbers in that release.
It does not know of the replay. The door serves the command all the same.

1. *On.* Set the command's own setting to `on` and restart the service. Switch one command at a time. What
   `blocks_a_switch` names is a warning: the service serves a command that is `on` without that evidence, and the status
   says so.
2. *Off at once.* If you see a wrong reply, give the command back to Python with one call and no restart:

   ```bash
   curl -fsS --unix-socket "$socket" -d 'withdraw read_memory' http://localhost/internal/read-door
   ```

   `$socket` is `read_door.socket` in the answer of `evermatter.service_upgrade --status`. The other commands
   are `record_memory`, `ask_memory`, `activate_context`, `activate_context_rest`, `ask_memory_rest` and
   `record_memory_rest`. The answer lists the command under `withdrawn`. This holds
   after a restart too, for the rest of the release. The service does the same by itself when it finds and confirms a
   wrong reply.

   The next release starts with that command in the shadow, although its setting says `on`. It serves the command once
   `blocks_a_switch` for that release is empty and no difference in what a caller may see is still undecided, or once you
   post the name (step 3). Until then the status names the command, the release that gave it back and what still forbids it.

   A 503 means that the service did not keep this: a door that starts again would serve the command. The running door
   has stopped serving it, and the status names the command under `withdrawn_unkept` as long as that lasts. A door that
   still starts serves nothing yet, and its status names no command. Repeat the call until it succeeds.
3. *On again.* Post the name alone: `-d 'read_memory'`. The evidence for that is a new replay with the release that your
   service runs.
4. *Off for good.* Set the command to `shadow` or `off`, or remove `EVERMATTER_READ_ENGINE`, and restart the service.
5. *Delete what the comparison kept.* `.read-door-shadow.sqlite` in the vault's state folder holds the requests whose
   replies differed, without what looks like a credential. Of a turn, a conversation and the people and speakers of a
   search it holds only the length. Once every command is `off` and the service has restarted, delete it with its `-wal`
   and `-shm` files. That also clears every withdrawn command and every count.

The `python-qualification-RUN-ATTEMPT` artifact and job summary identify the tag,
source, exact producer artifact, wheel and sdist hashes, and qualification time.
The build job records its original attempt as an output. Qualification keeps
that identity when GitHub carries a successful build into a later retry.
The receipt reports the verification attempt separately. Manual qualification
uses `--attempt` for the original build and `--verification-attempt` for the
publication retry to inspect. Verification defaults to the original attempt.
The helper verifies actual bytes from the producer, GitHub Release, and PyPI.
It retries missing PyPI distributions with a bounded backoff
(`PYPI_OBSERVATION_PAUSES` in `infra/scripts/release_recovery.py`, five minutes
in total). Conflicting immutable bytes fail immediately.

Python qualification leaves images unqualified and consumer verification
unverified. It grants no installation or rollout authority. Report source-ready
to Python-qualified latency from the recorded timestamps. Report ready-to-artifacts
latency only after Python and all required images qualify. Keep consumer installation
and rollout as a separate boundary. Report ready-to-production latency only after
the deployment owner supplies consumer verification and its timestamp.
Publication time cannot replace missing consumer evidence.

Every later push to `main` checks the newest release again and hands any missing
artifact to a run on its tag. Recovery verifies filenames, hashes, original image evidence, and each discovery
tag. It preserves published bytes and tagged digests. After three failed publish runs on one tag, pushes stop handing
that tag off.

### Publish a release by hand

A tag released before this workflow existed refuses the hand-off. For any other
tag, use these steps:

1. Run `gh workflow run release-please.yml --ref main -f tag=vX.Y.Z -f dry_run=true`.
2. Check that run's `plan` summary and image builds. The dry run builds every
   artifact and publishes nothing.
3. Run `gh workflow run release-please.yml --ref main -f tag=vX.Y.Z`.

The run on `main` hands the publish to a run on `refs/tags/vX.Y.Z`. That run
publishes only the artifacts the release lacks.

A branch dry run uses the dispatch commit's workflow and recovery tools. It
builds the selected tag's product source. Record both commits separately.
The dry run bypasses original-image recovery and publication, so it proves
build scheduling rather than publication acceptance or the current product source.

New images publish by digest. The workflow verifies and retains original
attestations before attaching version, commit, or floating tags to that digest.
Every supported image retains its original Sigstore bundle as a release asset.

A retry searches release assets and producer Actions artifacts, even when no
version tag exists. It fills missing files and tags from verified original bytes.
Partial release evidence can recover from a complete producer artifact.

Image publishers share one Actions concurrency group across release versions.
The workflow checks the latest release inside that group before each floating-tag
update. Images build in separate jobs before the publisher starts, so a queued
publisher waits only for attestation and tagging. Dry runs use separate groups
and do not occupy the publication queue.

A legacy image without original evidence remains visibly incomplete. It needs a
complete successor release.

Raw image recovery checks BuildKit's selected target for every platform and
GitHub's signed producer run and attempt. The receipt filename only locates the
evidence. Recovery checks every immutable alias before rebuilding and checks all
tag conflicts before its first publication write.

PyPI completeness requires both distribution formats with matching filenames
and SHA256 hashes. Complete published distributions take precedence over Actions
artifacts. For partial distributions, recovery selects a publication attempt
that matches the published bytes. GitHub step records exclude historical dry
runs; new dry runs use separate artifact names. Recovery downloads the exact
artifact ID and does not combine bytes from different producers.

Cloud completeness uses the committed release metadata. Conflicting immutable bytes stop publication for the release maintainer to resolve.
Dry runs still build during registry outages. They may retain temporary Actions
artifacts and caches, but create no release assets, registry publications,
attestations, deployments, or live records.

### Verify historical Hosted receipts

Current publication and automatic recovery support lean, ml, cuda, cloud and
cellctl. Historical Hosted assets remain unchanged, including their filenames,
signed bytes, producer fields, version alias and commit alias.

Use the original standalone verifier from the receipt's exact source commit.
Keep the maintained `gh` CLI available on `PATH` for attestation verification.

1. Resolve the historical release tag to its source commit; expect the receipt's `source.commit` to match.
2. Read `infra/scripts/hosted_image_candidate.py` from that commit with `git show`; expect the original standalone verifier.
3. Download the original candidate and both Sigstore bundles without renaming them; expect the three unchanged release assets.
4. Run the verifier's `verify` command with `--candidate`, `--candidate-bundle` and `--bundle`; expect authenticated image and candidate subjects.
5. Compare both immutable aliases with the verified image digest; expect the version and commit aliases to match.

This verifies historical publication evidence. It does not qualify the retired
runtime or establish a current rollback target.

The initial `0.1.0` baseline is recorded in `.release-please-manifest.json` and
`CHANGELOG.md`; future releases should come from Release Please rather than
manual version edits.

## PyPI trusted publishing

PyPI publishing is wired but off by default. To enable it:

1. Create the PyPI project and configure a trusted publisher for this repository.
2. Use workflow `.github/workflows/release-please.yml`, environment `pypi`, and
   the `publish-pypi` job.
3. Add a GitHub repository variable `PYPI_PUBLISH_ENABLED` with value `true`.
4. Keep the `pypi` environment protected if a manual approval gate is desired.

No long-lived PyPI token is required; the publish job uses GitHub OIDC (`id-token:
write`) and `pypa/gh-action-pypi-publish`.

`evermatter-core` needs a trusted publisher of its own. Before its first release, add it to the PyPI account as a
pending publisher with these five values: project `evermatter-core`, owner `substrate-systems`, repository `evermatter`,
workflow `release-please.yml` and environment `pypi-core`. PyPI creates the project when the `publish-engine` job first
asks for a token. The environment differs from the main package's, so a refused token never reaches `publish-pypi`.
Limit the environment to the tags `v*`: only a run on a release tag publishes.
