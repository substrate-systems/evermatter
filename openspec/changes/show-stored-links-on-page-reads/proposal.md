## Why

A person can link a line of a page to other pages and files. In store mode the store keeps such a link as a row beside the page, not in the page's text. An exact read of the one line shows the link. A read of the page does not, and a read of the linked file does not say that a line uses it. An agent can then tell the person that the link was lost, or that nothing uses the file.

The links are in the store already. The readers of a page do not look for them.

## What Changes

- Show the stored links of a page on each read that serves the page's text, in one new field, `stored_links`. The field lists the links that start at the page's lines and the links that end on the page.
- Show the lines that link a page or a file on the inbound read, in the same field. The links that pages write in their text stay apart.
- Lead each of these replies with a sentence that names the stored links, so that no reply opens as if nothing used the page.
- Say so in one sentence when the store cannot tell which links a page has.
- Count a stored link as a link when Evermatter suggests pages to link.
- Return stored links in the graph around a page, as links that the text holds are returned. Keep them there for a caller from whom another page is withheld.
- Show a stored link only while both of its ends stand, and only to a caller that may see both.
- Count a link to a file that a correction replaced for the version that answers now, and name the version that the line links.
- Name the lines that link a page or a file in the reply that deletes it. Today that reply can say 0.
- Keep the read engine from answering for a linked page until it builds the field itself.
- State what a one-line observation with several kinds of link does in store mode. The specification says that it refuses; the store keeps the links.
- Find a page whose title ends in `.md` when a link names it by that title. This repairs a promise that the specification makes already.

Links that people saved before this change show too, because the readers take them from the store when the page is read. The change adds no table and no store version, and it derives nothing again.

The text and the hash of a page stay as they are, and so do the lists and counts of written links. `design.md` names what else this change leaves alone, under "Goals and non-goals".

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `get-payload-shape`: owns the field on a page read, the sentence for an unchecked page and the duty of every route. It also owns the rule for both ends and for an earlier version.
- `epistemic-graph`: owns stored links on the inbound read, in the reply to a delete, in the graph and in link suggestions.
- `semantic-write-contract`: says in which mode an observation refuses links that are not source citations, and what the store does with them.

## Impact

- **Code:** the store's relationship reads, the page read, the inbound read, the delete reply, link suggestions, the graph view, link name resolution, and the read engine.
- **Replies:** a page read, a graph reply and the reply to a delete keep their bytes in file mode. Two things change in both modes: a link that names a page by a title that ends in `.md` now finds it, in a save too, and the inbound read makes one choice among the visible pages of the same name. A read of a page without stored links keeps its bytes, as long as the store can answer.
- **Callers with limited access:** they hear that recent saves wait only when a page that they may see is among them. Before, a withheld page alone could cause that sentence in search, recall, the map, the brief, the graph and the settings.
- **Order:** the engine's refusals and the Python part ship in one release (see `design.md`, "D8").
- **Later work outside this change:** the owner of the read engine ports the field.
