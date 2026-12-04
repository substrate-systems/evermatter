## Context

The capture reader, owner recovery job and date index already share the capture fields. The reader currently requires a time to the second. The date index currently derives the fallback day from vault entry.

## Decisions

### Read declared metadata at its stated precision

Read in order: EXIF original timestamp, valid GPS date and time, XMP EXIF original date, XMP IPTC content creation date, then IPTC content creation date. A GPS timestamp carries UTC. A local datetime keeps its stated offset. A full calendar day can supply a date on its own. Only a value with seconds supplies a timestamp. Subseconds use the existing seconds precision.

Reuse Pillow for the metadata sections and the existing hardened XML parser for XMP. Read only the original-date properties defined by the metadata specifications. A malformed section must leave independently readable fields available. [EXIF properties](https://developer.adobe.com/xmp/docs/xmp-namespaces/exif/), [IPTC Date Created](https://www.iptc.org/std/photometadata/specification/IPTC-PhotoMetadata-2024.1.html).

### Reuse the name registry and the capture block

Add clock basis and purpose to name formats. Existing formats default to local capture time. Ship the Pixel UTC timestamp, the macOS and Windows screenshot timestamps, and the chat attachment save stamp. Count only complete names that the shipped formats accept. A save format records a day in `capture_saved_date`. Re-extraction reproduces it from the original name, including when evidence supplies the capture date.

The page view selects the evidence day first, the saved day second and the vault-entry day third. It supplies the existing date and source index columns. Keep one owner recovery preview and the existing plan-bound write. The preview counts dates for classified pages and reports skipped pages separately. Matching can give a timestamp to a copy that has no original date. It requires a donor with an original timestamp and copies that timestamp's clock basis. Upload and re-extraction use the same file and name readers.

## Proof

Drive ingest and date search with an original day, a UTC named timestamp and a saved day. Exercise recovery on a disposable vault with a copy whose own day conflicts with a match, and a copy that receives a UTC timestamp. Preserve the text and losslessly report the changed capture fields. Run the same cold owner find on a 20,000-page store before and after the change. Use the existing owner first-read budget in `docs/observability.md` and verify date and source predicates use the existing indexes. Recovery makes one census pass and retains the existing copies-by-originals comparison.

## Migration

The owner can preview recovery for existing sidecars. Bump the catalogue derivation stamp so upgrade and rollback rebuild the date rows from sidecars with the active rules. A foreground write or a rebuild batch clears an incompatible stamp in the same transaction that writes the derived rows. During the pass, a filtered search can use earlier date rows and includes a notice. The last batch records the new stamp.

Pending extraction results keep their previous capture projection. A separately validated extension carries capture facts that require day precision or a saved day. An older publisher can still commit the extracted text. After the rebuild, an older date search uses the vault-entry fallback for a page with only a saved day.
