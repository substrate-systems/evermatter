---
type: collection
exomem_id: 3cc0d09f-26a7-5cad-8857-54b62fa931a1
title: Books Finished
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: books
  format_version: 1
item_schema:
  natural_key:
  - finished_on
  fields:
    finished_on:
      type: string
      required: true
    title:
      type: string
    author:
      type: string
    notes:
      type: string
claims: {}
record_audit: {version: 1, head: a49d76d9d7244260b4be0bb5}
---

