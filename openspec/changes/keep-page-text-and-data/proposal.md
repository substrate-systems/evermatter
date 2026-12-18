# Proposal

## Why

A person saves a link to a page that shows their own figures for a year. The service fetches the page and keeps its HTML. The Source's text then holds only the page's questions and answers, and the reply says that the text is ready. The figures are in the saved file, and nobody is told.

Two things go wrong:

1. The main-text extractor is set for articles. On a page of many short sections it keeps one section and drops the others.
2. The page carries its figures as JSON in a `script` element. A script counts them up from zero for the visitor, so the HTML text itself says "0". The agent can neither see that data nor learn that it exists.

## What Changes

- The extractor runs in its own recall mode, which keeps the sections that it drops today.
- `dataset.query` reads the JSON data blocks of a saved HTML page, also of pages that were saved earlier. One call lists the names in the page's data. A new `search` argument finds a figure by one of them, and works for every JSON dataset.
- A field on the Source says what data the page carries. The save reply, the page and a search reply that finds it say that figures in the text can be missing or read 0, and how to look at the data. For a page saved earlier they say that its data was not checked.
- A page that holds data and no text is kept, and no longer saved as a link only.

## What stays the same

- The HTML stays the original. Rules for robots.txt, paid pages, reservations and limits do not change.
- No page is fetched twice and no script runs.
- Earlier Sources keep their text.

## Reuse

trafilatura has the recall mode. `dataset.query` has the paths, filters, limits and access checks. The HTML Standard defines a data block, so no new format is invented. The custom part is the step from an HTML file to its data blocks, the search over one file's members, and the field.

## Capabilities

### New Capabilities

- `saved-page-content`: what a saved page's text holds, how its data is read, and what the reply says is missing.

### Modified Capabilities

- `link-acquisition`: a page without main text that holds data keeps its HTML, and the supplied text comes from recall mode.

## Impact

- Code: `acquisition_policy.py`, `link_acquisition.py`, `query_data.py`, `query_compat.py`, `source_inspection.py`, the Source fields, the upload path (`preserve.py`), the search reply, the shipped skill and its generated files.
- No stored-data migration and no new dependency.
- Order: after `acquire-sources-from-links` is archived, whose requirements it modifies, and after `ingest-media-links`, which changes the same files.
