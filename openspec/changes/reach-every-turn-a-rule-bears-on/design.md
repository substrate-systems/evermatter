## Context

Four readers could serve a unit. The role and material lanes of the working set pass `allowed_parent_paths=set(neighbourhood)`. Task discovery fuses a keyword reading, a dense reading and a method search; each ranks pages, and the method search reads method categories only. `standing_rules` reads the turn slice's leads. `positions` reads the pages that discovery reached. No reader of a recall ranks all units of the vault by what they say. The code to do so exists (`embedding_index._unit_top`), and `search_memory` uses it when the caller filters by unit.

An every-turn rule sits on the global profile or on a page marked `stance: true`, and the stance serves it. Any other rule must be found.

Sources read for this design, from the primary-source roster's pick-by-problem row "Context is wrong, bloated, stale, or missing": effective context engineering, on serving the smallest set of high-signal text.

## Goals / Non-Goals

**Goals:**

- A question finds a current unit by what the unit says, whichever page holds it.
- The unit itself reaches the agent, with its date, its page and its reference.
- The agent can tell "the search found nothing" from "the search did not cover the vault".
- A rule meant for every turn is saved where every turn reads it.

**Non-Goals:**

- Finding every rule by search. A question often does not name what a rule is about. Decisions 5 and 6 carry the rest.
- The follow-ups that the proposal's Impact names, the search under a governance policy included.

## Decisions

### 1. One block beside the others

`found` is its own block with two lists, `rules` and `units`. It changes no other block and no ranking of discovery.

Joining the search to discovery's fusion as one more reading was considered. Reciprocal-rank fusion prefers a page that two readings rank, however low, to a page that one reading ranks first. A unit on a page about something else is the second case, so the fusion would drop what this change is for.

Units that carry `standing` are ranked among themselves and the others among themselves. In one list the many other units hide the rules. A category or kind query on the catalogue selects the standing units, through the registry trait.

### 2. What the search reads

It reads the current units of compiled pages and of Entity pages: positions, profile lines and stance lines included. The note type decides this through its registry role, not by a new test on paths: Sources, episodes among them, and evidence pages, which hold machine text, are neither compiled nor Entity pages. Navigation pages stay out through the existing eligibility check on file names, which the search reuses.

`found` leaves out a unit that another block of the same reply serves. A block serves a unit when it carries the unit's text in this reply, or when the caller already holds it from a block answered `unchanged`, such as a held stance. A unit that another block only names or counts is not served, so `found` may carry it. This is decided on the finished blocks, not on the kind of page. So a position that `positions` did not reach, or a stance line that did not fit, can still be found.

### 3. The unit's own text ranks it

The rank is the similarity of the turn to the unit's own stored vector. That vector exists, and it does not depend on the page. Adding the page's title, a second vector for each unit or a fusion with word ranking each costs more or brings the page back into the rank, and none showed a clear gain.

Rules are ranked by their own text as well, not by the page that holds them. A page that holds several rules gives each of them the page's rank, so another line on the right page can rank above the rule that settles the turn.

With a focus, the search ranks the focus too and fuses the two lists, as discovery does.

### 4. Where the vectors are, and what happens without them

The service keeps a matrix of the stored vectors of the units that the search reads, and no others. A warm-up and the background index work build it and follow each write. A request never loads it, never copies it and never loads a model. It can be one write behind, so a unit saved a moment ago may be missing; `limits` says so while a write is pending. A registry change that alters which units the search reads makes it rank by words until the matrix is rebuilt.

When the matrix, the encoder or the turn's vector is not ready, the search ranks by words in the lexical index. A hosted cell always does. Words miss a question phrased in other words, so `limits` says which of the two ran.

The units list has no score floor. A floor taken from chance similarity did not tell turns that ask nothing apart from real questions. The small bound of the list and the framing in `about` carry that risk instead, and the real-model check includes turns that ask nothing.

Each write splices its units into the matrix by copying it, so the background work coalesces the splices of a burst of writes, such as an import, into one.

### 5. The stance names what it leaves out

The stance serves whole lines in order. Lines that do not fit become titled references while those fit, then a count. The state is then `partial` with reason `truncated`. The compact reply keeps all three. A caller that holds the same stance still gets `unchanged`, for a `partial` stance too.

### 6. A save says whether every turn gets the rule

A write that adds or replaces a unit carrying `standing` or `position` returns `reach`. The server compiles the stance after the write and looks for the unit in its served lines:

- `every_turn`: the stance serves the line, for this caller at the time of the save. The reply says that a later line can push it out.
- `over_bound`: the line is on the global profile or a stance page, and only the stance bound left it out. The reply says so.
- `unknown`: the check could not run or finish, as when the stance is turned off or could not be compiled in the save's time; the written page is a stance page or the global profile that the catalogue does not yet hold as ready, because it is pending or not yet listed, as for a global profile that the ready call has just created; or a concurrent edit replaced the text that this caller saved. The reply carries no call.
- `when_relevant`: every other case, a domain profile and a stance line that admission drops included. Only when the line is not on a page that the stance reads does the reply carry the ready call that saves the line on the global profile, saying that the call is for a rule that the person meant for every turn. A line already on such a page gets no call, so an agent never saves it there twice.

The call is absent when the writer may not edit that page, and, when no global profile is ready, while the catalogue may still owe a pending one, so that the call never creates a second one. Without a global profile, the call creates one. With several, it names the first that the stance reads. The server never judges the rule's words.

There is no `reach` attribute on a unit. The page already decides it, and a second place to state it could disagree.

### 7. Reach states

`found.search` is `meaning`, `words`, `cut`, `fault` or `off`. They are exclusive: which ranking completed with its results read and admitted, that lack of time skipped or stopped it at any point, that it failed, or that none was allowed. A `cut` or `fault` block serves no list as complete. `state` is `ready`, `empty` or `unavailable`, as in the other blocks. An `empty` block with `search: meaning` means that nothing current was left to serve.

### 8. Who may read a unit

The search runs only for a caller with full source access, for whom no policy hides a page. The other rules still hold: a withheld class, currency, replacement and the unit verdict decide each result, and the terminal guard that `positions` uses decides each served, named and counted unit again. For any other caller `search` is `off`, with no count and no name, so the block is the same whatever is hidden. Full source access also needs a request with no bound collection writer; the build checks on the installed service that an owner's live recall meets every condition of it.

### 9. Repairs to served rules

- **A relation that the parser cannot read.** Admission drops a unit with any parser error in its lines, and then serves the rule that it replaced. Admission keeps the unit and its readable relations, as the write contract accepts it. When the unreadable part is a relation, the block says `supersession: unchecked`. A unit whose own text cannot be read stays out.
- **A second block name.** `annotate` resolves a `supersedes` target that uses another authored name of a unit.
- **A review date that has passed.** The rule carries `review_due`, as a position does.
- **One text bound for each page and reply.** `standing_rules` and `positions` each spend a page's whole bound today. They share one remaining bound, in the order in which they compile: the rules first.
- **Counts.** The stance and the skills list decide their counted units at terminal egress, as `positions` does.

### 10. The block ships switched off

The vault convention `found_enabled` switches the search on or off. The held-out ranking set scored the search below its pass mark, so the shipped value is off until a redesigned ranking passes a new held-out set. A vault can still switch it on in its own conventions. The switch is a value in the conventions file, so turning the search on needs no code change.

While the search is off, recall does no work for it: no ranking, no reading of result pages and no stage time. The warm-up builds no unit matrix. The reply carries no `found` block at all. A block with `search: off` would make `limits` say that a search did not run, so a switched-off search would read as a gap on every recall. The rest of this change ships on: the stance's overflow, `reach` on a save and the repairs.

## Risks / Trade-offs

- **Unrelated entries.** No score separates a turn that a rule settles from one that none settles. The bound is small, the block stands apart and `about` tells the agent that an entry may not bear on the turn. The real-model check measures whether agents misapply one.
- **Time.** Recalls are cut today because time goes before the final guard, and this adds work there. The search has its own small share of the budget, gives way first, and leaves the other blocks as they are. The gates are the share of cut recalls and the stage time, not only the lead count.
- **Memory.** The matrix grows with the number of units that recall can serve. The measurement before release records it, and a service whose memory profile does not allow it searches by words.
- **Scale.** One pass over the matrix for each query. Reading and admission grow with the results, never with the vault.

## Proof plan

The workflow is a question whose answer sits on a page about something else. The highest-level check runs the MCP recall handler, with its default compact reply, over a fixture vault of invented names. Units about a kiln repair sit on a page about a garden. Questions come separately from the repairer, the workshop, the part, the material and the plan, and each must return the unit's text with its date and page. One control holds the same units on their own page, and one on an Entity page. A question must not do worse because of the page.

Further cases: a rule on an unlinked page, a stance line that does not fit, a position that discovery did not reach, a replaced unit, a matrix that is not ready, a vault without vectors, a cut search, a vault with a governance policy, and a unit saved just before the question.

Before release, a held-out set decides whether the ranking holds. An author who has not seen the rankings writes the questions, every unit that answers is marked, and the pass mark is set before the run. Below the pass mark, the block ships switched off and the ranking is designed again. The run scored below its pass mark, so decision 10 applies. A real-model check on two models covers a turn that a found rule settles, a turn that none settles, a person who revisits a rule, a turn that asks nothing, and a save of a rule meant for every turn. Measured results stay in the private eval record.
