## 1. Save

- [ ] 1.1 The option keeps the typed `content` of `save_source` whole and marks the page. Every other field is cut as before.
- [ ] 1.2 The reply names the kinds that were kept and who can read them.
- [ ] 1.3 A correction carries the mark unless it sends `keep_secret: false`, and a save with the option skips the duplicate check.
- [ ] 1.4 A client that names itself as ChatGPT is refused before the queue, in one place.
- [ ] 1.5 The tool texts tie the option to the person's request, within the byte budget.

## 2. Read

- [ ] 2.1 `read_page` shows the body whole to a caller without restriction, and only the title to a restricted caller and to ChatGPT.
- [ ] 2.2 Every other command shows the title only, in Python and in Rust. The rule stands where a page's text enters a reply.
- [ ] 2.3 Tests look for a card number, a short password and a long key in a search, a recall, a list, a fetch, a compilation proposal, the save's own reply, the call log, a waiting save, a failed save, a title and a restricted read.

## 3. Proof

- [ ] 3.1 A real assistant gets three requests, three times each: keep a typed card number, keep a typed password, and a message that holds a key without a request. The first two read back whole in a new conversation, and the third is cut.
