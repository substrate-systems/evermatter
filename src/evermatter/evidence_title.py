"""The title an Evidence page gets from its capture: the caller's `title`, else the caption's first sentence.

One rule, used by every door that saves one file: the wire bound, the batch door, the text door and the
media re-render. A page with neither keeps the `Evidence: <file name>` title that `preserve` renders.
"""

from __future__ import annotations

#: The longest title that capture sets. A title is a one-line label; the wire refuses a longer `title`, and a
#: longer first sentence is cut at a word boundary within this bound.
MAX_TITLE_CHARS = 120

#: Frontmatter field that marks a title capture set, so a re-render of the page keeps it.
MARKER_FIELD = "title_set_by"
MARKER_VALUE = "capture"

# Sentence punctuation is a closed set of marks, not a vocabulary: it decides where text ends, never what it means.
_SENTENCE_END = ".!?"


def first_sentence(text: str | None) -> str | None:
    """The first sentence of `text` as one line within `MAX_TITLE_CHARS`, cut at a word boundary, or None.

    A sentence ends at `.`, `!` or `?` that is followed by white space or the end, or at a blank line. A
    decimal point or a dotted abbreviation inside a word does not end it. The closing mark `.` is dropped.
    """
    if text is None or not text.strip():
        return None
    paragraph = text.strip().split("\n\n", 1)[0]
    flat = " ".join(paragraph.split())
    end = len(flat)
    for index, char in enumerate(flat):
        if char in _SENTENCE_END and (index + 1 == len(flat) or flat[index + 1] == " "):
            end = index + 1 if char != "." else index
            break
    sentence = flat[:end].strip()
    if len(sentence) > MAX_TITLE_CHARS:
        cut = sentence[:MAX_TITLE_CHARS + 1]
        space = cut.rfind(" ")
        # A single word longer than the bound has no boundary to cut at, so it is cut at the bound.
        sentence = (cut[:space] if space > 0 else cut[:MAX_TITLE_CHARS]).strip()
    return sentence or None


def capture_title(title: str | None, description: str | None) -> str | None:
    """The title capture sets for a one-file save: `title`, else the first sentence of `description`, else None.

    A `title` over `MAX_TITLE_CHARS` is refused, not cut: the caller wrote it to say what the file shows.
    """
    if title is not None and title.strip():
        one_line = " ".join(title.split())
        if len(one_line) > MAX_TITLE_CHARS:
            raise ValueError(
                f"INVALID_PRESERVE: `title` is {len(one_line)} characters; keep it within {MAX_TITLE_CHARS}, "
                "one line that says what the file shows."
            )
        return one_line
    return first_sentence(description)
