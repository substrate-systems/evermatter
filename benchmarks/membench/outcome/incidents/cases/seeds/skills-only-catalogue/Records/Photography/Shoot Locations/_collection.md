---
type: collection
exomem_id: 8ac26144-f8bc-5db3-a0ff-9be5dbc9921d
title: Shoot Locations
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: locations
  format_version: 1
item_schema:
  natural_key:
  - location
  fields:
    location:
      type: string
      required: true
    detail:
      type: string
    when:
      type: string
    note:
      type: string
claims: {}
record_audit: {version: 1, head: 3aa1ea032fdc44328b976728}
---

