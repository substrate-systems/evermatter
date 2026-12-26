# Proposal

## Why

A recall reply has a fixed size. When it is too long, it is cut, and the person's standing wishes and the leads share the room that is left. Two texts take part of that room.

- **The notices on earlier saves.** A person whose saves failed gets `unsettled_writes` and `save_notice` in every recall. Both say the same thing in different words, and both are placed before the cut. The notices give way to a lead or a rule only. Standing wishes are neither, so a person with one failed save can lose wishes, also when the save failed days ago in another conversation. With nothing left to name, today's two texts still keep nearly their whole length.
- **The sentence on ideas said in passing.** The change `keep-an-idea-said-in-passing` puts the key `durable` into every form of the saving policy. The shortest form is a part of the status, which no cut may take. So the sentence can cost a wish, and at a small size it can turn an answer into a refusal.

## What Changes

- **A cut recall speaks of earlier saves in one short field.** It holds the failed saves and the unconfirmed saves as two counts, the call that lists them, and the words to look there before an unconfirmed save is called saved or is sent again. There is no second field, and `user_summary` says nothing of saves.
- **The newest save of the last minutes keeps its name.** A save that failed inside its naming window is named with the reason and the reference, and a kept one with the call that sends it again. When several failed inside the window, the newest is named and the others are counted.
- **The forms between the whole notices and the short one go.** Today four forms follow each other. A recall that is not cut keeps the whole one, and every cut one has the short one.
- **"Not checked" stays visible.** It is one short sentence, and never a count of zero.
- **The key `durable` gets a place in the order of the cut.** It gives way only to the first half of the standing lines, to a rule in force and to the first two leads. The third lead, the other standing lines, a profile and the dates of the day's items give way to it. It goes only when the saving policy already has its shortest form, and it never makes a reply a refusal.

Nothing changes in what clears a save, in the naming window, in the reply to a save, in a recall in full detail or in the review of saves. No setting is added.

## Impact

- Specs: `busy-write-intake` (the notices of a recall) and `context-activation` (the status of a cut reply, the saving policy and the order of the cut).
- Code: `write_intake_recall.py`, `write_intake_notice.py`, `write_intake.py`, the last step of a recall in `command_surface.py`, `recall_fit.py`, and the comparison of two read processes (`read_door_shadow.py`). The native read engine builds neither text.
- Who reads the fields: agents, and the comparison of two processes. No hook and no shipped skill reads `save_notice` or `unsettled_writes`.
- Active change `settle-saves-in-the-sending-conversation`: it adds "Save notices give way to a recall's answer", which this change MODIFIES. This block restates its text. Its scenario on three kept saves goes with the form that it describes.
- Active change `keep-owed-lines-longer-than-later-leads`: it adds or MODIFIES five requirements that this change MODIFIES. This change is built on it, and the blocks restate its text.
- Active change `keep-an-idea-said-in-passing`: it adds "The saving policy says where durable material is found" and MODIFIES "Every reply says what may be saved unasked". Both blocks here restate its text, the second one together with the text of `keep-owed-lines-longer-than-later-leads`.
- Archive order: a requirement that one of the three adds must be in the canonical spec before this change can modify it, so this change archives after them. Its copies are refreshed before that (task 6.3).
- The release check of `keep-an-idea-said-in-passing` tests a placement of its sentence. This change moves the sentence, so that check runs on a build that holds both changes.
