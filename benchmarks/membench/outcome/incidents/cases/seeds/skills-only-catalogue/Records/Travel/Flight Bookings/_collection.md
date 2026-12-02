---
type: collection
exomem_id: 8ca462ca-d4de-53ce-9b81-5cfc9fbca8ec
title: Flight Bookings
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: bookings
  format_version: 1
item_schema:
  natural_key:
  - booking
  fields:
    booking:
      type: string
      required: true
    detail:
      type: string
    when:
      type: string
    note:
      type: string
claims: {}
record_audit: {version: 1, head: 07e80273366c4aaeafcbff35}
---

