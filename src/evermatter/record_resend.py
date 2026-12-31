"""Whether an add names a row that is already saved, and what the refusal says when it holds other data.

The store and the file form of a collection both ask here, so the two give one answer.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

from . import context_refs, page_ids
from . import structured_collections as collections

#: What a difference in the row's text is called, beside the names of the row's fields.
BODY = "body"


def differing_fields(
    sent: Mapping[str, Any], body: str | None, held: Mapping[str, Any], held_body: str
) -> list[str]:
    """The names of the sent values that the row does not hold now, in the order they were sent.

    An add whose key a live row has is already saved when every value it sent, and its body when it sent one, equals
    the row's current value; fields it did not send do not count, whatever the row holds there. Each value is compared
    in the form the save would store: the caller passes checked and converted values, and here one spelling of a text or
    a reference and one form of a whole number compare equal, while a truth value never equals a number. A sent null
    equals only a field without a value, an empty text or list equals only itself, and any other difference means that
    the add is refused with these names.
    """
    names = [name for name, value in sent.items() if _stored_form(value) != _stored_form(held.get(name))]
    if body is not None and _stored_form(body) != _stored_form(held_body):
        names.append(BODY)
    return names


def _stored_form(value: Any) -> str:
    """One JSON text for every spelling of the same stored value."""
    return json.dumps(_plain(context_refs.stored_values(value)), ensure_ascii=False, sort_keys=True)


def _plain(value: Any) -> Any:
    if isinstance(value, str):
        return unicodedata.normalize("NFC", value)
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, Mapping):
        return {str(name): _plain(item) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def refusal(
    root: Path, key: str, version: str, *, sent: Mapping[str, Any], body: str | None,
    held: Mapping[str, Any], held_body: str, declared: Collection[str] = (),
) -> collections.CollectionError | None:
    """The refusal of an add whose key the row `held` has at `version`, or None when the row is already saved as sent.

    Ask only for a caller who may read every field of the row: the refusal names fields of that caller's own add.
    `declared` names the fields that this add itself brings to the collection: no row holds one yet, so a replay adds
    no field.
    """
    differing = differing_fields(sent, body, held, held_body)
    names = [name for name in dict.fromkeys((*sent, *differing)) if name in differing or name in declared]
    unshown = _unreadable(root, {name: value for name, value in sent.items() if name not in names},
                          None if BODY in names else body)
    return conflict(key, version, [*names, *unshown]) if names or unshown else None


def _unreadable(root: Path, sent: Mapping[str, Any], body: str | None) -> list[str]:
    """The names of the matching values that hold a reference which a restricted caller reads as a marker.

    The row shows that caller no such reference, so "already saved" would confirm a guess at it. The refusal is the
    one that a wrong guess gets.
    """
    from .governance import egress

    if not egress.caller_restricted(root):
        return []
    texts = {name: egress.reference_text({name: value}, None) for name, value in sent.items()}
    if body:
        texts[BODY] = egress.reference_text({}, body)
    if not texts:
        return []
    gone = egress.unavailable_references(root, list(texts.values()))
    return [name for name, hidden in zip(texts, gone, strict=True) if hidden]


def conflict(key: str, version: str, names: list[str] | None = None) -> collections.CollectionError:
    """The refusal of an add whose key the row at `version` has, with the id that an edit takes.

    `names` are the fields in which the add differs. Without them the add may equal the row, and nothing proves that an
    add wrote it.
    """
    current = page_ids.part_id(key, version)
    if not names:
        return collections.CollectionError(
            "RECORD_ID_CONFLICT",
            f"A row with this ID is already saved. Nothing was changed. Its id is {current}.",
            {"current_id": current},
        )
    return collections.CollectionError(
        "RECORD_ID_CONFLICT",
        f"This row is already saved with other data in {collections.listed_within(names)}. Nothing was changed. "
        f"To change it, edit the row by its id {current}.",
        {"current_id": current, "differing_fields": names},
    )
