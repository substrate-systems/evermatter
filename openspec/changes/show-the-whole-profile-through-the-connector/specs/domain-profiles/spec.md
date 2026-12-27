## MODIFIED Requirements

### Requirement: Maps responses serve the profiles that a turn touches

Unless `EXOMEM_ACTIVATION_PROFILES=off`, each maps response SHALL carry `domain_profiles` with `state`, `profiles`, `omitted` and `selection`.
Each profile entry SHALL carry `domain`, `label`, `generation`, `state`, `lines`, `omitted`, `expired` and `basis`. Each line SHALL be an admitted `{ref, text}` with `review_due` when applicable.

#### Scenario: Selection uses admitted profile pages
- **WHEN** a maps request reaches profile selection
- **THEN** The product SHALL decide which domains a turn selects by retrieval restricted to the caller's admitted profile pages. A page that is not a profile never touches a domain. The working subject's domains are touched in addition, under the requirement "Recall touches the working subject's domains".
- **AND** A semantic reading SHALL score each profile page's stored chunks against the turn's vector and take the page's best chunk score. The vector is the one the activation pass already encoded: the turn slice's, or the task-context dense lane's when the slice encodes nothing, as on a small catalogue. The response SHALL NOT encode the turn again.
- **AND** The semantic reading SHALL cost in proportion to the number of profile pages, not the size of the vault.
- **AND** A lexical reading SHALL run one bounded keyword query over the same pages. It SHALL read the catalogue at the lexical checkpoint the activation request already holds, and SHALL NOT take a new freshness snapshot or walk the vault. A catalogue that is not ready at that checkpoint leaves the reading unrun.
- **AND** A page that the semantic reading scored SHALL be selected only when its semantic score reaches `budgets.profile_semantic_floor`; its keyword score SHALL neither select nor rank it. A page that the semantic reading did not score SHALL be selected when its keyword score reaches `budgets.profile_lexical_floor`. The keyword query SHALL run only when at least one candidate page has no semantic score.
- **AND** Pages selected by their semantic score SHALL rank before pages selected by their keyword score, and within each group by the selecting score divided by its floor, and the response SHALL keep at most `budgets.profile_domains_max` selected domains. A selected domain that this cap cuts SHALL be listed in `omitted` with its `domain`, `label`, `ref` and `basis`, within the bound that a compact connector recall has for that list, after the same admission as a served one, unless it is already served as an ancestor of a kept domain. Subject domains have their own cap, and ancestors follow after both caps, so they count against neither.
- **AND** The three limits are vault-owned activation conventions with shipped defaults of 0.50, 8.5 and 2. The floors accept a number in 0..1 and 0..100, and the cap accepts a whole number in 1..8.
- **AND** `selection` SHALL be `semantic` when the vector reading ran, `lexical` when it could not run and only the keyword reading did, and `none` when neither reading could run.
- **AND** For a caller who sees only part of the vault, each reading SHALL score only the profile pages that caller can see, and the keyword reading SHALL take its statistics over those pages, so that no hidden page moves a score.
- **AND** It SHALL make no model call.
- **AND** The selection SHALL hold no list of domains or words, and no limit, in code. The bound on the names of profiles without room is not part of the selection.
- **AND** A turn that touches no domain with a profile, by selection or as a working subject, SHALL receive no domain profile.

#### Scenario: The profile block fits within its own budget
- **WHEN** the response fits the selected profiles
- **THEN** Each profile SHALL fit whole lines within the vault's `budgets.domain_profile_max_chars`.
- **AND** All domain profiles together SHALL fit within `budgets.profiles_max_chars`.
- **AND** Both are vault-owned activation conventions, with shipped defaults of 1200 and 2400. Each accepts a whole number in 0..8000.
- **AND** For a compact connector recall of at least the default size, `budgets.connector_profiles_max_chars` SHALL take the place of each of the two budgets that is smaller, unless one of them is 0. Its shipped default is 12000 and it accepts a whole number in 0..16000.
- **AND** The block SHALL have its own bound. It SHALL neither reduce the request's `max_chars` nor count in `budget.used_chars`.

#### Scenario: The profile block applies the fitting and release rules
- **WHEN** the response orders and releases the fitted profiles
- **THEN** For callers with unrestricted source access, the fitter SHALL consider directly touched domains first: the turn's selected domains in selection order, then the working subject's domains. Remaining ancestors follow in that order, nearest ancestor first for each touched domain.
- **AND** For other callers, the fitter SHALL consider each directly touched domain immediately followed by its ancestors, nearest first, the turn's selected domains before the working subject's.
- **AND** The block SHALL keep the fitter's order and include each domain once.
- **AND** When unrestricted source access changes the fitting order of a nonempty block, the packet guard and command release SHALL recheck access. If access has narrowed, the fitted reply, its continuation and its compiled generation SHALL be withheld. The dispatcher SHALL recheck collection ownership and full-source access before recording served context or one-time notices.
- **AND** A profile that does not fit SHALL be listed in `omitted` with its `domain`, `label`, `ref` and `basis`, so the agent can read it on demand. A compact connector recall bounds that list, under the requirement "A compact connector recall names few of the profiles that it leaves out".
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
- **THEN** its `basis` names the route: `semantic` or `lexical` with the score and the floor it reached for a turn-selected domain, `subject` for a working subject's domain, or `ancestor` with the touched domain it was added for
- **AND** a caller from whom egress may withhold any line receives, for a turn-selected domain, the route and the floor but no score, because a page's score follows all of its words, withheld ones included
- **AND** a domain reached by several routes names one, in this order: turn-selected, then subject, then ancestor
- **AND** the compact reply keeps `basis`
- **AND** `basis` does not enter the profile's `generation`, so a changed score alone does not resend an unchanged profile

#### Scenario: An incidental shared word does not select a profile when the vector reading ran

- **WHEN** the turn vector is available, a turn about a sore back shares one ordinary word with a travel profile, and the travel page's semantic score is below `profile_semantic_floor` while its keyword score reaches `profile_lexical_floor`
- **THEN** the travel profile is not served and not listed in `omitted`

#### Scenario: A profile the turn is about is not pushed out by a keyword score

- **WHEN** the turn vector is available, a health page's semantic score reaches the floor, and two other pages reach only the keyword floor
- **THEN** the health profile is served with `basis.route` `semantic`

#### Scenario: A cut turn-selected profile is listed

- **WHEN** three domains reach the semantic floor, none of them is an ancestor of another, and `profile_domains_max` is 2
- **THEN** the two highest-scoring profiles are served and the third is listed in `omitted` with its `basis`

#### Scenario: A page not yet embedded keeps the keyword rule

- **WHEN** the turn vector is available, a profile page was edited after the last embedding pass so the semantic reading has no score for it, and its keyword score reaches `profile_lexical_floor`
- **THEN** the profile is served with `basis.route` `lexical`

## ADDED Requirements

### Requirement: A connector recall brings the whole profile of the product

A compact connector recall of at least the default size SHALL bring every line of a touched profile that the caller may see, while the budget for connector recalls holds it. A profile without room SHALL NOT count as delivered. From the default size up, each profile with lines SHALL state before them how many it shows. A profile shown in a compact connector recall of any size SHALL state how many lines are missing when that count is nonzero.

#### Scenario: A goal past the ordinary budget
- **WHEN** an assistant without hooks recalls for the first time about a product whose profile is longer than the ordinary budget
- **THEN** the reply holds every line of that profile

#### Scenario: Two products, then the second alone
- **WHEN** one message is about two products and only the first profile has room, and the next message is about the second product
- **THEN** the second reply holds every line of the second profile

#### Scenario: The last goal was edited
- **WHEN** the last line of a delivered profile that fits the budget changes and the next message is about the same product
- **THEN** the reply holds the whole profile with the new line

#### Scenario: A small recall came first
- **WHEN** a caller asked for less than the default size and then recalls at the default size about the same product
- **THEN** the second reply holds every line of the profile

### Requirement: A compact connector recall names few of the profiles that it leaves out

A compact connector recall of any size SHALL name at most 3 of the profiles that it leaves out, in the order of the packet's list, and SHALL count the others in `omitted_more`. Both fields SHALL stand after `profiles`; only the definitions of categories and the note on the profiles' subject may follow them. Every other reply SHALL name each such profile.

#### Scenario: The order of the names
- **WHEN** a recall leaves out profiles that had no room and products past a cap
- **THEN** the profiles that had no room are named first, then the selected products past `budgets.profile_domains_max`, then a bound project's own past `budgets.profile_subject_domains_max`

#### Scenario: Many products match one message
- **WHEN** a compact connector recall, of the default size or one character less, matches 80 products and serves the profiles of two
- **THEN** the reply holds the goals of those two, then the names of 3 others, then the count of the remaining 75
