# Proposal

## Why

A recall reply has a fixed size. When it is too long, it is cut, and the person's standing wishes share the room that is left with the leads, the notices on earlier saves and the saving policy. In this change, a **wish** is a line in the first half of the stance's own bound: the lines that the order of the cut keeps longest.

- **Old failures take the room of wishes.** Saves that failed days ago in another conversation put `unsettled_writes` and `save_notice` into every recall. Both say the same thing in different words. They have no shorter form, because nothing in them has a name left to give up.
- **The other notices give way to a find, not to a wish.** They have shorter forms, but a recall takes one only for a lead or a rule.
- **One instruction stands once for each unconfirmed save.** The text on how to settle such a save is long, and it is the same for each save of one target.
- **The sentence on ideas said in passing can take a wish or a whole reply.** `keep-an-idea-said-in-passing` puts the key `durable` into the shortest form of the saving policy, which no cut may take.

## What Changes

- **Old failures alone take one sentence in a cut recall.** It gives the number, the seven days, the request to mention them only beside a save or if asked, and the call that lists them. It stands in `save_notice`, whose count is the one that keeps to seven days, and `unsettled_writes` keeps its numbers alone. A reply without that notice has the sentence in `unsettled_writes`.
- **In every other state, today's words stay.** That covers a new failure, an unconfirmed save of any age, a landed save inside its window whose follow-up failed, and a read that did not end. The shorter forms that exist today now step in for a wish or another owed line too, not only for a find.
- **The settle step stands once** before all unconfirmed saves that share it, with a lead-in that it is for each of them. Its words stay.
- **The key `durable` gets a place in the order of the cut.** It gives way to a wish, a rule in force and the first two leads. It never makes a reply a refusal.
- **A row found by its name outlives the wishes.** `find-rows-by-their-name` keeps its collection and the call; this change keeps the rows too.

What this costs, on a full day at the default size:

- The third lead, the stance lines after the first half and the owed profile entries go before the key does, so each is missing more often than without the key. When an owed line is missing for that reason, the dates of the day's items can go to bring it back.
- A new failure or an unconfirmed save loses its title, and an unconfirmed one its settle step, more often in a cut recall, because both give way to a wish or another owed line, as they did to a find before. The count and the way to the review stay, and the reply to the next save names it.
- Beside old failures some replies still lack a wish: on a day full of plans, and with a stance of full length on any day. `limits` counts the missing line where the status is not in its shortest form. Later work.
- Where the turn says a row's name, up to five rows from each of three collections can take the room of a wish.

Nothing changes in what clears a save, in the naming window, in the reply to a save, in a recall in full detail or in the review of saves. No setting is added.

## Impact

- Specs: `busy-write-intake` (the notices of a recall) and `context-activation` (the saving policy and the order of the cut).
- Code: `write_intake_recall.py`, `write_intake_notice.py`, the last step of a recall in `command_surface.py`, `recall_fit.py`, and the comparison of two read processes (`read_door_shadow.py`). The native read engine builds neither text.
- Who reads the fields: agents, and the comparison of two processes. No hook and no shipped skill reads `save_notice` or `unsettled_writes`.
- `settle-saves-in-the-sending-conversation` holds "Save notices give way to a recall's answer" and four requirements on what the block says after the window. `unify-durable-write-receipts` holds "Other owner logins see only a count of failed saves", and `land-every-valid-save` holds "A failure stops being announced a week after it failed" and "Every owner reply carries a save notice". This change MODIFIES the eight, and each block restates the text of its change.
- `keep-owed-lines-longer-than-later-leads` and `keep-an-idea-said-in-passing` hold the six requirements of `context-activation` that this change MODIFIES. This change is built on both.
- `find-rows-by-their-name` lets a cut reply keep the collection of a row found by its name, and the call that reads it, before the first lead. Three of the six name that row as an exception, so this change lands after that one.
- Archive order: this change archives after these six, because a requirement must be in the canonical spec before it can be modified. Its copies are refreshed before that (task 6.3).
- The release check of `keep-an-idea-said-in-passing` tests a placement of its sentence. This change moves the sentence, so that check runs on a build that holds both.
