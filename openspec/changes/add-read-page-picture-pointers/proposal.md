## Why

A search hit on a note already points at the photos the note links. An agent that reads that note with `read_page` gets the text and none of those pointers, so it cannot see or open the photos the note shows.

## What changes

- `read_page` of a note lists up to three picture pointers: label, media type, file and path, the same ones a search hit on that note carries.
- The note must be released whole to the reader, under the purpose the read declared. A note released only in part lists none.
- Each picture passes the reader's release check on its own. A picture that fails is left out.
- A read says when the budget cut the list, and when the pictures could not be checked, so a short list is never taken for the whole one.

## Capabilities

### Modified Capabilities

- `picture-findability`: a page read carries the pictures its note links, under the same release and budget rules as a note hit.

## Impact

- The `read_page` reply gains optional `pictures`, `pictures_truncated` and `pictures_unchecked` fields. Existing fields are unchanged.
- The next action of a read is unchanged; a picture pointed at is opened with its `media_file`, as for a search hit.
- Reading a picture's page does not list the notes that link it. That reverse listing is deferred.
