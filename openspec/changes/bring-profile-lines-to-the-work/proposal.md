## Why

A profile page holds the lines a person wants all work on a subject to respect. Most clients have no hook, so those lines reach the agent only through `recall_context`, and there they arrive in part:

- One profile gets 1,200 characters, and every line spends much of that on its own long reference. An ordinary profile is cut.
- A turn that sits between two subjects gets one profile. "I love the soundtrack of this game, what else should I listen to?" brings the games profile. The music profile lies below the score floor, and nothing names it.
- Just after a save, the check for lines that another page replaced has not caught up, and then a recall drops all profile and stance lines.
- An owner who writes on a page that one profile builds on another changes nothing: a profile inherits only by its domain's `parent` in the domain registry, and no save sets that on a domain that already exists.
- An agent that hands work on does not know that a line of the profile belongs in the brief.

## What Changes

- The profiles that stand out for a turn come whole, and all others are named. The agent decides which apply. The score floor is lower, belongs to the encoder, and has no cap on selected domains beside it.
- A turn that points to no subject, such as "make it shorter", selects none: the best page must stand out from the others. This rule needs six profiles that have a score. Where many profiles are alike, a question about what they share can select none of them. The names then lead to them.
- Once per conversation, one line names every profile that was not sent and the call that opens one. The name alone as a turn opens its profile. Only a runaway number of names is cut, and then the line gives the count of the rest and the call that lists them. A reply that had no room for the line leaves it owed, so the next turn brings it.
- A profile is a client's when its page names a project marked `tenant_scoped`, or when such a project alone holds its domain in the project registry. The profiles block and the profile of a session start serve and name it only when the turn says its name or the request works on that project. The rest of the reply treats its page as any other page.
- A served profile is whole. Its two budgets become safety ceilings of 15,000 characters. Over them the longest lines are cut and marked, and then the last profiles are named with their pages.
- While the check for replaced lines has not caught up, profile and stance lines are served, and the reply says that a later change may not be shown. The canonical requirement made the whole block unavailable then. This change replaces that sentence, and keeps it for recorded positions.
- That state ends. A check that needs longer gets more time on the next recall, and a large number of replacing pages no longer stops it. The label stays only past a guard against a runaway, or while a replacing page cannot be read or judged.
- The compact reply names each profile page once instead of once per line. Each line there is text that opens with its kind, such as `[goal]`, so a goal, a limit and a preference stay apart. It has no `categories` field and no reference of its own. The full reply keeps both.
- A `refines` relation from one domain profile page to another sets the `parent` of the domain in the same commit. Another parent is kept, a loop is never written, and a caller who may not change the registry still saves the page. The reply says which. The parent is only ever added: it stays when the relation is removed. To change it, edit `parent` of the domain in the domain registry.
- A page that the writer may not see counts as not there: no reply, refusal or registry entry tells of it or of its domain.
- The framing says which line goes into a brief for another agent.
- The start-of-turn hook prints fewer profile lines, counts them and names their pages, when all of them would push the other recalled context out of what the client shows.

A vault that sets its own budgets keeps them.

A whole profile takes room. A reply for which the caller named no size may grow up to its ceiling for what the turn needs, and profiles are part of that. When the reply reaches its limit, later Records rows, recorded positions and the fourth lead go before the lines of a profile, and the reply names what it left out.

## Not in this change

Which lines of a whole reply stay when the reply itself is over the request's allowance. That belongs to the design of how recall decides what bears on a turn. The selection is one function with the turn's readings and the pages as input, and the pages with their reasons as output, so that design can call it.

`print-the-whole-profile-at-session-start` owns the profile printed at the start of a session. Its requirement now says that long lines are cut there instead of dropped.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `domain-profiles`: selection, the size of a served profile, its references, the parent from a page relation, and the framing.
- `context-activation`: standing lines are served while the lookup for replaced lines has not finished.

## Impact

`domain_profile_selection.py`, `domain_profiles.py`, `domain_parents.py`, `session_units.py`, `stance.py`, `source_taxonomy.py`, `semantic_writes.py`, `recall_summary.py`, `embedding_backend.py`, `working_set_runtime.py`, `recall_fit.py`, `read_engine_recall_units.py`, `unit_corrections.py`, `epistemic_graph.py`, the native read engine, the retrieve hook with its generated copies, the shipped activation conventions and one behaviour in the relation registry. No tool or tool argument changes.

A save can add a `parent` to an entry of the vault's domain registry. That is the only stored data that changes. A revert of the code leaves these parents in place, and they work as parents that the owner set. To undo one, remove `parent` from the entry; the registry version before each write is kept.
