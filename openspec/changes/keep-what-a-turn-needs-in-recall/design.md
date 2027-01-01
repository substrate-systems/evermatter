# Design

## Two bounds in one cut

The cut already orders what it gives up, least wanted first. Each step now has one of two bounds:

- a step that takes something the turn can do without applies while the reply is longer than 6,000 characters;
- a step that takes something the turn needs applies only while the reply is longer than 20,000.

No second ranking and no model call. What decides that a thing is needed is the block it stands in, which the packet already declares. A caller that names a size has that one bound for both.

## No refusal

A cut that finds no answer within the size first drops the notices on earlier saves, and then doubles the size until an answer fits, up to 20,000. A size too small for any answer is a request for a compact one, not for none.

## What changes beside the cut

- A connector call that names no size now compiles its packet at 20,000, so more is selected and the compile can take longer. The comparison of old and new measures it.
- The command and API doors have the same default and ceiling.
- The prompt hook names its own size and is unchanged.
- The agenda is a general list. A compile at the ceiling takes its share of 6,000 characters, in both engines, and a named size below the ceiling takes its share of at most 8,000. Without this a busy day would take more than three times the share of an ordinary recall.
- A caller that names a small size now gets the agenda share of the list bound, not of its own size, so its reply can hold more dated rows and fewer later leads.
- The bound on the positions block stays at 3,000. One page can hold dozens of positions, and a larger block gives all of them to a turn that needs one.

## Rejected

- **Growing every ordinary reply to 20,000.** It brings general lists and unrelated material with every reply.
- **Keeping the refusal with a better message.** The person still gets nothing.

## Open

Rows of a collection that the turn reached only by a weak route still take what the packet has left.
