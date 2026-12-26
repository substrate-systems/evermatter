## Decisions

**One item for each refused write.** A write is finished or discarded alone, so an item for the whole collection would stay open while its members change. The queue's own cap bounds what one call shows, and it reports how many more there are.

**A category of its own.** `collection_view_corrections` holds an owner's edit of a view. A refused write is usually an agent's, and it is resolved by a corrected write, not by a choice between two versions.

**The item names the field at fault, never a value.** The saved copy holds the values, and its own release decision covers a read of it.

**Unknown is not zero.** A store, manifest, folder or saved copy that cannot be read leaves the category's coverage unknown. Items that were read are still shown.

**No automatic repair.** The correct value is a fact that only the user or a source can supply. The item says to ask instead of guessing.

**One item for all Sources without a kind.** One import can leave thousands, and an item for each would bury every other finding. The weekly number is what shows new debt.
