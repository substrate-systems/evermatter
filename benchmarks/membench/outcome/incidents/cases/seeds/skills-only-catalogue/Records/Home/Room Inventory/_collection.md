---
type: collection
exomem_id: e1d2574b-c850-5aa4-b551-5afcaf085fb4
title: Room Inventory
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: rooms
  format_version: 1
item_schema:
  natural_key:
  - room
  fields:
    room:
      type: string
      required: true
    detail:
      type: string
    when:
      type: string
    note:
      type: string
claims: {}
record_audit: {version: 1, head: 61ab3be162f249cbbb8e4fae}
---

