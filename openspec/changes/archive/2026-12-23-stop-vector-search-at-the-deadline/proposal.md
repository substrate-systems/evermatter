# Stop a vector search at the request deadline

## Why

A search asks for its deadline before the statement vector lane starts, and never again inside it. The current rule allows this: a read that began before the deadline runs whole. Three steps of that lane can each take minutes on a cold or busy service: the load of the statement matrix, the wait for another search's load, and the release decision for each parent page. The caller then waits with no answer, although word matches were ready.

## What Changes

- The statement vector lane asks for the deadline while it waits for its matrix, between release decisions and after scoring. At the deadline the lane gives no candidates, and the word matches of a statement search answer. A mixed search whose page half still needs a needed read ends with the refusal below.
- The matrix load runs once on a background thread. It goes on when the search that began it has stopped waiting.
- When a search is cut inside this lane, it starts no wider rerun and reads no more pages than its reply can show.
- When the deadline cut or skipped a stage, the notice says that time ran out, also while the service is still starting.
- When `budget` names no stage, the reply is byte-identical to the reply before this change.

The reply form of a search cut in this lane is the existing one: `budget.truncated` holds `vector`. In vector mode a managed reader with word matches to read, and a mixed search whose page half still needs a needed read, get the existing refusal `SEARCH_DEADLINE_REACHED`. No field is added.

## Impact

- Spec: `connector-request-budget`, two modified and two new requirements.
- Code: `find.py`, `embedding_index.py`, `commands.py` (`_search_notice`).

## Not in this change

- The cost of the release decisions. Each search decides each parent page alone and keeps nothing, so a statement search without a filter on a large vault can reach the deadline every time and answer by words. A retry does not help there; a category, kind or dimension filter can help; a project filter does not. Deciding fewer pages is a change of its own.
- The page vector lane.
