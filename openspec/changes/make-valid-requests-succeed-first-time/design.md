## Decisions

### 1. Only query columns get a new reading

Labels have their own change. Ids, keys, titles, privacy classes, argument names and SQL text resolve as their own specifications say, and this change adds no reading to them. `INV-1041` is one letter away from `INV-1042`, and both can exist, so a reading there could change the wrong row.

A column is safer: a wrong reading changes nothing and the reply names it. A changed letter is no slip, and a letter added or left out counts only in a long word, because two short real names can be one letter apart, such as `contact` and `contract`. Only columns that the caller may see count. A reply that names two candidates could otherwise show a name that is withheld.

The time of a row's last change stays out, because sorting by it can show that a withheld field changed.

An unknown name among the columns to return leaves the rows and their order as they are, so a plain query answers without it and says so first. Each page says it, because a later page would otherwise look complete. In every other position the same name would change which rows or totals come back, so the query is refused there.

### 2. No data file with a ground for each refusal code

A file that maps each refusal code to an allowed ground was considered and dropped. One code is raised on several grounds, many refusals carry no literal code, and a new refusal under an old code would pass. The test would stay green while the product stays the same. The grounds are a checklist for the reviewer in `AGENTS.md`. The tests check inputs that must succeed.

### 3. Counting

A new counter, `evermatter_tool_outcomes_total`, holds the client, the tool, its operation, the refusal code and one of these outcomes: `done`, `partial`, `preview`, `accepted`, `not_done`, `unknown`. The outcome is read before the reply is shortened, because a short reply can leave the status out.

The totals of each day stand in a small SQLite file in the state folder of the memory, because a counter in the process starts at zero after each restart. A call only adds to a dictionary, and a background thread writes the sums about once a second. A process that is killed loses about one second of counts.

The counter does not follow an accepted save to its end. A failed save can be sent again or settled later, so a second counter would count some ends twice. The intake queue holds the state of each save, and a daily report reads its totals by state.

A call is not a request. Three refused calls and one success are one request with friction. The counter cannot see that, so its share of `done` is an upper bound for first-try success, and a report must say so.

### 4. When a kind of failure closes

A kind is a cause, not a message. The evidence for closing it is the report of the owner's own use, which stays private. The repository holds only the date and the outcome.

## Risks

- A reading can be wrong although it is the only one. The reply always names it, and the caller can correct it.
- A wider reading can hide a mistake of the agent. The reading in the reply shows it.
