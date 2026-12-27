## Why

An assistant should know every standing goal of the product that a person works on. Clients with session hooks get the whole profile when a session starts. A client that has only the connector, such as a chat app or a phone, gets the profile from its first recall, and that profile is cut twice: once to a small budget, and again when the reply is fitted to its size. A goal that is cut is a goal that the assistant does not weigh.

The same reply also cuts the list of the person's own skills down to a count. The assistant then does not know that a skill exists.

## What Changes

- A connector recall of the default size or more asks the engine for whole profiles, through a budget of its own.
- The profiles stand beside the size that the caller asked for, last in the reply, and the fit no longer takes them away.
- In such a recall, a profile that is still cut says how many lines are missing.
- A message about more than two products brings the profiles of the two that fit it best. An owner can raise that number (`profile_domains_max`).
- A reply names at most three of the profiles that it leaves out, after the goals, and counts the others.
- When the skills' descriptions do not fit, the reply names the skills.
- Every connector reply begins with its summary, its limits and the next step, so that a client that cuts a long reply keeps them.

## Capabilities

### Modified Capabilities

- `domain-profiles`: a connector recall of the default size or more has its own profile budget.
- `context-activation`: profiles and skill names stand beside the caller's size, and a connector reply begins with its outcome.
- `vault-skills`: a short reply names the skills that it does not describe, and only a page that the caller may see marks the list as late.

## Impact

- `activation_conventions.py` and its shipped file, `domain_profiles.py`, `command_surface.py`, `recall_fit.py`, `recall_summary.py`, the step that adds the notices to a reply (`write_intake.py`, `write_intake_notice.py`, `reporting_detail.py` and their caller), and the settings that Python sends to the read engine (`read_engine_recall_units.py`).
- `skills_context.py`: `live_skills` leaves out the skill pages in an `excluded` folder. It also feeds the MCP skills extension, so the list of skills that a client reads as MCP resources loses them too, for the owner as well. Their addresses opened nothing before. The definition of a category stops naming such a skill.
- The two sources of the note about a late list, `context_catalogue.py` and the store's derivation queue, now name the waiting pages.
- The engine's profile budgets already come with each request. Its code changes in `profiles.rs`, the bound on the names of the profiles without room, and in `session.rs`, the whole text of a goal with its tags and context.
- `read_engine_recall_units.py` comes with the change that serves recall from the read engine, so this change is built on top of that one.
- Task 6.4 of `print-the-whole-profile-at-session-start` ends with this change.
