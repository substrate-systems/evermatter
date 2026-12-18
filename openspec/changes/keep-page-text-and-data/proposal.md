# Proposal

## Why

A person saves a link to a page that shows their own figures for a year. The service fetches the page and keeps its HTML. The Source's text then holds only the page's questions and answers, and the reply says that the text is ready. The figures are in the saved file, and nobody is told.

Two things go wrong:

1. The main-text extractor is set for articles. On a page of many short sections it keeps one section and drops the others.
2. The page carries its figures as JSON in a `script` element. A script counts them up from zero for the visitor, so the HTML text itself says "0". The agent can neither see that data nor learn that it exists.

## What Changes

- The extractor runs in its own recall mode, which keeps the sections that it drops today.
- `dataset.query` reads the JSON data blocks of a saved HTML page, as it reads a JSON file today. It also works for pages that were saved earlier.
- The save reply and the Source say how much of the page's visible text was kept, and whether the page carries data that its text does not show, with the call that reads it.

## What stays the same

- The HTML stays the original. Rules for robots.txt, paid pages, reservations and limits do not change.
- No page is fetched twice and no script runs.
- Earlier Sources keep their text.

## Reuse

trafilatura has the recall mode. `dataset.query` has the paths, filters, limits and access checks. The HTML Standard defines a data block, so no new format is invented. The custom part is the step from an HTML file to its data blocks, and one sentence in two places.

## Capabilities

### New Capabilities

- `saved-page-content`: what a saved page's text holds, how its data is read, and what the reply says is missing.

## Impact

- Code: `acquisition_policy.py`, `link_acquisition.py`, `query_data.py`, `source_inspection.py`, the shipped skill and its generated files.
- No stored-data migration and no new dependency.
- Order: after `ingest-media-links`, which changes the same files.
