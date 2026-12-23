## ADDED Requirements

### Requirement: The default connector reply fits the size asked for

The JSON text that the connector returns for a default `activate_context` call SHALL be at most the clamped `max_chars` long. Keys, escapes, the store block and every notice count, also one that the transport adds after the tool returns. This bound comes after each block's own bound. A reply that already fits SHALL be unchanged, byte for byte, unless it owes the saving policy. REST, the CLI and `response_detail="full"` SHALL NOT be cut.

#### Scenario: A short reply from a memory with many skills

- **WHEN** a caller asks for 2,500 characters and the skills list alone is longer
- **THEN** the whole returned text is at most 2,500 characters long

#### Scenario: Escaped and non-Latin text

- **WHEN** the leads hold quotes, tabs, newlines and non-Latin text
- **THEN** the returned text, with its escapes, is at most `max_chars` long

#### Scenario: A notice arrives after the packet

- **WHEN** a service notice, a disk warning or a save notice joins the reply
- **THEN** the reply with that notice is at most `max_chars` long

#### Scenario: A small memory

- **WHEN** the whole reply is shorter than `max_chars` and the caller holds the saving policy
- **THEN** the caller gets the same text as before this bound existed

#### Scenario: Full detail

- **WHEN** a caller asks for `response_detail="full"` with `max_chars` 500
- **THEN** the reply holds the whole released packet

### Requirement: The fit reads only the released packet

The connector SHALL fit the packet that the serving engine released, after the terminal filter and before the transport. It SHALL use the packet's wire fields and SHALL need no other state of the engine.

#### Scenario: Two engines release the same packet

- **WHEN** two engines release equal packets for one call
- **THEN** the fitted replies are equal

### Requirement: What the turn reached outlives what rides on every call

A reply that is too long SHALL drop the skills, the map and the standing preferences, and shorten the saving policy, before the rows, positions and later leads, and those before the rules in force, the choices of an ambiguous message and the pages that it names. A list SHALL shorten from its end, never inside an item, and rows by whole collections. Freed room SHALL go back to dropped blocks, the most wanted first.

#### Scenario: A short reply holds the turn's material

- **WHEN** a reply of 2,500 characters cannot hold everything
- **THEN** the skills list, the map and the preferences are cut and the policy is shortened, and the named pages and the rules in force stay

#### Scenario: A large block leaves room

- **WHEN** the reply shortens the saving policy and the preferences that were dropped before it now fit
- **THEN** the reply holds the preferences

#### Scenario: No rule is in force

- **WHEN** the rules block holds no rule and the reply is too long
- **THEN** the text that explains the block goes before any other block, and every other field stays, an empty list too

#### Scenario: The rules could not be read

- **WHEN** the rules block says that the rules could not be read and the reply is too long
- **THEN** the text that says that rules may exist goes only after the skills list, the map and the preferences

#### Scenario: A block with rules does not fit whole

- **WHEN** the text that explains the rules block takes the room of a rule
- **THEN** one sentence on how to use a rule replaces that text before any rule is cut
- **AND** where later changes to the rules were not checked, the short text tells the agent to say that one may not be shown

#### Scenario: A block without a rule costs the only lead

- **WHEN** a rules block that holds no rule and the first lead do not both fit, also without the block's text
- **THEN** the whole block goes and `omitted` names it

### Requirement: A reply with leads holds the first one before the owner's approaches

A cut reply SHALL place the first lead before the owner's approaches for the task, and those before the other leads. An approach SHALL NOT count as a lead. Whenever the packet holds leads and the first one fits beside the shortest status, the reply SHALL hold it. For one packet, a larger reply SHALL NOT lose the first lead that a smaller one holds.

#### Scenario: A selected approach with a long contract

- **WHEN** the packet holds a selected approach and leads, and the approach leaves no room for a lead beside the whole status
- **THEN** the status takes a shorter form and the reply holds the first lead

#### Scenario: The next step names an approach that was cut

- **WHEN** `next_action` says to follow the contract of a returned method, and the reply holds the first lead but no approach
- **THEN** `next_action` names a step for what the reply holds

### Requirement: A reply never hides that a rule may exist

A cut reply that lacks a rule in force of its packet SHALL say in `limits` that rules may exist that it does not show, and how to look for them. So SHALL a reply that cut the block, or its text, of rules that were not read in full. Every form of the status SHALL carry that limit, and no step SHALL cut it. A block that was checked and holds no rule SHALL NOT cause it. A held rule SHALL count for the choice of the status form as the first lead does, and the lead SHALL win a tie.

#### Scenario: A rule was cut

- **WHEN** the packet holds two rules and the reply holds one or none, at any size
- **THEN** `limits` says that rules in force may exist that this reply does not show

#### Scenario: The rules could not be read and the text went

- **WHEN** the rules block is unavailable and the reply holds it without its text, or not at all
- **THEN** `limits` says the same

#### Scenario: Checked and none

- **WHEN** the rules block was checked, holds no rule, and is cut
- **THEN** `limits` says nothing of rules

#### Scenario: Only the short status leaves room for a rule

- **WHEN** a lead fits beside the whole status, and a lead and a rule fit beside a shorter one
- **THEN** the status takes the shorter form

### Requirement: Every reply says what may be saved unasked

A default connector reply whose caller does not hold the current saving policy SHALL carry `capture_policy`, also when the packet has none: the longest of three forms that has room, whole, without `rules`, or `disposition` with the lead sentence. A shorter form SHALL name full detail only when that holds the whole at this size. The subjects that the owner quieted SHALL come whole beside it. The continuity token SHALL name the policy only when the whole block was sent. A refusal SHALL carry none.

#### Scenario: An engine left the policy out

- **WHEN** an agenda takes the room that a packet of 2,500 characters would reserve for the policy
- **THEN** the reply still holds the disposition and its lead sentence

#### Scenario: The rest comes when there is room

- **WHEN** a caller echoes the token of a reply that shortened the policy, and the next reply has room for the whole block
- **THEN** that reply holds the whole block, its token names the policy, and the reply after it carries none

#### Scenario: Full detail has no policy either

- **WHEN** the packet at the requested size is too small for the policy, so that full detail returns none
- **THEN** the short form does not name full detail, and `omitted` names `capture_policy`

#### Scenario: Only the policy was shortened

- **WHEN** a reply holds everything but the longer text of the policy
- **THEN** `omitted` names `capture_policy`, and `user_summary`, `limits` and `next_action` stay as they were

#### Scenario: A lowered setting

- **WHEN** the disposition is `off` or `advisory`
- **THEN** also the shortest form says that the setting outranks every keep-unasked rule

### Requirement: A fitted reply keeps its status

A fitted reply SHALL keep `user_summary` with the vault's name, `limits`, `next_action`, `later_turns`, `store`, the abstention, the continuity token, the caller's unsettled saves and an order to discard held skills. It MAY shorten them only when a lead, a rule or any other find would otherwise get no room: first the agenda to its counts, cut rows and unchecked coverage, then `user_summary`, `limits` and `next_action` to a short sentence each. An update notice then waits for a later reply.

#### Scenario: The agenda gives up its rows

- **WHEN** the agenda's rows leave no room for anything that the turn reached
- **THEN** the agenda keeps its counts, the number of rows not shown and its unchecked coverage

#### Scenario: The first recall of a conversation on a chat surface

- **WHEN** a packet carries `later_turns` and the reply is cut at any size
- **THEN** the reply holds `later_turns`, because the engine does not offer it to a call with a token

#### Scenario: A limit names query_records and the status is short

- **WHEN** a released limit says that rows were not searched or may be missing, and `limits` takes its short form
- **THEN** `limits` still sends the agent to `query_records`, with the names of collections that were not searched

#### Scenario: Agreed follow-ups without their rule

- **WHEN** the agenda is reduced to its counts
- **THEN** neither its counts nor `user_summary` counts the agreed follow-ups, whose rule on when to raise them left with their part

### Requirement: A recall without room for what it found is a refusal

The reply SHALL be the refusal `RECALL_NEEDS_ROOM`, with the store block and a retry, when its status does not fit, or when it would hold nothing that the turn reached although the packet held some or the engine reported that it had room for no lead. The retry SHALL be the default size, or from that size on the largest size in full detail. At the largest size an engine report alone SHALL be told in `limits`, not refused.

#### Scenario: The status does not fit

- **WHEN** a request for 500 characters owes an agenda, the policy and the store block
- **THEN** the reply is the refusal with a retry at the default size

#### Scenario: The engine had room for no lead

- **WHEN** the packet holds no lead and its limits say that more matched than the reply could hold
- **THEN** the reply is the refusal, also when it would have fitted

#### Scenario: Memory holds nothing for the turn

- **WHEN** nothing matched and nothing was cut from what the turn reached
- **THEN** the reply says that nothing matched, and is no refusal

### Requirement: A cut reply says what it left out

`omitted` SHALL name each block that the reply holds in part or not at all. When any of them is part of memory, `user_summary` SHALL say that the reply was cut, and `limits` SHALL say that missing material may still be in memory and how to get it. When rows were cut, `limits` SHALL name `query_records` for them and say that a page search finds no rows. No sentence SHALL claim content that was cut, and `next_action` SHALL NOT point at a block that the reply no longer holds.

#### Scenario: The rows were cut

- **WHEN** a reply leaves out rows of any collection, in part or whole
- **THEN** `limits` says to query the records before saying what the person has, whatever the recall itself lacked

#### Scenario: A cut reply to an ambiguous message

- **WHEN** the released summary says that `next_action` lists the choices, and the reply is cut
- **THEN** `user_summary` says that this reply lists them when it holds all, that it lists some when any was cut, and says nothing of them when it holds none

#### Scenario: A cut reply without a lead

- **WHEN** the released summary says to open a lead, and the reply holds no lead that can be opened
- **THEN** `user_summary` does not say to open one

#### Scenario: The list that the next step names was cut

- **WHEN** `next_action` points at a block that the reply no longer holds
- **THEN** it names a step for what the reply still holds, or a new recall with more room

### Requirement: Only what a reply holds counts as delivered

The continuity token SHALL NOT attest a block that the reply cut, and the served-context row SHALL describe only what the reply holds. A notice that comes once SHALL count as given only when the reply holds it. A refusal delivers nothing and SHALL leave no served-context row.

#### Scenario: The next call sends the cut block

- **WHEN** a reply cut the map and the caller returns its token
- **THEN** the token does not name the map's generation, so the next recall does not call the map unchanged

#### Scenario: A vocabulary notice did not fit

- **WHEN** a reply has no room for a new vocabulary notice
- **THEN** the notice is still owed to that conversation

## MODIFIED Requirements

### Requirement: Activation carries the live capture policy
When the request carries no continuity token, or its token names no capture-policy digest or a digest that differs from the current one, `activate_context` SHALL attach one `capture_policy` block. The block SHALL state the effective `proactive_capture` disposition in plain words and, unless that disposition is `off`, the vault's effective `link_acceptance` disposition, the durable-capture classes with their routing and quiet negatives, the check of the relation queue before an affiliation facet, the correction rule (stored advice the user says failed, or a claim the user corrects, is durable and is corrected under `proactive_capture`), the hand-over rule under `proactive_capture` (keep the exact bytes of every generated file handed to the user), and the route for a reported delivery (search for the artifact's Evidence receipt, then append one delivery Record that links it). Unless the disposition is `off`, the block SHALL carry the full capture rule under the key `rules`, and its `say` text SHALL carry a one-sentence form of that rule, because a hook installed before `rules` existed renders `say` alone. The server SHALL build the block from the constants that bootstrap serves, attach it outside the packet cache, reserve its characters inside `limit_chars` from the map's room and not from the turn slice's share, and compute it independently of the turn's content and free of vault content. The `rules` text SHALL have its own bound and SHALL NOT take map room: the server SHALL NOT reserve it, SHALL NOT count it in `budget.used_chars`, and SHALL NOT use it to decide whether the block fits. `budget.serialized_chars` SHALL still count it, because that field names what is sent. The server SHALL name the current digest in the continuity token that the response returns when the caller then holds the current policy, because the response carries the whole block or the request's token already named the digest, and SHALL keep no delivery state of its own. The default connector reply is fitted to `max_chars` after the packet, and there an owed block MAY take a shorter form, down to the disposition with its lead sentence; a shorter form SHALL NOT count as the block. A token that is not valid or a digest field that is absent SHALL read as no digest. The `say` text SHALL NOT exceed 1,600 characters rendered, header included, at every disposition and link-acceptance value. The `rules` text SHALL NOT exceed 1,000 characters.

#### Scenario: The block agrees with the bootstrap envelope
- **WHEN** the effective disposition is `off`, `advisory` or `silent`, set by prominence, by an envelope override or by the unreadable-preference floor
- **THEN** the block's `disposition` equals the disposition that bootstrap serves for `proactive_capture` in the same scope

#### Scenario: The block's link disposition equals bootstrap's
- **WHEN** the effective `link_acceptance` is `off`, `advisory` or `confirm-shortcut`, set by derivation from the level or by an envelope override
- **THEN** the block's `link_acceptance` equals the disposition that bootstrap serves for `link_acceptance` in the same scope
- **AND** the block's text states that value, not the derived one

#### Scenario: A link_acceptance change re-arms the block
- **WHEN** a caller holds the block and then the vault's `link_acceptance` changes
- **THEN** the next activation packet carries a block with the new value, even when the request carries the continuity token

#### Scenario: The block is sent once and re-armed
- **WHEN** a caller has received the block and next sends the continuity token that the response returned
- **THEN** the packet carries no block
- **AND** a request without a continuity token carries the block again

#### Scenario: The block is sent once over the stateless transport
- **WHEN** a client calls `recall_context` through the stateless HTTP transport, where every request is a fresh session, and echoes the returned continuity token on each call, and the first reply has room for the whole block
- **THEN** only the first reply carries the block

#### Scenario: A policy change reaches the next turn
- **WHEN** a caller saves a new preference after receiving the block
- **THEN** the next activation packet carries a block with the new disposition, even when the request carries the continuity token

#### Scenario: A full map still delivers the block
- **WHEN** the map fills the character budget and the block is owed
- **THEN** the packet carries the block and `used_chars` does not exceed `limit_chars`

#### Scenario: The block does not shrink the turn slice
- **WHEN** a request is owed the block and the turn reaches more leads than fit the slice's share of a budget that has no block
- **THEN** the packet serves the same leads as the same request that holds the policy
- **AND** the map's index is the part that holds fewer items

#### Scenario: A request too small for the block leaves it owed
- **WHEN** a request's budget would leave the map under the smallest budget that a request may ask for
- **THEN** the packet carries no block and the returned token names no digest
- **AND** the default connector reply carries a shorter form of it
- **AND** the next request that echoes that token and has the room carries the block

#### Scenario: A packet with no token carries the block every time
- **WHEN** the packet carries no continuity token, as an abstention under `EXOMEM_DISABLE_WORKING_SET` does
- **THEN** the packet carries the block, and so does every later packet that carries no token

#### Scenario: The quiet disposition carries no doctrine
- **WHEN** the effective disposition is `off`
- **THEN** the block states that writes need an explicit request and carries no capture classes, no `rules` and no `link_acceptance` value

#### Scenario: A client with no hook receives the full rule
- **WHEN** a client that has no hook calls `recall_context` at any disposition except `off`, and the reply has room for the whole block
- **THEN** the reply's block carries the full capture rule under `rules`
- **AND** the block's `say` text carries the one-sentence form of the rule

#### Scenario: The full rule takes no map room
- **WHEN** a request carries no continuity token and the block is attached with `rules`
- **THEN** the map is the same whatever the length of the `rules` text
- **AND** `budget.used_chars` does not count `rules`, and `budget.serialized_chars` does
- **AND** the smallest `max_chars` that receives the block is the same as it was without `rules`

#### Scenario: A hook that renders `say` alone still shows the rule
- **WHEN** a hook installed before the `rules` key existed renders the block at any disposition and link-acceptance value except `off`
- **THEN** its rendering is within 1,600 characters and contains the one-sentence form of the rule, not the lead sentence alone

#### Scenario: The block carries the correction rule
- **WHEN** the effective disposition is `advisory` or `silent`
- **THEN** the block states that stored advice the user says failed, or a claim the user corrects, is corrected under `proactive_capture`
- **AND** the sentence is the one that the `balanced` and `maximal` contracts serve
