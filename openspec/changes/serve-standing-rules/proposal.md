# Proposal

## Why

A person states a rule once: a decision or a constraint. Memory keeps it as a unit on a compiled page. A later turn asks a question that the rule settles, and the agent should apply the rule instead of asking again.

An incident on 15 December 2026 showed the gap. A recorded decision sat as a `[decision]` unit on the compiled note that was the turn slice's first lead, yet nothing in the recall result marked it as a rule in force, so the agent asked the person to decide again.

Recall has no notion of a rule in force today:

- No registry trait marks a decision or a constraint as standing. The `position` trait marks the person's own views, and the registry deliberately keeps it off `decision` and `constraint`, because a decision in a vault is not always the person's own view.
- A lead's served text is its catalogue description: the page summary or its first paragraph.

## What Changes

- Add the closed trait `standing` to the kind-trait set. The shipped pack gives it to the categories `decision` and `constraint` and to the kinds `decision` and `constraint`. A vault adds it to its own categories through a reviewed registry save, as it does for `position`. Code selects standing units only through the trait.
- Serve a `standing_rules` block in every served maps response, after `positions` and before the agenda. It holds the current standing units on the turn slice's lead pages. It compiles right after the turn slice and before task discovery, so a cut or overrun later in the request cannot empty it.
- Each item carries its text, date, unit reference, page title and reference, whether its own text shares terms with the turn, and the unit it replaced on the same page, one step back.
- The block says whether recall checked cross-page replacement for the caller (`supersession`), and every state of the block, including `empty` and `unavailable`, reaches the default compact reply.
- The block's framing attributes each rule to its page. The agent applies a rule that settles the turn, names it by title and date, and asks only when the person is revisiting it or no rule settles the turn.

## Capabilities

### New Capabilities

- `standing-rules`: the standing trait, the `standing_rules` block, its framing, its trail, its states and its cost.

### Modified Capabilities

- `context-activation`: the agenda follows `positions` and `standing_rules`.

## Impact

- `src/evermatter/semantic_kinds.py` and the core `kinds.yaml` and `categories.yaml` packs.
- A new `src/evermatter/standing_rules.py`, which reuses `positions`' ranking and fill helpers. `positions` ranks and fills as before.
- `session_units.py` and `working_set_currency.py`: two repairs to same-page replacement. On a store-mode vault, `positions`, the stance, domain profiles, the task context, the working set and the topic brief stop serving a unit that was replaced on its page. In both modes, `positions` stops serving a unit that a unit of another category replaced.
- `context_views.py` (compile inside the slice's hold, place after `positions`), `commands.py`, `governance/egress.py` (terminal pin and order), `recall_summary.py` (keep sets, every state, `limits` wording) and the retrieve hook's rendering.
- `activation_conventions.py` gains the budget `standing_rules_max_chars`.
- Out of scope, each a named follow-up (the design lists them with their reasons): rules on pages that only task discovery reached; units of Entity pages; a per-caller cross-page replacement check for restricted callers; `refines` edges and cross-page predecessors in the trail; `positions` reading the turn slice's leads; rules held only in captured Sources, which capture compiles; facts and requirements that reach the agent only through a page's first paragraph; link text that `egress.without_wikilinks` removes from that paragraph.
