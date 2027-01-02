"""What a door states with a save that adds fields to its collection, as `src/record/revise.rs` reads it.

The setting is the caller's own, so nothing here is kept for the next save (`save_state_records`).
"""

from __future__ import annotations

from . import automatic_collection, collection_profiles, envelope, record_formats, records, sensitivity_classes


def state() -> dict[str, object]:
    """Whether a save may add a field that nobody confirmed, how many a collection holds then, and the names it may not take."""
    reserved = records._SYSTEM_FIELDS | record_formats._system_fields(collection_profiles.RECORDS_PROFILE.name)  # noqa: SLF001
    # A row's own label declares a list, also where the row has one class as a text. The engine would declare a text.
    reserved |= {*record_formats.VIEW_STAMP_FIELDS, sensitivity_classes.FIELD}
    return {
        "automatic": automatic_collection.allows_automatic(envelope.active()["proactive_capture"]),
        "most": automatic_collection.MAX_FIELDS,
        "reserved": sorted(reserved),
    }
