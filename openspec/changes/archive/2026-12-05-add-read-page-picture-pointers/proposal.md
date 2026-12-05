## Why

A search hit on a note already points at the photos the note links. An agent that reads that note with `read_page` gets the text and none of those pointers, so it cannot tell which photos the note shows.

## What changes

- `read_page` of a note lists up to twelve picture pointers, in link order: label, media type, file and path, the same ones a search hit on that note carries. The assistant can open a photo from its file where the surface can show pictures.
- A read resolves up to two hundred links of the note. A search hit resolves twenty and lists three pointers, as before.
- The note must be released whole to the reader, under the purpose the read declared. A note released only in part, or with a source stripped, lists none.
- Each picture passes the reader's release check on its own. A picture that fails is left out.
- A read says when its list may be short: `pictures_truncated` when the budget cut it, `pictures_ambiguous` as the count of links that name several pages the reader may see, at least one a picture, and `pictures_unchecked` with its cause when links could not be checked. A short list is never taken for the whole one.
- A failed check never fails the read.
- The added work per read is bounded and was measured within the read route's latency budget on a generated vault.

## Capabilities

### Modified Capabilities

- `picture-findability`: a page read carries the pictures its note links, under the same release rules as a note hit, with a larger budget and a statement of what the list leaves out.

## Impact

- The `read_page` reply gains optional `pictures`, `pictures_truncated`, `pictures_ambiguous` and `pictures_unchecked` fields. Existing fields are unchanged.
- The next action of a read is unchanged. A surface that cannot show pictures sees each photo's label and file only.
- Reading a picture's page does not list the notes that link it. That reverse listing is deferred.
