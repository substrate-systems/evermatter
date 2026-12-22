# Design

## Context

`max_chars` is 6,000 characters by default and is clamped to 500 to 8,000. An engine spends it on the map, the leads, the positions and the agenda's reserved quarter. Four kinds of text come on top: the catalogue of skills and collections (its own bound), the saving policy (whole or absent), the rows (their own bound), and what the connector adds after the release (the store block, the notices, the reporting line). `recall_summary.project` reduces fields and drops empty blocks. It measures nothing.

## Goals / Non-Goals

**Goals:** the text that the connector sends for a default recall is at most `max_chars` long; what this turn reached outlives what rides on every call; nothing that was cut counts as delivered.

**Non-goals:** a new ranking, shorter prose in any block, a change to what an engine computes, a bound for REST, the CLI, the hook or full detail.

## Decisions

### 1. The fit runs on the released packet, in Python, after either engine

The seam is the end of `command_surface.bind_vault`, for the command `activate_context` alone. By then `invoke_command` has returned the packet of the serving engine, the terminal filter has released it, and routes and page names are spelled for the surface. The fit takes that packet, the fields that the connector adds, and a number of characters. It returns a reply and the released packet less what it cut.

It reads the packet's wire fields only: the blocks, their item lists, `next_action`, `limits`, `user_summary`, `continuity`. It does not run the engine's own summary step again, because that step needs state that the released packet no longer shows. An engine written in another language therefore has nothing of the fit to port, and must only release the packet that it releases today.

### 2. Which replies are fitted

The MCP default reply, which is the compact one. REST and the CLI never pass this seam. `response_detail="full"` passes it unfitted: its caller asked for the whole packet by name, and the cut reply points there for the full skills list. An error is not fitted.

The limit is the clamped `max_chars` less the room for what the transport adds after the tool returned: the reporting line, the save notice and the block of unsettled saves. Each is measured by adding it to a small probe reply, so its own code stays the only place that knows its text.

### 3. The order in which blocks yield

First to go first:

1. a block that the order does not name;
2. the owner page, later-turns hint, related pages, anchors, learning, domain registers;
3. the general skills list, which becomes the turn's own items and a count;
4. the map, the standing preferences, the vocabulary notice, the episode advice, the saving policy, the topic profiles, the due references;
5. the turn's own skills, down to one;
6. the rows, the positions, the leads;
7. the last own skill;
8. the rules in force, the ambiguity choices, the slice of pages that the message names.

The fit drops whole blocks until the rest fits, then puts back what still fits, the most wanted first: a block's items from the front, whole blocks where a large one left room. The last block dropped thus comes back shortened from its end, never cut inside an item. Rows shorten by whole collections, so a sum never stands beside part of its rows.

This keeps the order of an earlier reviewed draft, with four changes. The preferences, episode advice and saving policy move ahead of the profiles and rows, because they ride on every call and the policy is one large block. The vocabulary notice moves behind the map: it comes once, and the map fills whatever room it gets, so a large memory would never have received the notice. The skills yield in three stages, for decision 4. Putting blocks back is new: the policy is one block that cannot be shortened, so cutting it can leave more room than the blocks that went before it needed.

### 4. The turn's own skills

The owner wants their skills found and followed, and a chat client learns of them only here. The catalogue's listing does not depend on the turn, so a listed skill carries no mark that it fits. The fit takes as the turn's own, in this order:

- the items that the engine named for the turn (`turn_items`), always;
- a listed or named item whose page this packet shows that the turn reached;
- a listed or named item that shares content words with the turn, the most shared first. The words are compared with the stemmer that recall's own index uses, on the item's name, summary and `when` line.

The last two stay within the vault's existing bound for turn items, `skills_turn_max_chars`. The general list yields whole and never pushes out an own item. The rest becomes one sentence: how many skills and collections are not listed, the recall that lists them and the search that finds one. An item known by name alone keeps its name and the block's advice on opening named items.

An engine could mark fitting items itself. That would be more exact, and both engines would have to build it. A word match that is wrong costs one extra item within the bound.

What the sizes keep, on a memory whose list does not fit:

- **6,000 characters:** the whole status with the agenda's rows, every own skill, the slice, rules, leads, positions and rows that the engine found for the turn, then the preferences, profiles and as much of the map as fits. The general list goes. The saving policy usually goes, and the reply then says to read the settings before an unasked save.
- **2,500 characters:** the status with the agenda as counts, one or more own skills, the rules, the slice and the first leads. Rows, positions and the agenda's own rows stay only when the leads leave room.

### 5. The status, and its shorter forms

Never cut: the summary with the vault's name, `limits`, the next step, the store block, the abstention, the notices of the service and the disk, and the caller's unsettled saves. In a small reply the status can take almost everything, and a reply with only its status is of no use. So the status has shorter forms. The fit takes the longest one that leaves room for something that the turn reached, for a lead when there is one, and for one own skill, or that comes closest to it:

1. whole;
2. the agenda as its counts, the number of rows that it does not show, and what it could not check;
3. one short sentence each for `limits` and the next step;
4. a short summary, and no continuity token, served-context id or update notice, so the next call starts fresh and is told again;
5. no `omitted` list, and the owner's quieted subjects as an instruction to read the settings. The sentence in `limits` then covers every block.

The agenda's reserve therefore holds in every reply with room for the turn. The rule that agreed follow-ups are not raised in a crisis sits in the part that leaves with the rows, so the count of those follow-ups leaves with it. An order to discard held skills stays in every form.

At 500 characters a reply without an agenda holds little more than its status. With an agenda, the counts, the store block and the reporting line leave no room for the rest, so that call is refused rather than sent without its counts. When the last form does not fit, the reply is the refusal `RECALL_NEEDS_ROOM`. It says what to change and gives the retry: the default size, or full detail when the call already asked for that much. It is an ordinary refusal with its store block and notices, so it is not itself held to `max_chars`: a cut refusal could lose the notice that made it necessary.

### 6. What a caller sees

`omitted` lists each block that the reply holds in part or not at all. `limits` starts with a sentence that says so in words and names the way to more: a larger `max_chars` while one exists, else a search. `user_summary` says that the reply was cut, before the vault's name. Its count of leads stays, because it says what memory found. A sentence that claims every row of a collection is replaced when the rows were cut. When the next step points at a block that has gone, the fit picks the step for what is left, from the same rules as the engine's.

### 7. Nothing cut counts as delivered

| Record | What the fit does |
| --- | --- |
| Continuity token | removes the generation or digest of each cut block; the signed thread stays |
| Served-context row | rewritten from the cut packet; deleted when the reply is a refusal |
| Vocabulary notice | recorded after the fit, only when the reply holds it |
| Update notice | recorded after the fit, only when the reply holds it |
| Episode advice | its waiting time is cleared, so the next recall may carry it |

The row and the token are written at the release, before the fit, and are corrected after it. Holding them back instead would move the release's own records past the seam for one command. The correction is a second small write, and only for a reply that was cut.

## Risks / Trade-offs

- **The saving policy is often cut at the default size.** The reply says to read the settings before an unasked save, and the token stops claiming the policy, so a roomier reply carries it. A shorter policy text is a separate change.
- **A client that relied on the long default reply gets less.** It can ask for up to 8,000 characters, or for full detail.
- **A process that stops between the release and the correction** leaves a row that claims a cut block. The row is an audit aid; the token that the caller holds is right, because it leaves only in the fitted reply.
- **Cost.** The fit serializes the reply several times. That runs only for a reply that is too long.

## Migration Plan

None. No stored format changes. A rollback restores the long replies.
