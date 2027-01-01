## ADDED Requirements

### Requirement: The saving policy says where durable material is found

Unless the disposition is `off`, the `capture_policy` block SHALL carry one sentence under the key `durable`; the shortest form only where the cut leaves it room. The sentence SHALL say that durable material is also found in what the person says beside another request. It SHALL lift no limit that stands: a fleeting preference, a one-off, an incidental association and trivia get no note, as `durable-personal-baseline-capture` states. The `say` text SHALL NOT carry it. It SHALL count as map room.

#### Scenario: A reply is cut to its size

- **WHEN** a recall reply cannot hold everything at its size, and the order of `make-room-in-cut-recalls` reaches the key
- **THEN** the reply leaves the key `durable` out, and keeps the rest of the policy's shortest form

#### Scenario: The shortest form names an idea

- **WHEN** the disposition is `silent` or `advisory`, a reply has room for the shortest form of the policy only, and the key fits beside all that goes after it
- **THEN** that form carries the key `durable`
- **AND** its sentence says that durable includes what the person says beside another request, and names an idea that the person is only thinking of

#### Scenario: The quiet disposition carries no such sentence

- **WHEN** the disposition is `off`
- **THEN** no form of the policy carries the key `durable`
- **AND** no form says what counts as durable

#### Scenario: The sentence lifts no standing limit

- **WHEN** the reply to a turn's recall carries the key `durable`, and in that turn the person says, beside another request, a preference of the moment, an anecdote about a stranger, or a date from somebody else's story
- **THEN** the agent performs no durable write for that preference, that person or that date
- **AND** this holds also where that reply carries the shortest form of the policy

#### Scenario: A hook that renders `say` and `rules` alone renders them as before

- **WHEN** such a hook renders a block that carries the key `durable`, at any disposition except `off` and at any `link_acceptance` value
- **THEN** it renders the whole `say` text within 1,600 characters, header included, and not its first sentence alone
- **AND** it renders `rules` after it
- **AND** the rendered text equals the text for the same block without the key

#### Scenario: The key takes map room

- **WHEN** the server attaches a block that carries the key `durable`
- **THEN** it reserves the key's characters from the map's room and counts them in `budget.used_chars`

## MODIFIED Requirements

### Requirement: Every reply says what may be saved unasked

A default reply to a caller without the current saving policy SHALL carry `capture_policy`, in the longest form that has room: whole, without `rules`, or one sentence each for `disposition` and, except under `off`, `link_acceptance` and, where it has room, `durable`. A shorter form SHALL name full detail only when that holds the whole. The subjects that the owner quieted SHALL come whole. The continuity token SHALL name only a policy that was sent whole. A refusal SHALL carry none.

#### Scenario: An engine left the policy out

- **WHEN** an agenda takes the room that a packet of 2,500 characters would reserve for the policy
- **THEN** the reply still holds the disposition with its lead sentence, and the `link_acceptance` disposition with its own
- **AND** except under `off` it holds the sentence under the key `durable`, unless a part that goes after the key needs the room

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

### Requirement: Activation carries the live capture policy
When the request carries no continuity token, or its token names no capture-policy digest or a digest that differs from the current one, `activate_context` SHALL attach one `capture_policy` block. The block SHALL state the effective `proactive_capture` disposition in plain words and, unless that disposition is `off`, the vault's effective `link_acceptance` disposition, the durable-capture classes with their routing and quiet negatives, the check of the relation queue before an affiliation facet, the correction rule (stored advice the user says failed, or a claim the user corrects, is durable and is corrected under `proactive_capture`), the hand-over rule under `proactive_capture` (keep the exact bytes of every generated file handed to the user), and the route for a reported delivery (search for the artifact's Evidence receipt, then append one delivery Record that links it). Unless the disposition is `off`, the block SHALL carry the full capture rule under the key `rules`, and its `say` text SHALL carry a one-sentence form of that rule, because a hook installed before `rules` existed renders `say` alone. The server SHALL build the block from the constants that bootstrap serves, attach it outside the packet cache, reserve its characters inside `limit_chars` from the map's room and not from the turn slice's share, and compute it independently of the turn's content and free of vault content. The `rules` text SHALL have its own bound and SHALL NOT take map room: the server SHALL NOT reserve it, SHALL NOT count it in `budget.used_chars`, and SHALL NOT use it to decide whether the block fits. `budget.serialized_chars` SHALL still count it, because that field names what is sent. The server SHALL name the current digest in the continuity token that the response returns when the caller then holds the current policy, because the response carries the whole block or the request's token already named the digest, and SHALL keep no delivery state of its own. The default connector reply is fitted to `max_chars` after the packet, and there an owed block MAY take a shorter form, down to the shortest form that this spec names; a shorter form SHALL NOT count as the block. A token that is not valid or a digest field that is absent SHALL read as no digest. The `say` text SHALL NOT exceed 1,600 characters rendered, header included, at every disposition and link-acceptance value. The `rules` text SHALL NOT exceed 1,000 characters.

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
