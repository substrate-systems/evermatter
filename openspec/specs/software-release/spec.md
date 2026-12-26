# software-release Specification

## Purpose
Release reviewed source with reusable test evidence and independently qualified artifacts, while exposing delivery timing and incomplete states.

## Requirements

### Requirement: Pull requests run the partial tier and Full evidence comes from main

CI SHALL run, for each pull request, draft or ready, the partial-tier jobs other than the core and harness shards, and the test modules that the pull request adds or changes together with a fixed, declared set of repository-wide guard modules: core modules on the supported floor Python (`requires-python`) and the newest supported runtime, and harness modules on the floor. A docs-only pull request SHALL run no guard module. A pull request SHALL run no core or harness shard. Every push to main SHALL run every core and harness shard on the floor Python. A failure that only the shards on main or the Full tier catch SHALL be fixed forward on main, and a failing required gate on a push to main SHALL open or update one tracking issue that a later passing gate closes. Full coverage, with both supported Python runtimes and the specialized Full jobs, SHALL run on schedule and manual dispatch on main or a release cut; CI SHALL refuse a Full dispatch on any other branch and SHALL supply release evidence. Docs-only narrowing SHALL apply to every non-release pull request. The release PR SHALL retain targeted metadata and integration checks backed by source evidence. A reconciliation PR, which the cut controller opens from the same repository against `main`, SHALL run no test job only while merging it onto its base gives exactly the controller's projection of the accepted release origin for its source; code from the base SHALL check this, and any other content SHALL fail the required gate. Advisory measurements SHALL run outside the workflow whose completion release evidence requires.

#### Scenario: A pull request is opened or updated
- **WHEN** a source PR, draft or ready, that is not docs-only, is opened, reopened or updated
- **THEN** its partial-tier jobs other than the core and harness shards run, and no Full-only job runs
- **AND** the core test modules that it adds or changes run on the supported floor Python and the newest supported runtime, and its harness test modules run on the floor
- **AND** its run issues no Full receipt

#### Scenario: A pull request that changes no test still runs the guard modules
- **WHEN** a source PR that is not docs-only changes no test module
- **THEN** the declared guard modules run, core ones on the supported floor Python and the newest supported runtime
- **AND** a docs-only PR runs no guard module

#### Scenario: A failing main run is tracked
- **WHEN** the required gate fails on a push to main
- **THEN** one open issue labelled `ci-main-failing` names the run and the commit, and a repeat failure comments on it instead of opening another
- **AND** a later push run whose gate passes closes it

#### Scenario: A push to main runs every partial shard
- **WHEN** a commit is pushed to main
- **THEN** every core and harness shard runs on the supported floor Python
- **AND** a failure that only these shards or the Full tier catch is fixed forward on main

#### Scenario: Full runs only on schedule and dispatch
- **WHEN** CI runs for a schedule, or a manual dispatch on main or a release cut
- **THEN** the Full tier runs both supported Python runtimes and every specialized Full job against the checked-out commit
- **AND** its receipt claims Full only after every required Full dependency succeeds

#### Scenario: A feature branch cannot dispatch Full
- **WHEN** someone dispatches CI's Full tier on a branch other than main or a release cut
- **THEN** the first job fails with a message that names the allowed branches
- **AND** no Full job runs and no receipt is issued

#### Scenario: Long jobs keep their cases
- **WHEN** CI divides long-running Full work over several jobs
- **THEN** every collected case runs exactly once, apart from the single rerun of a failed case and the new-process run of a test that passed only on that rerun, which the rerun requirements allow, and the receipt retains observed timing, including queue time

#### Scenario: Paired sampling spans runners
- **WHEN** CI partitions paired recall cases across runners
- **THEN** each case retains both arms and every repeat on one runner with its original arm order
- **AND** aggregation verifies complete case coverage and common source, runtime, encoder, and corpus provenance before comparing the whole series once
- **AND** raw fragments carry no statistical verdict and no shard confidence intervals are averaged

#### Scenario: A package download uses its allowance
- **WHEN** package acquisition approaches its bounded allowance during CI setup
- **THEN** local installation retains a separate allowance and does not download packages
- **AND** a failed acquisition prevents installation while a failed installation stops without automatic replay

#### Scenario: Advisory measurements run outside release evidence
- **WHEN** an advisory measurement, such as the retrieval latency measurement, is scheduled or dispatched
- **THEN** it runs in its own workflow, nightly and on request
- **AND** the Full run completes, and its receipt is issued, without waiting for it

#### Scenario: A reconciliation PR carries only the controller's projection
- **WHEN** a reconciliation PR opens against `main`, including a repair that adds no origin or a branch updated from `main`
- **THEN** merging its head onto the base gives the tree the controller projects for that source's accepted origin
- **AND** its test jobs do not run, while metadata, package and integration checks do

#### Scenario: A reconciliation-named PR carries other content
- **WHEN** a PR on a reconciliation branch changes anything the controller's projection does not produce
- **THEN** the release evidence check fails the required gate and the change must land through an ordinary PR

### Requirement: Reuse complete evidence for the actual tested tree

Release acceptance SHALL reuse successful full CI when its actual tested tree equals the selected source tree. The evidence SHALL identify the repository, workflow, run, attempt, tested commit, tree, and full scope. Partial or unavailable evidence SHALL select a full run. Release metadata validation and a short integration check SHALL still run.

#### Scenario: Full source proof survives a squash merge
- **WHEN** a retained receipt from a Full run on a pull request's head succeeded and its tested tree equals the merged tree
- **THEN** the release reuses that evidence without running the corpus again

#### Scenario: Partial PR checks do not become full proof
- **WHEN** a successful PR run omits part of the full suite
- **THEN** release acceptance does not describe or accept that run as full evidence

#### Scenario: Changed tree needs fresh evidence
- **WHEN** the merged tree differs from the tested tree, or complete proof cannot be established
- **THEN** the release obtains a full run for the selected tree

#### Scenario: A retry retains an earlier successful gate
- **WHEN** the latest successful workflow attempt inherits an earlier successful Full gate and receipt
- **THEN** acceptance retains the receipt's issuing attempt and names the successful retry separately

### Requirement: Failed merge preflight stops the release command

The supported release command SHALL validate the selected cut source, reviewed head, configured required checks and complete source evidence before merging.
It SHALL pin the reviewed head and verify the actual squash parent and tree before tagging.
A main advancement alone MUST NOT invalidate an isolated cut.
An unexpected cut-branch or head change SHALL stop that cut without blocking unrelated delivery.

#### Scenario: Current main has moved
- **WHEN** an unrelated reviewed source merges after a cut selects its source
- **THEN** qualification continues for the selected source and excludes the later change from that release
- **AND** unrelated main merges and PR pushes remain available

#### Scenario: The cut branch changes unexpectedly
- **WHEN** the cut branch or reviewed release head differs from the selected identity
- **THEN** the command stops before publication and names the changed identity

#### Scenario: The squash outcome differs
- **WHEN** the merge parent or tree differs from the selected source and checked release tree
- **THEN** automation creates no release tag for that outcome

### Requirement: Qualify Python artifacts independently

Python qualification SHALL bind the exact tag, source commit, publisher run and attempt, and wheel and sdist hashes. It SHALL verify official GitHub and PyPI bytes without waiting for unrelated images. A missing image SHALL affect that image's qualification only. Qualification SHALL grant no installation or rollout authority.

#### Scenario: Images continue after Python publication
- **WHEN** the exact publisher has produced matching official Python distributions while images remain in progress
- **THEN** the Python handback passes and names its producer without claiming image qualification

#### Scenario: A retry inherits successful distribution bytes
- **WHEN** a publisher retry retains an artifact from an earlier successful job
- **THEN** the receipt keeps the original artifact producer attempt and records the later verification attempt separately

### Requirement: Report delivery boundaries separately

A release receipt SHALL record the ready PR/head event, all-green CI, artifact qualification, and consumer verification separately. It SHALL name each timestamp's source. It SHALL report ready-to-green and ready-to-qualified intervals with queue time and retries included. Python qualification SHALL remain distinct from complete image qualification. Missing consumer proof SHALL remain unverified.

#### Scenario: Package exists before consumer verification
- **WHEN** official artifacts qualify but no consumer verification exists
- **THEN** the receipt reports artifact latency and leaves ready-to-production latency unverified

### Requirement: An intended release lands when its checks pass

Release automation SHALL act only on an explicit intent naming the cut, source and reviewed head.
It SHALL apply main's configured required-check policy to that head and require complete source evidence and checked metadata.
It SHALL merge into the selected isolated branch and create a tag for the verified squash outcome.
Main pushes SHALL neither create competing release proposals nor publish the moving main tree.
The existing landing switch SHALL stop automatic landing.

#### Scenario: A nightly Full run passes while a release PR is open
- **WHEN** a scheduled Full run completes without an intent for a selected cut and head
- **THEN** automation may retain its evidence but merges and tags no release

#### Scenario: The release head changes after the intent
- **WHEN** an intent names an earlier release head
- **THEN** automation does not merge or tag the newer head

#### Scenario: Required checks are not all reported yet
- **WHEN** the head's CI is incomplete or a configured required check is missing
- **THEN** automation keeps the cut pending and does not treat a partial or empty list as success

#### Scenario: A required check fails
- **WHEN** a configured required check fails on the selected head
- **THEN** automation stops landing and names the failed check

#### Scenario: The intent named this head and every check passes
- **WHEN** complete evidence and checked metadata support the intended source and head
- **THEN** automation merges that head into its isolated branch and tags only the verified outcome

#### Scenario: Landing is switched off
- **WHEN** the landing switch is off as automation starts
- **THEN** automation merges and tags no new cut

### Requirement: Preserve release history across advancing main

Metadata reconciliation SHALL preserve intervening product changes and dependency selections on main.
It SHALL record the released source boundary rather than the later reconciliation boundary for the next release.
A subsequent cut SHALL contain the preceding reconciliation and matching published version state.
Only cuts and their reconciliation SHALL serialize; unrelated delivery MUST remain available.

#### Scenario: A change arrives during qualification
- **WHEN** a feature and dependency change merge after source selection but before metadata reconciliation
- **THEN** the current release excludes them and reconciliation preserves them on main
- **AND** the following release includes their behavior and changelog entry exactly once

#### Scenario: An older source is selected after reconciliation
- **WHEN** the selected source lacks the preceding reconciliation or has stale published version state
- **THEN** automation rejects that selection without starting a new Full run or changing an existing tag

#### Scenario: Generator inputs change before reconciliation merges
- **WHEN** current main changes an input to generated packages
- **THEN** reconciliation refreshes its generated outputs while retaining those source changes
- **AND** it does not restart qualification for the already selected source

### Requirement: Retain checked origins for isolated release tags

An isolated tag SHALL bind to a write-once record accepted on trusted main before artifact publication.
The record SHALL identify the selected source, reviewed tree, release outcome and complete evidence producer.
Publication SHALL verify that binding and source ancestry rather than require the release commit itself in main ancestry.
Legacy releases SHALL retain their existing origin path.

#### Scenario: The release commit is outside main
- **WHEN** a tag matches an accepted cut record and its source, parent, tree and evidence checks pass
- **THEN** its artifacts may qualify while current main contains later source changes

#### Scenario: A declared metadata path carries other content
- **WHEN** release metadata changes an undeclared JSON value or generated content differs from the deterministic output
- **THEN** automation rejects that candidate before tagging despite its allowed file path

#### Scenario: A record or immutable tag conflicts
- **WHEN** an existing record or tag identifies different content
- **THEN** automation reports the conflict and rewrites neither identity

### Requirement: Resume a cut without changing its source

A retry SHALL recover the same cut, source, version and release outcome from retained GitHub identities.
It SHALL reuse authentic evidence or an existing matching Full run before dispatching a fallback.
Recovery SHALL preserve published distributions, original image evidence and checked origin records.
Temporarily unavailable state SHALL remain visibly pending during bounded observation.

#### Scenario: Execution stops after tagging
- **WHEN** automation resumes after creating a tag but before completing reconciliation or publication
- **THEN** it resumes that version and source without selecting newer main, retagging or duplicating Full

#### Scenario: Temporary Actions evidence expires
- **WHEN** an accepted release needs artifact recovery after its original temporary evidence expires
- **THEN** recovery retains the accepted main record and verifies the immutable source and original artifact evidence

### Requirement: The release command selects the newest fully tested source

The supported release command SHALL select, by default, the newest commit on main's first-parent history since the preceding release reconciliation that has successful, authentic Full evidence the cut can reuse. When no such commit exists, it SHALL select main's tip, and the cut SHALL run its Full fallback. The selection SHALL report the reused evidence run, or report that none exists. The cut controller SHALL apply its own source and evidence checks to the selected source.

#### Scenario: A tested commit exists since the last release
- **WHEN** main's tip has no Full evidence and an earlier commit since the preceding reconciliation has a successful Full run whose receipt matches its tree
- **THEN** the release command selects that earlier commit and names its evidence run
- **AND** commits after it wait for the next release

#### Scenario: No tested commit exists since the last release
- **WHEN** no commit since the preceding reconciliation has reusable Full evidence, including when the only green Full run predates that reconciliation
- **THEN** the release command selects main's tip and reports no evidence run
- **AND** the cut dispatches its Full fallback as before

### Requirement: Main keeps recent Full evidence for release cuts

After each landing on main, CI SHALL dispatch one Full run on main when no Full run on main or on a release cut is queued or running, none has tested main's current commit, no run of the release-evidence workflow (such as an open cut's controller) is in progress, and no Full run on main started within a configurable window since the newest release reconciliation. A window of 0 SHALL disable the dispatch.

#### Scenario: Old evidence and a moved main
- **WHEN** no Full run on main started within the window since the newest reconciliation, no Full run is running, no release-evidence run is in progress, and no Full run has tested main's current commit
- **THEN** CI dispatches one Full run on main

#### Scenario: Recent, running or unchanged evidence
- **WHEN** a Full run on main or on a release cut is running, main's newest Full run started within the window, or a Full run tested main's current commit
- **THEN** CI dispatches nothing

#### Scenario: A cut is open
- **WHEN** a release cut's controller run is in progress (a resume run that only waits in its queue does not count)
- **THEN** CI dispatches nothing, because a Full run before the cut's reconciliation cannot serve the next release

#### Scenario: A recent Full run on main from before the newest reconciliation
- **WHEN** main's newest Full run started within the window but before the newest release reconciliation
- **THEN** it does not hold off the dispatch, because no cut can reuse it

#### Scenario: A cut's Full run on an older commit
- **WHEN** a cut's Full run on a commit before its reconciliation finished within the window and main's own newest Full run is older than the window
- **THEN** the cut's run does not hold off the dispatch

### Requirement: Every release publishes its own user notes file

Each published release SHALL attach `release-notes.json` in the user notes file format (`schema` 2), which the cell's reader shares. It SHALL hold only that release's notes: at most one entry, with the version, `released_on` (the tag's date) and the notes the generator gives that release. A release with no notes SHALL attach an empty `releases` list, so a missing file always means the notes are missing. The notes come from the tag's tree and the file from the code of the run that builds it.

#### Scenario: Release with notes

- **WHEN** release 1.3.0 contains two new note files
- **THEN** its `release-notes.json` has `schema` 2 and one entry for 1.3.0 with those two notes, newest first, and no other release

#### Scenario: Release without notes

- **WHEN** release 1.3.1 contains no new note file
- **THEN** its `release-notes.json` is `{"schema": 2, "releases": []}`, and the cell's notes reader accepts it

#### Scenario: Notes come from the release's tag tree

- **WHEN** a run builds the file of release 1.3.0 after release 1.4.0 exists and a note of 1.3.0 was edited in 1.4.0
- **THEN** the file holds the note as 1.3.0's tag has it

#### Scenario: A healed file has the schema of the run that heals it

- **WHEN** a schema change has shipped and a run on main builds the file of an older release that lacks it
- **THEN** that file has the new `schema`
- **AND** a run on an older release tag, which has that tag's code, writes the schema of that tag's code

### Requirement: The notes file format is a published contract

The format of `release-notes.json` SHALL be a contract with readers outside this repository. Any change to the format SHALL raise `schema`, and a reader SHALL accept the new schema before a release emits it. The format module SHALL name the outside reader. A consumer SHALL place a release in a month by its GitHub publish time, not by `released_on`.

#### Scenario: The format changes

- **WHEN** a change alters a key, the version shape or the date shape of the notes file
- **THEN** it raises `schema`, and no release emits the new schema until the monthly digest accepts it

#### Scenario: A consumer groups releases by month

- **WHEN** the monthly digest decides which month a release belongs to
- **THEN** it uses the release's GitHub publish time and not `released_on`

### Requirement: Publishing the notes never gates the release

The release workflow SHALL attempt the notes of every release; a later real run on `main` SHALL heal a failed one that is in its window or that a dispatch names, and that is the whole sense in which the notes are required. The file, the page section and the upload SHALL run in their own job, which no publish, image or deploy job needs. A failure there SHALL turn the job and the run red and SHALL stop no other job. The plan SHALL NOT count the file when it decides whether a release is complete.

#### Scenario: The notes cannot be built

- **WHEN** the notes of a release cannot be built
- **THEN** the notes job fails and the workflow run is red, and the PyPI, image and cell rollout jobs run as they would have

#### Scenario: A red run and the hand-off count

- **WHEN** the notes job fails in a run
- **THEN** that run counts toward the release plan's failed hand-off runs for its tag only when it is a dispatch run on that tag, which a push starts only when the tag misses another artifact

#### Scenario: A published file has other bytes

- **WHEN** release 1.3.0 already has a `release-notes.json` and a run builds the file with different bytes
- **THEN** the upload refuses to replace it and the notes job fails
- **AND** no other release artifact is changed or held

### Requirement: Every real run on main publishes the notes that recent releases lack

Every real run on `main` SHALL publish the file and the page section for each release published since the start of the previous UTC month that has assets and lacks the file, building each from its tag. It SHALL read the release list 100 a page until a page holds only releases published before that start. A draft SHALL NOT count, and a release with no asset SHALL be left alone, because the release controller reads its page for the changelog before publication starts.

#### Scenario: A failed run left a release without its notes

- **WHEN** the run that published release 1.3.0 failed before it uploaded the notes file
- **THEN** the next real run on `main`, a push or a dispatch from `main`, within the window, builds the notes from the 1.3.0 tag and publishes the file and the section

#### Scenario: A release from before this change

- **WHEN** release 1.2.0 was published in the previous month and has no notes file
- **THEN** the next real run builds its notes from the 1.2.0 tag and publishes them through the existing release upload path, which refuses to replace a published file with other bytes

#### Scenario: More than 100 releases in the window

- **WHEN** 130 releases were published since the start of the previous month and none has the file
- **THEN** the run reads the second page of the list and counts all 130

#### Scenario: The window ends

- **WHEN** a page of the list holds only releases published before the start of the previous month
- **THEN** the run reads no further page, and leaves the releases of that page alone

#### Scenario: An old release sits among recent ones

- **WHEN** a page holds a release published before the window beside releases published inside it, because the list is in version order, not publish order
- **THEN** the run still reads the next page and publishes the recent releases

#### Scenario: Every release has its file

- **WHEN** every release in the window has the file
- **THEN** the run builds nothing, uploads nothing and edits no page

#### Scenario: Publication has not started

- **WHEN** a release exists with no asset because the release controller has not finished with it
- **THEN** the run leaves that release's page and files alone

### Requirement: A run on a release tag serves that tag alone

A real run on a release tag SHALL publish the notes of that tag alone, when it lacks the file, and SHALL NOT sweep the window. That tag's code may be older than `main`'s, and the file and the page section it writes are permanent: the upload never replaces a file and the marker blocks a rewrite.

#### Scenario: A recovery run on an older release tag

- **WHEN** a real run on the tag of release 1.2.0 runs while newer releases lack the file
- **THEN** it builds and publishes the notes of 1.2.0 alone, when 1.2.0 lacks the file, with that tag's code
- **AND** it writes no file and no page section for any other release

### Requirement: One run handles at most 40 releases

A run SHALL handle at most 40 releases, so that the first run after a merge stays inside the repository's shared GitHub token budget. It SHALL take the release a dispatch names first and then the others oldest first, and SHALL say how many wait. The next run SHALL take them.

#### Scenario: A long backlog

- **WHEN** 130 releases in the window lack the file
- **THEN** the run handles the 40 oldest, says that 90 wait, and the next run handles the next 40

#### Scenario: A named release in a long backlog

- **WHEN** an operator names a release and 60 other releases lack the file
- **THEN** the run handles the named release and 39 others

### Requirement: A dispatch run can heal one named release

In a real `workflow_dispatch` run on `main`, the `tag` input SHALL join the releases above, whatever its age, when its release lacks the file. The run SHALL say why it leaves a named release alone. The notes job's concurrency group keeps one waiting run, so a newer real run that replaces the waiting run MAY drop the tag that run named; the operator SHALL dispatch again when the job shows cancelled.

#### Scenario: A dispatch names an older release

- **WHEN** an operator dispatches the workflow with the tag of a release published two months ago that lacks the file
- **THEN** that run publishes that release's notes in addition to the window's

#### Scenario: A newer run replaces the waiting dispatch

- **WHEN** a dispatch names an older release and waits for the notes job, and a newer real run then replaces it
- **THEN** the replaced run's notes job shows cancelled, a newer run on `main` checks the window only, a newer tag run checks only its own tag, and the operator dispatches again to heal the named release

#### Scenario: A dispatch names a release that has its file

- **WHEN** the named release already has its notes file
- **THEN** the run publishes nothing for it and says that it already has the file

### Requirement: Only a real run on main or the release tag writes to GitHub

The release plan SHALL decide whether a run writes the notes to GitHub: only a run that is not a dry run and runs on `main` or on the release tag SHALL. Any other run SHALL build the notes of its own tag and write nothing, because the upload path never replaces a published file and code that no review has passed must not leave one.

#### Scenario: A push to main

- **WHEN** a merge to `main` starts the workflow
- **THEN** the notes job publishes the notes that releases in the window lack

#### Scenario: A dispatch from a branch

- **WHEN** an operator dispatches the workflow from a feature branch, with or without the dry-run input
- **THEN** the notes job builds the notes of the named tag and uploads no file and edits no page

#### Scenario: A dispatch on the release tag

- **WHEN** a run on the release tag itself is not a dry run
- **THEN** the notes job publishes the notes of that tag alone, when it lacks the file, and sweeps no other release

#### Scenario: Dry run

- **WHEN** a dry run builds the artifacts of a release
- **THEN** the notes job builds that release's notes and neither uploads the file nor edits the release page

### Requirement: A run that writes nothing never displaces a run that writes

The notes job SHALL use one concurrency group for runs that write to GitHub and another for runs that do not, so that a run that writes nothing never displaces a run that waits to write.

#### Scenario: A dry run while a real run waits

- **WHEN** a dry run starts while a real run waits for the notes job
- **THEN** the dry run does not replace the real run

### Requirement: A release page starts with What's new

The release page body SHALL start with a "What's new" section above the technical changelog, listing each note's title, then its sentence. A note without a title SHALL show its sentence alone, and a release with no notes SHALL get no section. A job SHALL write the section whenever its hidden marker is absent from the page of a release it processes, and SHALL leave a page that has the marker as it is. It SHALL write the section before it uploads the file.

#### Scenario: Release with titled notes

- **WHEN** a release has a note titled "Photos keep their date" with its sentence
- **THEN** the page starts with "What's new", the title and then the sentence, and the changelog follows

#### Scenario: Note without a title

- **WHEN** a release has a note with a null title
- **THEN** the section shows that note's sentence alone

#### Scenario: Release without notes

- **WHEN** a release has no notes
- **THEN** the page body stays the technical changelog alone

#### Scenario: Run again on the same release

- **WHEN** a run processes a release whose page already has the marker
- **THEN** it leaves the body as it is and the page holds one section

#### Scenario: Marker absent

- **WHEN** a person deleted the section and a later run processes that release because its file is missing
- **THEN** the run writes the section again, once

### Requirement: Note text never links or formats on the page

A note's title and sentence SHALL NOT produce an @-mention, an issue, pull request or commit reference, an autolink, math or emphasis on the public release page. The page text SHALL be escaped for GitHub Markdown, and the notes file SHALL keep the original text. Other renderings that GitHub applies to plain text, such as an emoji shortcode, MAY still occur.

#### Scenario: Hostile text

- **WHEN** a note says `Ask @someone about #123 and GH-45 at https://example.com, fixed in a full commit hash, and use * freely`
- **THEN** GitHub's Markdown renderer shows that text with no mention, no issue, pull request or commit reference, no link and no emphasis

#### Scenario: Money text

- **WHEN** a note says `It costs $5 a month`
- **THEN** the page shows `$5 a month` and no math

### Requirement: A pull request that changes the product runs its likely tests

For a pull request that changes a file under `src/`, CI SHALL run one more core job, on the supported floor Python, that runs the core tests which the change is most likely to break, within a fixed budget of recorded test seconds. It is not a core shard, and the merge queue, pushes to main and the Full tier SHALL keep every shard.

#### Scenario: A change breaks a test in another module
- **WHEN** a pull request changes a file under `src/` and breaks a chosen test in a module that it does not change
- **THEN** the likely-tests job fails on the pull request, before the merge queue takes it

#### Scenario: A pull request changes nothing under src
- **WHEN** a pull request changes only tests, documents, scripts or workflows
- **THEN** no likely-tests job runs

### Requirement: The likely-tests job leaves out the modules that other test jobs own

The likely-tests job SHALL run no module that the pull request changes, no guard module, no harness module and no module that a serial timing job owns. It SHALL keep real disk syncs. A module that also runs in a job with another purpose, such as the Windows job, MAY run in both.

#### Scenario: A likely module is a guard module
- **WHEN** the change is tied to a guard module
- **THEN** the likely-tests job leaves it out, because the changed-tests jobs run it

#### Scenario: The choice is empty
- **WHEN** no core test outside those modules is tied to the change
- **THEN** the job runs no test and passes

### Requirement: The likely-tests job never fails for lack of time

The likely-tests job SHALL start no test after a fixed time limit that leaves the running tests room to end before the session timeout. It SHALL report each test that it leaves out this way as skipped, with the reason. A test without a recorded time SHALL count against the budget at more than a local run charges for it.

#### Scenario: The chosen tests are slower than their recorded times
- **WHEN** the time limit passes while chosen tests still wait to start
- **THEN** the job skips them, and passes when no test that ran has failed

### Requirement: CI keeps the measured test times

A Full run on `main` SHALL merge the times of the test jobs that passed into the last published ones and publish the result as one artifact. It SHALL publish nothing when it cannot read the last ones. No commit SHALL add or refresh a measured test time. No shard of the tests under `tests/` SHALL split them by recorded times. A reader SHALL take the times only from a run on `main` whose head repository is this one.

#### Scenario: The times cannot be fetched
- **WHEN** a CI run finds no published times
- **THEN** each test still runs in exactly one shard, and the likely-tests job charges every test as one without a recorded time
- **AND** no job fails for it

#### Scenario: A fork or another branch publishes times
- **WHEN** a run of a fork, or of a branch other than `main`, uploads an artifact with the same name
- **THEN** no reader takes it

#### Scenario: The published file is damaged
- **WHEN** the file is too large, or is not a list of test ids with times from zero to one day
- **THEN** a reader goes on as if no times were published
- **AND** the next Full run on `main` starts a new list

#### Scenario: The publishing job cannot read the last times
- **WHEN** GitHub does not answer the request of the publishing job for the last times
- **THEN** that job fails and publishes nothing, so the last artifact stays in use

#### Scenario: A shard of the Full run did not pass
- **WHEN** a test fails in one shard of a Full run on `main`, or the shard does not finish
- **THEN** a test function that no other job measured keeps its last known times
- **AND** a function that another job measured keeps only the cases measured there
- **AND** a test whose function no longer exists loses its time

#### Scenario: A parameter case is removed
- **WHEN** a Full run on `main` measures at least one case of a test function
- **THEN** the cases of that function that no job measured lose their times

### Requirement: A likely test may rerun once on a pull request

The likely-tests job SHALL rerun a failed test once, on the first run attempt only. A test that passed only on its rerun SHALL also pass alone in a new process, or the job SHALL fail. A test that the pull request adds or changes SHALL NOT rerun.

#### Scenario: A flaky likely test
- **WHEN** a chosen test fails on run attempt 1, passes on its rerun and passes alone in a new process
- **THEN** the job passes, and its summary names the test

#### Scenario: The pull request's own test is flaky
- **WHEN** a test that the pull request adds or changes fails in the changed-tests job
- **THEN** that job fails without a rerun
