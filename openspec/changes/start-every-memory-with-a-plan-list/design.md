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

A dated item adds `window_start` and `window_end` to a list that lacks them. The example declares both, so the first dated item needs no revision of the list.

### D5. Only the first list says that its plans are the owner's

`write_first_collection` sets `follow_up.vault_owner_default` and `vault_owner: [me]`. This is an exception to the rule of the plan reference that an assistant never decides these keys for the person. It holds for this list alone: it stands in the person's own memory before anybody else could share it, and asking a new person whose plans an empty list holds has no good answer. Another name in `owner` says that the plan is somebody else's: the agenda counts it and does not ask whose it is. The example leaves the key out: somebody may copy it for a plan that several people share, and there the assistant must ask.

## Risks

- **An empty list that nobody uses.** It is one small file. Once the store holds the list, the agenda names it among its plans, with no items. The recall map and a search name it too, which also tells the assistant where a plan goes.
- **Somebody else's promise counts as the owner's.** An assistant that saves what another person promised and names no `owner` puts it among the owner's agreed plans, and nothing asks whose it is. The tool that adds a plan item, also in the list for OpenAI's apps, now asks for the name of whoever promised it, when that is somebody else. Nothing checks it. The person sees it in the agenda and can correct it.
- **A second list.** A person who creates another list has two. An add names its list in each case, as today.
- **A later move to the store.** A new memory of plain files now holds a collection. So a dry run of that move says `blocked` where no writer coordinator is configured, as it does today for each memory with a list.
- **Code that expects a new memory without collections.** The tests that create a memory show it.
- **A count in the most detailed search reply.** Once a store holds a list, that reply leaves out the owner's count of names it rejected. It does so today in each memory whose store holds a list, and no result changes.
