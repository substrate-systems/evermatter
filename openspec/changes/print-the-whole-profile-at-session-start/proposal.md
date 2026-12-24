## Why

A profile page holds a product's standing goals and rules. A session that works on that product should start with all of them. In Claude Code and Codex it often does not:

- The session-start hook asks for one large packet. The profile is a small and fast part of it, but it is printed only when the whole packet arrives in time.
- Inside that packet each profile is cut at 1,200 characters, and every line spends much of that on its own long reference.
- The cut is silent, so the agent takes a part for the whole.

## What Changes

- The service gets one new REST path that returns the profile of the session's product: every live line, up to 8,000 characters, with the count of lines it could not show. Parent domains follow when they fit. A failure is told apart from "there is no profile".
- The retrieve hook gets a second session-start entry, `--session-profile`. It asks that path and prints the profile as soon as it arrives. The text names each profile page once and carries no reference per line.
- The existing session-start entry leaves out the lines of a profile that was already printed for this start.
- The installer registers the new entry for Claude Code and Codex, in native activation mode.
- Each start logs counts and times, and no text.

No existing reply changes. `recall_context`, its REST path and the connector return the same bytes as before. No model runs on the service. `EVERMATTER_ACTIVATION_PROFILES=off` turns the new path off as well.

## Not in this change

What an agent gets from its own `recall_context` call stays as it is: which profile leads there, its size, and how repeats are handled. Chat apps have no session-start hook, so they depend on that part. It changes a reply that is being ported to another engine, and it gets its own change together with that port. Task 6.4 keeps this change open until that change exists, because the connector alone must bring the whole profile and the hook only reinforces it.

The self-hosted plugin has no session-start entry today and makes no recall request until the person switches that on. It stays as it is.

## Overlap with an active change

`deliver-session-context-at-session-start` requires that the session context holds every profile line. The start entry now leaves out the lines that the profile entry printed, so both texts together hold them. That change archives first, and this one then refreshes the requirement.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `domain-profiles`: the profile of the session's product on its own path.
- `retrieve-inject-hook`: the profile entry, its text, its registration and its log row.

## Impact

`domain_profiles.py`, `commands.py`, `session_units.py`, `vocabulary_topics.py`, `project_keys.py`, `context_catalogue.py`, a guard for the new path in `governance/egress.py`, the retrieve hook with its generated copies, and `install_hook.py`. No tool, tool argument or stored value changes. An old hook works with the new service, and a new hook works with an old service.
