## REMOVED Requirements

### Requirement: Zero-Shot CLIP Image Tags

**Reason:** The generic tags misidentify picture content.
**Migration:** Search keeps OCR, source descriptions, picture metadata, and visual similarity.

### Requirement: Configurable Top-K and Threshold

**Reason:** The tagger is retired.
**Migration:** Remove the tagger threshold and limit settings.

### Requirement: Generic Tag Vocabulary

**Reason:** The tagger is retired.
**Migration:** No data migration is needed.

### Requirement: Default-Off and Byte-Identical When Unset

**Reason:** The extraction path no longer runs the tagger.
**Migration:** Remove the tagger setting.

### Requirement: Soft-Fail Degradation

**Reason:** The extraction path no longer runs the tagger.
**Migration:** Image OCR uses its existing failure handling.
