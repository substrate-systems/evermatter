"""The page link's contract file, and the function from an upload's stored state to the answer a page token gets."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evermatter import upload_page

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = json.loads((ROOT / "infra/contracts/upload-page-v1.json").read_text(encoding="utf-8"))
ROWS = [(state, row, on) for state, rows in CONTRACT["states"].items() for row in rows for on in row["on"]]
NOW = 1_000_000.0


def test_the_package_copy_equals_the_contract_file() -> None:
    # Catches a sentence changed in one file alone, which the gateway's page and the server would then word apart.
    assert upload_page.CONTRACT_FILE.read_bytes() == (ROOT / "infra/contracts/upload-page-v1.json").read_bytes()


def test_the_gateway_answers_a_file_above_its_limit_like_a_cell() -> None:
    # Catches an answer that the gateway's page has no text for.
    send = CONTRACT["gateway_answers"]["send"]
    answer = upload_page.answer(send["declared_size_above_the_gateways_limit"], on="send", max_bytes=CONTRACT["gateway_max_bytes"])

    assert (answer.http, answer.body()["max_bytes"]) == (413, 104_857_600)
    assert "104 MB" in answer.body()["text"]


@pytest.mark.parametrize(("state", "row", "on"), ROWS, ids=[f"{s}-{r['again']}-{on}" for s, r, on in ROWS])
def test_every_row_of_the_contract_has_its_answer(state, row, on) -> None:
    answer = upload_page.answer(state, on=on, again=row["again"], code="SOURCE_HASH_MISMATCH", max_bytes=5_000_000,
                                http=418)

    expected = row["text"].replace("{limit}", "5 MB").replace("{reason}", CONTRACT["reasons"]["other_file"])
    assert answer.body() == {"state": state, "text": expected, "again": row["again"],
                             **({"max_bytes": 5_000_000} if "max_bytes" in row.get("fields", []) else {})}
    assert set(answer.body()) <= set(CONTRACT["answer_fields"])
    if on == "read":
        assert answer.http == CONTRACT["read_http"].get(state, CONTRACT["read_http"]["every_other_state"])
    else:
        assert answer.http == (row["http"] if isinstance(row["http"], int) else 418)
    assert ("Retry-After" in answer.headers()) is (row.get("header") == "Retry-After")


@pytest.mark.parametrize("state", ["used", "busy", "too_large"])
def test_a_state_of_the_send_alone_is_no_answer_to_a_read(state) -> None:
    with pytest.raises(ValueError, match="no .* answer to a read"):
        upload_page.answer(state, on="read", max_bytes=1)


@pytest.mark.parametrize(("code", "reason"), [
    (upload_page.UPLOAD_BROKEN_OFF, "send_broken_off"), ("SOURCE_HASH_MISMATCH", "other_file"),
    (upload_page.UPLOAD_EMPTY, "empty"), ("HELD_UPLOAD_NO_SPACE", "no_room"), ("HELD_UPLOAD_QUOTA", "no_room"),
    ("MEDIA_SPACE_BUSY", "no_room"), ("MEDIA_ALLOWANCE_EXCEEDED", "no_room"), ("INVALID_UPLOAD", "other"),
    ("SOME_NEW_CODE", "other"), (None, "other"),
])
def test_a_refusal_code_reads_as_one_reason_of_the_closed_list(code, reason) -> None:
    assert upload_page.reason_key(code) == reason
    assert reason in CONTRACT["reasons"]


#: Each stored state of the contract's table, with the state that a read answers and whether the link takes a send.
STORED = [
    ({"state": "not_received"}, "ready", True),
    ({"state": "not_received", "last_refusal": "HELD_UPLOAD_QUOTA"}, "not_saved", True),
    ({"state": "arriving", "arriving_since": NOW - 10}, "arriving", False),
    ({"state": "arriving", "arriving_since": NOW - 10, "arrived": True}, "saving", False),
    ({"state": "arriving", "arriving_since": NOW - 5000, "arrived": True}, "saving", False),
    ({"state": "saved", "receipt": {"page": "x.md"}}, "saved", False),
    ({"state": "saved", "receipt": "pending"}, "saved", False),
    ({"state": "refused", "code": "INVALID_UPLOAD"}, "not_saved", False),
    ({"state": "failed", "code": "HELD_UPLOAD_EXPIRED"}, "not_saved", False),
    ({"state": "held"}, "held", False),
    ({"state": "waiting"}, "held", False),
    ({"state": "kept"}, "held", False),
    ({"state": "unknown"}, "unknown", False),
    ({"state": "arriving", "arriving_since": NOW - upload_page.LONGEST_SEND_SECONDS - 1}, "unknown", False),
    ({"state": "arriving"}, "unknown", False),
    ({"state": "a state of a later server"}, "unknown", False),
    ({}, "unknown", False),
    ({"state": "expired"}, "ended", False),
    ({"state": "not_found"}, "ended", False),
]


@pytest.mark.parametrize(("status", "state", "again"), STORED)
def test_each_stored_state_has_one_answer_to_a_read(status, state, again) -> None:
    answer = upload_page.stored_answer(status, on="read", now=NOW, max_bytes=2_500_000)

    assert (answer.state, answer.again) == (state, again)
    assert answer.http == (410 if state == "ended" else 200)
    assert "x.md" not in json.dumps(answer.body())


@pytest.mark.parametrize(("status", "state", "http"), [
    ({"state": "saved", "receipt": {"page": "x.md"}}, "used", 409),
    ({"state": "arriving", "arriving_since": NOW - 10}, "arriving", 200),
    ({"state": "arriving", "arriving_since": NOW - 10, "arrived": True}, "saving", 200),
    ({"state": "held"}, "held", 202),
    ({"state": "unknown"}, "unknown", 202),
    ({"state": "refused", "code": "INVALID_UPLOAD"}, "not_saved", 409),
    ({"state": "not_received"}, "busy", 503),
    ({"state": "expired"}, "ended", 410),
])
def test_a_second_send_hears_the_state_of_the_first(status, state, http) -> None:
    answer = upload_page.stored_answer(status, on="send", now=NOW, max_bytes=2_500_000)

    assert (answer.state, answer.http) == (state, http)


@pytest.mark.parametrize(("size", "text"), [
    (1_000_000, "1 MB"), (1_000, "1 KB"), (999, "999 bytes"),
    *((int(size), text) for size, text in CONTRACT["limit_text"]["examples"].items()),
])
def test_the_limit_is_rounded_down_so_a_file_of_that_size_is_taken(size, text) -> None:
    # The gateway's page writes a limit by the contract's rule, so its examples are this function's own answers.
    assert upload_page.limit_text(size) == text


@pytest.mark.parametrize("status", [{"state": "not_received"},
                                    {"state": "not_received", "last_refusal": upload_page.UPLOAD_EMPTY}])
def test_a_read_of_an_open_link_gives_its_limit(status) -> None:
    # The page refuses a larger file before it sends a byte.
    assert upload_page.stored_answer(status, on="read", now=NOW, max_bytes=2_500_000).body()["max_bytes"] == 2_500_000


def test_a_read_that_found_nothing_out_is_told_apart_from_an_unknown_file() -> None:
    nothing = upload_page.no_answer()
    assert nothing.body() == upload_page.answer("unknown", on="read").body() and nothing.http == 503


def test_no_answer_to_a_send_makes_a_browser_send_again_by_itself() -> None:
    sends = [row["http"] for rows in CONTRACT["states"].values() for row in rows if "send" in row["on"]]
    assert CONTRACT["send_http"]["never"] == [408]
    assert 408 not in [*sends, upload_page.BROKEN_OFF_HTTP]


def test_only_the_token_that_the_gateway_sends_on_names_a_secret() -> None:
    secret = "0123456789abcdef" * 4
    assert upload_page.parse_token(upload_page.page_token(secret)) == secret
    assert upload_page.page_token(secret, "abc123") == f"evermatter-upload-page:abc123.{secret}"
    for bad in (upload_page.page_token(secret, "abc123"), upload_page.page_token(secret.upper()),
                upload_page.page_token(secret[:-1]), upload_page.page_token(secret + "\n"), "exomem-upload:" + secret,
                secret, "", None, 7):
        assert upload_page.parse_token(bad) is None


@pytest.mark.parametrize("value", ["", "A" * 10, "a" * 321, "a.b", "a b", "a\n", "é", None, 5])
def test_a_pass_of_another_form_is_no_pass(value) -> None:
    assert upload_page.valid_pass(value) is None
    assert upload_page.valid_pass("a1" * 160) == "a1" * 160
