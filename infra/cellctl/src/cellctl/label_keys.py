"""The exomem.io -> evermatter.ai stored-identifier transition (readers step).

Every Kubernetes label and annotation key the platform emits lives under
`exomem.io/`; the rename moves the same suffixes to `evermatter.ai/`. Writers
keep emitting only the `exomem.io` spellings until a later release flips them,
but every reader accepts either spelling through these helpers, so a resource
carrying only the new key is already governed. Both spellings present with
different values is ambiguous: the read raises ValueError and the caller's
existing error handling takes the most restricted path, exactly the way it
refuses a malformed label or annotation.
"""

from __future__ import annotations

from collections.abc import Mapping

LEGACY_KEY_DOMAIN = "exomem.io"
KEY_DOMAIN = "evermatter.ai"


def renamed_key(key: str) -> str:
    """The evermatter.ai spelling of an exomem.io key."""
    if not key.startswith(LEGACY_KEY_DOMAIN + "/"):
        raise ValueError(f"not an exomem.io label or annotation key: {key!r}")
    return KEY_DOMAIN + "/" + key.split("/", 1)[1]


def read_key(values: Mapping[str, str], key: str) -> str | None:
    """The value under the evermatter.ai spelling first, then the exomem.io one.

    Both spellings present with different values raise ValueError, the same
    refusal the readers apply to a malformed value.
    """
    new_key = renamed_key(key)
    new = values.get(new_key)
    old = values.get(key)
    if new is not None and old is not None and new != old:
        raise ValueError(f"conflicting {key!r} and {new_key!r} values")
    return new if new is not None else old


def has_key(values: Mapping[str, str], key: str) -> bool:
    """The key is present under either spelling."""
    return key in values or renamed_key(key) in values


def key_selectors(key: str) -> tuple[str, str]:
    """A Kubernetes label selector cannot OR two keys: one presence selector per
    spelling, the exomem.io one first. List with each and merge."""
    return (key, renamed_key(key))
