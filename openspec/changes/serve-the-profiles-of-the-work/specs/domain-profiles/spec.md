## MODIFIED Requirements

### Requirement: Recall touches the working subject's domains

A maps request's working subjects SHALL be, each once and in order, the projects listing its `repositories`, its `repository`, the project keyed by its `workspace` (case-insensitive), and those listing its `workspace`.
Their domains, resolved as the vocabulary resolves them, SHALL be touched after the turn's, within `budgets.profile_subject_domains_max`.
An empty turn SHALL touch its subject domains only.

#### Scenario: A bound repository's unrelated turn gets the project's profile
- **WHEN** a recall's repository key matches project `atlas`, whose entry names domain `atlas`, the turn is "fix the flaky test", and the caller can see an `atlas` profile page
- **THEN** `domain_profiles` serves the `atlas` profile

#### Scenario: The empty session-start turn gets the project's profile
- **WHEN** the same repository's hook sends an empty-turn recall
- **THEN** `domain_profiles` is `ready` with the `atlas` profile, not `unavailable` for want of a turn reading

#### Scenario: A remote URL serves the project as its key does
- **WHEN** a recall sends `repository` `git@github.com:Acme/Atlas.git` and `github.com/acme/atlas` is listed on `atlas`
- **THEN** the `atlas` profile is served, and neither the URL nor the key appears in the packet

#### Scenario: A bound folder's key touches its project
- **WHEN** a recall sends `workspace` equal to a folder key that `atlas` lists under `workspaces:`
- **THEN** the `atlas` profile is served

#### Scenario: A bound folder's absolute path touches its project
- **WHEN** an agent without hooks sends `workspace` as the absolute path of a folder that `atlas` binds under `workspaces:`
- **THEN** the `atlas` profile is served, as it is for the folder's key

#### Scenario: A named workspace touches its project
- **WHEN** a recall without a repository key sends `workspace` "Atlas" and `atlas` is a registered project key with a profiled domain
- **THEN** the `atlas` profile is served

#### Scenario: Subject domains keep their own slot
- **WHEN** `profile_domains_max` is 2, the bound project names one domain, and the turn selects two other domains
- **THEN** all three domains are touched

#### Scenario: A subject domain never displaces a domain the turn selected
- **WHEN** `profiles_max_chars` holds one profile, the bound project names domain `cooking`, and the turn selects domain `astronomy`
- **THEN** the `astronomy` profile is served and the `cooking` profile is listed in `omitted`

#### Scenario: A subject domain without a visible profile touches nothing
- **WHEN** the bound project's domain has no profile page the caller can see
- **THEN** no profile is served for it, and no count, generation or omission reveals a hidden page

#### Scenario: Every touched repository serves its project
- **WHEN** a recall sends `repositories` [`harbor` remote] and `repository` the `atlas` key, both projects name one profiled domain, and the turn selects none
- **THEN** `domain_profiles` serves the `harbor` profile and the `atlas` profile, `harbor` first

## ADDED Requirements

### Requirement: A spent budget still serves the named subjects' profiles

A request whose budget cannot afford the turn's selection SHALL still serve its subject domains' profiles, with `selection` `none`.
The block SHALL be `unavailable` only when the turn's own profiles went unread and no subject's profile is served. An empty turn leaves nothing unread.

#### Scenario: A spent budget still serves the named repository's profile
- **WHEN** a request names a repository bound to project `atlas` and its budget cannot afford the turn's selection
- **THEN** `domain_profiles` serves the `atlas` profile with `selection` `none`

#### Scenario: A repository with no goals is not an unknown one
- **WHEN** a request with an empty turn names a repository that no project lists, and its budget cannot afford the turn's selection
- **THEN** `domain_profiles` is `empty`, not `unavailable`

### Requirement: A subject domain past the cap is listed

A subject domain that `profile_subject_domains_max` or the profile budget cuts SHALL be listed in `omitted` with its label and ref, as long as the caller can see its profile.

#### Scenario: The cap lists the cut repository's profile
- **WHEN** `profile_subject_domains_max` is 1 and a recall sends `repositories` [`harbor` remote, `atlas` remote]
- **THEN** the `harbor` profile is served and the `atlas` profile is listed in `omitted`

### Requirement: A recall names at most four touched repositories

`repositories` SHALL accept a list of at most 4 strings of at most 512 characters each, and `repository` SHALL keep its current shape.
Any other `repositories` value SHALL be rejected with an error that names the limit, before any read.

#### Scenario: A fifth repository is refused
- **WHEN** a recall sends five `repositories`
- **THEN** the call fails with an error that says at most 4 are accepted, and nothing is served

#### Scenario: An older service keeps today's profile
- **WHEN** the hook sends `repositories` to a service that does not know the field
- **THEN** the hook retries once without `repositories` only, and the working folder's profile is served

### Requirement: The hook finds touched repositories where the session worked

The Claude Code and Codex hooks SHALL take touched repositories from working directories only: each transcript record's own working directory and the hook payload's, within the existing conversation-tail bound.
They SHALL send at most 4 distinct keys, most recent first, and SHALL NOT parse command text.
No remote, path or key SHALL appear in the response or in text the hook adds.

#### Scenario: A shell that changed directory serves the other repository's goals
- **WHEN** a session whose working folder is bound to `atlas` changes directory, and the client keeps the change, into a worktree whose `origin` is listed on `harbor`, and the user sends the next prompt
- **THEN** the recall for that prompt serves the `harbor` and `atlas` profiles

#### Scenario: A path inside command text touches nothing
- **WHEN** the only reference to a `harbor` path is inside a shell command's text
- **THEN** the hook does not send the `harbor` key

#### Scenario: An unreadable transcript keeps today's behaviour
- **WHEN** the transcript cannot be read
- **THEN** the hook sends the working folder's key alone

### Requirement: Claude Code delivers a newly entered repository's goals mid-turn

In MCP activation mode the Claude Code installation SHALL register the hook after Bash calls with a filter for `cd`. When a main-agent call ends in a different repository than it began in, the hook SHALL fetch through the existing session path with the session's touched repositories, the new one first, and its continuity token, and add what that path renders to the tool result's context.

#### Scenario: The first command in another repository brings its goals
- **WHEN** in MCP mode a `cd` that the client keeps enters the `harbor` worktree for the first time this session
- **THEN** the context after that call carries the `harbor` profile lines, and a later call there makes no fetch

#### Scenario: A held profile is not sent twice
- **WHEN** the session returns to the `harbor` worktree after working elsewhere and still holds the `harbor` profile's generation
- **THEN** the fetch serves the profile as `unchanged` and the hook adds no lines

#### Scenario: A lane does not use up the main agent's goals
- **WHEN** a lane's tool call reaches the hook with a `harbor` directory and the main agent does not hold the `harbor` profile
- **THEN** the hook makes no fetch after that call, so the main agent's next fetch that names `harbor` still carries its profile lines
