# Proposal

## Why

Since the change `type-relations-between-entities`, a write that adds a plain link (`links_to`) between two entity pages is refused, and the agent must name how the two relate.
Three gaps remain.

1. For every other pair, the plain link is still one call away.
   An agent that does not want to choose writes a plain-link bullet or a `related:` entry between two notes, or between a note and an entity, even when the evidence states how they relate.
   The graph then records that two pages are connected and not how, and the agent is never shown the relations that would say it.
2. A weak relation commits when written directly.
   `knows` ranks last on the menu between two people, but an agent that writes it directly commits it. A note writes `mentions` the same way.
3. Relations stated in passing are not recorded.
   People say how others relate without asking for a link ("I talked to Dana, who is Sam's wife").
   The agent saves the note and links both names, but writes no relation between them.

The goal: an agent that adds an edge is shown the relations that fit and names the one the evidence states; where nothing states one, the link stays a mention in prose between notes, or is left out between entities. A weak relation takes a deliberate second step, and relations stated in passing are captured without the user asking. A link to a page that does not exist yet, or that the writer cannot see, keeps the plain link.

## What Changes

- Refuse an authored plain link for every pair of pages, as a `## Relations` bullet or a `related:` entry.
  A link in the page's prose stays writable: it is a mention, and it already counts for the rule that a new page connects to the vault.
- Make a weak relation (`knows`, and now `mentions`) commit only from a reviewed preview: the agent previews the write, reads the menu, and sends the same call with the preview's `review_token`, as a profile page already requires.
- Teach agents to record a relation that the user states in passing, in the same turn, as part of proactive capture.
  Prove it on real models, including cases where the text states no relation and the right answer is no edge.
- Update the refusal, candidate and teaching texts that still offer the plain link as the last resort.

Edits that keep an existing plain link or weak relation commit. Existing pages are not rewritten.

## Owner decisions (2026-11-30)

1. The second step for a weak relation is a reviewed preview.
2. The authored plain link is refused for every pair of pages.

What stays configurable, and where: the weak relations are those with the `fallback` behaviour in the relation registry. A vault's own extension of a weak relation is not weak, because it names a more specific meaning. Entity types and relations are registry data that a vault extends through its overlay or a promoted proposal. Code branches only on closed schema values: the note-type role that says which pages are entities, notes or collections, and the behaviour names.

## Impact

Capabilities:

- `relation-vocabulary-evolution`: the plain-link predicate, the reviewed second step for weak relations, the honest last resort and the generator choices.
- `epistemic-relation-registry`: `mentions` carries the `fallback` behaviour, and extensions do not inherit it.
- `markdown-relations`: bare entity connections become prose links or are refused between two entities.
- `graph-semantic-integrity`: similarity and co-participation candidates carry no plain link.
- `semantic-write-contract`: the all-generic advisory names the prose link.

Deferred, not dropped:

- Context-dependent menus, ranked by what the write says. The relation sensor (`relation_sensor.py`) is built to type links from their text, off the write path, but no sensor model is admitted yet (`sensing_llm.SENSOR_MODEL_PINS` is empty; task 9.1 of `add-sensed-epistemic-model`).
  Once a model is admitted, the sensor can also propose relations for entity pairs that one sentence links, and catch relations the agent missed.
- The owner's own relations, captured from what the owner says ("I talked to Dana"), belong to the owner-identity change.
