## Context

Recall serves leads for a turn in two parts. The turn slice lists the compiled pages the turn reached; it is built first, inside `prepare_slice`, under `request_budget.leaving(request_budget.task_context_reserve())`, so that task discovery keeps its reserve. Task discovery then finds further pages. Recall also serves a `positions` block: units on discovery's pages whose category or kind carries the trait `position`, framed as the person's own views and read first.

A rule in force has no path to the agent. Its unit is a `[decision]` or `[constraint]` line on a compiled page. Recall can serve the page as a lead, but the lead's text is the catalogue description.

Sources read for this design, from the primary-source roster's pick-by-problem row "Context is wrong, bloated, stale, or missing": effective context engineering on placing the deciding context where the agent reads it first, and the replays recorded in the `carry-recorded-positions` change, in which a framed block read first opened the first answer where the same content mid-packet mostly did not.

## Goals / Non-Goals

**Goals:**

- A turn whose slice lead holds a rule that settles it gets that rule, its date, its page and the rule it replaced, in a framed block read before the leads, also when task discovery is cut.
- Every state of the block reaches every client: a hook client and a connector client with the default compact reply.
- A client can tell an unchecked rule from a checked one, and "no rule" from "could not check".

**Non-Goals (named follow-ups):**

- Rules on pages that only task discovery reached.
- Units of Entity pages; they are not eligible for unit admission today.
- A per-caller cross-page replacement check for restricted callers. The requirement "Readable Cross-Page Unit Replacements Retire Current Context" governs it and needs its own delta. Task 3.5 records which state the owner's own connector gets; if it is `unchecked`, the follow-up opens at once.
- `refines` edges and cross-page predecessors in the trail.
- `positions` reading the turn slice's leads; it reads discovery's reach only.
- Saving a stated rule as a unit with its trail (capture), and rules held only in captured Sources.
- Facts and requirements that still reach the agent only through a page's first paragraph, and link text that `egress.without_wikilinks` removes from it.
- A unit with a parser error in its own lines: admission skips it, as before this change. A rule with such an error is not served, and a unit that it replaced on its page still is. One such error is an unregistered relation type, which a tool write to a file-mode vault accepts with a warning; a store-mode vault refuses it. The next change to this block makes admission accept that error, as the write contract does.
- A `supersedes` target that names a unit by a second block name instead of its id: `annotate` does not resolve it, as before this change.
- A mark on a rule whose review date has passed; the rule is served without it.
- Recall latency outside this block, and the question-time check that consumes the block.

## Decisions

### 1. A trait on two categories and two kinds

`standing` joins the closed `KIND_TRAITS` set. The shipped pack gives it to the categories `decision` and `constraint` and to the kinds `decision` and `constraint`. A vault adds it to its own categories by a reviewed registry save, through the category-trait mechanism that `position` uses. Code selects standing units only through `registry.categories_with("standing")` and `registry.kinds_with("standing")`.

The `correction` kind does not carry the trait: `supersede` writes it for any replaced compact observation, and a supersede keeps the original category, so a corrected decision stays standing through its category.

A unit whose category or kind carries `position` is left out of this block, so no unit is framed twice. Such a unit on a slice lead that discovery did not reach is served by neither block until the `positions` follow-up.

A vault cannot remove the shipped trait from `decision`, so the framing attributes each rule to its page, never to the person.

### 2. One block, compiled inside the slice's hold

The block compiles inside `prepare_slice`, right after `_turn_slice` returns, within the existing `leaving(task_context_reserve())` hold. It reads the slice items' `path`, never their `ref`, which is a page ref. It runs under `request_budget.capped(standing_rules_seconds())`, a named share of the request's own budget (`budget.request.seconds`, not the hold's shortened child budget) with a ceiling. Inside the hold, `capped` ends at the earlier of the hold's end less one stage reserve and the cap, so cooperative steps cannot spend the reserve that discovery gets once the hold ends. Page reads, parsing and classification are synchronous and can run past the cap; that is the same risk the slice already carries, and task 4.2 measures it. Its query reads at most `STANDING_RULES_ROWS` unit rows; beyond that the block is `partial` with reason `truncated`. Stance pages and profile pages are excluded, as `positions` excludes them.

`CurrencyUnavailable` from admission or `annotate` gives `{state: unavailable, reason: currency}` (decision 5). Any other exception in the block gives `{state: unavailable, reason: failed}`, logged. The fault isolation sits inside `prepare_slice`, because that call runs outside `compile_context`'s own try; a fault never reaches the slice or the recall. `prepare_slice` runs at most once (`slice_block is None` guard). When an operator has turned the slice off (`EVERMATTER_ACTIVATION_TURN_SLICE=off`), the packet carries the block as `unavailable` with reason `slice_off`, and `limits` says the turn slice is turned off, not that memory could not be read. An abstained maps packet carries no block, as it carries no other block; a client reads the advertisement from a served maps response only.

The packet places the block after `positions`. The slice's own pinned record does not change.

### 3. Shape

```
standing_rules: {
  about, state, supersession: checked | unchecked, reason?,
  items: [{text, date, ref, title, page_ref, shares_turn_terms, replaced: {text, date, ref, more?} | null}],
  overflow_refs, omitted
}
```

States: `ready` with items, including when replacement coverage is unproven (then with `supersession: unchecked` and reason `replacement_unproven`, never `partial`); `empty` when the slice served no lead or its leads hold no standing unit; `partial` with a reason; `unavailable` with a reason (`budget`, `currency`, `disabled`, `failed`, `guard`, `slice_off` or `slice_unavailable`; the last covers a slice that is `skipped` or `unavailable`, and `disabled` is `standing_rules_max_chars` set to 0, as `positions` treats its own budget). An unproven replacement walk is not `unavailable`: the items are served with `supersession: unchecked` and reason `replacement_unproven` (decision 5).

Items are ordered by shared turn terms, then newest unit date, then later line on the page. `date` is the unit's authored date as `admit` reads it: its `as_of`, or an ISO date in its context slot. It is absent when the unit has neither; a date written only in the unit's prose, such as "14 Dec 2026", is not parsed, and the agent reads it in the text. The ranking falls back to the page's date for ordering only; that date is never shown as the unit's. `shares_turn_terms` is true when the unit's own text, without its page title, shares a content stem with the turn or its focus. It measures overlap; whether a rule settles the turn is the agent's judgement. The shared ranking helper takes a parameter that keeps the title in `positions`' ranking, so `positions` ranks as before.

### 4. The trail: one step, same page, from the facts currency reads

A unit that replaced a predecessor on the same page gets `replaced` with the predecessor's text, date and reference. The block reads the same-page pairs that `working_set_currency.annotate` already resolves (its `supersedes_targets` resolution, in store and file mode alike; in store mode from `unit_edges.current_supersessions`). `annotate` gains an opt-in way to return those pairs, so its other callers keep their return type. `annotate` alone decides which pairs are real; `admit` only compares refs to choose the units that it passes in. `annotate` also now compares a stored edge and a unit in one ref spelling. Before, a store-mode replacement on one page never retired its predecessor, so on a store-mode vault every block that uses `annotate` changes with this: `positions`, the stance, domain profiles, the task context, the working set and the topic brief stop serving a unit that was replaced on its page. The predecessor is identified by its pair, never by its `SUPERSEDED` lifecycle, which the cross-page walk also sets. This is what `edit_note` with `action: supersede_observation` writes. `corrects` is not read: answering and supporting relations carry it too. A cross-page predecessor, such as one that `supersede_note` names at page level, is not read in this batch; that is a named follow-up.

Replacement is a fact between two units of any category; the caller's category filter decides only what is served. `session_units.admit` therefore also admits, for every caller, a unit of another category that replaced a unit the caller asked for, so `positions` stops serving a unit that another category replaced. For a caller that asks for pairs it also admits a unit that an asked unit replaced, and each pair carries its predecessor. A replacement between two units that the caller did not ask for stays out, so a page's other corrections add no unit to admission.

A unit can replace several. `replaced` then shows one: the first on the page that is itself a standing unit, else the first on the page. Its `more` counts the others that the caller may see, so one predecessor never passes for all of them. The framing calls `replaced` the earlier entry, not the earlier rule, because it may have been a finding or a question. The predecessor shares the item's page, so it is counted against that page's remaining text bound; when the bound has no room for it, `replaced` is null, exactly as if there were no predecessor.

The terminal guard is `positions`' existing guard, shared by block name, with two parameters that leave `positions`' behaviour as it is:

- **Prose count.** `_within_page_bounds` treats the entries before a given count as prose and the rest as refs. `positions` passes `len(items)`. `standing_rules` passes the number of prose entries, items plus non-null `replaced` values, and puts every served predecessor into `served` beside its item. Each predecessor is therefore re-decided at the terminal and charged to its page's text bound, like any line.
- **Empty block.** The guard builds its failure block with the block's own empty-maker. `positions` keeps `_empty("unavailable")`. `standing_rules` returns `{about, state: unavailable, reason: guard, supersession}`, so its framing about unknowns survives a guard failure.

Every outcome of the block is pinned, the fault block, the `slice_off` block and the `slice_unavailable` block included, so the terminal restores each with its own reason instead of reporting `guard`. Any failure of a served unit, predecessor, ref or counted unit makes the whole block `unavailable` with reason `guard`. Because the trail reads only same-page predecessors, a predecessor shares its item's page.

One release rule is new, and it holds for every block that `session_units.admit` feeds. An approval can release a page to a caller without the names of the page's withheld sources. Such a page gives the blocks no unit: not its text, title, anchor, date or count. A rule per field was tried first, and each new field could name the source again. The cost is that this caller gets no lines from the page in a block, also when no line names the source. The caller can still open the page, where the names are removed. `classify_units(whole_pages=True)` holds the rule, at admission and at each block's terminal guard.

### 5. Supersession

For a caller with unrestricted source access, `session_units.current` retires a unit that a cross-page successor replaces, and the block says `supersession: checked`. That walk is bounded (`unit_corrections.REPLACEMENT_SECONDS`). When it cannot prove coverage, `session_units.admit` raises `CurrencyUnavailable` today; for this block only, `admit` takes a choice that returns the units unretired with coverage marked unproven, and the block serves them with `supersession: unchecked` and reason `replacement_unproven`. A rule that may be replaced is shown and marked, never hidden under load. For every other caller the block says `supersession: unchecked`. When `annotate` itself raises `CurrencyUnavailable` (a page resolution is unavailable, or a write lands mid-read), the block is `unavailable` with reason `currency`, not `failed`.

### 6. Every state reaches the compact reply

`recall_summary._compact_block` drops `empty` and `unavailable` blocks today. `standing_rules` is exempt: the compact reply keeps `state`, `reason`, `supersession` and, when present, `about`, `items` and their fields, `overflow_refs` and `omitted`. `_BLOCK_NAMES` gains `"standing_rules": "rules in force"`, so `limits` names an unavailable block in words distinct from the stance's "standing preferences". A connector client therefore sees "no rule" and "could not check" as different, and the empty-turn fetch carries the block, which a client may read as the service's advertisement.

### 7. Framing

`about` leads the block in every state except an empty turn, so its instructions reach an `unavailable` or `partial` block too. It states that the items are rules recorded on the turn's leads, each with its date and page, and that the page says whose rule it is. Where a rule settles the question, the agent applies it, names it by title and date, and does not ask the person to decide again. When the person says they are revisiting the rule, or no rule settles the turn, the agent asks. When `supersession` is `unchecked`, the agent says a later change may not be shown. When the block is `unavailable` or `partial`, the agent says that rules may exist that are not shown. The framing never tells the agent to apply a rule that does not settle the question.

### 8. Bound

The block has its own character bound, `standing_rules_max_chars`, outside the turn allowance, with a shipped default and a range in `activation_conventions.BUDGET_BOUNDS`. Overflow becomes references within that bound.

## Risks / Trade-offs

- **Many decision lines.** Compiled notes hold many decision and constraint units. The overlap ranking orders them, the bound limits them, and the agent judges which settles the turn.
- **Lexical overlap.** A rule phrased in other words than the turn gets `shares_turn_terms: false`; it is still served below the rules that share terms.
- **Cost.** One query, one admission pass and one replacement walk over the slice's lead pages, plus the terminal recheck. The cost grows with the number of slice leads that hold a standing unit: `session_units.admit` reads, parses and classifies each such page, as it does for `positions`. The row cap does not bound that cost, and neither does the block's time cap in full: only the unit search stops at the cap, the admission loop does not check it, and the replacement lookup has its own cap (`unit_corrections.REPLACEMENT_SECONDS`). What bounds the admission loop is the slice's lead count, which the slice's character reserve sets. Task 4.2 gates the cost without comparing it to `positions`, because the two blocks admit different pages. The durable bars are the block's own time cap at both doors and the task leads served at the 6 s hook door. For this batch, a protocol written before the run adds regression ceilings on the block's median stage time per turn class, and reports the block's share of recall time. The protocol fixes each turn's class by turn id before measuring, compares against the merge-base of the measured head, counts any round the block ends `unavailable` as over the cap, and fails a class short of turns. Measured numbers go to the private eval-runs record and to the person; this change's files record only the outcome.

## Proof plan

The workflow this alters is recall for a turn that a rule on a slice lead settles. The highest-level check runs recall through the MCP tool's handler and reads its default compact reply over a fixture vault with invented names. A compiled slice-lead page holds a dated `[decision]` that settles the turn, and a `[constraint]` that replaced an earlier one on the same page through `supersede_observation`. Cases: a request deadline that cuts task discovery, with the rule still served; an empty turn; an `unavailable` block; an injected fault; a restricted caller's `unchecked`; a predecessor beyond its page's text bound; a page hidden between compile and the terminal guard. After release, an installed read-only recall repeats the incident's turn shape. Because the framing steers the answer, a real-model check on subscription subagents (Sonnet and Haiku) runs four cases with invented names: a turn the rule settles, a turn where the person revisits the rule, a rule on the lead that does not settle the turn, and two contradictory undated decisions. It runs at one draw while iterating and at three draws on each case at hand-over, reported as right on every draw.
