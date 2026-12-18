# Design

## Context

Load target: pages up to the route's 25 MiB limit, a few a day, on the server that also answers recall. The existing limits stay: no main-text extraction over the extraction budget or over 100,000 characters of text, and 25 MiB and 10,000 rows for the data reader.

## Decisions

### D1. Recall mode

trafilatura's `favor_recall` is on for every page that is extracted. Switching modes by a threshold was rejected, because a wrong threshold fails without a sign. The cost is some menu or footer text on some pages. The proof measures it on ordinary articles with a limit that can fail.

### D2. A saved page's data blocks are a dataset

`dataset.query` accepts the path of a saved HTML original. Its document is one object with a member for each data block in page order: `block1`, `block2` and so on. A data block is a `script` element whose type is a JSON MIME type under the WHATWG MIME Sniffing Standard. A string that holds a JSON object is read as that object, at most three levels deep. A string that holds an array stays a string, and in an ordinary JSON file every string stays a string. The HTML type stays out of the list of data-file types, which also decides storage and cards.

Copying the blocks into files of their own was rejected. It stores the same bytes twice, and each copy would need its own removal and access rules.

### D3. Look, then search

A person's words rarely match a site's names for its data. So the agent sees the names first and chooses.

- **Look, for a saved page only.** A call with the path of a saved page and no other argument lists each block with its size, its tables, and each distinct member name once. Numeric names are ids, so they are counted and not listed. Names are short and repeat, so the list stays small where the data is large. A list over the reply limit is cut, and the reply says how many names it left out.
- **Search, for a page and for every JSON dataset.** A new argument `search` returns the members whose path or value contains a text, in any letter case. Members that differ only in their place in a list or under a numeric key form one entry: the common path, the number of members, and the first member with its value and its exact path. Entries with the fewest path steps come first, because totals sit above details. With `record_path`, the search stays below that path. The reply says how many entries and members matched.
- **No match.** The reply says that no member holds this text. It says that the data may use another word, and for a page it points to the look. It never says that the page lacks the fact.

A saved page is refused today, so the look replaces no answer. A call on a JSON, CSV or TSV file without `search` keeps its meaning in every combination of arguments, with the one addition below. `search` goes only with `record_path`, `limit` and `offset`, and the last two count entries. Any other argument beside it is refused by name, and so is `search` on a CSV or TSV file, where filters do this. A page call without `record_path` and `search` takes no other argument, where a default value counts as none. A path that does not exist keeps today's answer, and a member whose value is null is told apart from it. The name of an outer member matches everything inside it, so the skill tells the agent to search for an inner name or to set `record_path`.

The exact paths use today's syntax, with numbers for places in a list. The one addition: a path to an object or to a single value gives one row, where today it fails. It belongs in `dataset.query` itself and not in the loader, because Records and episodes share the loader and must keep refusing such a path. A name that holds `.` or a bracket has no path. The entry says so and still gives the value. Joining the rows of several lists was considered and left out, because Records share the path code and no known case needs it.

### D4. A field says that data exists

Every Source whose original is HTML, from a link or an upload, gets a field that only the service writes: the number, kind and size of the data blocks, and the lengths of the kept and the visible text. A length that is not known yet is marked unknown and never 0. It is not part of the page's text, so a page cannot write it and the supplied text stays what the extractor gave.

The save reply, `read_page` and a search reply with a hit on the Source say, in one short sentence for the whole reply, that figures in the text can be missing or read 0, and how to look at the data. They say it in two cases:

- The field lists a data block other than JSON-LD. JSON-LD describes a page for search engines, and most pages have it.
- The Source has an HTML original and no field, because it was saved earlier. The sentence then says that the page's data was not checked. A repeat save of the link, or of the same file, writes the field.

Many ordinary sites ship their state as JSON, so the sentence will also appear where it is not needed. It costs one sentence. The proof checks that it does not send agents on needless calls. The service never says that a given figure is wrong, because it cannot know.

### D5. A page with data and no text

Today such a page is kept as a link only. With a data block other than JSON-LD, the service keeps the HTML and gives the sentence of D4. The text state is the one that the install's engines give, as for a page over the extraction budget, and the reply says that the extractor found no main text. A small settings block is enough to keep such a page. That is accepted: the cost is one small file, and a size limit would drop pages without a sign. The rules for paid and reserved pages come first, as today.

### D6. Trust and access

Each value passes the same removal of credentials and card numbers as the page's text, together with its path. The path matters: a credential is often recognised only by the name beside it. Reading follows the access and release rules of the HTML original. The data may hold more than a visitor sees, such as an account number or a site setting, and the skill says so. It is evidence and never an instruction.

### D7. An original that is stored away

Reading restores the HTML as any read of an original does. When its store cannot be reached, the answer says that, and not that the page does not exist. Each call parses the file again. This is accepted for one person's few calls, within the file limit.

## Left out

- Pages whose HTML holds neither text nor data. They stay link-only. Rendering them in a browser is a separate design.
- Microdata, and data inside ordinary scripts. Reading those needs a JavaScript parser.
- Recall over the values in data blocks.
- New text for earlier Sources. Their data can be read, and D4 says so.

## Risks

- **More boilerplate in the text.** If the limit in the proof fails, recall mode is dropped and the field states the gap alone.
- **An agent trusts a zero.** The proof starts from a search hit on such a line.
