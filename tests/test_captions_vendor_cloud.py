"""transcribe-youtube-links-on-cloud: a Cloud cell saves a YouTube video's existing captions.

The broker cases drive the real ASGI app, the cell cases the command that `save_source` runs over the real
HTTP wire, and the vendor is the same loopback TLS origin the link-acquisition tests use: the adapter's
base URL is pointed at it, so no live call is possible. Every spec-delta scenario is covered here, including
the empty enabled list, `mode=native` on every request and the key reaching no reply or log.
"""

# ruff: noqa: F811 - fixtures imported from the personal-path and broker modules are redefined as arguments
from __future__ import annotations

import datetime
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from test_link_acquisition import Page, _pages, origin, upload_env  # noqa: F401 - fixtures
from test_link_acquisition_cloud import (  # noqa: F401 - fixtures
    CELL,
    _acquire,
    _save,
    broker,
    cell,
    gateway,
)

from evermatter import captions_vendor, media_engines

ID = "AbCdEfGhIjK"
CANONICAL = f"https://www.youtube.com/watch?v={ID}"
VENDOR_KEY = "sk-test-fake-vendor-key-0123456789abcdef"
ROW_REASON = ("Links from this site are saved as links. For a video, save it with the app's own save or "
              "download, then upload the file.")


def _transcript(*segments: tuple[str, int, int], lang: str = "en") -> bytes:
    """A Supadata 200 body: `content` in milliseconds, `lang` and `availableLangs`."""
    return json.dumps({
        "content": [{"text": text, "offset": offset, "duration": duration} for text, offset, duration in segments],
        "lang": lang, "availableLangs": [lang],
    }).encode()


def _captions_state(tmp_path: Path, origin, *, cells: str, key: str | None = VENDOR_KEY,
                    daily_cap: int = 100, request_credits: int = 1) -> captions_vendor.Captions:
    """The broker's captions state against the loopback vendor: the enabled list, the cap and the adapter."""
    file = tmp_path / "captions-cells.txt"
    file.write_text(cells, encoding="utf-8")
    return captions_vendor.Captions(
        cells_file=str(file),
        adapter=captions_vendor.Supadata(key, base_url=origin.url("")) if key else None,
        daily_cap=daily_cap, request_credits=request_credits)


@pytest.fixture
def captions(broker, origin, tmp_path, monkeypatch):
    """The route configured on the broker: `CELL` enabled, the loopback vendor, a cap of 100 requests a day."""
    monkeypatch.setattr(captions_vendor, "VENDOR_PORTS", frozenset({origin.port}))
    state = _captions_state(tmp_path, origin, cells=f"{CELL}\n")
    broker.acquisition.captions = state
    return SimpleNamespace(state=state, file=Path(state.cells.path))


def _vendor_requests(origin) -> list[str]:
    """The paths the vendor adapter asked for, in order; vendor paths carry the `/v1/` prefix."""
    return [path for path, _agent in origin.requests if path.startswith("/v1/")]


def _params(path: str) -> dict[str, list[str]]:
    return parse_qs(urlsplit(path).query)


# --- the broker ----------------------------------------------------------------------------------------------


def test_a_cell_not_on_the_enabled_list_gets_no_vendor_request(broker, gateway, origin, captions, monkeypatch):
    captions.file.write_text("other-cell\n", encoding="utf-8")

    response = _acquire(broker, gateway.grant("https://youtu.be/" + ID), "https://youtu.be/" + ID)

    assert response.status_code == 502 and response.json()["cause"] == "cell_not_enabled"
    assert _vendor_requests(origin) == []


def test_a_cell_added_to_the_enabled_list_is_served_without_a_restart(
        broker, gateway, origin, captions, monkeypatch):
    captions.file.write_text("other-cell\n", encoding="utf-8")
    url = "https://youtu.be/" + ID
    assert _acquire(broker, gateway.grant(url), url).json()["cause"] == "cell_not_enabled"

    captions.file.write_text(f"{CELL}\n", encoding="utf-8")
    origin.serve("/v1/transcript", _transcript(("first line", 0, 900)))

    assert _acquire(broker, gateway.grant(url), url).status_code == 200


def test_every_vendor_request_carries_mode_native_and_the_canonical_address(broker, gateway, origin, captions):
    origin.serve("/v1/transcript", _transcript(("a caption", 0, 900), ("another", 1000, 800)))
    url = f"https://m.youtube.com/watch?v={ID}&t=30"

    response = _acquire(broker, gateway.grant(url), url)

    assert response.status_code == 200
    (request,) = _vendor_requests(origin)
    params = _params(request)
    # The given address never reaches the vendor; the canonical address does, in native mode only.
    assert params["url"] == [CANONICAL] and params["mode"] == ["native"]


def test_the_vendor_neutral_document_returns_timed_segments_language_and_label(broker, gateway, origin, captions):
    origin.serve("/v1/transcript", _transcript(("first", 0, 900), ("second", 1000, 500), lang="sv"))
    url = "https://www.youtube.com/shorts/" + ID

    response = _acquire(broker, gateway.grant(url), url)

    document = json.loads(response.content)
    assert response.status_code == 200
    assert document["segments"] == [{"text": "first", "offset": 0, "duration": 900},
                                    {"text": "second", "offset": 1000, "duration": 500}]
    assert document["language"] == "sv" and document["available_languages"] == ["sv"]
    assert document["retrieved_via"] == "Supadata"
    # Nothing of the origin was asked: no site-policy read, no youtube.com fetch.
    assert [path for path, _agent in origin.requests] == _vendor_requests(origin)


@pytest.mark.parametrize("status,cause", [(206, "captions_none"), (404, "video_gone"), (403, "video_restricted")])
def test_the_vendors_empty_and_refused_answers_map_to_their_causes(
        broker, gateway, origin, captions, status, cause):
    origin.serve("/v1/transcript", b"", status=status)
    url = "https://youtu.be/" + ID

    response = _acquire(broker, gateway.grant(url), url)

    assert response.status_code == 502 and response.json()["cause"] == cause


def test_a_rate_limit_retries_twice_inside_the_grant_then_reports_the_vendor_error(
        broker, gateway, origin, captions, monkeypatch):
    origin.serve("/v1/transcript", b"", status=429, headers={"Retry-After": "0"})
    monkeypatch.setattr(captions_vendor, "_RETRY_WAITS", (0.0, 0.0))
    url = "https://youtu.be/" + ID

    response = _acquire(broker, gateway.grant(url), url)

    assert response.status_code == 502 and response.json()["cause"] == "vendor_error"
    assert len(_vendor_requests(origin)) == captions_vendor.Supadata.RETRIES + 1


def test_a_vendor_job_is_polled_until_it_completes(broker, gateway, origin, captions, monkeypatch):
    origin.serve("/v1/transcript", json.dumps({"jobId": "job-1"}).encode(), status=202)
    origin.serve_in_turn("/v1/transcript/job-1",
                         Page(200, json.dumps({"status": "queued"}).encode(), content_type="application/json"),
                         Page(200, json.dumps({"status": "active"}).encode(), content_type="application/json"),
                         Page(200, json.dumps(
                             {"status": "completed", "result": {"content": [
                                 {"text": "late captions", "offset": 5, "duration": 100}], "lang": "en"}}).encode(),
                              content_type="application/json"))
    monkeypatch.setattr(captions_vendor, "_POLL_START", 0.0)
    url = "https://youtu.be/" + ID

    response = _acquire(broker, gateway.grant(url), url)

    assert response.status_code == 200
    polled = [path for path in _vendor_requests(origin) if path.startswith("/v1/transcript/job-1")]
    assert len(polled) == 3 and all(_params(path)["mode"] == ["native"] for path in polled)


def test_a_vendor_job_that_outlives_the_grant_window_times_out(broker, gateway, origin, captions, monkeypatch):
    origin.serve("/v1/transcript", json.dumps({"jobId": "job-1"}).encode(), status=202)
    origin.serve("/v1/transcript/job-1", json.dumps({"status": "active"}).encode())
    monkeypatch.setattr(captions_vendor, "_POLL_START", 0.01)
    url = "https://youtu.be/" + ID

    response = _acquire(broker, gateway.grant(url, window=3), url)

    assert response.status_code == 502 and response.json()["cause"] == "captions_timeout"


def test_over_the_daily_cap_the_broker_asks_nothing_and_names_the_wait(broker, gateway, origin, captions):
    captions.state.cap.spent = captions.state.cap.cap
    url = "https://youtu.be/" + ID

    response = _acquire(broker, gateway.grant(url), url)

    assert response.status_code == 502 and response.json()["cause"] == "captions_cap"
    assert int(response.headers["x-exomem-origin-retry-after"]) > 0
    assert _vendor_requests(origin) == []


@pytest.mark.parametrize("status,body", [
    (402, b""),
    (200, b'{"error": "limit-exceeded"}'),
])
def test_a_spent_quota_answers_failed_and_turns_the_alert_gauge_on(
        broker, gateway, origin, captions, status, body):
    origin.serve("/v1/transcript", body, status=status)
    url = "https://youtu.be/" + ID

    response = _acquire(broker, gateway.grant(url), url)

    assert response.status_code == 502 and response.json()["cause"] == "quota_spent"
    assert "exomem_artifact_broker_captions_quota_spent 1" in broker.acquisition.metrics().decode()


def test_the_key_reaches_the_vendor_and_nowhere_else(broker, gateway, origin, captions, caplog):
    origin.serve("/v1/transcript", b'{"error": "the request said x-api-key"}', status=500)
    url = "https://youtu.be/" + ID

    response = _acquire(broker, gateway.grant(url), url)

    assert response.status_code == 502
    assert VENDOR_KEY not in response.text and VENDOR_KEY not in caplog.text
    vendor = [i for i, (path, _agent) in enumerate(origin.requests) if path.startswith("/v1/")]
    assert vendor and all(origin.request_headers[i].get("x-api-key") == VENDOR_KEY for i in vendor)
    # And the key was never sent to anything else: only the vendor adapter carries it.
    assert all(origin.request_headers[i].get("x-api-key") in (VENDOR_KEY, None) for i in range(len(origin.requests)))


# --- a cell through the wire ---------------------------------------------------------------------------------


def test_a_captioned_video_files_its_timed_text_with_the_provenance_header(cell, captions, origin, upload_env):
    origin.serve("/v1/transcript", _transcript(("the moon pulls the sea", 0, 900), ("twice a day", 1000, 500)))
    url = f"https://youtu.be/{ID}?si=x"
    cell.sign(url)

    reply = _save(upload_env, {"title": "Notes on tides", "url": url})

    assert (reply["outcome"], reply["text"]) == ("saved_text_only", "ready")
    assert reply["reason"] == "the video file was not kept"
    assert reply["next_step"] == "upload the file to keep it"  # the fixture cell runs no speech engine
    (page,) = _pages(upload_env[0], ".txt.md")
    text = page.read_text(encoding="utf-8")
    assert "document_form: full-text" in text
    original = page.with_suffix("").read_text(encoding="utf-8")
    for line in (CANONICAL, "YouTube captions, which may be YouTube's automatic captions.",
                 "Retrieved via Supadata", "Language: en", "Duration:"):
        assert line in original.split("\n\n", 1)[0]
    assert "the moon pulls the sea" in original and "twice a day" in original
    (request,) = _vendor_requests(origin)
    assert _params(request)["url"] == [CANONICAL]
    # The caller's title never reaches the vendor, only the Source.
    assert "Notes on tides" in text


@pytest.fixture
def searchapi(broker, origin, tmp_path, monkeypatch):
    """The route on the SearchApi adapter: `CELL` enabled, the loopback vendor."""
    monkeypatch.setattr(captions_vendor, "VENDOR_PORTS", frozenset({origin.port}))
    file = tmp_path / "captions-cells.txt"
    file.write_text(f"{CELL}\n", encoding="utf-8")
    broker.acquisition.captions = captions_vendor.Captions(
        cells_file=str(file), adapter=captions_vendor.SearchApi(VENDOR_KEY, base_url=origin.url("")),
        daily_cap=100, request_credits=1)


def test_searchapi_files_the_videos_own_track_in_milliseconds(cell, searchapi, origin, upload_env):
    origin.serve("/api/v1/search", json.dumps({
        "search_parameters": {"engine": "youtube_transcripts", "lang": "pt"},
        "available_languages": [{"name": "Portuguese (auto-generated)", "lang": "pt"}],
        "transcripts": [{"text": "a lua puxa o mar", "start": 0.28, "duration": 2.84}],
    }).encode())
    url = f"https://youtu.be/{ID}?si=x"
    cell.sign(url)

    reply = _save(upload_env, {"title": "Marés", "url": url})

    assert reply["outcome"] == "saved_text_only"
    original = _pages(upload_env[0], ".txt.md")[0].with_suffix("").read_text(encoding="utf-8")
    header = original.split("\n\n", 1)[0]
    assert "Retrieved via SearchApi" in header and "Language: pt" in header
    assert "a lua puxa o mar" in original
    (request,) = [path for path, _agent in origin.requests if path.startswith("/api/v1/search")]
    assert _params(request)["video_id"] == [CANONICAL]


def test_searchapi_without_a_track_files_the_link_only(cell, searchapi, origin, upload_env):
    # The engine answers a video with no track, a removed video and a live stream alike: 200 with an error.
    origin.serve("/api/v1/search", json.dumps({"error": "There is no available translation for this video."}).encode())
    url = "https://youtu.be/" + ID
    cell.sign(url)

    reply = _save(upload_env, {"title": "Silent film", "url": url})

    assert reply["outcome"] == "saved_link_only" and reply["reason"] == "this video has no captions"


def test_two_share_links_file_one_source_and_cost_one_vendor_request(cell, captions, origin, upload_env):
    origin.serve("/v1/transcript", _transcript(("same video", 0, 900)))
    first_url = f"https://youtu.be/{ID}?si=x"
    second_url = f"https://m.youtube.com/watch?v={ID}&t=30"
    cell.sign(first_url)
    first = _save(upload_env, {"title": "One video", "url": first_url})
    cell.sign(second_url)

    second = _save(upload_env, {"title": "One video", "url": second_url})

    assert first["outcome"] == "saved_text_only"
    assert second["outcome"] == "already_saved" and second["source"] == first["source"]
    assert len(_vendor_requests(origin)) == 1


def test_a_channel_link_files_the_link_only_without_a_vendor_request(cell, captions, origin, upload_env):
    url = "https://www.youtube.com/@achannel"
    cell.sign(url)

    reply = _save(upload_env, {"title": "A channel", "url": url})

    assert reply["outcome"] == "saved_link_only" and reply["reason"] == ROW_REASON
    assert _vendor_requests(origin) == []


def test_a_cell_off_the_list_files_the_link_only_without_a_vendor_request(cell, captions, origin, upload_env):
    origin.serve("/v1/transcript", _transcript(("not asked", 0, 1)))
    captions.file.write_text("other-cell\n", encoding="utf-8")
    url = "https://youtu.be/" + ID
    cell.sign(url)

    reply = _save(upload_env, {"title": "Not listed", "url": url})

    assert reply["outcome"] == "saved_link_only" and reply["reason"] == ROW_REASON
    assert _vendor_requests(origin) == []


@pytest.mark.parametrize("status,body", [
    (206, b""),
    # The vendor's own speech recognition, which `mode=native` still returns for some videos without captions.
    (200, json.dumps({"content": [{"text": "misheard lyric", "offset": 0, "duration": 900}], "lang": "en",
                      "availableLangs": ["en"], "source": "ai"}).encode()),
])
def test_a_video_without_captions_files_the_link_only_with_the_engines_next_step(
        cell, captions, origin, upload_env, status, body):
    origin.serve("/v1/transcript", body, status=status)
    url = "https://youtu.be/" + ID
    cell.sign(url)

    reply = _save(upload_env, {"title": "Silent film", "url": url})

    assert reply["outcome"] == "saved_link_only" and reply["reason"] == "this video has no captions"
    assert reply["next_step"] == "upload the file to keep it"


def test_a_video_without_captions_on_a_cell_with_speech_promises_a_transcription(
        cell, captions, origin, upload_env, monkeypatch):
    monkeypatch.setenv(media_engines.ENGINES_ENV, media_engines.SPEECH)
    origin.serve("/v1/transcript", b"", status=206)
    url = "https://youtu.be/" + ID
    cell.sign(url)

    reply = _save(upload_env, {"title": "Silent film", "url": url})

    assert reply["outcome"] == "saved_link_only" and reply["next_step"] == "upload the file to transcribe it"


@pytest.mark.parametrize("status,reason", [
    (404, "This video is private or removed; upload the file instead."),
    (403, "This video is restricted; upload the file instead."),
])
def test_a_private_or_restricted_video_files_the_link_only(cell, captions, origin, upload_env, status, reason):
    origin.serve("/v1/transcript", b"", status=status)
    url = "https://youtu.be/" + ID
    cell.sign(url)

    reply = _save(upload_env, {"title": "Hidden video", "url": url})

    assert reply["outcome"] == "saved_link_only" and reply["reason"] == reason
    assert "upload the file" in reply["next_step"]


def test_a_persistent_vendor_failure_ends_failed_with_a_retry_hint(
        cell, captions, origin, upload_env, monkeypatch):
    origin.serve("/v1/transcript", b"", status=500)
    monkeypatch.setattr(captions_vendor, "_RETRY_WAITS", (0.0, 0.0))
    url = "https://youtu.be/" + ID
    cell.sign(url)

    reply = _save(upload_env, {"title": "Flaky vendor", "url": url})

    assert reply["outcome"] == "failed" and reply["reason"] == "the captions service could not answer"
    assert reply["retry_after_ms"] > 0 and not _pages(upload_env[0], ".txt.md")


def test_over_the_daily_cap_the_save_files_nothing_and_the_next_day_retries(
        cell, captions, origin, upload_env):
    origin.serve("/v1/transcript", _transcript(("saved the next day", 0, 900)))
    captions.state.cap.spent = captions.state.cap.cap
    url = "https://youtu.be/" + ID
    cell.sign(url)

    reply = _save(upload_env, {"title": "Capped", "url": url})

    assert reply["outcome"] == "failed" and reply["reason"] == "YouTube transcripts reached today's limit"
    assert reply["retry_after_ms"] > 0
    assert _vendor_requests(origin) == [] and not _pages(upload_env[0])

    # 00:00 UTC passes: the in-memory count resets on the next spend, and the save files one Source.
    captions.state.cap._day = datetime.date(2000, 1, 1)
    cell.sign(url)
    again = _save(upload_env, {"title": "Capped", "url": url})

    assert again["outcome"] == "saved_text_only" and len(_vendor_requests(origin)) == 1


def test_a_spent_quota_pauses_the_route_and_files_nothing(cell, captions, origin, upload_env):
    origin.serve("/v1/transcript", b'{"error": "limit-exceeded"}')
    url = "https://youtu.be/" + ID
    cell.sign(url)

    reply = _save(upload_env, {"title": "Out of quota", "url": url})

    assert reply["outcome"] == "failed"
    assert reply["reason"] == "YouTube transcripts are paused until the monthly allowance renews"
    assert not _pages(upload_env[0])


def test_a_job_past_the_window_ends_failed_as_too_long(cell, captions, origin, upload_env, monkeypatch):
    origin.serve("/v1/transcript", json.dumps({"jobId": "job-1"}).encode(), status=202)
    origin.serve("/v1/transcript/job-1", json.dumps({"status": "active"}).encode())
    monkeypatch.setattr(captions_vendor, "_POLL_START", 0.01)
    url = "https://youtu.be/" + ID
    cell.sign(url, window=3)

    reply = _save(upload_env, {"title": "Long lecture", "url": url})

    assert reply["outcome"] == "failed" and reply["reason"] == "the transcript took too long; call again"


def test_a_transcript_over_100000_characters_is_kept_whole(cell, captions, origin, upload_env):
    line = "the lecturer explains the instrument at length "
    count = 2400  # about 110,000 characters of timed lines
    origin.serve("/v1/transcript", _transcript(
        *[(f"{line}segment {i}", i * 1000, 900) for i in range(count)], lang="en"))
    url = "https://youtu.be/" + ID
    cell.sign(url)

    reply = _save(upload_env, {"title": "Three-hour lecture", "url": url})

    assert reply["outcome"] == "saved_text_only"
    (page,) = _pages(upload_env[0], ".txt.md")
    original = page.with_suffix("").read_text(encoding="utf-8")
    assert f"segment {count - 1}" in original and len(original) > 100_000


def test_the_captions_pool_runs_beside_the_link_pools(broker, captions):
    assert broker.acquisition.pools.slots["captions"] == captions_vendor.DEFAULT_SLOTS
    assert set(broker.acquisition.pools.in_use) == {"small", "large", "captions"}
