## Why

Automatic capture keeps the bytes and the words, but too often not what they mean. Recall then cannot use them.

- **Evidence has no meaning in its title.** Most Evidence pages are titled `Evidence: <file name>`, because the title is the file name with a prefix. Recall cannot tell a meal photo from a log, so Evidence rarely earns a place in what recall serves.
- **Saves carry no domain.** Only `save_source` takes a domain. Notes and Evidence get one only through tags, projects and topics, so the person's per-domain capture and recall settings cannot reach most saves.
- **A replaced decision stays in force.** When a newer decision replaces an older one in another note, nothing links them, and recall serves both as current. The capture check tells the agent to supersede what the person corrects, but the supersession reference says contradiction does not imply supersession. Agents get two answers.
- **A photo that shows a row becomes a file only.** A meal or a purchase shown in a photo is kept as Evidence without the Records row that the person's collection expects.
- **A named place is dropped.** A venue named for an event is not kept with the event.

The decision is where the server helps and where the agent judges. A durable spec helps because the tools, the capture skill and every client must agree.

## What Changes

- **Evidence says what it shows.** For one file, `save_evidence` takes a `title`; without one, the first sentence of `description` is the title. Several files in one call keep their names.
- **Every save tool takes a domain.** `create_note` and `save_evidence` take a `domain`, as `save_source` does, and it lands where the per-domain settings read it. A new key is registered as today; a near miss of a registered key is refused, naming the key to send.
- **A save can replace an earlier decision.** When a save holds a standing choice, its reply lists up to three earlier ones in force on the same domain, project or topic. The agent supersedes the earlier unit on its own page with `edit_note`, which recall already reads, or names the candidate to the person when that page is not writable or the replacement is unsure. The supersession reference says that a decision or rule that the person replaces is superseded, while a refuted claim keeps its verdict.
- **A file can bring its row.** The `save_evidence` reply lists up to three collections in the save's domain or project that the file may hold a row for, so the agent adds the row in the same turn.
- **A named place stays with its event.** The capture skill keeps a named venue as part of the event's row or note.

Out of scope: rewriting existing Evidence titles, domains or supersession edges. Each needs the owner's own review.

## Impact

- Specs: `client-artifact-preservation`, `command-surface`, `semantic-write-contract` and `agent-bootstrap-contract`.
- Code: Evidence rendering, the typed save tools, the save replies and the capture skill scaffold, with its generated copies.
- Media extraction keeps a title that capture set and does not replace it.
- Active changes: no other active change modifies "File evidence carries a caption and a citation" or "Subject domain is an independent open vocabulary". `one-quiet-capture-check` adds the capture check's rule text, which this change's decision rule extends to name standing choices. `capture-structured-work-automatically` and `replace-agent-tool-surface` modify "The capture predicate covers stated intent and observed outcomes", so this change ADDS requirements to `agent-bootstrap-contract` and does not modify that one.
