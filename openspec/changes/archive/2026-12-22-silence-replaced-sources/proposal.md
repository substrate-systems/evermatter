## Why

A Source is append-only, so a person who asks to forget one thing in it gets a corrected copy: the assistant saves a replacement and a correction receipt names the page it replaces. Page reads, downloads and compilation follow that receipt. Nothing else does. Search, related pages, the graph, review lists and recall still name and quote the replaced page, so the thing that was to be forgotten keeps coming back. The specification even asks for it: a search result lists the replaced page and marks it.

A replaced conversation recap has a second fault. Its replacement is filed as an ordinary Source, so the conversation leaves the recent work, with the parts that nobody asked to forget.

## What Changes

- A Source with a correction receipt is named and quoted by no reply. Its current successor answers instead, on its own words. The replaced page, its original and the receipt keep every byte, and no stored format changes.
- Which page speaks is a question of its own, apart from who may read. A receipt adds no admission check, so an owner stays an unrestricted caller and keeps the result cache and every other answer.
- The names of the receipt files decide. A receipt whose content is damaged still silences its Source, and an unchanged vault costs one file-status read.
- A page that links to a replaced Source keeps its own text. The reply no longer shows the replaced page's title for that link.
- Text that only a replaced Source holds counts as not stored, so saving it again writes a new Source.
- The replacement of a conversation recap is filed as that conversation's recap, and the next recap of the conversation goes to it.
- **BREAKING**: search results no longer carry `corrected_by`, because the page that it marked is no longer a result.

Words that stand only in a replaced page are no longer found. A caller who may read a replaced Source but not its successor gets neither.

Two simpler shapes were tried and refused. A filter over the finished results drops the successor under a small limit. A recall exclusion changes which pages the index counts, so an existing vault answers only that its index is warming.

A replaced page is still reachable for someone who opens it on purpose: an exact unit reference, `follow_corrections=false`, a vault export, the folder overview, the file list, the generated index, the log and a status or preview that lists stored files. Removing content for good is `captured-source-erasure`.

A reader that has to remember to ask is a reader that forgets. So the shared page walk and the shared graph view ask by themselves, a reader that needs the replaced pages says so by name, and one test asks every read operation that the registry publishes.

## Capabilities

### Modified Capabilities

- `durable-source-capture`: a replaced Source is silent in every reply, a receipt changes nothing else, and a recap's replacement is a recap. The requirement that marked a replaced Source in search is removed.
