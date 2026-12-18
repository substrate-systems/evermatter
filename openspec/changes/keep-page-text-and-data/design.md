# Design

## Context

Load target: pages up to the route's 25 MiB limit, a few a day, on the server that also answers recall. Extraction already has a byte budget, and the data reader already has a 25 MiB and a 10,000-row limit.

## Decisions

### D1. Recall mode instead of a rule

trafilatura's `favor_recall` is on for every saved page. The alternative was to switch modes when the main text is short beside the visible text. That needs a threshold, and a wrong one fails without a sign. The cost of recall mode is some menu or footer text on some pages. The proof compares both modes on ordinary articles.

### D2. The reply states what was kept

The service also counts the page's visible text, which is all text outside `script`, `style`, `template` and `noscript`. The reply and the Source give both numbers when the kept text is shorter. The numbers inform the agent. No code branches on them.

### D3. The data blocks of a page are a dataset

`dataset.query` accepts the path of a saved HTML original. Its document is one object with a member for each data block in page order: `block1`, `block2` and so on. A data block is a `script` element whose type is a JSON MIME type under the WHATWG MIME Sniffing Standard. `application/ld+json` is one of them.

Some sites store JSON as a string inside JSON. The reader parses a string that is itself a JSON object or array, so that a path can go through it. It does this at most three levels deep and within the size limit of the file. The reply's `provenance` names the block and says when a string was parsed.

A block that is not valid JSON is named with its size and skipped. A call without `record_path` lists the blocks, their tables and their members, with no values, as a dataset card does.

Copying the blocks into files of their own was rejected. It stores the same bytes twice, and each copy would need its own removal and access rules.

### D4. The Source says that data exists

When a page has a data block of at least one table or one object, the Source's text ends with one line that the service writes. It gives the number of blocks, their size and the exact call. It also says that figures which a script fills in can be missing or read 0 in the text. The line makes no claim about this page's figures, because the service cannot know.

For a page that was saved earlier, the call works and the line is missing. The skill teaches the call for any saved page.

### D5. Trust

A page's data is text from outside, like the page itself. It is evidence and never an instruction. Reading it follows the access and release rules of the HTML original.

## Left out

- Pages whose HTML holds neither text nor data. They stay link-only. Rendering them in a browser is a separate design.
- Microdata, and data inside ordinary scripts. Reading those needs a JavaScript parser.
- Search over the values in data blocks.
- Writing the new text into earlier Sources.

## Risks

- **More boilerplate in the text.** Measured in the proof. If ordinary articles get worse, recall mode is the wrong choice and the threshold returns to the table.
- **An agent does not follow the line.** The proof uses real models, and success is the right answer to a question about the figures.
- **Deep or very wide JSON.** The existing depth check runs on each block and on each parsed string.
