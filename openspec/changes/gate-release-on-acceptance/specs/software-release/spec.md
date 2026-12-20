## MODIFIED Requirements

### Requirement: An intended release lands when its checks pass

Release automation SHALL act only on an explicit intent naming the cut, source and reviewed head.
It SHALL apply main's configured required-check policy to that head and require complete source evidence, checked metadata and an acceptance decision to proceed.
It SHALL merge into the isolated branch and tag the verified squash outcome.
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
- **WHEN** complete evidence, checked metadata and the acceptance decision support the intended source and head
- **THEN** automation merges that head into its isolated branch and tags only the verified outcome

#### Scenario: Landing is switched off
- **WHEN** the landing switch is off as automation starts
- **THEN** automation merges and tags no new cut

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
- **THEN** the page body gets no section and stays the technical changelog, with the acceptance statement where there is one

#### Scenario: Run again on the same release

- **WHEN** a run processes a release whose page already has the marker
- **THEN** it leaves the body as it is and the page holds one section

#### Scenario: Marker absent

- **WHEN** a person deleted the section and a later run processes that release because its file is missing
- **THEN** the run writes the section again, once

## ADDED Requirements

### Requirement: A release cut waits for acceptance evidence for its source

With acceptance turned on, a release cut SHALL start an acceptance run on its cut branch beside Full and SHALL wait a bounded time for its evidence before it lands. A wait that ends early SHALL leave the cut pending, and a retry SHALL resume it. A source without the workflow SHALL proceed without a run. A cut that landed SHALL keep the decision it landed on. The pull request tier SHALL NOT run acceptance.

#### Scenario: Acceptance is turned off

- **WHEN** acceptance is turned off and no journey of the source failed in two runs
- **THEN** the cut starts no run and proceeds
- **AND** unless every journey passed, its release page says that acceptance is unavailable because it is turned off, with what its runs left unsettled

#### Scenario: GitHub refuses to start the run

- **WHEN** the request for a run fails
- **THEN** the cut stops, and the next retry asks again

### Requirement: Acceptance evidence comes from a trusted run of the exact source

The cut SHALL accept evidence only from a `workflow_dispatch` run of `.github/workflows/acceptance.yml` in the same repository, on the source's own cut branch, through its single artifact whose recorded digest matches and whose summary names the cut's exact source commit. A failed read of GitHub SHALL stop the cut for a retry and SHALL NOT count as a missing result.

#### Scenario: Evidence names another commit

- **WHEN** the only summary names a commit other than the cut's source
- **THEN** it counts as no evidence

#### Scenario: A trial run on main

- **WHEN** a maintainer runs the journeys on `main` at a commit that later becomes a cut's source
- **THEN** that run decides nothing for the cut

### Requirement: Each journey is settled over the runs of its source

The cut SHALL settle each journey over every trusted run of the source, in any order. Two failed plays SHALL fail the journey. With fewer, one passed play SHALL pass it. While a journey has neither, the cut SHALL start another run until the source has had three.

#### Scenario: A step fails by chance

- **WHEN** a journey fails in one run and passes in another run of the same source
- **THEN** the journey passes and the release page names the step that failed

#### Scenario: A journey passes after two failures

- **WHEN** a journey failed in two runs and a later run of the same source passes it
- **THEN** the cut stops on the failure

### Requirement: The settled journeys decide the cut

The cut SHALL proceed when every journey passed and SHALL stop when one failed, also with acceptance turned off. After three runs, it SHALL stop on a journey that failed once with no pass, ran out of time, could not be graded or met the cap, and on a source with no evidence. It SHALL proceed when the provider served no play of each journey that has no pass. Each stop SHALL name the journeys and point to the procedure.

#### Scenario: A journey fails

- **WHEN** a journey failed in two runs of the source
- **THEN** the cut stops before it lands
- **AND** the error names the journey and its failed steps

#### Scenario: An outage follows a failure, a hang or a runner fault

- **WHEN** one run leaves a journey failed, timed out or ungraded and the provider serves none of the later runs
- **THEN** the cut stops after three runs

#### Scenario: The provider is unavailable

- **WHEN** the provider did not serve a journey in any of three runs and every other journey passed
- **THEN** the cut proceeds and its page says that acceptance is unavailable, never that it is verified

### Requirement: A release page states its acceptance result

The release page SHALL state once which journeys verified the release, with each step that failed and each journey that ran out of time in any run of the source, or that acceptance is unavailable and why.

#### Scenario: Every journey passes

- **WHEN** every journey passed for the cut's source
- **THEN** the release page says that acceptance is verified and names the journeys

#### Scenario: A retried publication

- **WHEN** a publication runs again on a page that has the statement
- **THEN** the page holds it once
