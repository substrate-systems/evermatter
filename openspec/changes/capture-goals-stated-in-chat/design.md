## Context

`domain_profiles.ABOUT` is the one framing text of a profiles block that holds lines; the hook renders the same text. `profile-curation` raises one `upkeep_profile_curation` item per profile when a page in its domain gains a unit whose category the role registry maps to `preferences` or `constraints`; the agent proposes exact lines, the owner confirms, and a dismissal holds until the evidence changes. The response also serves each domain's capture value (per-domain values are being added by a separate change; until it merges, the global capture policy applies).

## Decisions

### D1. One sentence in the one framing text

`ABOUT` gains: when the person states or defends a lasting goal for one of these domains that no line here holds, propose that line and ask them to confirm its words now; if they do not, save it as a preference or constraint in that domain, as the capture value for that domain allows. Whether a statement is a lasting goal, and which category fits, is the agent's judgement; the category comes from the vault's registry through the agent's ordinary save, never from code.

`ABOUT` stays one constant per block. Per-domain behaviour comes from the capture value the response already serves for each domain ("as the capture value for that domain allows"), so a domain whose capture is off gets no save; the two texts are read together rather than the framing text varying by domain.

### D2. The existing curation loop is the later check

A goal saved as a unit in its domain is evidence for `upkeep_profile_curation`, which already names the evidence, proposes nothing on its own, waits for the owner's confirmation of exact lines and keeps a dismissal fingerprinted over its evidence. This gives a goal missed in the turn a second, visible path without a new item kind, store or decision route.

Alternatives rejected: a recap field that creates review items with stored profile previews (duplicates curation; a stored preview is bound to the page's hash and goes stale; no decision route confirms a preview); a server-side check matching chat to profile lines (needs a word list or a second model).

## Risks / Trade-offs

- Agents may over-propose. Measure false offers on real models against a before run on the unchanged text; the bar is offers on stated goals rising with false offers at most 1 in 10 (task 2.1).
- A goal for a domain with no profile page is not steered; stated as out of scope.
