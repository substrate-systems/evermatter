---
type: collection
exomem_id: 6a828769-214c-5d34-bec0-8263f681bcaa
title: Eye Tests
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: tests
  format_version: 1
item_schema:
  natural_key:
  - tested_on
  fields:
    tested_on:
      type: string
      required: true
    detail:
      type: string
    when:
      type: string
    note:
      type: string
claims: {}
record_audit: {version: 1, head: c7097cb78b5049fe811c643c}
---

