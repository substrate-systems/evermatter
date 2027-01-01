"""Whether an add names a row that is already saved, and what the refusal says when it holds other data.

The store and the file form of a collection both ask here, so the two give one answer.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

from . import context_refs, page_ids, unicode_forms, word_match
from . import structured_collections as collections

#: What a difference in the row's text is called, beside the names of the row's fields.
BODY = "body"
#: How the advice of a differing add begins until its reader shows the row's values in the refusal (`row_refusal`).
READ_FIRST = "Read the row first. "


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


def say_what_the_row_gained(
    values: Mapping[str, Any], sent: Collection[str], body: str | None, held: Mapping[str, Any], held_body: str,
    *, apart: str,
) -> None:
    """Name in the reply of a replay what the row has now and its add did not send.

    The same thing may have moved on, such as a loan that is marked returned, or the add may be another real entry. The
    add would be confirmed either way, so its caller must see the difference. `values` are the add's own values with
    the defaults of its type, which count as nothing new.
    """
    gained = [name for name, value in held.items()
              if name not in sent and _stored_form(value) != _stored_form(values.get(name))]
    if body is None and held_body.strip():
        gained.append("body text")
    if gained:
        word_match.note(
            f"The row also has {collections.listed_within(gained)}, which this save did not send and did not change. "
            f"If this is another entry, save it with {apart} that tells the two apart")


def _stored_form(value: Any) -> str:
    """One JSON text for every spelling of the same stored value."""
    return json.dumps(_plain(context_refs.stored_values(value)), ensure_ascii=False, sort_keys=True)


def _plain(value: Any) -> Any:
    if isinstance(value, str):
        return unicode_forms.normalize("NFC", value)
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, Mapping):
        return {str(name): _plain(item) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def refusal(
    root: Path, key: str, version: str, *, sent: Mapping[str, Any], body: str | None,
    held: Mapping[str, Any], held_body: str, declared: Collection[str] = (), apart: str,
) -> collections.CollectionError | None:
    """The refusal of an add whose key the row `held` has at `version`, or None when the row is already saved as sent.

    Ask only for a caller who may read every field of the row: the refusal names fields of that caller's own add.
    `declared` names the fields that this add itself brings to the collection: no row holds one yet, so a replay adds
    no field. `apart` is what tells another entry from this one (`telling_apart`).
    """
    differing = differing_fields(sent, body, held, held_body)
    names = [name for name in dict.fromkeys((*sent, *differing)) if name in differing or name in declared]
    unshown = _unreadable(root, {name: value for name, value in sent.items() if name not in names},
                          None if BODY in names else body)
    return conflict(key, version, [*names, *unshown], apart=apart) if names or unshown else None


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


def telling_apart(manifest: collections.CollectionManifest, *, given_key: bool) -> str:
    """How an add of another entry differs from one whose key a row has: what its caller changes, in words.

    The key of an add that gives none comes from its natural key fields, so another value there is another row. An add
    that gives its own key needs another one, and still another value there, since no two rows share those.
    """
    fields = f"a value in {collections.listed_within(manifest.schema.natural_key)}" if manifest.schema.natural_key else None
    key = f"another {'plan_id' if manifest.semantic_profile == 'planning' else 'item_key'}"
    return " and ".join(filter(None, (key, fields))) if given_key else fields or key


def conflict(
    key: str, version: str, names: list[str] | None = None, *, apart: str | None = None
) -> collections.CollectionError:
    """The refusal of an add whose key the row at `version` has, with the id that an edit takes.

    `names` are the fields in which the add differs. An add that must create a row has none. The refusal shows no value
    of the row: the text also stays with a queued save, and the reader of a direct refusal adds them for its caller.
    The add may be the same thing with newer values, or another real entry, and only the caller knows which.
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
        f"Its id is {current}.",
        {
            "current_id": current, "differing_fields": names,
            "remediation": f"{READ_FIRST}If it is the same thing, edit it by its id {current}. If it is another one, "
                           f"save it with {apart} that tells the two apart.",
        },
    )
