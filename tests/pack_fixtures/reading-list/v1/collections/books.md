---
type: collection
title: Books
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
item_schema:
  natural_key: [book_key]
  fields:
    book_key: {type: string, required: true}
    title: {type: string, required: true}
    author: {type: string}
    last_session: {type: string, references: {collection: '@sessions'}}
---

One row per book. Log a reading session in [[@sessions]] and record what you thought in [[@opinions]].
