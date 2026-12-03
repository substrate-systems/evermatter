## 1. Capture metadata

- [x] 1.1 Read GPS, XMP and IPTC original dates. The picture decoder tests cover day precision, source precedence and a malformed section.
- [x] 1.2 Ship Pixel, macOS and Windows capture-time formats and the chat attachment save format. The name tests cover each shipped format and the existing overlay.

## 2. Capture recovery and search

- [x] 2.1 Bind the saved day to the recovery plan. The recovery test preserves a matching copy's original day and carries a UTC basis to another copy.
- [x] 2.2 Resolve the evidence, saved and vault-entry days in the indexed view. Verify date-and-source search before and after a rebuild and its lag notice while store rows can still reflect the prior rules.
- [x] 2.3 Cold owner find met its median budget at the store load target before and after the change. The date-and-source query used the capture-day index.

## 3. Release acceptance

- [x] 3.1 Verify the published package records file-declared dates through recovery and returns them through date search on a disposable vault.
