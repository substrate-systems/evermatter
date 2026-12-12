---
type: collection
title: Book opinions
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
item_schema:
  natural_key: [opinion_key]
  fields:
    opinion_key: {type: string, required: true}
    book: {type: string, required: true, references: {collection: '@books'}}
    verdict: {type: string}
    revises: {type: string, references: {collection: '@opinions'}}
---

What you thought of a book. A later opinion names the earlier one it revises.
