---
type: collection
exomem_id: 4fd10e4b-a441-59ca-82ff-a04b8c818bfe
title: Maintenance Log
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: jobs
  format_version: 1
item_schema:
  natural_key:
  - done_on
  fields:
    done_on:
      type: string
      required: true
    job:
      type: string
    parts:
      type: string
    notes:
      type: string
claims: {}
record_audit: {version: 1, head: a6e3d685f10548db81131a27}
---

