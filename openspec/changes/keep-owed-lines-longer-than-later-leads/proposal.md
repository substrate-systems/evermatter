# Proposal

## Why

A person states how the assistant shall work for them: never use exclamation marks, always give prices with tax. The lines stand on the profile that every chat gets, and a chat still breaks them.

The default connector reply has a fixed size. When it is too long, the fit drops the standing preferences early, before the saving policy shortens and before the tenth lead goes. A fourth or tenth lead is one page more to open. A standing line is how every text of this chat must read, and nothing in the reply says that it is missing. The hook has the same gap from the other side: it can cut the stance to fit the client and still tell the service that the caller holds it, so the missing lines never come.

## What Changes

- **Owed lines outlive the later leads.** Lines of the stance and of the domain profiles are *owed* when the released packet holds them. In a reply that is too long they go after everything except the fields that no step cuts, the rules in force, the first three leads with the owner's approaches, and the choices and pages that the message names. The leads after the third go before them.
- **The order of giving up is one complete list**, with every block and level, and the freed room goes back in the reverse order.
- **A lead in a cut reply holds one reference.** It has two today, for the same page. The first step of the order drops the path where the page's own reference opens the page for this caller.
- **The day's agenda items stay.** The rows for today and the overdue ones outlive the owed lines and the second and third lead. The other agenda rows become counts before an owed line goes.
- **The stance and the profiles share the room.** The lines beyond the first half of the stance's own bound go first, then the profile entries, then the first half. A caller that returns its token gets the rest of the stance on its next call.
- **A cut reply words owed lines shortly.** A stance names each page once for all its lines, and the profiles block opens with one short framing. No line is lost by this.
- **What is missing is counted and named.** `limits` says how many standing lines the reply lacks, for which subjects, and how to get them before the assistant writes or decides for the person. It counts the lines that the stance's own bound left out too, and tells the two apart, because a larger recall brings back only the first kind.
- **The hook keeps the standing lines longer, and stops claiming what it cut.** The stance goes directly before the profiles, which stay last. The token that the hook keeps names no standing block that it showed only in part.

REST, the CLI and `response_detail="full"` get one new field, `stance.omitted_pages`, only when the stance's own bound left lines out. A default reply that already fits keeps its form, and gains the number of lines that this bound left out.

What a save says about the reach of its lines is a separate change, `say-where-a-standing-line-reaches`. This one does not depend on it.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `context-activation`, modified requirements: "What the turn reached outlives what rides on every call", "A reply with leads holds the first one before the owner's approaches", "A fitted reply keeps its status", "A cut reply says what it left out", "Only what a reply holds counts as delivered".
- `context-activation`, added requirements: which lines are owed, when they arrive, the order between the stance and the profiles, one reference per lead, the short wording, the pages whose lines the stance left out, the numbers in the blocks, the count in `limits`, and the search for the fewest steps.
- `domain-profiles`, one added requirement: the short form of the framing for a cut reply. It says the same four things, so "The profiles block frames its lines as goals" stays as it is.
- `retrieve-inject-hook`, two added requirements: the order in which session context gives way, which no requirement fixed before, and the token that the hook keeps.

### Unchanged Capabilities

- `context-activation`, "Recall carries the owner's dated agenda" and its scenario "An untopical question gets the agenda": the day's items stay as it says.

## Impact

- `src/evermatter/recall_fit.py`: the order, new levels for the leads and the agenda, one level per profile entry and stance line, the short wording, and the search in the order of the steps. `recall_summary.py` keeps the stance's number and pages, and gains the limit sentence in two forms.
- `src/evermatter/command_surface.py`: two more inputs of the fit from the vault, half of the stance's bound and the leads whose own reference opens.
- `src/evermatter/stance.py`: `omitted_pages`. The native read engine needs no change for this repair and may add the field later. `src/evermatter/domain_profiles.py`: the short framing beside the long one.
- `src/evermatter/_hooks/evermatter_retrieve_nudge.py`: the order of `_SHED_ORDER`, the comment that explains it, and the fields that leave the token.
- The continuity token's fields, the stored formats and the tool arguments do not change. The default reply's `stance.items` may hold page items with `lines`, only in a cut reply.
- No model runs on the server and no optional capability is added.
- Cost: a caller that returns no continuity token gets the owed lines on every call, so each of its replies pays the stance's size per call, in room that later leads had before.
- Out of scope: moving lines that were saved earlier; lines with the trait `standing`; a project that touches no domain and names no workspace; a smaller size for the fields that no step cuts.
