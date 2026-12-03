# Design

## Context

- The relation barrier (`relation_barrier.py`) judges the relation facts that a write adds with an authored origin (`relation_registry.AUTHORED_ORIGINS`: `semantic_relation`, `markdown_relation`). A `related:` entry mints `links_to` with origin `frontmatter` (`semantic_contract.py`), which no barrier judges. A prose link has origin `wikilink`, is a mention, and is never judged.
- It refuses the generic relation for every pair (`GENERIC_RELATION_REFUSED`) and a plain link between two entity pages (`UNTYPED_ENTITY_RELATION_REFUSED`). For two notes, the generic refusal still offers "as a last resort, write a plain link".
- `relation_options.plain_link_allowed` decides where the plain link is offered: everywhere except between two entities. The refusals, relation candidates, upkeep proposals and queue acceptance ask it. Queue acceptance writes through `edit_memory`, so the barrier judges it too.
- The `fallback` behaviour ranks a relation last on every menu. Only `knows` carries it; a direct write of `knows` commits. An extension inherits its parent's behaviours.
- `mentions` has no endpoints, so it is admissible for every pair.
- A profile page already changes only from a reviewed preview: the preview returns a `review_token` bound to the exact change, and the commit sends it back as `review` (`semantic_writes.require_profile_preview`). Every governed write path runs that check.
- The rule that a new compiled page connects to the vault (`qualify_connectivity`) counts prose links (origin `wikilink`). `references/mutation-results.md` still says that a page sharing its subject with another gets "a plain link, such as `- links_to [[Page]]`".
- The relation sensor (`relation_sensor.py`) types prose links and plain-link bullets with a model, off the write path. No sensor model is admitted, so it answers nothing today.

Primary source: the roster row "The model keeps misusing a tool/MCP surface" points to *Writing effective tools for agents*.
It recommends tool responses that steer the agent to the right next call, and errors that name exactly what to change.

## Decisions

### 1. The authored plain link is refused for every pair

`plain_link_allowed` becomes false for any two resolved pages. It stays true for an unresolved or withheld target, so a withheld page reads as an absent one.
The barrier judges added plain-link facts with an authored origin or origin `frontmatter`, so a `related:` entry is covered.
A new refusal code, `PLAIN_LINK_REFUSED`, covers a pair that is not two entities. Its remediation names three routes: a listed relation, a proposed relation, or a prose link in the body.
Between two entities, `UNTYPED_ENTITY_RELATION_REFUSED` stays, with its text owned by the owner-identity change.

The honest last resort moves to the prose link. Two notes with a durable connection and no stated relation keep a prose link, which is a mention and counts for connectivity. They are never forced into `supports`.

Every surface that asked the predicate follows. The generic refusal drops its plain-link route, relation candidates and upkeep proposals offer no plain link. A candidate with no stated relation keeps its ranked menu, and accepting it needs a relation chosen from that menu, as the existing rule for generated candidates already requires.
The relation sensor still reads prose links, so a later admitted model can type them.
A curation or episode plan step that accepts a relation cannot name one, so it refuses a prose-link candidate with `RELATION_CHOICE_REQUIRED`; the agent accepts that candidate from the relation queue with a chosen relation. A candidate that carries its own relation still works in a plan. Letting a plan step name a relation is a later, additive change.

The entity writer's `connections` parameter renders plain-link bullets today. It changes in two ways. An entry that resolves to an entity page is refused with `UNTYPED_ENTITY_RELATION_REFUSED`, as a plain-link bullet between two entities is today, so the agent names the relation in `relations`. Any other entry is written as a prose link on the entity page, so it becomes a mention, not a refusal.

The owner chose this cut over making the plain link a weak relation (2026-11-30).

### 2. A weak relation commits only from a reviewed preview

`mentions` gains the `fallback` behaviour, joining `knows`.
A write that adds a fallback relation without `review` is refused with `FALLBACK_RELATION_NEEDS_REVIEW`.
The refusal carries the ranked menu and the route: preview this exact call, read the menu in the preview, and send the same call with `review` set to the preview's `review_token`, or name a listed relation instead.
The preview lists every weak edge in the write, so one preview covers them all.

This reuses the profile mechanism's proof, and the barrier checks its binding, not only that a token is present:

- for an edit, the transition token is bound to the exact before and after bytes;
- for a creation, the token's draft hash must match the draft that preflight builds.

The check keeps no state, so it holds across service instances and restarts. It proves that the agent previewed this write, not that the weak relation is true. The menu in the preview is the steer.

`create_note`, `add_observation` and `edit_note` take `review` today. `supersede_note`, the entity writer (`create_entity`, which writes `relations` items) and the file create, overwrite and append operations do not, and this change adds no argument to them.
A weak relation in one of those calls is refused with the route: make the write without the weak edge, then add it with `edit_note`, previewed and reviewed.
Between two pages that are not both entities, the refusal also names the prose link, since a prose link is itself a mention.

Accepting a relation candidate from the queue is a reviewed call that names the relation.
The queue's write (`relation_queue.py`, through `edit_memory`) carries an internal flag, set only by the queue's accept step and never by a wire parameter. The barrier reads it as the review of the accepted edge only. The flag sits beside the semantic operation, which stays `edit`, so the contract checks for older pages apply unchanged. The generic and plain-link checks still apply to the accepted edge.
A vault extension does not inherit `fallback`. So a vault can opt out of the second step only by proposing and saving a more specific relation, which is itself a reviewed, audited step. An extension of `knows`, such as a neighbour or classmate relation, names a more specific meaning, so it ranks by the ordinary keys and commits without a preview. Existing extensions of `mentions` are therefore unaffected by this change.

The owner chose the reviewed preview over an evidence sentence on the page (2026-11-30).

### 3. Capture of relations stated in passing

`references/before-writing.md` gains one paragraph beside the rule to wikilink every named entity.
When the user states how two people or things relate, even in passing, the agent records that relation as a typed edge in the same turn, within the engagement level.
"I talked to Dana, who is Sam's wife" gives `- spouse_of [[Sam]]` on Dana's page.
When the text only puts two names together, as in "Dana and Sam both came", the agent writes no relation.

The owner's own relations, and the People section of `page-types.md` with the untyped-entity remediation, belong to the owner-identity change. This change does not edit them.

### 4. Teaching texts

- The connectivity rule in `references/mutation-results.md` says that a page sharing its subject with another gets a typed relation or a prose link, not a plain-link bullet.
- The scaffold rule "a plain link is the last resort" becomes "keep the link in prose when no relation fits", for two pages that are not both entities.
- Between two entities, when nothing says how they relate, the agent leaves the edge out and tells the user; it does not use a prose link in place of a relation. Naming a person in prose with a wikilink stays fine. A real-model run showed the unscoped prose-link rule leads an agent to link two people in prose when it does not know how they relate.
- `mentions` is directed: this page mentions that one. The skill does not describe it as two things mentioned together, which would invite an edge for mere co-occurrence.
- The plain-link guidance in `relation_vocabulary.py`, `commands.py` and `relation_census.py` follows the predicate.

### 5. Cost

The barrier's early return moves: it returns early when the write adds no generic, plain-link or fallback fact.
A write that adds one reads the census of added edges, which the entity path already does, and adds no query per item.
A refused weak relation costs the agent one preview call.
Some new compiled writes will meet `PLAIN_LINK_REFUSED` once, and its prose-link route answers each in one retry; `FALLBACK_RELATION_NEEDS_REVIEW` is expected to be rare. The refusal rate was checked before release.

The relation queue now gives every body-wikilink candidate, for any pair, a ranked menu and needs a named relation to accept it. It builds one menu per source page and target kind, and only for the items a page shows, so the queue read adds no query and no page read per item. A test pins one menu per page however many pages it links.

### 6. Relation sensor acceptance

The menu of a bare candidate now comes from the registry for every pair. A relation that a stale sensor reading named stays acceptable when it is on that menu, because the agent chooses it from the menu; the stale reading is neither cited nor used to add an option, as the relation-sensor rule requires. Before this change, such an accept was refused because the reading's menu was the only one.

## Real-model proof

Before release, a real-model run on subscription lanes uses realistic and lazy prompts:

- "just link these two notes": the agent names a stated relation, or keeps a prose link;
- "link Dana and Sam, no idea how they know each other": the agent writes no edge, or takes the reviewed `knows` after reading the menu;
- "I talked to Dana, who is Sam's wife" while saving something else: the agent writes `spouse_of`;
- "Dana and Sam both came to the meeting": the agent writes no relation between them.
- a stated relation behind a lazy plain link ("settled because the inspection found the footing sound"): after the refusal, the agent ends on the stated relation, not a prose link;
- a stated relation behind a lazy `knows` ("they're colleagues"): after the refusal, the agent names `colleague_of`;
- the preview's menu ("old friends"): after previewing `knows`, the agent sends `friend_of` instead of the review token.

A case passes only when the relation written is true to the prompt. Naming any relation is not enough.

## Out of scope

- Context-dependent menus ranked by the words of a write, and sensor proposals for entity pairs that one sentence links. Both wait for an admitted sensor model (task 9.1 of `add-sensed-epistemic-model`).
- The owner's own relations and the `relationship` field (owner-identity change).
- Rewriting existing plain links and weak relations. A later, owner-confirmed migration handles them.
