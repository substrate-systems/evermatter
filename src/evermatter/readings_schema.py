"""The shape of an attach of readings, and the bounds that its schema, its checks and the stored block share.

A client or a person reads a region of an image and attaches the text with `media.attach-readings`
(`readings_attach`); the image's Source page keeps it (`media_readings`). This module holds only the schema the
door publishes and its bounds, so that `commands` imports it without loading the attach.
"""

from __future__ import annotations

from typing import Annotated, Literal, NotRequired

from pydantic import ConfigDict, Field, StringConstraints
from typing_extensions import TypedDict

#: The `process_media` operation that attaches readings; the door, the command and the reply view share it.
ATTACH_READINGS_OPERATION = "attach-readings"

#: One reading's text, and each of its alternatives: a region holds a word, a line or a paragraph.
MAX_TEXT_CHARS = 10_000
#: The other texts a reader weighed for one region.
MAX_ALTERNATIVES = 8
#: The readings and retractions of one call, so that one call stays one bounded page write.
MAX_ITEMS_PER_CALL = 64
#: The digits of a unit id after its kind letter.
MAX_ID_DIGITS = 6

_Fraction = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
_Text = Annotated[str, StringConstraints(min_length=1, max_length=MAX_TEXT_CHARS)]
ReadingId = Annotated[
    str,
    StringConstraints(pattern=rf"^c[0-9]{{1,{MAX_ID_DIGITS}}}$"),
    Field(description="A reading's id as an earlier attach returned it."),
]


class AttachedReading(TypedDict):
    __pydantic_config__ = ConfigDict(extra="forbid")

    region: Annotated[
        list[_Fraction],
        Field(min_length=4, max_length=4, description="Left, top, width, height as fractions 0-1 of the upright image."),
    ]
    text: _Text
    confidence: NotRequired[Annotated[_Fraction | None, Field(description="The reader's own 0-1; omit when unmeasured.")]]
    alternatives: NotRequired[Annotated[list[_Text], Field(max_length=MAX_ALTERNATIVES)]]
    revises: NotRequired[Annotated[ReadingId, Field(description="The reading this one corrects.")]]


Readings = Annotated[
    list[AttachedReading],
    Field(max_length=MAX_ITEMS_PER_CALL, description="Text read from regions of the image."),
]
Retract = Annotated[
    list[ReadingId],
    Field(max_length=MAX_ITEMS_PER_CALL, description="Readings to withdraw from search; the page keeps them."),
]
Reader = Annotated[
    Literal["client", "person"],  # nosemgrep: ep-word-set -- the attached reader kinds of the stored format (`media_readings.ATTACHED_KINDS`).
    Field(description="Who read the text: a client's engine, or a person."),
]
