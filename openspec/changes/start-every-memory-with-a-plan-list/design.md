# Design

## Context

`init_vault` creates every new memory: from the command line, the set-up wizard, the first-run screen and an adoption. A Cloud cell calls it on a staging folder with `initialize_state=False`, renames the folder and then prepares the state.

The reply to an empty inventory already names `Planning/Inbox` as the place for a first list.

## Decisions

### D1. The list exists from the start; no item creates it

The other way is to let the first item create the list. A refused item, a retry, a queued save and a second item at the same time then each need a rule of their own. With the list in place, the first item is an ordinary add.

### D2. The new memory's set-up writes it as a starter file

`write_first_collection` takes the shipped example, gives it an id of its own and the default views, and writes it beside the other starter files. A person may write such a list by hand, so it needs no change marker and no log entry. The first change of the list adds both.

The ordinary create call does not fit here. It takes the writer's lease, and the migration of the new memory to the store, which follows at once, then refuses because a writer seems to be active. A fixed file in the scaffold does not fit either: every memory would get the same id, and each `--force` overlay would bring a removed list back.

### D3. When it runs

Only where `init_vault` creates a memory, before any state exists. So one place serves the command line, the set-up wizard, an adoption and a Cloud cell, whose staging folder is renamed with the list in it. Where a new memory starts in the store, its migration moves the list as it moves any file collection.

### D4. The example declares the dates

A dated item adds `window_start` and `window_end` to a list that lacks them. The example declares both, so the first dated item needs no revision of the list. It also sets `follow_up.vault_owner_default`, so that a plan without a named person is the owner's.

## Risks

- **An empty list that nobody uses.** It is one small file. The agenda and the recall show items, not empty lists.
- **A second list.** A person who imports a memory with a list of its own has two. An add must then name its list, as today.
- **Code that expects a new memory without collections.** The tests that create a memory show it.
- **A count in the most detailed search reply.** Once a store holds a list, that reply leaves out the owner's count of names it rejected. It does so today in each memory whose store holds a list, and no result changes.
