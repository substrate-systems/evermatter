## Why

An assistant should know every standing goal of the product that a person works on. Clients with session hooks get the whole profile when a session starts. A client that has only the connector, such as a chat app or a phone, gets the profile from its first recall. That profile is cut twice: once to its own budget, and again when the reply is fitted to its size. A goal that is cut is a goal that the assistant does not weigh.

The same reply also cuts the list of the person's own skills. The assistant then does not know that a skill exists.

## What Changes

- When a recall reply brings the profile of the product that the message is about, it brings every line of it, beside the size that the caller asked for.
- When the reply has no room for the skills' descriptions, it still names the skills.
- Nothing else in the reply changes, and a later recall of the same conversation does not repeat the profile.

## Capabilities

### Modified Capabilities

- `domain-profiles`: a connector's recall reply holds the whole profile of the first product.

## Impact

- `src/evermatter/command_surface.py` (`fitted_recall`), `recall_fit.py`, `domain_profiles.py`, `governance/egress.py`.
- No tool, argument or stored data changes. The engine's packet stays as it is, so an engine in another language needs no change.
- Task 6.4 of `print-the-whole-profile-at-session-start` ends with this change.
