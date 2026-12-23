# Propose facts from imported chats

## Why

An import of a chat export files each conversation as its own Source. The chats become searchable, but nothing tells the assistant who the person is. The person has to state again what they already said in hundreds of chats.

The assistant cannot do this well today. No served route lists imported chats by their own date, no call marks a batch of them as read, and nothing remembers a line that the person dropped.

## What Changes

- **A queue of unread imported chats.** `list_review_items(queue="imported_chats")` lists them newest first, by the date of the chat. A row holds the title, date, page and length, and no text of the chat.
- **One call marks a batch.** `decide_review_item` with `dismiss` takes a list of these items. The reason says whether the chats were read, left out by the person, or had a line dropped.
- **An offer after an import.** When filing ends and the import held chats, the reply points to the queue. The assistant offers once to read the newest chats.
- **Proposed lines wait in the conversation.** The assistant shows at most 10 numbered lines, each with its chat and date. The person keeps or drops each one. Nothing is saved before that answer.
- **Kept lines use the existing profile writes.** The assistant reads the existing lines first and proposes a change where one already covers the subject.
- **Imported chats leave the `unprocessed_source` backlog.** They wait in their own quiet family.

## Capabilities

### New Capabilities

- `imported-chat-reading`: list unread imported chats, propose lines about the person from them, and remember what was read, left out and dropped.

### Modified Capabilities

- `attention-queue`: an imported chat is not an `unprocessed_source` finding.

## Impact

- **Code:** `vocabulary/packs/core/source-kinds.yaml` and its reader, `audit.py`, `attention.py`, `commands.py`, `public_tools.py`, `review_ids.py`, `review_state.py`, `import_filing.py`.
- **Skill text:** a new `references/imported-chats.md`, with pointers from `importing.md`, `profiles.md`, `tools.md` and the ingest workflow. The plugin copies are regenerated.
- **Tool schema:** one new value in the `queue` list of `list_review_items`. No new tool and no new field.
- **Depends on:** the change that shows existing profile lines in a preview.
- **Release:** the pull request stays open until the owner has judged the trial in task 6.
