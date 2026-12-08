"""The internal header spelling helper emits one value under both spellings."""

from evermatter import wire_headers


def test_a_renamed_spelling_writes_both_spellings_with_one_value() -> None:
    headers: dict[str, str] = {}
    wire_headers.write(headers, "x-evermatter-request-id", "request-1")

    assert headers == {
        "x-evermatter-request-id": "request-1",
        "x-exomem-request-id": "request-1",
    }
    assert wire_headers.write_pairs([(b"x-evermatter-request-id", b"request-1")]) == [
        (b"x-evermatter-request-id", b"request-1"),
        (b"x-exomem-request-id", b"request-1"),
    ]
