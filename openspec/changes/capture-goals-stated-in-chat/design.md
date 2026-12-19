## Context

`domain_profiles` holds the one framing text (`about`) of a profiles block that holds lines; the hook renders the same text. `profile-curation` raises one `upkeep_profile_curation` item per profile when a page in its domain gains a unit whose category the role registry maps to `preferences` or `constraints`; the agent proposes exact lines, the owner confirms, and a dismissal holds until the evidence changes. The response also serves each domain's capture value (per-domain values are being added by a separate change; until it merges, the global capture policy applies).

## Decisions

### D1. One sentence in the one framing text

`about` gains: when the person states or defends a lasting goal for one of these domains that no line here holds, propose that line and ask them to confirm its words; if they go on without confirming or declining it, save it on a compiled note whose `topics` hold that domain, in a category that a curation role maps, as the capture value for that domain allows; a declined line is not saved. Whether a statement is a lasting goal, and which category fits, is the agent's judgement; the sentence lists the categories to choose from, which the service reads from the vault's registry through the same projection that curation reads. So the sentence can be followed as it stands on every client: it sends the agent to no reference or call, and no category is written in code. A restricted caller gets the offer without the save clause, because the vault's category names are not theirs to see.

`about` stays one text per block. Per-domain behaviour comes from the capture value the response already serves for each domain ("as the capture value for that domain allows"), so a domain whose capture is off gets no save; the two texts are read together rather than the framing text varying by domain.

### D2. The existing curation loop is the later check

A goal saved as a unit is evidence for `upkeep_profile_curation` only when the unit sits on a live compiled note (not an entity, project, plan, record, Source or recap page), the note's own `topics` declare the domain or one below it (or the profile links the note), and its category is one the context-role registry maps to a curation role (shipped: preference, constraint, requirement, assumption; a vault's own `goal` category counts only once the vault maps it). Tags do not make a note a member of a domain. Under those conditions curation already names the evidence, proposes nothing on its own, waits for the owner's confirmation of exact lines and keeps a dismissal fingerprinted over its evidence. This gives a goal missed in the turn a second, visible path without a new item kind, store or decision route.

Alternatives rejected: a recap field that creates review items with stored profile previews (duplicates curation; a stored preview is bound to the page's hash and goes stale; no decision route confirms a preview); a server-side check matching chat to profile lines (needs a word list or a second model).

## Risks / Trade-offs

- Agents may over-propose. Measure false offers on real models against a before run on the unchanged text; the bar is offers on stated goals rising with false offers at most 1 in 10 (task 2.1).
- A goal for a domain with no profile page is not steered; stated as out of scope.
