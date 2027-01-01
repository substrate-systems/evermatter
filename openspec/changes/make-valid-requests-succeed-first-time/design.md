## Decisions

### 1. What may be read, and what must match

| Input | Rule |
|---|---|
| A label of an open or closed list, a column of a collection | read when it has one meaning |
| An id, key, title, number, date, argument name, SQL text, privacy class, and each input of a deletion | match exactly |

`INV-1041` is one slip away from `INV-1042`, and both can exist. A slip in an id would change the wrong row, so ids are never read.

An input has one meaning when case, space, hyphen, underscore or a declared alias leads to exactly one known name, or when a plural does and the pair is no exception of the vocabulary registry, or when exactly one known name is one typing slip away. Only names that the caller may see count. A reply that names two candidates could otherwise show a name that is withheld.

### 2. No data file with a ground for each refusal code

A file that maps each refusal code to an allowed ground was considered and dropped. One code is raised on several grounds, many refusals carry no literal code, and a new refusal under an old code would pass. The test would stay green while the product stays the same. The grounds are a checklist for the reviewer in `AGENTS.md`. The tests check inputs that must succeed.

### 3. Counting

A new counter, `evermatter_tool_outcomes_total`, holds the tool and one of these outcomes: `done`, `partial`, `preview`, `accepted`, `not_done`, `unknown`. The outcome is read before the reply is shortened, because a short reply can leave the status out.

The counter does not follow an accepted save to its end. A failed save can be sent again or settled later, so a second counter would count some ends twice. The intake queue holds the state of each save, and a daily report reads its totals by state.

A call is not a request. Three refused calls and one success are one request with friction. The counter cannot see that, so its share of `done` is an upper bound for first-try success, and a report must say so.

### 4. When a kind of failure closes

A kind is a cause, not a message. The evidence for closing it is the report of the owner's own use, which stays private. The repository holds only the date and the outcome.

## Risks

- A reading can be wrong although it is the only one. The reply always names it, and the caller can correct it.
- A wider reading can hide a mistake of the agent. The reading in the reply shows it.
