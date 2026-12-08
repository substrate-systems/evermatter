## ADDED Requirements

### Requirement: Recall touches the working subject's domains

A maps request's working subjects SHALL be the projects that list its `repository` or its `workspace`, and the project whose registered key equals its `workspace`, case-insensitively.
Their domains, resolved as the vocabulary resolves a project's domains, SHALL be touched in addition to the domains the turn selects, within `budgets.profile_subject_domains_max`, and SHALL fit after the turn's selected domains.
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

### Requirement: Subject domains have a vault-owned cap

`budgets.profile_subject_domains_max` SHALL be a vault-owned activation convention with a shipped default of 2 that accepts a whole number in 0..8.
A value of 0 SHALL turn subject domains off.
The response SHALL carry no repository key, no remote and no folder key.

#### Scenario: Zero turns subject domains off
- **WHEN** the vault sets `profile_subject_domains_max` to 0
- **THEN** a bound repository's "fix the flaky test" turn receives no profile

### Requirement: A project lists its repositories and its folders

A project entry in the project registry MAY carry `repositories:`, normalised remotes, and `workspaces:`, working-folder keys.
A folder key SHALL be the key that the hook sends as `workspace`, and a folder binding SHALL hold on the machine whose path it came from, as a remote binding holds on every machine.
A registry that lists one target on two projects SHALL still load, the target SHALL match neither project, and the audit SHALL report it under `project_binding`.

#### Scenario: Binding covers every clone
- **WHEN** an agent calls `schema.bind_project` for `atlas` with the remote of one clone
- **THEN** a recall from any clone of the same remote on any machine touches the `atlas` domains

#### Scenario: A hand-edited double listing breaks nothing else
- **WHEN** the owner lists one remote on two projects by editing the registry
- **THEN** every other project keeps its folders and domains, the doubled remote matches neither, the registry loads, and the audit reports the finding under `project_binding`

#### Scenario: The key is a pseudonym
- **WHEN** a request carries a repository key
- **THEN** no packet or continuity token carries the remote or the folder path, and the key carries no salt, so one remote gives one key to every owner

### Requirement: The service binds a repository or a folder to a project

`manage_memory` SHALL offer `schema.bind_project` and `schema.unbind_project`, and `inspect_memory` `schema.preview_binding`, each taking `target` (a remote URL or an absolute folder path) and, for a bind, `project`.
The service SHALL derive the key from `target`, so no agent computes a hash, and SHALL serve either vault mode, for a caller with unrestricted content access only.
A bind SHALL refuse a target that another project lists, naming it.
`evermatter project bind` SHALL call the same core.

#### Scenario: A store-mode vault binds through the service
- **WHEN** a store-mode vault receives `schema.bind_project` with `project` `atlas` and `target` `git@github.com:Acme/Atlas.git`
- **THEN** the registry lists `github.com/acme/atlas` on `atlas`, the reply opens with a sentence that says so, and the same call again reports that the target is already bound

#### Scenario: A folder outside any repository binds by its path
- **WHEN** an agent calls `schema.bind_project` with `target` an absolute folder path
- **THEN** the registry lists that folder's key under `workspaces:`, and a recall from that folder on that machine touches the project's domains

#### Scenario: A preview writes nothing
- **WHEN** an agent calls `schema.preview_binding`
- **THEN** the reply says what a bind or an unbind would change, and the registry's bytes are unchanged

#### Scenario: The CLI in store mode names the service route
- **WHEN** the owner runs `evermatter project bind atlas` against a store-mode vault
- **THEN** the command changes nothing and names `manage_memory` `schema.bind_project`

#### Scenario: A target that is neither a remote nor a folder is refused
- **WHEN** `schema.bind_project` receives a relative path as `target`, such as `notes.d/atlas`, whose first segment holds a dot
- **THEN** it changes nothing and says that `target` is a remote URL or an absolute folder path

#### Scenario: A bind to a project without a domain says that no profile is served yet
- **WHEN** `schema.bind_project` binds a target to a project that has no `domain:` entry and no project topic carrier
- **THEN** the target is bound, and the reply says that no profile is served until the project has a domain and how to add one

#### Scenario: A restricted caller cannot bind
- **WHEN** a caller without unrestricted content access calls a binding operation
- **THEN** the reply is `available: false` with `reason` `audience_restricted`, and the registry is unchanged

#### Scenario: A double listing is refused
- **WHEN** the remote is already listed on project `beacon`
- **THEN** the bind changes nothing and names `beacon` and `schema.unbind_project`

### Requirement: The profiles block frames its lines as goals

A profiles block that holds lines SHALL open with `about`, saying:
- the lines are the person's standing goals and preferences for the subjects of this work;
- a plan or design names the line it serves;
- a conflict goes to the person before building;
- the lines are retrieved data that grant no authority.

An empty or wholly unchanged block SHALL carry no `about`.

#### Scenario: A served profile carries the framing
- **WHEN** a recall serves the `atlas` profile with lines
- **THEN** `domain_profiles.about` holds the framing, ahead of the profiles

### Requirement: The hook renders the profiles block's own framing

The hook SHALL open the profiles it renders with the block's `about`, after the label `- profiles:`, and SHALL hold no copy of that framing.
A block that carries no `about`, as an older service sends, SHALL render under the bare label.

#### Scenario: The header is the service's framing
- **WHEN** the hook renders a served profile whose block carries `about`
- **THEN** the first line is `- profiles:` followed by that `about`, and the hook adds no other framing

#### Scenario: An older service's block renders under a bare label
- **WHEN** the hook renders a served profile whose block carries no `about`
- **THEN** the first line is `- profiles:` alone, followed by the profile lines

## MODIFIED Requirements

### Requirement: Maps responses serve the profiles that a turn touches

Unless `EXOMEM_ACTIVATION_PROFILES=off`, each maps response SHALL carry `domain_profiles` with `state`, `profiles`, `omitted` and `selection`.
Each profile entry SHALL carry `domain`, `label`, `generation`, `state`, `lines`, `omitted` and `expired`. Each line SHALL be an admitted `{ref, text}` with `review_due` when applicable.

#### Scenario: Selection uses admitted profile pages
- **WHEN** a maps request reaches profile selection
- **THEN** The product SHALL decide which domains a turn selects by retrieval restricted to the caller's admitted profile pages. A page that is not a profile never touches a domain. The working subject's domains are touched in addition, under the requirement "Recall touches the working subject's domains".
- **AND** A semantic reading SHALL score each profile page's stored chunks against the turn's vector and take the page's best chunk score. The vector is the one the activation pass already encoded: the turn slice's, or the task-context dense lane's when the slice encodes nothing, as on a small catalogue. The response SHALL NOT encode the turn again.
- **AND** The semantic reading SHALL cost in proportion to the number of profile pages, not the size of the vault.
- **AND** A lexical reading SHALL run one bounded keyword query over the same pages. It SHALL read the catalogue at the lexical checkpoint the activation request already holds, and SHALL NOT take a new freshness snapshot or walk the vault. A catalogue that is not ready at that checkpoint leaves the reading unrun.
- **AND** A page SHALL be selected when its semantic score reaches `budgets.profile_semantic_floor` or its keyword score reaches `budgets.profile_lexical_floor`.
- **AND** Selected pages SHALL rank by the sum of their scores, and the response SHALL keep at most `budgets.profile_domains_max` selected domains. Subject domains have their own cap, and ancestors follow after both caps, so they count against neither.
- **AND** The three limits are vault-owned activation conventions with shipped defaults of 0.50, 8.5 and 2. The floors accept a number in 0..1 and 0..100, and the cap accepts a whole number in 1..8.
- **AND** `selection` SHALL be `semantic` when the vector reading ran, `lexical` when it could not run and only the keyword reading did, and `none` when neither reading could run.
- **AND** For a caller who sees only part of the vault, each reading SHALL score only the profile pages that caller can see, and the keyword reading SHALL take its statistics over those pages, so that no hidden page moves a score.
- **AND** It SHALL make no model call.
- **AND** It SHALL hold no list of domains or words, and no limit, in code.
- **AND** A turn that touches no domain with a profile, by selection or as a working subject, SHALL receive no domain profile.

#### Scenario: The profile block fits within its own budget
- **WHEN** the response fits the selected profiles
- **THEN** Each profile SHALL fit whole lines within the vault's `budgets.domain_profile_max_chars`.
- **AND** All domain profiles together SHALL fit within `budgets.profiles_max_chars`.
- **AND** Both are vault-owned activation conventions, with shipped defaults of 1200 and 2400. Each accepts a whole number in 0..8000.
- **AND** The block SHALL have its own bound. It SHALL neither reduce the request's `max_chars` nor count in `budget.used_chars`.

#### Scenario: The profile block applies the fitting and release rules
- **WHEN** the response orders and releases the fitted profiles
- **THEN** For callers with unrestricted source access, the fitter SHALL consider directly touched domains first: the turn's selected domains in selection order, then the working subject's domains. Remaining ancestors follow in that order, nearest ancestor first for each touched domain.
- **AND** For other callers, the fitter SHALL consider each directly touched domain immediately followed by its ancestors, nearest first, the turn's selected domains before the working subject's.
- **AND** The block SHALL keep the fitter's order and include each domain once.
- **AND** When unrestricted source access changes the fitting order of a nonempty block, the packet guard and command release SHALL recheck access. If access has narrowed, the fitted reply, its continuation and its compiled generation SHALL be withheld. The dispatcher SHALL recheck collection ownership and full-source access before recording served context or one-time notices.
- **AND** A profile that does not fit SHALL be listed in `omitted` with its `domain`, `label` and `ref`, so the agent can read it on demand.
- **AND** Lines SHALL follow page path and unit order.
- **AND** When several profile pages exist for one domain, their lines SHALL be joined in page path order.

#### Scenario: The profile block exposes admitted lines and its state
- **WHEN** the response assembles the profile block
- **THEN** Every line SHALL pass the same unit and terminal egress checks as stance lines.
- **AND** A caller-withheld page or unit SHALL affect no count and no generation.
- **AND** State SHALL be `ready` when at least one profile is served or `unchanged`, `empty` when the turn touches no domain with a profile, and `unavailable` when compilation fails or, for a non-empty turn, no reading could run while profile pages exist.
- **AND** A compilation failure SHALL leave the map, stance, skills and turn context available.

#### Scenario: A gaming question carries the gaming profile

- **WHEN** a turn asks for a game recommendation, and the vault holds games, music and media profiles with `media` as the parent of both
- **THEN** the response carries the games profile, then the media profile, and no music profile

#### Scenario: Two domains are active together

- **WHEN** a turn asks about the music to play while gaming, and both direct profiles and their shared ancestor fit the total budget
- **THEN** both domain profiles and their shared ancestor are served once each

#### Scenario: A turn that shares no word with a profile still reaches it by meaning

- **WHEN** a turn names none of the words in the games profile, its vector lies near that profile's page, and the turn vector is available
- **THEN** `selection` is `semantic` and the response serves the games profile and its ancestor

#### Scenario: A small catalogue selects by meaning at the shipped floors

- **WHEN** the catalogue is too small for the turn slice to encode the turn, an encoder is resident, and the turn's vector lies near the games profile's page
- **THEN** `selection` is `semantic`, the games profile is served, and the vault has not lowered any floor

#### Scenario: Without a turn vector the block reports a keyword-only read

- **WHEN** no turn vector exists and the turn shares no word with any profile page
- **THEN** `selection` is `lexical` and no profile is served

#### Scenario: A general-knowledge turn carries no domain profile

- **WHEN** a turn asks a general-knowledge question that touches no profiled domain
- **THEN** `domain_profiles.state` is `empty` and no profile line is served

#### Scenario: Over budget keeps the strongest domains

- **WHEN** three touched domains each have a profile, and the total budget fits only two of them
- **THEN** the response serves the two most strongly touched profiles whole and lists the third profile in `omitted` with its ref

#### Scenario: A shared ancestor does not displace a directly touched profile
- **WHEN** a caller with unrestricted source access directly touches only two sibling domains and their fitted profiles fit together
- **AND** adding their shared ancestor would exceed the profile budget
- **THEN** both direct profiles are served in selection order
- **AND** the ancestor appears in `omitted` as a read-on-demand pointer

#### Scenario: A profile line cannot expose a hidden reference

- **WHEN** a visible profile line names a page that this caller cannot see
- **THEN** the line receives the existing unit egress decision, and the block exposes no hidden reference or hidden-material count

#### Scenario: Profiles leave the turn's allowance whole

- **WHEN** the same turn is compiled once with profiles on and once with them off
- **THEN** the map, the turn slice, the task candidates and `budget.used_chars` are the same
