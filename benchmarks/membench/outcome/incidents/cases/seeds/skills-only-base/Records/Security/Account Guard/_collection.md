---
type: collection
exomem_id: 2cebb803-4627-5483-b967-fd219c299762
title: Account Guard
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: entries
  format_version: 1
item_schema:
  natural_key:
  - service
  fields:
    service:
      type: string
      required: true
    guards:
      type: string
    recovery:
      type: string
    notes:
      type: string
claims: {}
record_audit: {version: 1, head: 02c41da9ecbb43bab3096288}
---

