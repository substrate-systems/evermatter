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

Step 3 goes for saved pages. The owner decides membership in the manifest. For the rest, the agent that saves the page judges, as the standing capture rules ask. It has read the page, and it can query the collections.

Rejected:
- **Require a word that the owner chose and that few pages hold.** It needs page counts from the search index, a rule for a missing index, and counts per reader. A rare shared word still does not say that the page belongs.
- **Require two words that the owner chose.** Simpler, with the same fault.
- **Keep the hint at save and drop it from the review list.** The hint at save is what the agent acts on, so the harm stays.
- **Count a page that holds a whole row key.** Such a page is about a row that exists. The review list already treats it as reflected, so the route adds nothing there.

### 2. Silence may belong, another value does not

A declared key has three states on a page: it holds, the page is silent, or the page states other values. Step 2 stays for a page that holds at least one key and is silent about every other one. It is never `strong`.

It still needs shared words, and only words that the owner declared count. Words of row values and the subject signal go from this step, for the reason in decision 1.

This replaces the rule that only `type` and `project` can contradict. For `tags` it is a choice, not a finding: nearly every page has tags, so in practice a silent page is one with no project, or an artifact with no type. The choice only removes weak hints.

`tags` reads the tags of a page's units too, as `category` reads their categories. A collection that grew out of a recurring topic is often justified by unit tags, so a declaration must be able to name them.

### 3. Two functions, one for each question

`route_page(terms, facets, targets)` answers for a saved page, with steps 1 and 2. `route_turn(terms, targets)` answers for a turn, with step 3 as it is today. Today one function changes its rule when `facets` is absent, so a caller that loses the facets silently gets the weaker rule.

### 4. Old entries leave by the existing paths

- **Single entries.** The served list already routes each entry again from its stored terms and facets. An entry without a declared route disappears from the list and from every count. The next recompute drops it.
- **Grouped entries.** These are served without routing, and no recompute is scheduled, so waiting for one could keep a wrong group for long. The group gains a mark of the rule that found it. The served list, the counts and the recompute ignore a group without the mark. The recompute then drops the old cursor too and scans from the first page. `signal_version` does not change, so an earlier decision still holds.

Stored facets of an older entry lack unit tags until the page is saved again or a recompute runs. Such an entry can be missing until then. It is never wrong.

No page, record or manifest changes.

### 5. Coverage says unknown

Inspection reads a collection as complete when no page waits for a row. Without a declaration no page is ever compared, so the state is `unknown`. `unknown` already exists for an incomplete projection, and the two differ: one heals by itself, the other needs the owner or an agent. So the state carries a reason, and `no_declaration` names the next action.

Both cases report null counts. Today an incomplete projection reports 0, which reads as a fact.

### 6. An action needs `matched_predicates`

A strong route that no declaration produced needed a failure-shaped note before it could carry an action. The gate now reads the proof itself: no `matched_predicates`, no action. `strength` alone no longer decides, so a part of a declaration can never file a row.

### 7. The guidance names the one thing to declare

The Records guidance and the text for creating a collection say: when pages will feed a collection, declare `claims.match` with the type, category, project or tags that those pages carry. One distinctive tag is often enough. The paragraphs that teach word routes are rewritten, not extended.

### 8. The registered replay journey stays as it is

Journey f29 seeds a collection without a declaration. It is registered in advance, so this change does not edit it. Its notes record that it now measures the agent's own judgement, without a hint.

## Cost

The rule does less work than today. A save no longer ranks every collection by words. The backfill's pre-filter reads only frontmatter. A declaration of only `category` or `tags` still admits every old page to the scan, because units are unknown before parsing. The limit of parsed pages per recompute bounds that, as today.

## Risks / Trade-offs

- **A collection without a declaration loses its hints.** Some of them were right. The agent's own judgement and the standing capture rules remain. Coverage says `unknown` and names the declaration as the next action. A declaration helps only where the pages of a collection share a value.
- **A page with no facets gets no suggestion.** It has not said what it is.
- **An owner's declaration can be too wide.** Its suggestions are then wrong until the owner narrows it. The reason is visible in `matched_predicates`.

## Proof plan

One table of invented pages goes through a real save, the audit and the served list, and the three agree. It holds the cases of the specification: a whole declaration, a unit's tag, a silent key, another category, shared words alone, a Japanese page, and old entries of both kinds. The private before and after comparison runs on the finished code and stays outside the repository.

## Open Questions

None.
