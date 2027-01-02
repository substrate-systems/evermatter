# Design

## Two bounds in one cut

The cut already orders what it gives up, least wanted first. Each step now has one of two bounds:

- a step that takes something the turn can do without applies while the reply is longer than 6,000 characters;
- a step that takes something the turn needs applies only while the reply is longer than 20,000.

No second ranking and no model call. What decides that a thing is needed is the block it stands in, which the packet already declares. A caller that names a size has that one bound for both.

## No refusal

A cut that finds no answer within the size first drops the notices on earlier saves, but for a line on a save that stored something wrong, and then doubles the size until an answer fits, up to 20,000. A size too small for any answer is a request for a compact one, not for none.

## What changes beside the cut

- A connector call that names no size now compiles its packet at 20,000. The map, the slice and the leads are still chosen for 8,000, and at the other doors for 6,000 where no size is named, as before this change. The ceiling is there so that nothing chosen is cut. It is no target to fill.
- Above that size a lead comes in only when the turn names its page: two words of the title stand in one sentence of the turn. Likeness of meaning beside a shared word was considered as the sign and left out, because most leads found by meaning also share a word, so it would bring back the weak ones.
- The command and API doors have the same default and ceiling.
- The prompt hook's code and its bounds are unchanged. It names its own size, and nobody cuts its packet: it shows its rules whole and each list whole or not at all. So the larger bounds on rules, rows and values hold only in a packet that the connector cuts afterwards. The service decides this, not the hook, because installed hooks are older copies. A bound that the vault sets itself holds in both. What the hook does show can differ: a shortened line says that it goes on, and a list's line follows the turn.
- The agenda is a general list, so a compile at the ceiling does not size it. It takes its share of the size that the caller named, or of 6,000 where none was named, and of at most 8,000, as it does today. Both engines read that size.
- A list's line is chosen per turn, and a governed read decides every row of its list. So the service keeps the names in each file of a list, compares each file's stat with the kept one at every turn, and reads through the governed query only the files that hold a name from the turn. The query alone decides what is shown.
- Those names are every row's, so only a caller from whom nothing could be withheld gets the lookup. For any other caller the time of the lookup, and of the read it leads to, would tell that a name stands in a withheld row or link. Reading every list at every turn for such a caller would hide that too, but it costs seconds on large lists. Names kept per caller and policy would need each row decided again after every change of either. So such a caller's line shows the newest row when the turn names the list, and no row otherwise. A list that the store holds has its own index and stays as it is.
- A list that is one file is read whole, up to the most rows that a query returns and the most bytes that its answer holds. A named row beyond them is not shown.
- The bound on the positions block stays at 3,000. One page can hold dozens of positions, and a larger block gives all of them to a turn that needs one.

## Rejected

- **Growing every ordinary reply to 20,000.** It brings general lists and unrelated material with every reply.
- **Keeping the refusal with a better message.** The person still gets nothing.

## Open

Rows of a collection that the turn reached only by a weak route still take what the packet has left.
