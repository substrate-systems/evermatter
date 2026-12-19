## Context

`collection_claims.route` picks one collection for a page, in three steps:

1. A collection whose whole `claims.match` holds wins as `strong`.
2. A collection whose declaration holds in part comes next, when the page also shares enough words with it.
3. Otherwise the collection that shares the most words wins.

A save, the audit and the served review list call it with the page's facets (`type`, `category`, `project`, `tags`). Recall calls it for a turn, which has words and no facets.

Step 3 decides from words what a page is about. Its word set includes every repeated row value. Step 2 rejects a page only when its `type` or `project` contradicts the declaration, so another category passes.

## Goals / Non-Goals

**Goals**
- A suggestion names a collection that the page belongs to, by what the owner declared.
- A page that lost one field still reaches its collection.
- Nothing claims that a collection is complete when no page is compared with it.

**Non-Goals**
- Recall's choice of a collection for a turn.
- A model call at save time.
- Writing declarations for existing collections.

## Decisions

### 1. Shared words alone suggest nothing

Step 3 goes for saved pages. The owner decides membership in the manifest, and the agent that saves the page can judge the rest. It has read the page, and it already sees the owner's collections.

Rejected:
- **Require a word that the owner chose and that few pages hold.** It needs page counts from the search index, a rule for a missing index, and counts per reader. A rare shared word still does not say that the page belongs.
- **Require two words that the owner chose.** Simpler, with the same fault.
- **Keep the hint at save and drop it from the review list.** The hint at save is what the agent acts on, so the harm stays.
- **Count a page that holds a whole row key.** Such a page is about a row that exists. The review list already treats it as reflected, so the route adds nothing there.

### 2. Silence may belong, another value does not

A declared key has three states on a page: it holds, the page is silent, or the page states other values. Step 2 stays for a page that holds at least one key and is silent about every other one. It still needs shared words, and it is never `strong`.

This replaces the rule that only `type` and `project` can contradict. A page with categories has said what it holds. For Evidence, `type: source` stays silence, because it names a layer.

The cost: a page with a wrong or extra tag no longer reaches a collection that declares `tags`, unless one of its tags matches. Any one matching value is enough for a key.

### 3. Two functions, one for each question

`route_page(terms, facets, targets)` answers for a saved page, with steps 1 and 2. `route_turn(terms, targets)` answers for a turn, with step 3 as it is today. Today one function changes its rule when `facets` is absent, so a caller that loses the facets silently gets the weaker rule.

### 4. Old entries leave by the existing paths

- **Single entries.** The served list already routes each entry again from its stored terms and facets. An entry without a declared route disappears from the list and from every count. The next recompute drops it.
- **Grouped entries.** The recompute carries found pages forward while its scan cursor is valid. The cursor's key gains a mark for this rule, so the scan starts again and keeps only pages that satisfy the whole declaration. The entry's `signal_version` does not change, so an earlier decision still holds.

No page, record or manifest changes.

### 5. Coverage says unknown

Inspection reads a collection as complete when no page waits for a row. Without a declaration no page is ever compared, so the state is `unknown`, and `unreflected` and `pending` are null. `unknown` already exists for an incomplete projection.

### 6. The failure-shaped gate goes

A strong route that no declaration produced needed a failure-shaped note before it could carry an action. No such route remains, so the gate has nothing to guard.

### 7. The guidance names the one thing to declare

The Records guidance says: when pages will feed a collection, declare `claims.match` with the type, category, project or tags that those pages carry. Without it, the agent files rows by its own judgement.

## Cost

The rule does less work than today. A save no longer ranks every collection by words. The backfill's pre-filter reads only frontmatter.

## Risks / Trade-offs

- **A collection without a declaration loses its hints.** Some of them were right. The agent's own judgement and the standing capture rules remain, and one declaration brings exact hints.
- **A page with no facets gets no suggestion.** It has not said what it is.
- **An owner's declaration can be too wide.** Its suggestions are then wrong until the owner narrows it. The reason is visible in `matched_predicates`.

## Proof plan

One table of invented pages goes through a real save, the audit and the served list, and the three agree. It holds the cases of the specification: a whole declaration, a silent key, another category, shared words alone, and old entries of both kinds. The private before and after comparison runs on the finished code and stays outside the repository.

## Open Questions

None.
