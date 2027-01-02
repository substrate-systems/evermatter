# Design

## D1. What the pause depends on

The prompt hook already leaves a mark for the next Stop when a person can have typed the turn. The Stop hook now also keeps the time of the last such turn, beside its time stamp of the last check. Where a check is later than the person's last words, the pause is the longer one.

The mark is the one that the episode ask uses, with its known limits. A harness that types a message into the terminal as a person would is taken for a person, and that session keeps the ordinary pause.

## D2. Why 30 minutes, and not no check at all

No check at all in such turns would be the cheapest. But a session that works by itself also finds things that a later one needs, and no person's turn may follow for hours. So the check stays, and only its pace changes.

The pause was chosen with a replay on recorded sessions, which compared several lengths, a minimum number of tool calls, and no check. 30 minutes was the shortest pause with most of the gain. A longer one gained little more and delayed a save for longer, and a minimum number of tool calls changed little. The counts are kept with the maintainer and not here, because they describe a person's use.

The replay says when a check would come. It does not show that the assistant then saves the same thing. The conversation still holds it, unless it was compacted in between.

## D3. What stays

Below the most aggressive level a check still needs a landing or a file that was handed over. The check of written files keeps its own pace, because it names files that would otherwise stay unsaved. A pause that a person set through the environment holds for every turn.

## D4. What shows that it works

The test runs both hooks as a client does, with a person's turn, a notification and a client without the prompt hook. After the release, the same count over a week of transcripts shows whether the cost fell and whether saves were lost. The change is reverted when the checks bring about clearly fewer saves than before.
