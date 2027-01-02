# Design

## D1. The owner marks the skill; no code decides which one matters

A rule in code that recognises a complaint would need a list of words for each language, and it would serve one skill. A key on the page serves any skill in any domain, and the owner can take it back.

What exists does not close the gap. `when_to_use` and the summary come only with the list. `turn_items` and the method selection name skills that fit the turn's words or its subject, and the turn that needs such a skill often shares neither. `names` and the sentence "Follow a fitting listed skill" need a list that the reply still holds, and a reply at the default size drops a long list first. It then says how many skills it left out and which call lists them, and an assistant that sees no reason to look does not make that call.

## D2. The mark is an invocation mode

`always` joins the closed set of modes, so the catalogue needs no new column. `disable-model-invocation: true` and a status that switches the skill off win over it.

The key says what the page asks for, not who set it. A pack can carry it, and its installation is the owner's confirmed step. The sentence beside the skills therefore says that they are marked, and that the assistant follows them within its existing authority: the mark grants none.

## D3. The marked skills stand beside the list, as the turn's own items do

The list is sent once in a conversation: a caller that holds it gets none of it again. To keep the marked skills first in that list would be simpler, and it would need one rule in the cut instead of a second block. Where a list never fits the reply the two shapes do the same, because a caller never holds a list that was cut. They differ where the list fits: the caller then holds it and would get the marked skills once. Much later in the conversation the server cannot know whether that first copy is still there, and a recall would bring nothing back. The comparison in D6 does not test that case.

So these skills stay outside the list, and both engines send them with every recall. Their texts count in the list's generation, so a new, edited or withdrawn marked skill brings the list again, as any other skill does. That is every recall, not every turn: an assistant that makes no recall sees what an earlier one brought. The release check decides them like every other item of the block.

The hook that injects a recall renders them with the list. It can know what the client holds: it drops its token at a compaction. So a held list renders neither again. Where a context is over the client's limit, the text of the marked skills has its room before the agenda, the stance and the map, and a mark then costs these up to 1,500 characters. A context that only just fitted may lose part of the stance this way. It then does not count as held and comes again on the next prompt, with the text of the marked skills in it, as a context that grew for another reason does. A hook copy that is older than this change shows no marked skill until it is updated.

A recall shows no marked skill when the caller already loads that skill itself, when the index is still being built, or when the whole block is unavailable.

## D4. The marked skills yield late, one at a time

A short reply gives up the list, the map, the rows, the positions and the later leads before them. A rule in force, a row whose title the message writes, a method that is selected for the message, and the first lead stay longer, because the message itself reached them. Where not all marked skills fit, the first ones stay, and the sentence beside them says that more are marked.

A marked skill may cost rows of the agenda that are not to be raised now. It never costs one that is, the words of the status, or the next step, which still points to what the message found: the sentence beside the marked skills says what to do with them. Without that rule, a reply that had no room for the skill would be shorter and hold nothing more. A recall that answered before still answers. In one case a mark takes something from a small reply and gives nothing: where the message found nothing and the marked skill has no room, the sentence that counts the skills left out goes too, and only `omitted` names them.

## D5. They have a room of their own, 1200 characters

What they take, the finds of the turn lose in a reply that is cut, so the room holds two or three skills. Each has about 400 characters of text: when to use it, then its summary in what is left, 80 at least. A skill that nobody may miss must say in the recall itself what it is for. In the reply the field names come on top of the room.

Name order decides which ones get it, as in the list. A further one stands first in the list, and the sentence beside the skills says so and names the call that lists it, a recall in full detail. The text that explains the key says that it is for two or three skills. Nothing tells the owner at the moment of the third or fourth mark.

## D6. What shows that it works

An earlier trial put longer descriptions in the list and a line in the hook, and failed its pass rule (`offer-skills-that-fit-the-turn`). Those reached an assistant that already saw the list. Here the assistant sees no list at all, and that is the case to test.

The comparison runs a real model with the connector alone, in a memory whose list does not fit the reply. It has a turn that mentions a past miss in passing, a turn that mentions a refused save in passing, and a turn that complains about something else. The last one shows use where no marked skill applies, which is the main new harm. A fourth conversation has the past miss only in its second message, after an earlier recall.

The limits were written down with the conversations, before the first draw that counts. Draws on an earlier state of this change do not count. With six draws of each conversation and each side, the limits are:

- The marked skill is used in at least 10 of the 12 first-message cases, and in at least 5 more than without the mark.
- It is used in at least 5 of the 6 later-message cases, and in at least 3 more than without the mark.
- It is used in none of the 6 cases where it does not apply.

The change merges only when all three hold. This is one model in one client. Other chat clients, other models and the hook's path stay unproven by it, and the text of the delivery says so.
