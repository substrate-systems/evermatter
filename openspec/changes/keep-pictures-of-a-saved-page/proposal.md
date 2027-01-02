# Proposal

## Why

A saved web page keeps its HTML file and its main text. Its pictures are not kept, and neither the text nor the reply says that there were any. A chart or a diagram that the page is about is then missing, and nobody is told. Nobody can keep it either: a save of the picture's own address keeps only the link, because no rule names an image file.

## What Changes

- The text of a saved page ends with a section that names its pictures: the caption or the alternative text of each, and its address. This costs no further request to the site. Pictures without words are named by their address alone.
- The first line of the text says that the section is there, because a long page is read in parts.
- The section says what was found and claims no completeness. An agent never concludes from it that a page has no pictures.
- `save_source(title, url)` with the address of a picture fetches the file and keeps it as a Source, as it does for a PDF. It works on Cloud as on a personal server.
- The shipped media skill says when to save a picture of a page.

So the person or the agent sees what a page showed and keeps the one picture that matters with one more call. A picture that nobody saves is still lost when the site takes it down.

## What stays the same

- A page save fetches one page, and a picture save fetches one picture.
- A picture's address passes the same checks as any other link, with the rules for the host that serves it.
- Pages behind a paywall keep only their link, and get no section.

## Capabilities

### Modified Capabilities

- `link-acquisition`: the section on a page's pictures, and image files among the files that a link save keeps.

## Impact

- Code: `acquisition_policy.py`, `link_acquisition.py` and a new module that reads the pictures of a page from its HTML.
- Vocabulary: one row in `link-providers.yaml`.
- Cloud: the broker that fetches for the cells ships before them.
- Shipped texts: the media skill, the tool text, the generated plugins and a user note.
