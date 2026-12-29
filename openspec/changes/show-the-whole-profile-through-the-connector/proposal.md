## Why

An assistant should weigh the goals that a person set for the product they work on. Clients with session hooks get the whole profile when a session starts. A client that has only the connector, such as a chat app or a phone, gets the profile from its first recall about the product, and that profile is cut twice: once to a small budget, and again when the reply is fitted to its size. An assistant does not weigh a goal that it never got.

The same reply also cuts the list of the person's own skills down to a count. The assistant then does not know that a skill exists.

## What Changes

In a recall through the connector, for a caller with unrestricted access:

- A recall of the default size or more, in full detail too, serves whole profiles from a budget of its own (`connector_profiles_max_chars`).
- A second product of the same message that has no room whole gets the short form that every recall serves today, with the count of its missing lines. It is only named when that form has no room either.
- In a compact recall of the default size or more, the profiles stand beside the size that the caller asked for, last in the reply, and the fit no longer takes them away. Below the default size the fit can still cut them (design, decision 3).
- Each profile line of a recall of the default size or more is served as its author wrote it, with its tags and the remark in brackets at its end. Such a remark often holds the exception to a rule.
- A compact recall names at most three of the profiles that it leaves out, after the goals, and counts the others.
- When the skills' descriptions do not fit, a compact recall of the default size or more names the skills.

In every recall through the connector:

- A profile that is still cut says how many lines are missing, in a compact recall of any size.
- A recall reply begins with its summary, its limits and the next step, and its text is written in lines, so that a client that cuts a long reply keeps the outcome and the first goals.

On every surface, so also in REST, the CLI and the hooks:

- **The last release check decides more.** It decides every line that a count, or a profile that the caller already holds, rests on, and not only the lines that are shown. The same holds for the list of skills. When one of them may no longer be released, the whole block is withheld.
- The owner gets no note about a late list of skills for a skill page in an `excluded` folder.

**A caller with limited access keeps the recall that it had.** For a caller from whom the release rules may withhold a page or a line, the profiles are chosen as before, fitted within the ordinary budgets and counted in the size that it asked for. It gets no whole profile and no names of skills (design, decision 7).

## Not ready to merge

The read engine answers every recall of a caller with unrestricted access, and those are the callers that this change serves. The engine's half of this change is written. It was never compiled, tested or timed. This change cannot merge before tasks 1.12, 2.1, 2.8 and 2.9 are done.

## What it costs

- **Longer replies.** With the shipped numbers, the parts of a default recall can hold about 21,000 characters: 6,000 of the size asked for, 12,000 of whole profiles, 2,400 of short forms and 600 of skill names. JSON adds its marks to that. The expectation is that most recalls stay far below it, because most messages are about one product and few profiles are that long. No count of recalls supports that expectation yet.
- **Twice on the wire.** A recall reply carries its content as text and as a structured copy. What the assistant reads of the two is the client's choice.
- **Again without the token.** The server knows what a conversation holds only from the token that the client sends back. With the token, a product costs its profile once, and again after an edit or after a recall below the default size. A client that does not return the token gets, and pays for, the whole profile on each recall about the product.
- **Once more for a client with hooks.** Its session start showed the profile, and its first own recall brings it again.
- **Full detail.** A recall in full detail of the default size brings whole profiles as well, so it no longer makes the next recall send them again.
- **The time of a recall is not known where it counts.** The read engine answers the callers that get whole profiles, and it was not timed (task 2.9).

An owner can lower the setting. At 0, every recall serves the ordinary budgets.

## Capabilities

### Modified Capabilities

- `domain-profiles`: whole profiles in a connector recall, the short form for one without room, the authored line, and the release check of every counted line.
- `context-activation`: profiles and skill names stand beside the caller's size, and a recall reply through the connector begins with its outcome.
- `vault-skills`: a short reply names skills that it does not describe, the release check decides every counted skill, and only a page that the caller may see marks the list as late.

## Impact

- **What is released:** `domain_profiles.py`, `skills_context.py`. A review for isolation starts here.
- **The budget of the profiles, and who gets it:** `connector_profiles.py` (new), `activation_conventions.py` and its shipped file with the copy in the plugin, `command_surface.py`.
- **The reply:** `recall_fit.py`, `recall_summary.py`, `server.py` (the step that writes the text in lines), and the notices that join a reply after the fit (`write_intake.py`, `write_intake_notice.py`, `reporting_detail.py`).
- **The note about a late list:** `context_views.py` and `read_engine_recall_work.py` name the reader's pages to it.
- **The read engine:** `read_engine_recall_units.py` sends the forms of a profile, the bound on the names and the authored line with each request. `profiles.rs` is written to serve the forms and cut the names, and `session.rs` to write the authored line. Neither file was compiled, tested or timed with these changes. The engine answers only callers with unrestricted access, so it holds no rule for limited access.
- **The tool's contract:** the description of `max_chars` and of two other arguments (`commands.py`), with the files made from it: `tool_surface_contract.json`, `personal-plugin-contract.json` and the fixture of the tool schemas.
- **Other changes:** task 6.4 of `print-the-whole-profile-at-session-start` ends with this one. The design and the spec of `skill-lifecycle` say whose skill pages the late note counts.
