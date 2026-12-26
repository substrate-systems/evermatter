## Context

The session-start hook sends one session fetch and joins it against 7 seconds. The packet holds the stance, the skills listing, the map, the agenda, the registers and the profiles. The profile stage reads a few admitted pages and needs no turn, no vector and no search. It is a small share of the packet's time, and it is lost whenever the packet is late.

`domain_profiles.compile_block` keeps whole lines within `domain_profile_max_chars` (1200), counts each line's reference in that size, and counts the rest in `omitted`. The hook never reads that count.

The client applies its text cap of 10,000 to each hook entry. The saving policy, the headers and the framing sentence can take about half of it. A long profile and the policy do not fit in one entry.

## Goals / Non-Goals

Goals: in Claude Code and Codex, with the hooks installed in native activation mode, every live line of the session's product reaches the agent at each session start, and the profile is ready in under one second for 19 of 20 starts. No gap at a session start is silent. Each start is countable from real use.

Non-goals: the agent's own recalls and the chat apps (see the proposal); how long the client waits for the rest of the session context; the hook that runs when a session switches repository; any change to who may see a line.

## Decisions

### D1. The profile has its own path

`POST /api/session_profile` takes the same attribution fields as the session fetch (`repositories`, `repository`, `workspace`) and nothing about a turn. It runs under the same authentication, admission and request budget as `/api/recall_context`. It is a route for the hook, not a tool: it is in no tool list and in no tool schema.

The reply holds `state`, `profiles` and `about`.

| `state` | Meaning |
| --- | --- |
| `ready` | at least one bound product's profile is served |
| `none` | everything was read, and no working subject has a profile that this caller may see |
| `unavailable` | the catalogue or the project registry could not be read, a page of the first bound product's profile is still being read, or the release was lost before the answer left |
| `off` | the switch is off, or a profile budget of the vault is 0 |

A failure is never `none`. A pending page of a further bound product or of a parent names that profile with its page. A pending page of any other product changes nothing. A new page whose topics are not known yet gives `unavailable` only when no bound product's profile was found. The path has its own egress guard over the served lines, because today's profile guard runs only as part of a map reply. When a release is lost, the whole reply becomes `unavailable`, as the block does today.

Each profile holds `domain`, `label`, `role` (`product` or `parent`), `pages`, `lines`, `live`, `omitted` and `unreadable`. A line keeps `ref`, `categories`, `text` and `review_due` as today.

- `live` is the number of lines that this caller may see, and `omitted` those the ceiling cut. A profile that is only named has null for both.
- `unreadable` counts the page's units with a parser error. A line that goes on below its row counts here too: a wrapped sentence, or exceptions in a nested list or an indented paragraph. A page with text and no line counts as one. For a caller without unrestricted source access a page with text and no line reads as `none`, and the count is null, because the count could reveal a hidden line. An ordinary bullet, a numbered item or a paragraph beside the lines is not counted: it is no line, and such a start logs `complete`.
- Archived, superseded and expired lines stay out, as today.

The route has its own compile function. It shares the reading and the admission with `compile_block` but not its size rule or its cache key, so every existing reply keeps its bytes. A test compares the replies before and after.

Rejected: *a flag on the session fetch*. It would keep the profile behind the packet, or make one route behave in two ways. *Raising the budget of the existing block.* It would send the whole profile with each recall that touches it, and change a reply that is being ported.

### D2. Whole, up to a ceiling

The size of a line here is its label, categories and text as the hook prints them, without the reference. The ceiling for the reply is 8,000 characters of such lines.

1. The first bound product is served first. Only it can be cut: its lines go in page order, and the first one that does not fit ends it.
2. Further bound products follow, then the parent domains that today's block inherits, nearest first. Each is whole when it still fits, else named with its page.
3. A category definition is sent once per category while it fits. Lines go first, and a definition that does not fit is left out.

### D3. A second hook entry, because the text needs its own room

`--session-profile` runs on every `SessionStart` source beside `--session-start`. Two entries give the profile the client's whole text cap, so a long profile pushes out neither the policy nor the other blocks. They also keep the profile when the other entry is stopped. They do not bring the first prompt forward: the client holds it until both have ended.

1. The entry asks the first credentialed lane, within the same 7 seconds.
2. It prints the profile, flushes, and only then writes the printed domains with a time to a small file beside the session's token.
3. It writes one log row (D5).

The text has the framing sentence, one line per profile line without a reference, one line that names the page, and the counted line when something is missing. For `none` it says that no profile was found for this folder's work. For `unavailable` it says that the profile could not be read, and names no reason. For `off` it prints nothing.

The `--session-start` entry reads that file just before it prints, and leaves out the profiles of the domains that were printed after its own start. If both print at the same moment, the profile appears twice, which is harmless. If the profile entry fails, meets an old service (404) or ends early, the packet's profile is printed as today. That fallback also says how many lines it leaves out and names the page: `omitted` is in the packet already.

The entry stores no continuity token. When the packet times out as well, the first prompt's fetch brings the shorter profile block once more, as today. That block does not say what it leaves out. The other entry stores a level that was saved as `off` in the service, so this entry obeys it from the next start.

Rejected: *both requests in one entry*. It needs no file and no second registration, but one text cap would have to hold the policy, the profile and everything else. *A cached profile on the client*, which copies vault text outside the service's access rules.

### D4. Who registers it

| Package | Entry |
| --- | --- |
| Installer, Claude Code and Codex, native activation mode | yes, beside `--session-start` |
| Self-hosted Claude Code plugin | no: it makes no recall request until the person switches that on, and it has no session-start entry today |
| Antigravity with a self-hosted service | with the change `give-antigravity-every-hook` |
| Cloud editions, Grok, editions without hooks | no: their hooks have no route to a service |

Like `--session-start`, the entry works in native activation mode only. It sends nothing in another mode, when the level is `off`, when `EVERMATTER_RETRIEVE_NUDGE_DISABLE` is set, or when no credentialed lane exists.

### D5. The mark and the log

The mark: at 19 of 20 real starts of a session with a bound product, the product's whole profile is printed, and it is ready in under one second.

Each run of the entry that had a lane writes one `session profile` row, also when it printed nothing. These rows alone are the count, so nothing is paired with another log.

| Field | Value |
| --- | --- |
| `outcome` | `complete`, `cut`, `none`, `unavailable`, `timeout`, `no_path` or `failed` |
| `shown`, `live`, `unreadable` | for the first bound product; null when not read |
| `ready_ms` | from the entry's first statement until the answer was held; null without an answer |

- `complete` means that shown equals live and `unreadable` is 0 or null. Any `unreadable` above 0 is `cut`, because a goal may be in it. The repair is on the page then, not in the service. `complete` in under one second meets the mark. `cut`, `unavailable`, `timeout`, `no_path` and `failed` are misses.
- `none` is reported beside the mark. No product was known, or the product has no profile, or the header of its page is broken. So such a miss is not in the mark.
- `off` and a run without a lane write no row.
- A run that the client stops leaves no row. The number of `session start` rows of the same client, without those that say `session=none`, is a rough sign of how often that happens, not a count.
- `ready_ms` does not hold the start of the interpreter. Task 1 measures that part from outside.
- No row can say that the product was the wrong one. Task 6.3 compares the printed product with the session's folder in the client's own transcripts.

No row holds a domain, label, reference or text, or a hash of one. An unread count is null, never 0.

## Risks / Trade-offs

- **A second request and a second process per start.** The client already waits for the slower entry.
- **A profile longer than the ceiling.** The first lines arrive, with the count and the page.
- **Codex counts its text cap in bytes.** A letter outside the Latin alphabet takes two to four bytes, so on Codex such a profile is cut well before the ceiling of 8,000 characters. The count and the page say so.
- **An own budget is not kept here.** A person who set `domain_profile_max_chars` to a small number still gets up to 8,000 characters at a start. Only 0 switches the profile off. The setting sizes the block of a recall, and a start that shows a part is the fault that this change ends.
- **A page whose header is broken.** Once such a page is read, nothing says any more that it is a profile, so the reply is `none` or lacks it. The same holds for an ordinary page that is being turned into a profile, until it is read again. Counting every unread page would make `unavailable` the answer in each folder without a profile.
- **The order of the products.** The repository touched last comes first, then the folder. A new session has touched none, so its folder decides. After a compaction the last work decides.
- **What a whole profile does to an agent's work is not shown by the code.** Task 5 checks it on a real model before the merge.

## Migration Plan

Service and hook ship in one release. Either order of update works. Rollback is the previous release: an old hook never asks the path, and an old service answers 404.
