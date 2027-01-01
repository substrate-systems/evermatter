## Why

A profile page holds the lines a person wants all work on a subject to respect. Most clients have no hook, so those lines reach the agent only through `recall_context`, and there they arrive in part:

- One profile gets 1,200 characters, and every line spends much of that on its own long reference. An ordinary profile is cut.
- A turn that sits between two subjects gets one profile. "I love the soundtrack of this game, what else should I listen to?" brings the games profile. The music profile lies below the score floor, and nothing names it.
- Just after a save, the check for lines that another page replaced has not caught up, and then a recall drops all profile and stance lines.
- An owner who writes on a page that one profile builds on another changes nothing: a profile inherits only by its domain's `parent` in the domain registry, and no save sets that on a domain that already exists.
- An agent that hands work on does not know that a line of the profile belongs in the brief.

## What Changes

- Every profile that a turn may concern is served, and the agent decides which apply. The score floor is lower, belongs to the encoder, and has no cap on selected domains beside it.
- A turn that points to no subject, such as "make it shorter", selects none: the best page must stand out from the others.
- Once per conversation, one line names every profile that was not sent and the call that opens one. The name alone as a turn opens its profile.
- The profile of a project marked `tenant_scoped` is served and named only when the turn says its name or the request works on that project.
- A served profile is whole. Its two budgets become safety ceilings of 15,000 characters. Over them the longest lines are cut and marked, and then the last profiles are named with their pages.
- While the check for replaced lines has not caught up, profile and stance lines are served, and the reply says that a later change may not be shown.
- The compact reply names each profile page once instead of once per line. Each line keeps its categories, so a goal, a limit and a preference stay apart.
- A `refines` relation from one domain profile page to another sets the `parent` of the domain in the same commit. Another parent is kept, a loop is never written, and a caller who may not change the registry still saves the page. The reply says which.
- The framing says which line goes into a brief for another agent.
- The start-of-turn hook prints fewer profile lines, counts them and names their pages, when all of them would push the other recalled context out of what the client shows.

A vault that sets its own budgets keeps them.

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

`domain_profile_selection.py`, `domain_profiles.py`, `domain_parents.py`, `session_units.py`, `stance.py`, `source_taxonomy.py`, `semantic_writes.py`, `recall_summary.py`, `embedding_backend.py`, `working_set_runtime.py`, the native read engine, the retrieve hook with its generated copies, the shipped activation conventions and one behaviour in the relation registry. No tool or tool argument changes.
