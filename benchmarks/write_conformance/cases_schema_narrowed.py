"""The cases of the registries whose overlay may touch a shipped entry: the fields of a page, the formats of an app's
export and the roles of a relationship. `cases` adds them to its own.

Each case starts without an overlay, since the one before it removes its own at the end. The names of a row's attributes
are in no alphabetical order, since a preview keeps the caller's order.
"""

from __future__ import annotations

from typing import Any

from .cases import _ROSTER, GOVERNED, READ, SAVED, Case, Edit, Replies, Step, _recall
from .cases_note_fields import _set
from .cases_schema import _LADEN, _kept, _look, _none, _restore, _save, _saved, _upsert
from .cases_schema_taxonomy import _capture, _hand, _refused, _seen

_FIELDS, _FORMATS, _ROLES = "page-fields", "source-formats", "relationship-roles"
_START = "entries:\n"
#: What another writer brings while the engine plans: a page that no save of a registry touches.
_ICE = Edit("log", "\n---\n", "\n---\n\n## [2026-03-01] another | ice\n\nAn invented entry.\n\n")


def _attributes(key: str, **attributes: Any) -> dict[str, Any]:
    return _upsert(key, {"attributes": attributes})


def _inspect(subject: str) -> Step:
    """All entries: those of a vault come last, after the first page of a longer registry."""
    return _look("inspect", subject, limit=50)


def _retired(*keys: str) -> dict[str, Any]:
    return {"deprecate": dict.fromkeys(keys)}


def _overlay(subject: str) -> str:
    return f"_Schema/{subject}.yaml"


def _bare(subject: str) -> Step:
    """Another writer removes the overlay, so that the next case finds none."""
    return _hand(Edit(_overlay(subject)))


def _by_hand(subject: str, old: str, new: str) -> Step:
    return _hand(Edit(_overlay(subject), old, new))


def _shown(step: int) -> Step:
    """A read of the page that this earlier step saved."""
    return Step("read_page", lambda replies: {"page": replies[step]["path"]}, READ)


def _citing(title: str, step: int) -> Step:
    """A note whose source is the page that this earlier step saved, which then names the note."""
    def arguments(replies: Replies) -> dict[str, Any]:
        source = replies[step]["path"].rpartition("/")[2].removesuffix(".md")
        return {"title": title, "type": "insight", "content": f"{title} hold.\n\n## Observations\n- [finding] The rope held #rope",
                "sources": [f"[[{source}]]"], "unlinked_reason": "An invented page stands alone."}

    return Step("create_note", arguments, SAVED)


def _person(name: str, relationship: str) -> Step:
    return Step("manage_memory", {"operation": "connections.create_entity", "arguments": {
        "entity_type": "person", "name": name, "summary": "An invented name of the workshop.", "relationship": relationship,
    }}, SAVED)


#: One format for each parser.
_LOGBOOK = {"parser": "chatgpt-conversations", "item_keys": ["tide", "berth"], "file_glob": "logbook-*.json", "item_kind": "session",
            "untitled": "Untitled watch", "roles": {"pilot": "The pilot", "keeper": "The keeper"}, "attachment": "Chart"}
_HERBS = {"root": "herb-export", "file_glob": "*.herb", "parser": "evernote-notes", "item_kind": "app-note", "untitled": "Blatt ö: # 1",
          "words": {"updated": "Pressed again", "created": "Pressed", "tags": "Beds", "source": "Garden", "kept": "kept in the press",
                    "attachments": "Leaves", "extracted": "filed alone", "cut_short": "[leaf cut]"}}
_POSTBAG = {"parser": "gmail-mbox", "file_glob": "postbag?.mbox", "label_header": "X-Postbag", "skip_labels": ["on", "Old rope"],
            "item_kind": "correspondence", "untitled": "1_000",
            "words": {"kept": "kept in the bag", "attachments": "Parcels", "cut_short": "[cut]", "extracted": "filed alone"}}
_SLIDES = {"parser": "photo-sidecar", "replaced": {"?": "_", "&": "-"}, "item_keys": ["title", "shutter"], "file_glob": "*.slide.json",
           "suffix_word": "slide-facts", "media_name_limit": 47, "sidecar_name_limit": 255}
_SUPPLIER = {"label": "Supplier", "description": "who sells the rope: \"hemp\", no text\nof the shop",
             "aliases": ["rope vendor", "Händler", "seller's"]}

CASES: tuple[Case, ...] = (
    Case("schema_memory/fields", (
        _capture("Letter about hemp", "letter"), _citing("Hemp ropes", 0), _shown(0),
        _look("preview", _FIELDS, proposal=_retired("ingested-into")),
        _save(_FIELDS, _retired("ingested-into"), _none),                                                          # 4
        _inspect(_FIELDS), _shown(0), _citing("Hemp cords", 0), _shown(0),
        _save(_FIELDS, _retired("next-part"), _saved(4), meanwhile=(_ICE,)),                                         # 9
        _inspect(_FIELDS), _set(_ROSTER, "next_part", "The invented rota"), _recall("Which ropes hold?"),
        _save(_FIELDS, _upsert("projects", {"status": "deprecated"}), _saved(9)),                                  # 13
        _look("history", _FIELDS),
        _restore(_FIELDS, _kept(13), _saved(13)),                                                                  # 15
        _inspect(_FIELDS),
        _restore(_FIELDS, _kept(4), _saved(15)),                                                                   # 17, as before the first one
        _inspect(_FIELDS), _shown(0), _citing("Hemp nets", 0), _shown(0),
        _bare(_FIELDS),
    )),
    # The mark of the owner's own page, which the index of the pages keeps.
    Case("schema_memory/own_page_field", (
        _person("Odda Quill", "colleague"), _set("Odda Quill", "self", True), _recall("What does Odda Quill make?"),
        _inspect(_FIELDS), _save(_FIELDS, _retired("self"), _seen(3)),                                             # 4
        _inspect(_FIELDS), _shown(0), _recall("What does Odda Quill make?"),
        _restore(_FIELDS, _kept(4), _saved(4)),                                                                    # 8
        _shown(0), _recall("What does Odda Quill make?"),
        _bare(_FIELDS),
    )),
    # Comments, another order of the keys, the line ends of another system and no end of the last line.
    Case("schema_memory/fields_by_hand", (
        _inspect(_FIELDS), _save(_FIELDS, _retired("uploader"), _seen(0)),                                         # 1
        _by_hand(_FIELDS, f"{_START}  uploader:\n    status: deprecated\nschema_version: 1\n",
                 "# Fields that we do not use.\r\nentries:\r\n  published:\r\n    status: deprecated   # nobody asks\r\n"
                 "    label: Published\r\n  \"uploader\": {status: 'deprecated'}\r\nschema_version: 1"),
        _inspect(_FIELDS),
        _save(_FIELDS, _retired("link-provider"), _seen(3)),                                                       # 4
        _inspect(_FIELDS), _capture("Letter about flax", "letter"), _shown(6),
        _restore(_FIELDS, _kept(4), _saved(4)),                                                                    # 8, a text with comments
        _inspect(_FIELDS), _bare(_FIELDS),
    )),
    Case("schema_memory/fields_refused", (
        _inspect(_FIELDS),
        _refused(_FIELDS, "STALE_REGISTRY", _retired("uploader"), lambda _replies: "0" * 64),
        _refused(_FIELDS, "PAGE_FIELD_SHIPPED_ONLY", _upsert("buoy-number", {"label": "Buoy number", "attributes": {
            "field": "buoy", "role": "pointer"}}), _seen(0)),
        _refused(_FIELDS, "PACK_ENTRY_FIXED", _upsert("uploader", {"label": "Sender"}), _seen(0)),
        _refused(_FIELDS, "IMMUTABLE_REGISTRY_MEANING", _attributes("uploader", link="sender"), _seen(0)),
        _refused(_FIELDS, "UNKNOWN_REGISTRY_KEY", _retired("buoy-number"), _seen(0)),
        _save(_FIELDS, _retired("uploader", "published"), _seen(0)),                                               # 6, two in one verb
        _save(_FIELDS, _retired("uploader"), _saved(6)),                                                           # 7, the same bytes
        _refused(_FIELDS, "IMMUTABLE_REPLACEMENT", _upsert("uploader", {"status": "active"}), _saved(6)),
        _save(_FIELDS, _retired("discussion"), _saved(6), why="See [[Harbor tide log]]."),                          # 9
        _inspect(_FIELDS), _bare(_FIELDS),
    ), python="Python refuses such a save, or the engine leaves its judgment to Python"),
    Case("schema_memory/formats", (
        _look("preview", _FORMATS, proposal=_upsert("harbor-logbook", {"label": "Harbor logbook", "attributes": _LOGBOOK})),
        _save(_FORMATS, _upsert("harbor-logbook", {"label": "Harbor logbook", "attributes": _LOGBOOK})),           # 1
        _inspect(_FORMATS),
        _save(_FORMATS, _upsert("herb-notes", {"description": "Leaves of an invented garden.", "attributes": _HERBS}), _saved(1)),
        _save(_FORMATS, _upsert("claude-logbook", {"attributes": {**_LOGBOOK, "parser": "claude-conversations"}}), _saved(3)),
        _save(_FORMATS, _upsert("postbag-letters", {"attributes": _POSTBAG}), _saved(4)),                          # 5
        _save(_FORMATS, _upsert("old-slides", {"attributes": _SLIDES}), _saved(5)),                                # 6
        _inspect(_FORMATS),
        _save(_FORMATS, _retired("evernote-notes"), _saved(6)),                                                    # 8, a shipped one
        _save(_FORMATS, _attributes("chatgpt-conversations", roles={"user": "Me", "assistant": "It"}, untitled="Untitled watch"),
              _saved(8), meanwhile=(_ICE,)),                                                                       # 9, its words
        _save(_FORMATS, _attributes("gmail-mbox", skip_labels=["Offers"]), _saved(9)),                             # 10
        _save(_FORMATS, _upsert("herb-notes", {"label": "Herb notes"}), _saved(10)),                                # 11
        _save(_FORMATS, _retired("old-slides"), _saved(11)),                                                       # 12
        _inspect(_FORMATS), _look("history", _FORMATS), _capture("Letter about herbs", "letter"),
        _restore(_FORMATS, _kept(12), _saved(12)),                                                                 # 16
        _restore(_FORMATS, _kept(8), _saved(16)),                                                                  # 17, the shipped one again
        _inspect(_FORMATS),
        _restore(_FORMATS, _kept(1), _saved(17)),                                                                  # 19, as before the first one
        _inspect(_FORMATS), _bare(_FORMATS),
    )),
    Case("schema_memory/formats_by_hand", (
        _inspect(_FORMATS), _save(_FORMATS, _retired("gmail-mbox"), _seen(0)),                                     # 1
        _by_hand(_FORMATS, _START, f"# The exports of the harbor.\r\n{_START}"),
        _inspect(_FORMATS),
        _save(_FORMATS, _upsert("harbor-logbook", {"attributes": _LOGBOOK}), _seen(3)),                            # 4
        _inspect(_FORMATS),
        _restore(_FORMATS, _kept(4), _saved(4)),                                                                   # 6
        _inspect(_FORMATS), _bare(_FORMATS),
    )),
    Case("schema_memory/formats_refused", (
        _inspect(_FORMATS),
        _refused(_FORMATS, "STALE_REGISTRY", _retired("gmail-mbox"), lambda _replies: "0" * 64),
        _refused(_FORMATS, "IMMUTABLE_REGISTRY_MEANING", _attributes("evernote-notes", root="herb-export"), _seen(0)),
        _refused(_FORMATS, "IMMUTABLE_REGISTRY_MEANING", _attributes("evernote-notes", file_glob="*.herb"), _seen(0)),
        _refused(_FORMATS, "PACK_ENTRY_FIXED", _upsert("evernote-notes", {"label": "Leaves"}), _seen(0)),
        _save(_FORMATS, _upsert("harbor-logbook", {"attributes": {**_LOGBOOK, "file_glob": "logs/*.json"}}), _seen(0)),
        _save(_FORMATS, _upsert("harbor-logbook", {"attributes": {**_LOGBOOK, "item_keys": "tide"}}), _seen(0)),
        _save(_FORMATS, _upsert("harbor-logbook", {"attributes": {**_LOGBOOK, "parser": "harbor-logbook"}}), _seen(0)),
        _inspect(_FORMATS),
    ), python="Python refuses each of these saves, or answers it with its findings"),
    Case("schema_memory/roles", (
        _person("Brack Fenlow", "supplier"), _recall("What did my rope vendor bring?"),
        _look("preview", _ROLES, proposal=_upsert("supplier", _SUPPLIER)),
        _save(_ROLES, _upsert("supplier", _SUPPLIER)),                                                             # 3
        _inspect(_ROLES), _recall("What did my rope vendor bring?"), _recall("What did my Händler bring?"),
        _person("Tilda Marsh", "partner"),
        _save(_ROLES, {"alias": {"partner": ["Co-founder", "STRASSE", "учитель"]}}, _saved(3), meanwhile=(_ICE,)),  # 8, a shipped role
        _inspect(_ROLES), _recall("What does my co-founder say?"), _recall("What does my strasse say?"),
        _save(_ROLES, _attributes("supplier", bare=["Supplier"]), _saved(8)),                                      # 12
        _recall("What did supplier bring?"),
        _save(_ROLES, _upsert("workshop-mentor", {"label": "Mentor", "aliases": ["the mentor"]}), _saved(12)),     # 14
        _save(_ROLES, _retired("supplier"), _saved(14)),                                                           # 15
        _recall("What did my rope vendor bring?"),
        _save(_ROLES, {"alias": {"workshop-mentor": ["rope vendor"]}}, _saved(15)),                                 # 17, a form of the retired one
        _inspect(_ROLES), _recall("What did my rope vendor bring?"), _look("history", _ROLES),
        _restore(_ROLES, _kept(17), _saved(17)),                                                                   # 21
        _restore(_ROLES, _kept(8), _saved(21)),                                                                    # 22
        _inspect(_ROLES), _recall("What does my co-founder say?"), _recall("What did my rope vendor bring?"),
        _restore(_ROLES, _kept(3), _saved(22)),                                                                    # 26, as before the first one
        _inspect(_ROLES), _recall("What did my rope vendor bring?"), _bare(_ROLES),
    )),
    Case("schema_memory/roles_by_hand", (
        _inspect(_ROLES), _save(_ROLES, _upsert("supplier", {}), _seen(0)),                                        # 1
        _by_hand(_ROLES, _START, "entries:   # our own\r\n"
                 "  workshop-mentor: {attributes: {bare: [MENTOR]}, aliases: [Mentor, \"the mentor's\"]}\r\n"),
        _inspect(_ROLES),
        _save(_ROLES, {"alias": {"workshop-mentor": ["master"]}}, _seen(3)),                                       # 4
        _inspect(_ROLES), _recall("What does my master say?"),
        _restore(_ROLES, _kept(4), _saved(4)),                                                                     # 7
        _inspect(_ROLES), _bare(_ROLES),
    )),
    Case("schema_memory/roles_refused", (
        _inspect(_ROLES),
        _refused(_ROLES, "STALE_REGISTRY", _upsert("supplier", {}), lambda _replies: "0" * 64),
        _save(_ROLES, _upsert("supplier", {"aliases": ["rope, seller"]}), _seen(0)),                               # 2, punctuation
        _save(_ROLES, _upsert("supplier", {"aliases": ["one who sells rope"]}), _seen(0)),                         # 3, too many words
        _save(_ROLES, _upsert("supplier", {"aliases": ["Partner"]}), _seen(0)),                                    # 4, taken
        _save(_ROLES, _attributes("supplier", bare=["vendor"]), _seen(0)),                                         # 5, no form of it
        _refused(_ROLES, "PACK_ENTRY_FIXED", _upsert("partner", {"label": "Boat owner"}), _seen(0)),
        _refused(_ROLES, "INVALID_REGISTRY_KEY", _upsert("Rope Seller", {}), _seen(0)),
        _inspect(_ROLES),
    ), python="Python refuses each of these saves, or answers it with its findings"),
    Case("schema_memory/many_roles", (
        _inspect(_ROLES),
        *(_save(_ROLES, _upsert("supplier", {**_SUPPLIER, "description": f"The state of day {day}."}),
                _seen(0) if day == 0 else _saved(day)) for day in range(_LADEN + 2)),
        _look("history", _ROLES), _inspect(_ROLES),
        _restore(_ROLES, _kept(1), _saved(_LADEN + 2), expect="UNKNOWN_REGISTRY_VERSION"),
        _restore(_ROLES, _kept(_LADEN), _saved(_LADEN + 2)),
        _bare(_ROLES),
    )),
    Case("schema_memory/roles_governed", (
        _save(_ROLES, _upsert("supplier", _SUPPLIER)), _inspect(_ROLES),
    ), GOVERNED, python="the engine gives the save of a registry back in a vault with an access policy"),
)
