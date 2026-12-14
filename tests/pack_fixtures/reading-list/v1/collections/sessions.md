---
type: collection
title: Reading sessions
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
item_schema:
  natural_key: [session_key]
  fields:
    session_key: {type: string, required: true}
    book: {type: string, required: true, references: {collection: '@books'}}
    pages_read: {type: integer}
    source_page: {type: link, relation: vault.reading_note}
capture:
  method: '@reading'
---

One row per sitting with a book from [[@books]].
