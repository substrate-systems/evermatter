## Context

`domain_profiles.ABOUT` is the one framing text of the profiles block, rendered by the service and by the hook. Profile pages change only from a reviewed preview the owner confirms (`PROFILE_PREVIEW_REQUIRED`). `op_episode_memory` records a session recap with `decided`, `said`, `open` and other fields. Per-domain capture values (`capture_scopes`, `value_for(domains)`) are being added by a separate change.

A goal said once becomes a profile line, which later sessions are served and later checks can hold work to.

## Decisions

### D1. Steering text, in the one framing source

`ABOUT` gains one sentence: when the person states or defends a lasting goal for one of these domains that no line here holds, preview it as a line of that profile and ask them to confirm the exact words before saving. The text lives in `ABOUT` only, so service and hook render the same words. Whether a statement is a lasting goal is the agent's judgement; the service never classifies chat.

### D2. The episode recap reports stated goals

`op_episode_memory` `record` accepts `goals`: a list of at most 8 objects `{text, domain, line}`, where `line` is the ref of the served profile line that holds the goal, or null. The service validates the shape and that a non-null `line` names a line of that domain's profile. For each goal with a null `line`, the service creates one review item of a new kind carrying a profile preview built by the existing preview path; deciding it confirms or dismisses the line. The service does not compare goal text with profile text: whether a line holds a goal is the agent's judgement, recorded in `line`.

Alternative rejected: a server-side check that matches chat text to profile lines. It needs a word list or a second model, which the repository's rules exclude.

### D3. Capture value per domain

Before offering a preview (D1) or creating a review item (D2), the domain's capture value is read with `capture_scopes.value_for`. `off` suppresses both; `advisory` and `silent` allow them, because a profile line always needs the owner's confirmation. Until the auto-capture batch merges, the global capture policy applies.

## Risks / Trade-offs

- Agents may over-propose goals. The cost is one review item the owner dismisses; measure the rate on real models (task 3.2).
- Agents may miss goals; the episode field is the second chance, and the review queue makes a miss visible.
