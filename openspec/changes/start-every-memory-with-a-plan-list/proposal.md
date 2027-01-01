# Start every memory with a plan list

## Why

A person says "I will send the slides by Friday". Evermatter should keep that as a plan. In a new memory no plan list exists, so the assistant must first ask for the list of lists, read an example, copy a long manifest and create the list, and only then add the item. An assistant can stop at each of these steps, and then the promise is a plain note or is not kept.

With a list in place, the same promise is one write, once the assistant knows the list. That assistants then keep more promises is expected and not shown yet (task 2.2).

## What Changes

- **A new memory is created with one plan list**, `Planning/Inbox`. This holds for a memory that a person sets up and for a new Cloud memory.
- **In that list, a plan that names nobody is the owner's.** So the agenda can list an agreed plan without a date, once the memory keeps its lists in the store. A memory of plain files has no agenda.
- **The tool that adds a plan item asks for the owner** when somebody else made the promise.
- **The shipped example of a plan list declares its two date fields.** The new list is made from that example.
- **A memory that exists today gets no list.** There the first plan creates one, as today. Setting up again over an existing memory adds none either.

## What stays the same

- Which statement becomes a plan, and at which saving level, does not change.
- A list that is made later from the example does not say whose its plans are. The assistant asks the person once, as today.
- The list is an ordinary one, and a person can rename or revise it. In a memory of plain files a person can also remove it, and it does not come back. A memory that keeps its collections in the store cannot delete a collection yet, whichever it is.

## Impact

- Spec: `planning` (one modified requirement, one added).
- Code: `init.py`, `planning.py` and the example in `structured_collections.py`.
- No store version changes, and no stored data is rewritten.
