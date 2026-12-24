## MODIFIED Requirements

### Requirement: Handing a generated file to the user adopts it
The active agent SHALL keep the exact bytes of each generated file that it hands to the user, as it hands it over, without waiting for the user to choose it. On a client with the file check, it SHALL also keep a report file that a helper agent or a workflow run hands to it when the work rests on that report, even if the user never sees it. Other drafts, previews and variants SHALL stay ephemeral. File name, MIME type and apparent quality SHALL NOT decide. The `proactive_capture` disposition SHALL govern both.

#### Scenario: A file handed over is kept without being asked
- **WHEN** the agent gives the user a generated ZIP to download and the user says nothing about choosing it
- **THEN** the agent preserves that ZIP's exact bytes as it hands it over, under `proactive_capture`

#### Scenario: A helper's report is kept
- **WHEN** a helper agent on Claude Code writes a report file into a plain folder, names it to the active agent, and a conclusion rests on it
- **THEN** the active agent keeps the report's exact bytes as a Source or Evidence, under `proactive_capture`

#### Scenario: Drafts never handed over cause no writes
- **WHEN** the agent generates several intermediate files and hands only the final one to the user
- **THEN** it invokes no Source, Evidence, Record or adoption-receipt write for the files it never handed over

#### Scenario: A helper's scratch file causes no write
- **WHEN** a helper agent leaves a temporary file that no conclusion rests on
- **THEN** the active agent does not keep it

#### Scenario: Files in the user's own workspace are out of scope
- **WHEN** the agent edits a file in the user's own repository
- **THEN** it invokes no Source, Evidence or adoption-receipt write for that edit

#### Scenario: A later revision is kept beside the first
- **WHEN** the agent hands over a file and later hands over a revised version under the same file name and a new adoption key
- **THEN** both exact files are preserved, the revision under the next free file name
- **AND** handing over identical bytes again, under any key or file name, returns `already_stored` for the existing copy and writes nothing

#### Scenario: Delivery report preserves before recording
- **WHEN** the user reports that one uniquely identified offered artifact was sent but no local adoption receipt exists
- **THEN** the agent first attempts exact-byte preservation of that artifact and does not record delivery until a committed local receipt exists

## ADDED Requirements

### Requirement: Adoption leaves the user's own project files alone
Adoption SHALL NOT cover a file inside a git working tree, or an edit to a file that the user already had, because both persist there. This SHALL hold for the active agent and for its helpers. A definite sent or published report about one uniquely identified offered artifact SHALL require local exact-byte adoption before any delivery observation is recorded. Eligibility SHALL NOT be reported as a confirmed write.

#### Scenario: A helper's file in a repository stays there
- **WHEN** a helper agent writes a file inside a git working tree
- **THEN** the active agent does not keep it under the adoption rule
