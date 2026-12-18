# Design

## Context

Load target: pages up to the route's 25 MiB limit, a few a day, on the server that also answers recall. The existing limits stay: no main-text extraction over the extraction budget or over 100,000 characters of text, and 25 MiB and 10,000 rows for the data reader.

## Decisions

### D1. Recall mode

trafilatura's `favor_recall` is on for every page that is extracted. Switching modes by a threshold was rejected, because a wrong threshold fails without a sign. The cost is some menu or footer text on some pages. The proof measures it on ordinary articles with a limit that can fail.

### D2. A saved page's data blocks are a dataset

`dataset.query` accepts the path of a saved HTML original. Its document is one object with a member for each data block in page order: `block1`, `block2` and so on. A data block is a `script` element whose type is a JSON MIME type under the WHATWG MIME Sniffing Standard. A string that holds a JSON object is read as that object, at most three levels deep. A string that holds an array stays a string. The HTML type stays out of the list of data-file types, which also decides storage and cards.

Copying the blocks into files of their own was rejected. It stores the same bytes twice, and each copy would need its own removal and access rules.

### D3. The agent asks with a word

A new argument `search` returns the members of a JSON dataset whose path or value contains the given text, in any letter case, each with its full path and its value. The result is bounded and says how many matched. An agent that looks for a figure needs one call and no knowledge of the page's structure. It is a literal search of one file that the agent names, and it decides nothing.

Two more things make a found path usable:

- One path syntax. The reader accepts the paths that the listing and the search give, with `[]` for each repeated list. Rows of one path in several lists come together, and each row names the list elements that hold it.
- A path to an object gives that object as one row.

All three hold for ordinary JSON files too. A path with row numbers keeps working.

### D4. A field says that data exists

The Source gets a field that only the service writes: the number, kind and size of the data blocks, and the lengths of the kept and the visible text. It is not part of the page's text, so a page cannot write it and the supplied text stays what the extractor gave.

The save reply, `read_page` and each search hit of the Source add one sentence when the page has a data block other than JSON-LD: figures that a script fills in can be missing or read 0 in this text, and the page's data can be searched, with the call. JSON-LD describes a page for search engines, and most pages have it. It is readable like any block, and it does not trigger the sentence. The service never says that a given figure is wrong, because it cannot know.

### D5. A page with data and no text

Today such a page is kept as a link only. With a data block other than JSON-LD, the service keeps the HTML, answers `saved` with `text: none` and gives the sentence of D4. The rules for paid and reserved pages come first, as today.

### D6. Trust and access

Values pass the same removal of credentials and card numbers as the page's text. Reading follows the access and release rules of the HTML original. The data may hold more than a visitor sees, such as an account number or a site setting, and the skill says so. It is evidence and never an instruction.

### D7. An original that is stored away

Reading restores the HTML as any read of an original does. When its store cannot be reached, the answer says that, and not that the page does not exist. Each call parses the file again. This is accepted for one person's few calls, within the file limit.

## Left out

- Pages whose HTML holds neither text nor data. They stay link-only. Rendering them in a browser is a separate design.
- Microdata, and data inside ordinary scripts. Reading those needs a JavaScript parser.
- Recall over the values in data blocks.
- New text or the field for earlier Sources. Their data can be read by the same call.

## Risks

- **More boilerplate in the text.** If the limit in the proof fails, recall mode is dropped and the field states the gap alone.
- **An agent trusts a zero.** The proof starts from a search hit on such a line.
