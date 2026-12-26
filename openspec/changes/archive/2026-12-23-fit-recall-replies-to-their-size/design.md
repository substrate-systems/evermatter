# Design

## Context

`max_chars` is 6,000 characters by default and is clamped to 500 to 8,000. An engine spends it on the map, the leads, the positions and the agenda's reserved quarter. Four kinds of text come on top: the catalogue of skills and collections (its own bound), the saving policy (whole or absent, and absent without a word in a small packet that keeps room for an agenda), the rows (their own bound), and what the connector adds after the release (the store block, the notices, the reporting line). `recall_summary.project` reduces fields and drops empty blocks. It measures nothing.

## Goals / Non-Goals

**Goals:** the text that the connector sends for a default recall is at most `max_chars` long; what this turn reached outlives what rides on every call; a caller that does not hold the saving policy always learns what may be saved unasked; nothing that was cut counts as delivered.

**Non-goals:** a new ranking, shorter prose in any block, a change to what an engine computes, a bound for REST, the CLI, the hook or full detail.

## Decisions

### 1. The fit runs on the released packet, in Python, after either engine

The seam is the end of `command_surface.bind_vault`, for the command `activate_context` alone. By then `invoke_command` has returned the packet of the serving engine, the terminal filter has released it, and routes and page names are spelled for the surface. The seam first adds the saving policy when the caller is owed it and the packet lacks it (decision 5). The fit then takes that packet, the fields that the connector adds, and a number of characters. It returns a reply and the released packet less what it cut.

It reads the packet's wire fields only: the blocks, their item lists, `next_action`, `limits`, `user_summary`, `continuity`, and the reasons in `missing`. It also knows some English sentences of the engine by their exact text: the limit that says that not all fitted, the limits of incomplete rows, the limit on the agenda's rows, the ends of the summary, and the start of the move to the skills. They stand in `recall_summary` and `read_next_action`, and the fit's own copies of the summary's ends stand in `recall_fit`. An engine in another language must send the same text. With another text the fit still holds the size, but a released sentence can stay that the cut made untrue, and the refusal for a recall without room for a lead (decision 6) does not come. It does not run the engine's own summary step again, because that step needs state that the released packet no longer shows. An engine written in another language therefore has no cutting to port, and releases the packet that it releases today. It has one more duty: a record that says something was delivered must wait for the fit. The vocabulary notice is such a record. The Python engine writes it at the release, so the seam holds the write back until the fit has kept the notice. An engine that writes the record itself must hand it to the seam in the same way, or a notice that was cut never comes again.

### 2. Which replies are fitted

The MCP default reply, which is the compact one. REST and the CLI never pass this seam. `response_detail="full"` passes it unfitted: its caller asked for the whole packet by name, and the cut reply points there for the full skills list. An error is not fitted.

The limit is the clamped `max_chars` less the room for what the transport adds after the tool returned: the reporting line, the save notice and the block of unsettled saves. Each is measured by adding it to a small probe reply, so its own code stays the only place that knows its text.

The tool writes the reply as JSON, and the transport writes it again when it adds a line. The two writers spell some numbers differently: `1e-7` in one is `1e-07` in the other. The seam does not know which of them writes last, so the longer of the two texts counts.

### 3. The order in which blocks yield

First to go first:

1. a block that the order does not name;
2. the text that explains the rules block, when no rule is in force; every other field stays, an empty list too;
3. the owner page, related pages, domain registers;
4. the general skills list, which becomes the turn's own items and a count;
5. the map, the standing preferences, the advice on a missed name, the vocabulary notice, the episode advice;
6. the longer text of the saving policy (decision 5), the topic profiles, the due references;
7. the turn's own skills, then the text of every other rules block (below);
8. the rows, the positions, the leads down to the first;
9. a rules block that holds no rule;
10. the owner's approaches for the task (`methods`), and with them the first lead while the status has a shorter form;
11. the rules in force, the choices of an ambiguous message (`ambiguity`, `anchors`), the slice of pages that the message names;
12. in the shortest status, the first lead.

The fit takes these steps until the rest fits, then puts back what still fits, the most wanted first: a block's items from the front, a longer form of the policy, whole blocks where a large one left room. The last block dropped thus comes back shortened from its end, never cut inside an item. Rows shorten by whole collections, so a sum never stands beside part of its rows.

This keeps the order of an earlier reviewed draft, with four changes. The preferences, episode advice and saving policy move ahead of the profiles and rows, because they ride on every call and the policy is long. The three notices that come once stand behind the map, because the map fills whatever room it gets: in a large memory none would ever arrive. The skills yield in two stages, for decision 4. Putting blocks back is new: a long block that shortens can leave more room than the blocks that went before it needed.

A rules block without a rule says "checked, none" or "could not be checked". Both must stay apart from a missing field, so its short form drops only the text on how to use a rule. After "checked, none" that text has no use, so it goes first. After "could not be checked" it tells the agent that rules may exist, so it goes only after what rides on every call and the own skills. That short form of an unreadable block loses `about` and keeps `state` and `reason`, and a limit then says that rules may exist. Either short form costs about a third of a lead, so it outlives the later leads and yields before the first. When it goes, it goes whole and `omitted` names it.

A block with rules carries the same text, which is longer than most rules. Where the block does not fit whole, one sentence takes the place of the text before any rule is cut: apply only a rule that settles the question, and name its title and date. Where later changes to the rules were not checked, it also tells the agent to say so. It does so before a lead or a row is cut: what else the text explains, the agent can still read from the block's fields. A block that holds every rule beside the sentence is not a cut block.

A rule that is cut in silence is the worst loss of all: the agent asks or decides what the owner has settled, and the name in `omitted` is the same as that of a cut block that was checked and is empty. So a limit says that rules in force may exist that the reply does not show, and how to look for them. It stands in every form of the status when a rule was cut, and when a block that was not read in full has lost its own text. It is status: no step cuts it, and a reply without room for it and something that the turn reached is the refusal. That moves the smallest reply up by the length of the sentence. A block that was checked and is empty never gives the limit, or the limit would mean nothing.

The owner's approaches stand in the same block as the leads, and a selected one carries a contract that can be longer than several leads. The first lead is placed before them, and they are placed before the second lead, because the leads are read by them. An approach is no lead: a reply that holds only an approach still lacks one, and its status shortens. With the approaches first and counted as a lead, a larger reply could hold a long contract, no lead, and a summary that told the agent to open one. In the shortest status nothing is left to shorten, so there the first lead yields after all else. The size from which a reply holds a lead is then one number for each packet, and no larger reply for that packet loses it. The packet itself changes with the size that is asked for: at some sizes the engine gives its room to an approach and releases no lead.

### 4. The turn's own skills

The owner wants their skills found and followed, and a chat client learns of them only here. The catalogue's listing does not depend on the turn, so a listed skill carries no mark that it fits. The fit takes as the turn's own, in this order:

- the items that the engine named for the turn (`turn_items`), always;
- a listed or named item whose page this packet shows that the turn reached;
- a listed or named item that shares content words with the turn, the most shared first. The words are compared with the stemmer that recall's own index uses, on the item's name, summary and `when` line.

The last two stay within the vault's existing bound for turn items, `skills_turn_max_chars`. The general list yields whole and never pushes out an own item.

An own skill costs nothing that the turn reached. A shared word is a weak sign: a question about one kiln shares a word with every skill about kilns. A first version kept one own skill longer than the leads. At some sizes the reply then said that memory found leads, and held a loosely matching skill in their place. So all own skills yield before the rows, positions and leads. One own skill may still cost the agenda its rows. It never makes the summary or the limits take their short form: apart from the agenda, a packet gives the same leads, summary and limits with and without own skills. The price is that a reply of about 2,500 characters usually holds no own skill. It says how many exist only when that sentence fits.

What does not fit of the catalogue becomes one sentence: how many skills and collections are not listed, the recall that lists them and the search that finds one. An item known by name alone keeps its name and the block's advice on opening named items.

An engine could mark fitting items itself. That would be more exact, and both engines would have to build it. A word match that is wrong costs one extra item within the bound.

The match has two known limits. The stemmer knows English endings, so a language that inflects its nouns matches only where the same form of a word stands in both texts; a skill that misses becomes part of the count, and the search that the count names can still find it. And a skills block that the engine marks `unchanged` lists nothing, so a reply that shortens beside it names no own skill; the caller holds the list then. Neither is changed here.

What the sizes keep, on a small invented memory whose skills list does not fit:

- **6,000 characters:** the whole status with the agenda's rows, every own skill, the slice, rules, leads, positions and rows that the engine found for the turn, then the first map items when room is left. The general list goes. The saving policy usually has its shortest form.
- **2,500 characters:** the status, the shortest saving policy, the slice, the rules in force and the first leads. The agenda has its counts only, and the summary, limits and next step are short when the first lead would otherwise get no room. An own skill or the count of the skills stands there only when the leads leave room.

### 5. The saving policy

A chat client may learn only from this reply what it may save without asking, so the policy yields its text and never goes. It has three forms, built from the wording that exists:

1. whole;
2. without `rules`: `say` was written to stand alone, for the hook's small budget;
3. the disposition with the lead sentence, below `silent` the sentence that this setting outranks every keep-unasked rule, and the owner's setting for queued relations (`link_acceptance`) with its own sentence. No tool refuses to accept a relation against that setting, so a reply that said only "save without asking" would seem to allow it. Under `off` the block has no such setting, and this form is the whole block today. The second sentence makes the smallest reply that can be given longer by its own length, so a recall for 1,500 characters that owes the policy can now be a refusal. At 2,500 characters only an unusually full status, or a long service notice beside it, comes near that.

The two shorter forms end on where the rest is, `response_detail='full'` on this same call, when that call holds it. The sentence names only the argument, because it rides on every short reply. A packet that is too small for the policy has none in full detail either; there the short form ends without the sentence, and `omitted` names the policy. The packet that the engine returns does not change; the fit adds the words.

The third form belongs to the status. Which form a reply gets follows from one question: is the policy owed, and not in the reply? The seam answers it from the caller's token, not from the packet, because an engine with a small budget leaves the policy out and reports nothing. For the same reason it adds the subjects that the owner quieted: the lead sentence without its exceptions would allow a save that the owner forbade. They are never shortened.

The continuity token names the policy only when the whole block was sent. A client that echoes the token of a shortened reply is therefore still owed the block. It gets the whole with the first reply that has room, such as one for a turn that few pages match, and none after that. When no reply ever has room, each one repeats the longest form that fits. The caller then always knows both dispositions and never holds the rules for borderline cases. `omitted` names the policy each time. That costs the two sentences on every call. The alternative, letting the policy outrank leads until it was sent once, would take most of a small reply from the question that was asked.

A cut of the policy alone is named in `omitted` and changes no sentence: nothing of memory is missing.

### 6. The status, its shorter forms, and the refusal

Never cut: the summary with the vault's name, `limits`, the next step, the store block, the abstention, the continuity token, the names of cut blocks, the owner's quieted subjects, the notices of the service and the disk, and the caller's unsettled saves. So is `later_turns`. The requirement "A hookless agent's first recall asks for a lookup on later new questions" of `agent-prominence-control` says that the first result of a conversation on a chat surface carries it. The engine offers it only to a call without a token, and every reply carries a token, so a reply that cut it was the only one that could have held it. In a small reply the status can take almost everything. So the status has two shorter forms. The fit takes the longest form that leaves room for something that the turn reached, for the first lead and for a rule in force, where the packet has them, or that holds the most of the three. Between a lead and a rule the lead decides, so a lead that fits beside the shortest status is always held. Before a rule counted here, the whole status could stand where the short one had room for a rule and a lead. An own skill counts for the choice between the first two forms only:

1. whole;
2. the agenda as its counts, the number of rows that it does not show, and what it could not check;
3. one short sentence each for the summary, `limits` and the next step, and an update notice waits. The summary keeps the number of leads; the leads carry their titles. A released limit that sends the agent to `query_records` keeps its meaning, whoever cut the rows: which collections were not searched, that their list could not be loaded, or that some rows may be missing. The next step of an ambiguous message stays the choice while the reply holds the choices.

The agenda's reserve therefore holds in every reply with room for the turn. The rule that agreed follow-ups are not raised in a crisis sits in the part that leaves with the rows, so the count of those follow-ups leaves with it, in the block and in the summary. An order to discard held skills stays in every form.

A draft had two shorter forms still, which gave up the summary, the token and the list of cut blocks. With the policy's lead sentence and the refusal below they served only requests a little above the smallest one, and each made a reply that starts the conversation fresh or hides what is missing. They are gone.

A reply that holds nothing for the turn, although the packet did, is of no use and reads as an empty memory. So the reply is the refusal `RECALL_NEEDS_ROOM` in three cases: the shortest status does not fit; it fits and nothing that the turn reached fits beside it, own skills left out; or the engine itself reports that it had room for no lead, and the packet holds nothing else that the turn reached. The refusal says what to change and gives the retry: the default size, or from there on the largest size in full detail. At the largest size the third case is not refused, because no retry could help: the reply then says that more matched than fitted. A short list of leads is not such a report; an engine fills its list on every broad turn.

At 500 characters a recall that found something is usually refused, and so is any with an agenda. It is an ordinary refusal with its store block and notices, so it is not itself held to `max_chars`: a cut refusal could lose the notice that made it necessary.

### 7. What a caller sees

`omitted` lists each block that the reply holds in part or not at all. `limits` starts with a sentence that says so in words and names the way to more: a larger `max_chars` while one exists, else a search. When rows were cut, the next sentence sends the caller to `query_records`, whatever the recall itself lacked: a page search does not find rows, and its empty answer would read as "you have none". A sentence that claims every row of a collection goes. `user_summary` says that the reply was cut, before the vault's name. Its count of leads stays, because it says what memory found, and its agenda line is that of the block which the reply holds. The engine's summary of an ambiguous message says that `next_action` lists the choices, but they stand in a block of their own. A cut reply says that this reply lists them, or some of them when any was cut, or leaves the words out when it holds none. A summary that says to open a lead loses that sentence when the reply holds no lead to open. A reply that fits keeps the engine's sentence. When the next step points at a block that has gone, the fit picks the step for what is left, from the same rules as the engine's. When the step is to check the owner's skills and the reply lacks some, it says so and names the note that tells how to find the rest: "are listed in this recall" would let an agent conclude that no skill fits.

### 8. Nothing cut counts as delivered

| Record | What the fit does |
| --- | --- |
| Continuity token | removes the generation or digest of each cut or shortened block; the signed thread stays |
| Served-context row | rewritten from the cut packet; deleted when the reply is a refusal |
| Vocabulary notice | recorded after the fit, only when the reply holds it |
| Update notice | recorded after the fit, only when the reply holds it |
| Episode advice | its waiting time is cleared, so the next recall may carry it |
| Advice on a missed name (`learning`) | its wait for that page and kind of miss is cleared, so the next miss may carry it |

The row and the token are written at the release, before the fit, and are corrected after it. Holding them back instead would move the release's own records past the seam for one command. The correction is a second small write, and only for a reply that was cut.

What this gives is a chance, not a delivery. A cut block is offered again whole, and the next reply cuts it by the same order. A list shortens from its end, so at the same size a map gives the same first items again, and the general skills list stays a count. The rest comes with a larger `max_chars`, with full detail, or on a turn that leaves room. The price is that a caller with small replies is sent such a part on each turn, where it once got the whole and then the word `unchanged`. Each of those turns with an own skill also asks the agent to check the skills again, because the token never says that it holds the list. That is wanted here: the own skills are chosen for the turn, so they can differ each time.

One once-only item stays outside this rule. The compact projection has always left out `upkeep`, although the release records its item as given. The fit never sees that block and does not repair the record.

## Risks / Trade-offs

- **The saving policy is often short at the default size.** In a memory where most turns find much, the leads and own skills take the room and the caller sees the two short sentences for a whole conversation (decision 5). The check on real models (task 5.1) covered wrong saves, and found none. It did not measure whether a model misses saves that the whole policy would have caused; that is open. A shorter policy text is a separate change.
- **A client that relied on the long default reply gets less.** It can ask for up to 8,000 characters, or for full detail.
- **A process that stops between the release and the correction** leaves a row that claims a cut block. The row is an audit aid; the token that the caller holds is right, because it leaves only in the fitted reply.
- **A model may read a refusal as a failure.** The refusal names the one argument to change, and only a request well below the default size meets it often.
- **Cost.** To find what fits, the fit writes the reply as JSON dozens of times, each time with both writers. That runs only for a reply that is too long, but in a large memory most default replies are.

## Migration Plan

None. No stored format changes. A rollback restores the long replies.
