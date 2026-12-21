# Proposal

## Why

A person says a thing once, and an agent saves it as one line, a semantic unit, on some page. A later question needs that line. Today recall finds it only when the turn already leads to the right page:

- The role and material lanes read units only from pages near the turn's anchor: the anchor and at most two link steps. A unit on an unlinked page is never their candidate, whatever it says.
- Task discovery ranks pages, not units. A unit about one subject on a page about another takes the rank of that page.
- `standing_rules` reads the turn slice's lead pages only.
- A rule for every turn reaches every turn only from the global profile or a stance page. An agent that saves it elsewhere is not told so, and lines that do not fit the stance become a bare count that the compact reply drops.

An incident on 18 December 2026 showed the first gap.

The page that holds a unit is storage. It must not decide whether a question can find the unit.

## What Changes

- Recall searches the current units of every category and kind in the vault once for each turn, by each unit's own text, whichever page holds it.
- A new block, `found`, serves what the search returns and no other block of the reply serves: rules in one list, other units in a second. Each entry carries its text, date, page and reference, so the agent reads the answer and not only a title.
- The block says how far the search reached: the vault by meaning, the vault by words, no search, or a search that was cut.
- The block ships switched off by a conventions setting. It turns on only after a redesign passes a new held-out ranking set, because the first held-out run fell below its pass mark.
- The stance names the lines that it leaves out, also in the compact reply.
- A save of a rule says whether every turn will get the rule, and gives the call that makes it so.
- Repairs to rules that recall already serves: a relation that the parser cannot read no longer drops its rule, a rule past its review date says so, one page's text bound covers the whole reply, and each count is decided again before the reply leaves.

## Capabilities

### New Capabilities

- `unit-reach`: the search over current units, the `found` block, its reach states and its cost.

### Modified Capabilities

- `standing-rules`: the save reply and the repairs.
- `context-activation`: the stance's overflow and the decision of counts.

## Impact

- A new `src/evermatter/found_units.py`. Changes in `embedding_index.py`, `context_views.py`, `session_units.py`, `stance.py`, `positions.py`, `standing_rules.py`, `recall_summary.py`, `governance/egress.py`, the write replies and the retrieve hook.
- The service keeps one more matrix in memory: the stored vectors of the units that recall can serve. No new vector is made or stored.
- **The search is off where a governance policy, a restricted connector or a bound collection writer applies**, also for the vault's owner. The reply says so. A search for such callers is the first follow-up, because their released corpus has its own preparation and cost.
- Out of scope, each a named follow-up: rules held as Records rows, which a declaration in the collection's manifest would add; units found from a thing that they concern, which the typed-unit work adds as a second reading; a mark on one unit for every-turn use.
