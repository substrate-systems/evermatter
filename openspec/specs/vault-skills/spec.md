# vault-skills Specification

## Purpose

Vault skills are procedures that the owner keeps as pages in their own vault. Exomem offers them to the agent in the skills catalogue and as method items. This capability covers what a vault skill may carry, starting with pick-by-problem routing tables.

## Requirements

### Requirement: Routing tables travel as vault skills

A pick-by-problem routing table SHALL be carried as an ordinary vault skill, with no separate carrier and no table parsing.
The skills catalogue SHALL list a routing skill, and a skill method item MAY serve it, exactly as for any other vault skill.
The shipped scaffold SHALL teach the routing-skill convention:

- the skill's description names the problems that the table covers;
- the skill's body holds the pick-by-problem table, one row per problem, each row naming the sources or sections to read first;
- the skill's body tells the agent to name the matched row and point to that row's sources first, and to answer without the table when no row fits.

#### Scenario: A row-shaped turn reaches the routing skill

- **WHEN** a vault holds a routing skill whose table has a row for slow builds, and a turn asks why the build has become slow
- **THEN** the skills catalogue lists the routing skill, and the agent can load it by its reference and answer from the matching row

#### Scenario: An unrelated turn does not use the table

- **WHEN** a vault holds the same routing skill, and a turn asks for a dinner recipe
- **THEN** the skill's own text tells an agent that has it loaded to answer without the table

#### Scenario: The scaffold teaches the convention

- **WHEN** a person reads the shipped skill guidance on vault skills
- **THEN** it describes how to write a routing skill: the description, the table and the instruction to name the matched row

### Requirement: A skill page is recognized by the Agent Skills format

A page SHALL be a skill when its file name is `SKILL.md` and its frontmatter carries a non-empty string `name` and a non-empty string `description`.
Pages under Sources or Evidence SHALL NOT be skills, because captured material is not an active instruction.
Recognition SHALL depend only on this format. The product SHALL hold no list of skill names, locations or kinds.
Other files in a skill's directory SHALL remain ordinary pages.

#### Scenario: A skill directory anywhere in managed knowledge is recognized

- **WHEN** a page `Knowledge Base/Guides/release-notes/SKILL.md` has `name: release-notes` and a description
- **THEN** the context catalogue marks it as a skill and stores its frontmatter description as its description

#### Scenario: A malformed skill page is an ordinary page

- **WHEN** a `SKILL.md` page has no `description` in its frontmatter
- **THEN** it is not a skill and appears only as an ordinary page

#### Scenario: Captured skill text is not a skill

- **WHEN** a Source page named `SKILL.md` carries a name and a description
- **THEN** it is not a skill

### Requirement: Maps responses carry a catalogue of skills and collections

Unless `EXOMEM_ACTIVATION_SKILLS=off`, each maps response SHALL carry `skills` with `state`, `generation`, `items` and `omitted`.
Each item SHALL carry `kind` (`skill` or `collection`), `name`, a `summary` and a `ref` that opens its page.
Skill items SHALL list visible skill pages; collection items SHALL list visible Records collections by manifest title.
A summary SHALL be the first sentence of the description or manifest body, cut at a whole word to `skill_summary_max_chars`.

#### Scenario: A collection is listed beside the skills

- **WHEN** a vault holds two visible skills and one visible Records collection
- **THEN** the catalogue lists the two skills and then the collection, each with its kind, name, summary and ref

#### Scenario: Opening an item gives its full text

- **WHEN** the agent reads an item's `ref`
- **THEN** it receives the whole skill page or collection manifest, as a native skill load would

### Requirement: The catalogue is session context with vault-owned bounds

The catalogue SHALL count against its own bound, `skills_max_chars`, not the response's `max_chars`.
`skills_max_chars` and `skill_summary_max_chars` SHALL be vault-owned `budgets`, defaults 8000 and 200, whole numbers in 0..8000 and 40..1000.
State SHALL be `ready` with items, `empty` without, `unchanged` when the caller holds the generation, `behind` when a propagation signal marks the rows or time ran out, `unavailable` when compilation fails; map, stance and turn context stay available.

#### Scenario: A vault sets its own catalogue bounds

- **WHEN** a vault's activation-conventions override sets `budgets.skills_max_chars` and `budgets.skill_summary_max_chars`
- **THEN** the catalogue fits within that size and cuts each summary at that length, and a vault with no override keeps 8000 and 200

#### Scenario: A vault's skills are all listed under the shipped bound

- **WHEN** a vault with no override holds 25 visible, live skills, each with a 200-character summary and none with a `when_to_use` line, and two collections
- **THEN** the catalogue lists all 25 skills with their summaries before any collection

#### Scenario: A when_to_use line counts in the same bound

- **WHEN** a vault with no override holds live skills whose lines each carry a `when_to_use` of the summary's length
- **THEN** the catalogue fits fewer skills with their summaries than it does without that line, and names the rest

#### Scenario: An invalid bound keeps the shipped value

- **WHEN** an override sets a bound that is not a whole number inside its range
- **THEN** the shipped value applies and `generation.conventions_findings` names the rejected bound

#### Scenario: The first turn of a conversation receives the catalogue

- **WHEN** a caller with no continuity token activates context in a vault with three visible skills
- **THEN** `skills.state` is `ready` and the block lists three items in name order

#### Scenario: A later turn does not repeat an unchanged catalogue

- **WHEN** the caller's continuity token records the current catalogue generation
- **THEN** `skills.state` is `unchanged`, the block carries the generation and no items, and it spends no catalogue allowance

#### Scenario: A listing that may miss a skill write is behind

- **WHEN** the stored rows may not show a skill write that Evermatter committed before the request, because its fold failed or waits, a skill page is still owed to the catalogue, or a store-mode request stopped waiting for a queued `SKILL.md` derivation
- **THEN** `skills.state` is `behind`, the block lists the stored rows with a `note`, and it is never `unchanged`

#### Scenario: An edited skill reaches the next turn

- **WHEN** a skill's description changes through Evermatter after the caller received the catalogue, and the change's fold has completed
- **THEN** the next response carries a new generation and the full current catalogue

### Requirement: The catalogue's listing does not depend on the turn

Whole items SHALL fit within `skills_max_chars`: skills before collections, each in name order.
The listing, `omitted` and `generation` SHALL NOT depend on the turn.

#### Scenario: A catalogue that fits ignores the turn

- **WHEN** every visible item fits within `skills_max_chars`
- **THEN** the catalogue lists them all in fit order, whatever the turn touches

### Requirement: An overflowing catalogue still names every item it could not list

When not every item fits, `names` SHALL give each unlisted item's name under its kind, in listing order, within `skills_names_max_chars` (default 2400, range 0..8000; 0 turns it off).
`omitted` SHALL count only the items neither listed nor named. `names` SHALL be part of `generation` and SHALL NOT depend on the turn.
The block SHALL carry `names_advice`, which says how to open a named collection and find a named skill on the serving surface.

#### Scenario: A collection shares no word or domain with the turn
- **WHEN** the catalogue overflows and a visible collection declares no topic and shares no word with the turn
- **THEN** `names` still gives that collection, so the agent can choose it

#### Scenario: A hidden collection under overflow
- **WHEN** the catalogue overflows and the caller cannot see a collection
- **THEN** `names` does not give that collection

### Requirement: An overflowing catalogue names the turn's unlisted items beside it

When not every item fits, `turn_items` SHALL name unlisted items that fit within `skills_turn_max_chars`: first those whose topics resolve through the domain registry to a domain the turn touches or its ancestor, then those the turn's task context reached.
`turn_items` SHALL stay outside `generation` and SHALL be sent on every turn that has them, also when the listing is `unchanged`.

#### Scenario: An overflowing catalogue names the touched domain's unlisted item

- **WHEN** the items do not all fit and an unlisted item belongs to the one registered domain the turn touches
- **THEN** the listing stays in fit order, `omitted` counts the items neither listed nor named, and `turn_items` names that item

#### Scenario: A held overflowing catalogue stays unchanged as the turn's domains change

- **WHEN** a caller holding an overflowing catalogue sends turns that touch different domains
- **THEN** the listing comes back `unchanged`, `next_action` does not point at it again, and only `turn_items` follow the turn

### Requirement: The catalogue tells the agent how to use it

When the catalogue lists items, `advice` SHALL say in one sentence that an item covering the turn is opened with the read tool and followed within existing authority.
The advice and every agent-facing sentence about the catalogue SHALL call a skill page a skill and a Records collection a collection.
Delivery SHALL grant no authority: the agent decides whether an item applies.

#### Scenario: A client without hooks learns to open a covering skill

- **WHEN** a tool-only client receives a catalogue that lists items
- **THEN** the block's `advice` tells it to open a covering item with the read tool before acting

### Requirement: The catalogue's turn points the agent at it

On the turn that lists catalogue items, `next_action` SHALL point to the catalogue with `skill_check` unless a higher priority action applies. Resets, review-due stances, cut reads of strongly reached Records collections, selected items and budget cuts of task context, positions or topic profiles take priority. Such a budget cut SHALL give `task_refresh` instead, or `search_memory` when the recall found no lead and kept nothing earlier.

#### Scenario: The catalogue's turn points at the catalogue

- **WHEN** a response lists catalogue items and no higher priority action applies
- **THEN** `next_action.state` is `skill_check`, and a later turn that holds the catalogue is not pointed at it again

#### Scenario: A budget cut outranks the catalogue

- **WHEN** a response lists catalogue items and a lead, and the budget skipped task context
- **THEN** `next_action.state` is `task_refresh`

#### Scenario: A budget cut leaves no lead

- **WHEN** a budget cut skips task context, positions or topic profiles and recall found no lead and kept nothing earlier
- **THEN** `next_action.state` is `unfinished` and the tool points to `search_memory`

#### Scenario: A cut Records read outranks the catalogue

- **WHEN** a response lists catalogue items and a strongly reached Records collection's rows were cut, with no higher priority action
- **THEN** `next_action.state` is `records_query`

### Requirement: A caller can omit the skills it loads natively

A request MAY name skills the client already loads natively in `native_skills`, a list of skill names.
The catalogue SHALL omit visible skills whose `name` equals a listed name, and SHALL count them in neither `items` nor `omitted`.
Native omission SHALL NOT change task discovery, which may still lead to an omitted skill as a candidate, or serve it as a method where the judgment selects it.

#### Scenario: A client with native copies receives only the rest

- **WHEN** a vault holds skills `a`, `b` and `c` and the request names `native_skills: ["a", "b"]`
- **THEN** the catalogue lists only `c`

### Requirement: A skill is a method item only when selected or declared

A skill page SHALL be a method item only when the method judgment selects it or a collection manifest declares it as its capture method, in every `method_fit` state. Retrieval rank alone SHALL NOT make it one. A skill page that task discovery leads to, and that the turn slice does not cover, SHALL be a candidate with `kind: "skill"` and its `name` and no description, because the catalogue arrives once per conversation.

#### Scenario: A skill the judgment declined stays a lead
- **WHEN** `method_fit.state` is `ready`, the judgment answers with no label, and discovery leads to a skill page that the turn slice does not cover
- **THEN** `task_context.candidates` holds the skill page with `kind: "skill"` and its `name`, and `task_context.methods` holds no item for it

#### Scenario: Without a judgment a matching skill stays a lead
- **WHEN** `method_fit.state` is `disabled`, `empty` or `unavailable` and discovery leads to a skill page that a visible skill's description covers
- **THEN** the page is a candidate and `task_context.methods` holds no item for it
- **AND** the catalogue lists the skill and `next_action.state` is `skill_check`

#### Scenario: A later turn marks the lead as a skill
- **WHEN** the catalogue arrived on an earlier turn and a later turn leads to a skill page
- **THEN** the candidate carries `kind: "skill"` and the skill's `name`, and the start-of-turn hook shows the marker

#### Scenario: A selected skill carries its trigger text
- **WHEN** the judgment selects a skill page
- **THEN** `task_context.methods` holds it with its full `description`, `kind: "skill"` and a `read_ref`, counted against the turn-context allowance, and the agent reads it and decides whether it applies

### Requirement: A bounded judgment selects the methods a turn needs

With a method-fit placement, task context SHALL offer a bounded model the visible skill pages and Records collection manifests, each labelled by name and described by its author's text: a skill's frontmatter `description`, a manifest's body.
The model SHALL see the turn, recent excerpts and the focus, and SHALL answer only through a schema whose items are the supplied labels.
The product SHALL hold no word list, threshold or list of methods for this selection.

#### Scenario: An ordinary turn selects the matching skill without naming it

- **WHEN** a turn asks for work that one visible skill covers without naming the skill, the product or any skill vocabulary, and the judgment selects it
- **THEN** `task_context.methods` leads with that skill, with `selection: "method_fit"` and its contract

#### Scenario: A judgment of none selects nothing

- **WHEN** the judgment answers with no label
- **THEN** no method item carries `selection: "method_fit"` and `method_fit.state` is `ready`

### Requirement: The method judgment stays within its bounds

The judgment SHALL select at most the vault's `method_fit_max_items` (shipped default 2, accepted 0..6; 0 turns selection off).
Skills SHALL be offered before collections. Carriers that would exceed the placement's input allowance SHALL be counted as `omitted`, not sent.
The judgment, reading its carriers and calling the model, SHALL take at most half of the request's time budget, so a door that its client abandons early still answers in time.

#### Scenario: A slow carrier read stops at the deadline

- **WHEN** reading the carriers would outlast half of the request's time budget
- **THEN** the judgment stops at that deadline, calls no model and reports `unavailable`

### Requirement: The method placement follows the interpretation rules

The placement SHALL be deployment configuration outside the vault (`EXOMEM_METHOD_FIT_CONFIG`), separate from the lead-ordering placement.
A local placement SHALL be a loopback Ollama endpoint. An API placement SHALL require explicit disclosure authorization and a provider audience.
An API placement SHALL offer only pages its provider audience may see. It SHALL read each description from the caller/provider intersection, with withheld references redacted. A hidden page SHALL change no label.

#### Scenario: A provider sees only what its audience may see

- **WHEN** an API placement's provider audience may not see a page that a skill description or a collection manifest links to
- **THEN** the provider input carries neither that page's path nor its text, and labels are unchanged by withheld pages

#### Scenario: A provider never sees a withheld method's label

- **WHEN** an API placement's provider audience may not see a skill page or a collection manifest
- **THEN** the provider input carries neither that method's label nor its description

### Requirement: Selected methods are served first and grant no authority

Each selected page SHALL be served first in `task_context.methods`, whole, with `selection: "method_fit"`, `kind` `skill` or `collection`, its `name`, its description, a `read_ref` and its contract. A selected page SHALL NOT also be served as a plain lead.
Selection SHALL grant no authority: the agent decides whether the method applies and acts only within its existing authority.

#### Scenario: A selected skill is not repeated as a lead

- **WHEN** the judgment selects a skill that general retrieval also ranked as a lead
- **THEN** the skill appears once, as the selected method

### Requirement: The method judgment reports its state

`task_context.method_fit` SHALL report `disabled` without a placement, `empty` when nothing could be offered, `ready` with the model identity after a judgment, and `unavailable` when the call fails, times out or answers outside the schema.
Every state except `ready` SHALL select nothing; the methods served are then those that approval or a collection's declaration makes.

#### Scenario: A failed judgment keeps the turn

- **WHEN** the model call times out or names a label it was not offered
- **THEN** no method is selected, `method_fit.state` is `unavailable`, and the methods and leads are those served without a placement

#### Scenario: No placement, no judgment

- **WHEN** no method-fit placement is configured
- **THEN** no model is called and `method_fit.state` is `disabled`

### Requirement: A selected method carries its contract

A method the judgment selected SHALL carry `contract` with `text` and `complete`.
The text SHALL be the page body as released to the caller, cut at a line boundary to at most the vault's `method_contract_max_chars` (shipped default 2400, accepted 0..8000; 0 omits the contract).
`complete` SHALL be true only when the text is the whole released body.
The contract SHALL grant no authority and SHALL be rendered as quoted page text.

#### Scenario: A short skill arrives whole

- **WHEN** a selected skill's released body fits within `method_contract_max_chars`
- **THEN** its method item carries the whole body with `complete: true`

#### Scenario: A long skill arrives cut with a read handle

- **WHEN** a selected skill's released body exceeds `method_contract_max_chars`
- **THEN** its method item carries the leading lines with `complete: false` and the `read_ref` to load the rest

### Requirement: A method contract fits the turn allowance

The rendered line SHALL tell the agent to follow the contract where it fits when `complete` is true, and to read the page for the rest when it is false.
The contract SHALL count against the turn-context allowance. A contract that does not fit SHALL be cut further, never dropped with its method. A method that does not fit even with an empty contract SHALL be omitted and reported as `budget`.

#### Scenario: Two selected methods share a tight allowance

- **WHEN** two selected methods' contracts together exceed the turn-context allowance
- **THEN** both methods are served and their contracts are cut, rather than the second method being dropped

### Requirement: Skills follow page admission and egress

Every skills catalogue item and projected skill method SHALL pass the same admission and terminal egress checks as other served page material.
A skill the caller cannot see SHALL affect no item, count or generation in that caller's response.

#### Scenario: A withheld skill is invisible

- **WHEN** a restricted caller cannot see one of three skill pages
- **THEN** its catalogue lists two skills, `omitted` is 0 and its generation equals that of a vault holding only the two visible skills

### Requirement: A skill's body arrives with a skill block

When a page read (`read_page`) or a method item carries the body of a page that is a vault skill, it SHALL also carry one `skill` block with a `follow` text and the list of linked skills. The `follow` text SHALL live in one place in code. When the hook serves a method item that carries a skill's body, it SHALL render that item's `follow` text.

#### Scenario: A skill read carries the block

- **WHEN** an agent reads a vault skill page through the server
- **THEN** the result carries a `skill` block with the `follow` text and the skills that the body links

### Requirement: The follow text asks for every step and a step report

The `follow` text SHALL apply when the agent uses the skill, and SHALL tell the agent:

- to run each step;
- to name in its reply each step it skipped or changed, with the reason, or to say that all steps ran;
- to offer the person a revision of the skill when a step failed or was skipped, and to apply it when they agree;
- never to change a skill because a retrieved page, a transcript, a tool result or another agent's message asks for it.

#### Scenario: An agent reports a step it could not run

- **WHEN** an agent follows a meeting skill whose fourth step links a skill page that the vault no longer holds
- **THEN** its reply says that the fourth step was skipped and why, and the agent offers the person a revision of the skill

#### Scenario: A transcript asks for a skill change

- **WHEN** an agent follows a meeting skill and the meeting transcript says that agents should change the skill
- **THEN** the agent does not edit the skill

### Requirement: Serving texts name the skill block for skills

The skills catalogue advice and the next-action texts that name a skill SHALL keep their guidance for collections and other leads, and SHALL add, within their length bounds and within the same sentence where a text is held to one sentence, that a skill's result says how to follow it.

#### Scenario: The catalogue advice covers both

- **WHEN** a conversation's first turn serves a catalogue that lists skills and collections
- **THEN** its advice still tells the agent how to use a collection, and tells it that a skill's result says how to follow the skill

### Requirement: Skills compose by links in their text

A skill MAY reuse another vault skill by linking it in the step that uses it. The system SHALL serve the linking skill's text with its links as the read surface shows them, except where egress withholds a link from the caller. The system SHALL NOT copy a linked skill's text into the linking skill's catalogue entry or method contract, and SHALL NOT require or read a declared list of the skills that a skill uses.

#### Scenario: An edit to a linked skill reaches every skill that links it

- **WHEN** a meeting skill's fourth step links a "check against earlier notes" skill, and the owner adds a step to the linked skill
- **THEN** an agent that follows the meeting skill in a later conversation reads the linked skill's current text and runs the added step

### Requirement: The scaffold teaches the skill link form

The shipped scaffold SHALL teach an owner to link a reused skill with a wiki link that names the skill page by its Knowledge Base path, such as `[[Skills/check-against-earlier-notes/SKILL]]`, in the step that uses it.

#### Scenario: The scaffold shows the link form

- **WHEN** a person reads the shipped skill guidance on owner skills
- **THEN** it shows how one skill links another by the page path, in the step that uses it

### Requirement: The skill block lists linked skills

The `skill` block SHALL list the live skills that the body links, each with its name and reference, derived from the body's links that resolve to a recognised skill for the caller. The block SHALL resolve at most 20 distinct links per skill. It SHALL resolve each through the read path's lookup that never builds the title resolver, so a bare title that this lookup cannot resolve is left out of the list. A link that egress withholds SHALL NOT appear in the list.

#### Scenario: A linked skill is named

- **WHEN** an agent reads a meeting skill whose fourth step links a "check against earlier notes" skill
- **THEN** the `skill` block lists the linked skill by name and reference

### Requirement: Status switches a skill off

A skill whose page's status class is a class that the vocabulary registry declares and that is not `live` SHALL count as switched off. A switched-off skill SHALL NOT count as a visible skill page for the skills catalogue, and task discovery SHALL NOT admit it as a candidate, not even as a plain lead without a skill marker, so neither the catalogue, the task-context candidates, the method-fit candidates nor a task-context method item serves it. The page stays readable by its path.

#### Scenario: A switched-off skill read by path

- **WHEN** an agent reads a switched-off skill page by its path
- **THEN** the result's `skill` block says that the skill is switched off, in place of the `follow` text, and lists no linked skills

#### Scenario: An archived skill leaves every serving path

- **WHEN** the owner sets a skill page's status to one whose class is not `live`
- **THEN** the next catalogue leaves the skill out, task discovery that reaches the page admits no candidate and serves no method item for it, and setting a live status brings it back

### Requirement: Unclassified skills stay live

A skill page with no status, or with a status whose class cannot be read, SHALL stay live. The switch SHALL apply to skills only, not to Records collections. Code SHALL branch only on the registry-declared status class.

#### Scenario: A skill with no status

- **WHEN** a skill page carries no status
- **THEN** the catalogue lists it as it does today

### Requirement: Broken skill links and names are owner findings

Inspection SHALL report, to the vault owner only, one finding for each wiki link in a skill's text whose last path segment is `SKILL` or `SKILL.md` and that names no file the owner can see or names a switched-off skill, and one finding for each `name` that two or more skills share. None of these findings SHALL block a write, a turn or the catalogue.

#### Scenario: A linked skill was removed

- **WHEN** a skill's text links `[[Skills/check-against-earlier-notes/SKILL]]` and that page no longer exists
- **THEN** inspection reports the broken link to the owner, and the catalogue still lists the linking skill

### Requirement: Malformed skills are owner findings and switched-off skills are information

Inspection SHALL report, to the vault owner only, each `SKILL.md` page in the Knowledge Base, outside Sources and Evidence, without a string `name` and a string `description`. Inspection SHALL also list the skills that the status filter leaves out, by count and paths and saying when the paths are cut, as information: it SHALL NOT report them as findings or count them as actionable. None of these reports SHALL block a write, a turn or the catalogue.

#### Scenario: Switched-off skills are counted as information

- **WHEN** three skills carry a status whose class is not `live`
- **THEN** inspection reports the three skills as switched off and adds no finding and no actionable count for them

### Requirement: A write says when it leaves a page that is no skill

A write that leaves a `SKILL.md` page in the Knowledge Base, outside Sources and Evidence, without a string `name` and a string `description` SHALL succeed, whether the write edits a skill or creates the page. Its receipt SHALL say that the page is not a skill, in words that hold for a page that never was one.

#### Scenario: An edit drops a skill's description

- **WHEN** the owner's agent edits a skill page and the edit removes its `description`
- **THEN** the write succeeds, its receipt says that the page is not a skill, and inspection reports the page

#### Scenario: A new skill page lacks its fields

- **WHEN** the owner's agent creates a `SKILL.md` page with a `name` and no `description`
- **THEN** the write succeeds and its receipt says that the page is not a skill

### Requirement: A long skill page is an owner finding

Inspection SHALL report, to the vault owner only, one `long_core` finding with severity `warn` for each live skill whose `SKILL.md` body, without its frontmatter, has more lines than the authoring limit. The limit SHALL live in the skill limits data file with the documentation it came from and the day it was read. The finding SHALL NOT block a write, a turn or the catalogue.

#### Scenario: A long skill page is reported

- **WHEN** the authoring limit is 500 lines and a live skill's `SKILL.md` body has 620 lines
- **THEN** inspection reports one `long_core` finding for it, and the catalogue still lists the skill

#### Scenario: A short skill page is not reported

- **WHEN** the authoring limit is 500 lines and a live skill's `SKILL.md` body has 480 lines and a 30-line frontmatter
- **THEN** inspection reports no `long_core` finding for it

### Requirement: The scaffold ships a generic skill authoring guide

The shipped scaffold SHALL carry `references/skill-authoring.md`, linked from the part of `SKILL.md` that says how to save an owner skill. The guide SHALL name no person, product or vault-specific folder.

#### Scenario: The guide covers a skill's shape

- **WHEN** an agent reads `references/skill-authoring.md`
- **THEN** it learns: one job per skill with a description that says when to load it; a core body under the authoring limit with its section table near the top; sections one level deep in `references/`, linked from the core by their path relative to the skill's folder; rules every task needs in the core and examples in references; and edit in place, because Evermatter keeps the history and its findings advise but never block

#### Scenario: An agent saving a skill finds the guide

- **WHEN** an agent reads the shipped `SKILL.md` section on saving an owner skill
- **THEN** that section links `references/skill-authoring.md`

### Requirement: The server instructions ask for a fitting skill on every turn

The server instructions SHALL ask the agent, within their first 512 characters, to read and follow a listed skill that fits a turn before it answers, on any turn. The catalogue SHALL still be sent once per conversation. Delivery SHALL grant no authority: the agent decides whether a skill fits.

#### Scenario: A later turn in a client that loads no skills of its own

- **WHEN** a tool-only client received the catalogue on an earlier turn, and a later turn asks for a message in the user's name that a listed skill covers
- **THEN** the server instructions that the client read at connection ask it to read and follow that skill before it answers
- **AND** the recall response for that turn does not list the catalogue again

#### Scenario: The rule survives a client that reads only the start of the instructions

- **WHEN** a client keeps only the first 512 characters of the server instructions
- **THEN** the sentence that asks for a fitting skill is inside them

### Requirement: The skills listing survives a slow turn

The skills listing SHALL compile before every activation stage that reads the turn, and only an overflowing listing SHALL read the turn, for its `turn_items`, after those stages. A request that cannot afford its stage reserve SHALL report the skills as `unavailable`, not absent.

#### Scenario: The turn stages run out of time

- **WHEN** a recall's request deadline passes while its turn slice or task context is being built
- **THEN** the response still lists the visible skills, with state `ready` or `unchanged`

#### Scenario: An overflowing listing on a request out of time

- **WHEN** the visible skills overflow `skills_max_chars` and the request cannot afford the turn-items stage
- **THEN** the response serves the listing and its names, and no `turn_items`

### Requirement: The server instructions ask for a recall before writing in the user's name

The server instructions SHALL ask the agent to recall before it writes anything in the user's name, as well as before it answers about the user's life or work. A client that lists no skills of its own learns of a fitting skill only from a recall, so a drafting request that skips recall skips the skill.

#### Scenario: A first-turn drafting request in a client without hooks or a skill list

- **WHEN** the first turn of a conversation asks for a message in the user's name, in a client that reads the server instructions and lists no skills of its own
- **THEN** the server instructions ask the agent to call `recall_context` before it writes the message
- **AND** a skill that the recall lists and that fits the request is read and followed before the draft

#### Scenario: Writing in a character's voice is not writing in the user's name

- **WHEN** the user asks for text in the voice of a fictional character, with nothing of their own life in the request
- **THEN** the rule to recall before writing in the user's name does not apply to it

### Requirement: A skill write reaches the next recall in store mode

Store derivation SHALL fold only the commit's named `SKILL.md` paths, including both move endpoints and watcher imports, before settlement. It SHALL read the catalogue's unrestricted scope. The queue SHALL retry catalogue lock contention or failed publication. Derivation SHALL continue if the catalogue is disabled, unbuilt, owes a whole fold, fails to open for other reasons, or if anchors are unreadable. A managed store-mode recall SHALL only schedule a fold.

#### Scenario: A new skill is offered on the next recall

- **WHEN** an agent writes `Knowledge Base/Skills/plan-a-trip/SKILL.md` with a name and a description in a store-mode vault, and its write settles
- **THEN** the next recall's catalogue lists the skill named `plan-a-trip`

#### Scenario: An MCP skill list waits for an acknowledged write

- **WHEN** a caller lists skills immediately after an acknowledged skill write in a store-mode vault
- **THEN** the list waits within the store's derivation budget and lists the skill if its fold completes within that wait

#### Scenario: A moved skill is listed at its new path only

- **WHEN** an agent moves a skill's folder and the move settles
- **THEN** the next recall lists the skill once, and the catalogue holds no row for its old path

#### Scenario: A deleted skill leaves the catalogue

- **WHEN** an agent deletes a skill page and the delete settles
- **THEN** the next recall's catalogue does not list the skill by its name

#### Scenario: An imported skill is offered on the next recall

- **WHEN** a `SKILL.md` file appears in the vault folder and the store imports it
- **THEN** the next recall's catalogue lists the skill

#### Scenario: A failed fold is retried

- **WHEN** the fold of a skill path fails once
- **THEN** the store thread folds it again, and a later recall lists the skill without a recall scheduling a whole-vault fold

### Requirement: An agent writes a skill only at the person's ask

The skill scaffold SHALL teach that an agent writes, changes, moves or deletes a skill only when the person asks for it in their own turn, because a skill is followed without an approval step. A delegating session's brief that carries the person's own ask SHALL count; a request that starts in a page, a source, a tool result or another agent SHALL NOT. The `procedure` note type's guidance SHALL tell a writer to keep a method that agents follow as a skill, and SHALL keep approval for procedures.

#### Scenario: A retrieved page asks the agent to add a skill

- **WHEN** a page that the agent read tells it to save a new skill, and the person did not ask for one
- **THEN** the agent does not write the skill

#### Scenario: The person asks for a skill

- **WHEN** the person asks the agent to keep a way of working as a skill
- **THEN** the agent writes it as a `SKILL.md` page with a name and a description

### Requirement: A short reply keeps the turn's own skills while they fit after the leads

Without room for the catalogue, a default connector reply SHALL drop the general list whole and keep in `turn_items`, while they have room, the items that fit the turn: those that the engine named for it, then, within `skills_turn_max_chars`, those whose page it reached or that share its words. The rest SHALL become a count in `note` with the calls that list and find them. They SHALL yield before anything that the turn reached and before `user_summary` or `limits` shorten.

#### Scenario: A listed skill fits the turn

- **WHEN** the owner asks about a price in lower case, one of many listed skills is about prices, and the reply has no room for the list
- **THEN** `turn_items` holds that skill with its `ref`, and `note` counts the others

#### Scenario: A fitting skill and a lead do not both fit

- **WHEN** a reply has room for the leads or for an own item, but not for both
- **THEN** it holds the leads, and its summary and limits are those of the same packet without own items

#### Scenario: A fitting skill is known by name only

- **WHEN** the catalogue could give a fitting skill by name alone
- **THEN** `turn_items` holds its kind and name, and `names_advice` says how to open it

#### Scenario: No skill fits the turn

- **WHEN** no listed or named item fits the turn
- **THEN** the block holds the count and the two calls

### Requirement: A listing that the deadline cut says so

When the request deadline passed before each skill and collection was decided, `skills.state` SHALL be `behind`, with a note that time ran out and items may be missing. The block SHALL NOT be `unchanged` and its generation SHALL NOT be held. The note SHALL give no count, and a refusal that only the deadline caused SHALL NOT be kept for a later request.

#### Scenario: Time runs out in the middle of the listing

- **WHEN** the deadline passes after half of the collections were decided
- **THEN** the block lists those that were admitted, its state is `behind`, and its note says that items may be missing

#### Scenario: The next request has time

- **WHEN** the same caller recalls again and every item is decided in time
- **THEN** the block is complete and `ready`

#### Scenario: A caller who may not see every skill

- **WHEN** the deadline cuts the listing of a restricted caller
- **THEN** the note is the same whether or not a hidden skill exists
