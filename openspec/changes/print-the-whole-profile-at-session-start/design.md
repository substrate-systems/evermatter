## Context

The session-start hook sends one session fetch and joins it against 7 seconds. The packet holds the stance, the skills listing, the map, the agenda, the registers and the profiles. The profile stage reads a few admitted pages and needs no turn, no vector and no search. It is a small share of the packet's time, and it is lost whenever the packet is late.

`domain_profiles.compile_block` keeps whole lines within `domain_profile_max_chars` (1200) and counts the rest in `omitted`. The hook never reads that count.

## Goals / Non-Goals

Goals: in Claude Code and Codex, every live line of the session's product reaches the agent at each session start, in under one second for 19 of 20 starts. No gap is silent. Each start is countable from real use.

Non-goals: the agent's own recalls and the chat apps (see the proposal); the speed of the rest of the session context; the hook that runs when a session switches repository; any change to who may see a line.

## Decisions

### D1. The profile has its own path

`POST /api/session_profile` takes the same attribution fields as the session fetch (`repositories`, `repository`, `workspace`) and nothing about a turn. It runs under the same authentication, admission, request budget and terminal egress as `/api/recall_context`. It is a route for the hook, not a tool: it is in no tool list and in no tool schema.

The reply holds:

| Field | Meaning |
| --- | --- |
| `product` | `bound` when a working subject has a profile, else `unknown` |
| `profiles` | the bound domains' profiles in the order of today's working subjects |
| `about` | today's framing sentence |
| `pending` | true when a profile page that this caller sees could not be read yet |

Each profile holds `domain`, `label`, `pages`, `lines`, `live`, `omitted` and `unreadable`. A line keeps `ref`, `categories`, `text` and `review_due` as today, so a program can still identify it.

- `live` is the number of lines that this caller may see.
- `omitted` counts those the ceiling cut.
- `unreadable` counts the page's list items that are no unit, without relations, link lists and tasks, and the units with a parser error. A caller without unrestricted source access gets null, because the count could reveal a hidden line.
- Archived, superseded and expired lines stay out, as today.

The route reuses `compile_block`'s parts for reading, admission and the pin. `compile_block` itself, and with it every existing reply, keeps its bytes. A test compares the replies before and after.

Rejected: *a flag on the session fetch*. It would keep the profile behind the packet, or make one route behave in two ways. *Raising the budget of the existing block.* It would send the whole profile with each recall that touches it, and change a reply that is being ported.

### D2. Whole, up to a ceiling

The first bound product is served whole up to 8,000 characters, the largest value that `profiles_max_chars` accepts. A further bound product is served whole when it still fits, else it is named with its page. Only the first can be cut, by whole lines at the end, and the text then says "40 of 52 lines shown". A vault that sets either profile budget to 0 gets no profile here either.

A category definition is sent once per category while it fits the ceiling, and lines go first. A definition that does not fit is left out.

### D3. The hook prints it at once

`--session-profile` runs on every `SessionStart` source beside `--session-start`. The client runs both in parallel and applies its text cap to each, so the profile has 10,000 characters to itself.

1. It asks the first credentialed lane, within the same 7 seconds.
2. It prints the profile, flushes, and only then writes the printed domains with a time to a small file beside the session's token.
3. It writes one log row.

The text has the framing sentence, one line per profile line without a reference, one line that names the page, and the counted line when something is missing. For `unknown` it prints one line: no profile was found for this folder's work. For `pending` it says that a profile page could not be read yet.

The `--session-start` entry reads that file just before it prints. It leaves out the profiles of the domains that were printed after its own start. If both print at the same moment, the profile appears twice, which is harmless. If the profile entry fails, meets an old service (404) or ends early, no file exists and the packet's profile is printed as today.

The entry stores no continuity token. When the packet times out as well, the first prompt's fetch brings the shorter profile block once more, as today.

Rejected: *both requests in one entry*, because it prints once, when the slower answer is there. *A cached profile on the client*, which copies vault text outside the service's access rules.

### D4. Who registers it

| Package | Entry |
| --- | --- |
| Installer, Claude Code and Codex, native activation mode | yes, beside `--session-start` |
| Self-hosted Claude Code plugin | yes; without a local service it exits at once and prints nothing |
| Cloud editions, Grok, Antigravity, editions without hooks | no: their hooks have no route to a service |

The entry sends nothing when the level is `off`, when `EVERMATTER_RETRIEVE_NUDGE_DISABLE` is set, or when no credentialed lane exists. With the installer's hooks and the plugin both present, the installer's rule that removes duplicates covers this entry too.

### D5. The mark and the log

The mark: at 19 of 20 real starts the product's whole profile is printed in under one second.

The hook writes one `session profile` row after the print: `shown`, `live`, `unreadable`, `product` (`bound`, `unknown`, `pending`) and `printed_ms`, from the entry's first statement until the print. The number of starts is the number of `session start` rows, which exist today. A start without a profile row is unread and counts against the mark.

A complete start has product `bound` and shown equal to live. `unreadable` is reported beside the mark, not inside it, because an ordinary list item on a page is no missing goal. No row holds a domain, label, reference or text, or a hash of one. An unread count is null, never 0.

## Risks / Trade-offs

- **A second request per start.** It is small. The session context no longer has to be on time for the goals.
- **A profile longer than the ceiling.** The first lines arrive, with the count and the page.
- **What a whole profile does to an agent's work is not shown by the code.** Task 5 checks it on a real model before the merge.

## Migration Plan

Service and hook ship in one release. Either order of update works. Rollback is the previous release: an old hook never asks the path, and an old service answers 404.
