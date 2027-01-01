# Design

## D1 The statement is the confirmation

The envelope asks for confirmation in the conversation so that no history is replaced on the agent's own judgment. When the person states the correction, there is no judgment of the agent left to confirm. The old text also stays: a replaced line remains readable and linked to the new one, so a mistake is undone by one more correction.

Alternative: move the replacement of one claim to `proactive_capture`. Rejected. An agent that finds a contradiction in a source would then replace the person's line on its own reading.

Alternative: leave the contract and remove "at once" from the capture check. Rejected. The person has just said what holds, and a question repeats it back to them.

## D2 What the statement has to hold

Both parts: that the saved claim no longer holds, and what holds now. "That is out of date" alone names no new claim: the agent saves that the line no longer holds, as an assessment, and replaces nothing. A statement that fits two saved lines gets a question.

A doubt is no statement. "I am not sure that is still right" is saved as a doubt.

## D3 Whole pages

A decision or rule that the person replaces can be a page of its own. The same rule holds, and `supersede_note` does it. Saying that two pages are equal is not a correction, so a merge keeps its question.

## D4 Limits

The server does not check any of this today, and the served contract already says so. The change is a text, so it makes the right behaviour likely and cannot guarantee it.
