# Proposal

## Why

A person states how the assistant shall work for them: never use exclamation marks, always give prices with tax. The lines stand on the profile that every chat gets, and a chat still breaks them.

The default connector reply has a fixed size. When it is too long, the fit drops the standing preferences early, before the saving policy shortens and before the tenth lead goes. A fourth or tenth lead is one page more to open. A standing line is how every text of this chat must read, and nothing in the reply says that it is missing. The hook has a gap of its own: it gives up the stance early to fit the client, and after such a cut it asks for every block again. The map then takes the same room, so with many skills a wish can be missing on every prompt. And a profile that the hook's other entry printed only in part counts as printed.

## What Changes

- **Owed lines outlive the later leads.** Lines of the stance and of the domain profiles are *owed* when the released packet holds them. In a reply that is too long they go after everything except the fields that no step cuts, the rules in force, the first two leads with the owner's approaches, and the choices and pages that the message names. The leads after the third go before them. The third lead goes before the touched profile and the first half of the stance.
- **The order of giving up is one complete list**, with every block and level, and the freed room goes back in the reverse order. In the shortest status, a short block of rows and the finds of a reply that would hold none come back before the owed lines, so that the owed lines make no small size a refusal and take no rule from it. One trade stays as it is: where the first lead and the rules in force do not both fit, the lead wins. A lead in a cut reply is shorter now, so it wins at a slightly smaller size too, and the rules are missing there (design decision 6).
- **The day's agenda items stay.** The rows for today and the overdue ones outlive the owed lines and the second and third lead. The other agenda rows become counts before an owed line goes. The agreed follow-ups are never shown without a rule. Where none of their rows fits, their count stays with a short one, and leaves where that has no room either.
- **On a day with plans the day's items give up their dates for an owed line.** Each keeps its title, state and id. Its date or time and the name of its plan go only where an owed line is missing and the reply then holds more of what the order puts first and no wish less, and they come back before anything else. A reply that owes nothing keeps them. Some limits of the proof are still missed on such a day. Design decision 12 names them and accepts them.
- **The stance and the profiles share the room.** The lines beyond the first half of the stance's own bound go first, then the third lead, then the profile entries, then the first half. A caller that returns its token gets the rest of the stance on its next call, as far as it fits there.
- **A lead in a cut reply holds one reference.** It has two today, for the same page. The first step of the order drops the path where the page's own reference opens the page for this caller.
- **The definitions of the profiles' categories go before a standing line does.** Each line still names its category.
- **A cut reply words owed lines shortly.** The stance and each profile name a page once for all its lines, and the profiles block opens with one short framing that says the same rules. No line is lost by this. A stance line that is due for review says so in a reply that fits too.
- **What is missing is counted.** `limits` says how many standing lines the reply lacks, and tells the assistant to call again with more room before it writes or decides for the person. The sentence also names the subjects, except in its short form, which a reply with little room gets. It counts the lines that the stance's own bound left out too, and says of these that the list for every chat is full, because a larger recall does not bring them back.
- **The hook keeps the standing lines longer, and asks again only for what it cut.** The stance goes only after the skills' descriptions, the agenda, the map's cut part and the upkeep line. The skills' names, the registers and the profiles outlive it. The token that the hook keeps names no standing block that it showed only in part. A profile that the hook's other entry printed at the same start counts as shown only when every line that the packet holds of it was printed.

The packet of either engine does not change, so REST, the CLI and `response_detail="full"` stay as they are. A default reply that already fits keeps its form, and gains the number of lines that this bound left out.

What a save says about the reach of its lines is a separate change. This one does not depend on it.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `context-activation`, modified requirements: "What the turn reached outlives what rides on every call", "A reply with leads holds the first one before the owner's approaches", "A fitted reply keeps its status", "A cut reply says what it left out", "Only what a reply holds counts as delivered", "Recall carries the owner's dated agenda", "Every reply says what may be saved unasked". The one on the agenda promises less than today for a reply that must be cut: the rows for today and the overdue ones, and counts for the rest. The last one changes in one scenario: a reply that shortened only the policy also counts the lines that the stance's own bound left out.
- `context-activation`, added requirements: which lines are owed, when they arrive, the order between the stance and the profiles, the short wording, one reference per lead, the definitions of the categories, the short rows of the day, the numbers in the blocks, the count in `limits` and what it may not cost, and the search for the fewest steps.
- `domain-profiles`, one added requirement: the short form of the framing for a cut reply. It says the same four things and when an offered line is not saved, so "The profiles block frames its lines as goals" stays as it is.
- `retrieve-inject-hook`, two added requirements: the order in which session context gives way, and the token that the hook keeps. No current requirement fixes that order. The open change `deliver-session-context-at-session-start` states one, with the stance before the map. This change alters only the place of the stance there; its requirement that a cut context names the listed skills stays word for word.

## Impact

- `src/evermatter/recall_fit.py`: the order, new levels for the leads, their references, the agenda, its dates and the definitions, one level per profile entry and stance line, the short wording, the sentence on missing lines in two forms, and the search in the order of the steps. `recall_summary.py` keeps the stance's number and a line's review date.
- `src/evermatter/command_surface.py`: two more inputs of the fit from the vault, half of the stance's bound and the leads whose own reference opens. The served-context row is still written from the packet with both references. `governance/egress.py` answers that look-up in one batch, and `read_door_shadow.py` treats the two forms of a block as equal.
- `src/evermatter/read_next_action.py`: the sentence on opening a lead, for leads that hold `ref` alone.
- `src/evermatter/domain_profiles.py`: the short framing beside the long one, and one function that words a line for the reply and the hook.
- `src/evermatter/_hooks/evermatter_retrieve_nudge.py`: the order of `_SHED_ORDER`, the comment that explains it, and the fields that leave the token. `scripts/refresh-skill-contract.py` copies the wording of a line into it.
- `src/evermatter/_scaffold/_Schema/references/recall.md`, the shipped skill's page on recall: it said that another call gains nothing after a reply was cut by its size. Now it says to call again with the larger `max_chars` when `limits` say that standing lines are missing, and otherwise the same as before. The plugin trees that are built from it follow.
- The continuity token's fields, the stored formats and the tool arguments do not change. The default reply's `stance.items` and the `lines` of a profile may hold page items with `lines`, a lead may lack `read_ref`, and the profiles block may lack its definitions, only in a cut reply.
- No model runs on the server and no optional capability is added. The release waits for two things. The first is a proof with a model: of the recorded chats that broke a wish, the new version breaks no more than the old. How often every wish is in the context of the chat that writes is reported with it and holds nothing. The second is the change that gives the notices about failed saves one short form in a cut reply. Without it, a person with failed saves and a day with plans can still miss a wish on the first call, so both changes are released together. The short form does not promise every wish either (design, "A person whose saves failed").
- Cost: a caller that returns no continuity token gets the owed lines on every call, so each of its replies pays the stance's size per call, in room that later leads had before.
- Out of scope: moving lines that were saved earlier; lines with the trait `standing`; a project that touches no domain and names no workspace; a smaller size for the fields that no step cuts, and shorter entries of the turn's own part. The last two are the follow-up of this change (design, non-goals).
