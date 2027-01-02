## MODIFIED Requirements

### Requirement: Maps responses serve the profiles that a turn touches

Unless `EXOMEM_ACTIVATION_PROFILES=off`, each maps response SHALL carry `domain_profiles` with each profile that stands out for the turn whole, and SHALL name the others once per conversation; the agent decides which apply.

#### Scenario: The block has a fixed shape
- **WHEN** a maps response carries `domain_profiles`
- **THEN** the block SHALL hold `state`, `profiles`, `omitted` and `selection`, and once per conversation `others`, the names of the profiles that it does not send
- **AND** Each profile entry SHALL carry `domain`, `label`, `generation`, `state`, `lines`, `omitted`, `expired` and `basis`. Each line SHALL be an admitted `{ref, text}` with `review_due` when applicable. The compact reply SHALL name each page once, as `{ref, lines}`.

#### Scenario: Selection uses admitted profile pages
- **WHEN** a maps request reaches profile selection
- **THEN** The product SHALL decide which domains a turn selects by retrieval restricted to the caller's admitted profile pages. A page that is not a profile never touches a domain. The working subject's domains are touched in addition, under the requirement "Recall touches the working subject's domains".
- **AND** A semantic reading SHALL score each profile page's stored chunks against the turn's vector and take the page's best chunk score. The vector is the one the activation pass already encoded: the turn slice's, or the task-context dense lane's when the slice encodes nothing, as on a small catalogue. The response SHALL NOT encode the turn again.
- **AND** The semantic reading SHALL cost in proportion to the number of profile pages, not the size of the vault.
- **AND** A lexical reading SHALL run one bounded keyword query over the same pages. It SHALL read the catalogue at the lexical checkpoint the activation request already holds, and SHALL NOT take a new freshness snapshot or walk the vault. A catalogue that is not ready at that checkpoint leaves the reading unrun.
- **AND** A page that the semantic reading scored SHALL be selected only when its semantic score reaches the semantic floor. Where at least six pages have such a score, none SHALL be selected by it unless the best score lies above their median by the encoder's margin. So a turn about what many similar profiles share MAY select none of them. Its keyword score SHALL neither select nor rank it. A page that the semantic reading did not score SHALL be selected when its keyword score reaches `budgets.profile_lexical_floor`. Both floors SHALL be set so that a profile too many is served rather than one that fits is kept out. The keyword query SHALL run only when at least one candidate page has no semantic score.
- **AND** Pages selected by their semantic score SHALL rank before pages selected by their keyword score, and within each group by the selecting score divided by its floor, and the response SHALL keep at most `budgets.profile_domains_max` selected domains, where the vault sets that cap. A selected domain that this cap cuts SHALL be listed in `omitted` with its `domain`, `label`, `ref` and `basis`, after the same admission as a served one, unless it is already served as an ancestor of a kept domain. Subject domains have their own cap, and ancestors follow after both caps, so they count against neither.
- **AND** The semantic floor and its margin SHALL be stored with the encoder that they were set on. An encoder without its own SHALL use a floor of 0.5 and no margin. `budgets.profile_semantic_floor`, a number in 0..1, SHALL replace the floor when the vault sets it.
- **AND** `budgets.profile_lexical_floor` accepts a number in 0..100 and ships as 8.5. `budgets.profile_domains_max` accepts a whole number in 1..8, and SHALL NOT be set in the shipped file.
- **AND** A turn that is the label or the key of a profile's domain and nothing else SHALL select that profile before all others, with `basis.route` `named`.
- **AND** `selection` SHALL be `semantic` when the vector reading ran, `lexical` when it could not run and only the keyword reading did, and `none` when neither reading could run.
- **AND** For a caller who sees only part of the vault, each reading SHALL score only the profile pages that caller can see, and the keyword reading SHALL take its statistics over those pages, so that no hidden page moves a score.
- **AND** It SHALL make no model call.
- **AND** It SHALL hold no list of domains or words in code.
- **AND** A turn that touches no domain with a profile, by selection or as a working subject, SHALL receive no domain profile.

#### Scenario: The profile block fits within its own budget
- **WHEN** the response fits the selected profiles
- **THEN** Each profile SHALL be served with every admitted line whole, unless its lines exceed `budgets.domain_profile_max_chars` or all lines together exceed `budgets.profiles_max_chars`.
- **AND** Both are vault-owned activation conventions that only stop a runaway reply, with shipped defaults of 15000. Each accepts a whole number in 0..20000, and 0 turns profiles off.
- **AND** Over a ceiling, the longest lines SHALL be cut to one common length and end in `…`, and no shorter line SHALL change. Where lines of 160 characters do not fit either, the last profiles SHALL be listed in `omitted` instead.
- **AND** `note` SHALL say that lines were cut, and that `omitted` names further profiles, each only when it is so.
- **AND** `omitted` SHALL list up to 100 profiles and `others` SHALL hold up to 8,000 characters of names. Past either bound the block SHALL give the count of the rest and the call that lists them.
- **AND** The block SHALL have its own bound. It SHALL neither reduce the request's `max_chars` nor count in `budget.used_chars`.

#### Scenario: The profile block applies the fitting and release rules
- **WHEN** the response orders and releases the fitted profiles
- **THEN** For callers with unrestricted source access, the fitter SHALL consider directly touched domains first: the turn's selected domains in selection order, then the working subject's domains. Remaining ancestors follow in that order, nearest ancestor first for each touched domain.
- **AND** For other callers, the fitter SHALL consider each directly touched domain immediately followed by its ancestors, nearest first, the turn's selected domains before the working subject's.
- **AND** The block SHALL keep the fitter's order and include each domain once.
- **AND** When unrestricted source access changes the fitting order of a nonempty block, the packet guard and command release SHALL recheck access. If access has narrowed, the fitted reply, its continuation and its compiled generation SHALL be withheld. The dispatcher SHALL recheck collection ownership and full-source access before recording served context or one-time notices.
- **AND** A profile that is not served SHALL be listed in `omitted` with its `domain`, `label`, `ref` and `basis`, so the agent can read it on demand.
- **AND** Lines SHALL follow page path and unit order.
- **AND** When several profile pages exist for one domain, their lines SHALL be joined in page path order.

#### Scenario: The profile block exposes admitted lines and its state
- **WHEN** the response assembles the profile block
- **THEN** Every line SHALL pass the same unit and terminal egress checks as stance lines.
- **AND** A caller-withheld page or unit SHALL affect no count and no generation.
- **AND** State SHALL be `ready` when at least one profile is served or `unchanged`, `empty` when the turn touches no domain with a profile, and `unavailable` when compilation fails or, for a non-empty turn, no reading could run while profile pages exist and no working subject's domain has a profile page the caller sees.
- **AND** When no reading could run and such a subject exists, the block SHALL serve the subject's domains with `selection` `none`.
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

- **WHEN** three touched domains each have a profile, and the ceiling fits only two of them with lines of 160 characters
- **THEN** the response serves the two most strongly touched profiles whole and lists the third profile in `omitted` with its ref

#### Scenario: A shared ancestor does not displace a directly touched profile
- **WHEN** a caller with unrestricted source access directly touches only two sibling domains and their fitted profiles fit together
- **AND** adding their shared ancestor would exceed the ceiling, also with cut lines
- **THEN** both direct profiles are served in selection order
- **AND** the ancestor appears in `omitted` as a read-on-demand pointer

#### Scenario: A profile line cannot expose a hidden reference

- **WHEN** a visible profile line names a page that this caller cannot see
- **THEN** the line receives the existing unit egress decision, and the block exposes no hidden reference or hidden-material count

#### Scenario: Profiles leave the turn's allowance whole

- **WHEN** the same turn is compiled once with profiles on and once with them off
- **THEN** the map, the turn slice, the task candidates and `budget.used_chars` are the same

#### Scenario: A known subject's goals survive an unrun selection

- **WHEN** a non-empty turn carries a `workspace` that equals a registered project key, the project's domain has a visible profile page, and neither selection reading can run
- **THEN** `selection` is `none`, the block is `ready`, and the project's profile is served

#### Scenario: A known subject whose profile admits no line stays unknown

- **WHEN** a non-empty turn carries a known project, neither selection reading can run, and the project's visible profile page admits no line
- **THEN** the block is `unavailable`, not `empty`

#### Scenario: The reply says the turn's own topics were not read

- **WHEN** the block is `ready` with `selection` `none` for a non-empty turn, whether the profile is served or `unchanged`
- **THEN** `limits` states that the turn's own topics were not checked and only the project's goals were looked up
- **AND** an empty turn adds no such limit

#### Scenario: Each profile says why it was chosen

- **WHEN** a response serves or omits a profile
- **THEN** its `basis` names the route: `named`, `semantic` or `lexical` with the score and the floor it reached for a turn-selected domain, `subject` for a working subject's domain, or `ancestor` with the touched domain it was added for
- **AND** a caller from whom egress may withhold any line receives, for a turn-selected domain, the route and the floor but no score, because a page's score follows all of its words, withheld ones included
- **AND** a domain reached by several routes names one, in this order: turn-selected, then subject, then ancestor
- **AND** the compact reply keeps `basis`
- **AND** `basis` does not enter the profile's `generation`, so a changed score alone does not resend an unchanged profile

#### Scenario: An incidental shared word does not select a profile when the vector reading ran

- **WHEN** the turn vector is available, a turn about a sore back shares one ordinary word with a travel profile, and the travel page's semantic score is below `profile_semantic_floor` while its keyword score reaches `profile_lexical_floor`
- **THEN** the travel profile is not served

#### Scenario: A profile the turn is about is not pushed out by a keyword score

- **WHEN** the turn vector is available, a health page's semantic score reaches the floor, and two other pages reach only the keyword floor
- **THEN** the health profile is served with `basis.route` `semantic`

#### Scenario: A cut turn-selected profile is listed

- **WHEN** three domains reach the semantic floor, none of them is an ancestor of another, and `profile_domains_max` is 2
- **THEN** the two highest-scoring profiles are served and the third is listed in `omitted` with its `basis`

#### Scenario: A page not yet embedded keeps the keyword rule

- **WHEN** the turn vector is available, a profile page was edited after the last embedding pass so the semantic reading has no score for it, and its keyword score reaches `profile_lexical_floor`
- **THEN** the profile is served with `basis.route` `lexical`

#### Scenario: A question between two subjects brings both profiles

- **WHEN** a turn says that the person loves the soundtrack of a named game and asks what else to listen to, and the vault holds a games and a music profile
- **THEN** both profiles are served whole

#### Scenario: A turn that points to no subject selects nothing

- **WHEN** a turn such as "make it shorter" scores about the same against every one of eight profile pages, also above the floor
- **THEN** no profile is selected, and the profiles that the client holds stay in its continuity token

#### Scenario: The other profiles are named once

- **WHEN** the first non-empty turn of a conversation serves some of the caller's profiles, or none
- **THEN** `others` names in one line every admitted profile that the caller was not sent, with the call that opens one
- **AND** a later turn with the returned continuity token carries no `others`

#### Scenario: A reply without room leaves the names owed

- **WHEN** the reply is cut to the caller's size and `others` does not fit, or the hook does not print it
- **THEN** the continuity token does not say that the names were delivered
- **AND** the next turn with that token carries `others` when its reply has room

#### Scenario: A name opens its profile

- **WHEN** the turn is the label of a profile's domain and nothing else, and no reading would select that profile
- **THEN** the profile is served whole with `basis.route` `named`

#### Scenario: A client's profile stays with its project

- **WHEN** a profile page names a project that the project registry marks `tenant_scoped`, or such projects alone hold its domain in that registry, and the request neither works on that project nor says the profile's label or key
- **THEN** neither `domain_profiles` nor the profile of a session start serves or names that profile
- **AND** the other parts of the reply treat its page as any other page
- **AND** a request that works on the project, or that says the name, treats it as any other

### Requirement: The start-of-turn hook renders the profiles

The hook SHALL render served domain profiles outside its render ceiling, as it renders the stance and skills blocks.
The hook's own cap SHALL equal the largest `profiles_max_chars` that a vault may set. It SHALL name each profile page once, and print the profiles of `omitted` with their pages and the line of `others`.
The hook SHALL keep held profiles through the continuity token and SHALL keep no separate state file for them.

#### Scenario: A real service packet renders whole profiles

- **WHEN** the hook renders the maps response of a served vault with a games profile under a tight render ceiling
- **THEN** the games profile lines appear whole, and the map and turn context keep their own ceiling

#### Scenario: Long profiles do not cost the turn its other context

- **WHEN** the recalled context and its whole profiles are together longer than the client shows
- **THEN** the map and the turn context are printed, and the last profiles lose their closing lines, which the hook counts, or are named with their page
- **AND** the same holds for the text of a session start, where profiles of up to 4,000 characters give way last and longer ones keep at least that much

### Requirement: Served profile lines carry their categories
A served profile line that is a semantic unit SHALL carry `categories`, and every renderer of the line SHALL show them before its text. The `domain_profiles` block SHALL carry `category_definitions`: for each category that a served line uses, its `teach` line or else its `description`, and its `skill` when set. Lines SHALL take `budgets.profiles_max_chars` first, and definitions SHALL fill what is left. A definition that does not fit SHALL be counted in `definitions_omitted`.

#### Scenario: A goal line is served as a goal
- **WHEN** a selected profile holds `- [goal] Keep monthly spending under budget`
- **THEN** the served line carries `categories` `["goal"]`, the rendered block shows `[goal]` before the text, and `category_definitions` carries the meaning of `goal`

#### Scenario: Profiles use the same key with different meanings
- **WHEN** two served profiles use one category key with different admitted definitions
- **THEN** each definition names the pages whose lines it covers
- **AND** an edit to a served definition changes the profile generation

#### Scenario: A client holds another profile
- **WHEN** the client refreshes one profile while keeping another unchanged
- **THEN** each vault definition names the pages of the refreshed lines it covers even if the other use of its key stays on the client
- **AND** the service does not repeat unchanged lines or their definitions

#### Scenario: Definitions never push out a profile line
- **WHEN** the profile block has room for its lines but not for every definition
- **THEN** every line that fitted before is still served, `omitted` is unchanged, and `definitions_omitted` counts the missing definitions

#### Scenario: The compact reply keeps the categories
- **WHEN** a client receives the compact form of a maps response that serves a `[goal]` line
- **THEN** the line is text that opens with `[goal]`, under the one reference of its page, and has no `categories` and no reference of its own
- **AND** the block keeps its `category_definitions`

## ADDED Requirements

### Requirement: A profile that builds on another gives its domain that parent

A page relation whose definition declares the behaviour `nests_domain`, from one live domain profile page to another, SHALL give the first page's domain the second page's domain as `parent` in the domain registry, in the commit of the save that leaves the relation. The page SHALL be saved whatever happens to the registry, and the reply SHALL say what happened.

#### Scenario: What declares the behaviour
- **WHEN** a relation is the shipped `refines`, or an extension of it
- **THEN** it has the behaviour

#### Scenario: The rest of the registry
- **WHEN** a save writes a parent
- **THEN** the comments and the other values of the registry stay, and the version before the write is kept

#### Scenario: The owner says that one profile builds on another
- **WHEN** a save adds `refines` from the board games profile to the games profile, and the domain `board-games` has no parent
- **THEN** the same commit sets `parent: games` on `board-games`, and the reply says so

#### Scenario: The domain is new
- **WHEN** a new profile page introduces its domain and builds on the games profile
- **THEN** one write of the registry adds the domain with its parent

#### Scenario: The broader page comes later
- **WHEN** a profile page is created that an existing profile page already names with such a relation
- **THEN** the domain of the existing page gets its parent in the commit of the creation

#### Scenario: The domain has another parent
- **WHEN** `board-games` has the parent `hobbies`
- **THEN** it keeps that parent, and the reply names both

#### Scenario: The relation is removed
- **WHEN** a later save removes the relation that gave `board-games` its parent
- **THEN** the domain keeps that parent until its `parent` in the domain registry is changed

#### Scenario: A page that the writer may not see
- **WHEN** the save, or a page that it points at or that points at it, concerns a profile page that the writer may not see
- **THEN** the reply and the registry are the same as in a vault without that page

#### Scenario: A loop
- **WHEN** `games` already builds on `board-games`
- **THEN** no parent is written, and the reply says that it would be a loop

#### Scenario: The caller may not change the registry
- **WHEN** the registry is read-only, or belongs to an owner who is not the caller, or needs an approval of its own
- **THEN** the page is saved, the registry keeps its bytes, and the reply names the entry that the owner has to set

#### Scenario: One line refines another
- **WHEN** a relation stands on a line of a profile, or points at one
- **THEN** no domain gets a parent from it

### Requirement: The framing says what to pass on

The `about` of a profiles block and of a session profile SHALL say that an agent which passes work on puts in the brief the one line that clearly decides how the work is done, or none, and that what a line calls for beyond the request is proposed to the person, neither built unasked nor dropped.

#### Scenario: A turn with a profile
- **WHEN** a recall serves the `atlas` profile with lines
- **THEN** its `about` holds that sentence once, and a later recall that repeats no line does not repeat it
