"""The release installer that every CI shard runs waits out a rate limit."""

from __future__ import annotations

import importlib.util
import io
import urllib.error
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ci_install_release.py"


@pytest.fixture
def installer(monkeypatch):
    spec = importlib.util.spec_from_file_location("ci_install_release", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.waits = []
    monkeypatch.setattr(module.time, "sleep", module.waits.append)
    return module


def _answers(monkeypatch, installer, codes: list[int]) -> None:
    def urlopen(url, timeout):
        code = codes.pop(0)
        if code != 200:
            raise urllib.error.HTTPError(url, code, "refused", None, None)
        return io.BytesIO(b"content")

    monkeypatch.setattr(installer.urllib.request, "urlopen", urlopen)


def test_a_rate_limit_that_lasts_a_minute_does_not_fail_the_download(installer, monkeypatch, tmp_path):
    """Fails when the tries end within seconds, as they did for a whole run of shards at once."""
    _answers(monkeypatch, installer, [429, 429, 429, 200])

    installer._download("https://example.org/uv.lock", tmp_path / "uv.lock")

    assert (tmp_path / "uv.lock").read_bytes() == b"content"
    assert len(installer.waits) == 3 and 60 <= sum(installer.waits) <= 160


def test_a_missing_release_fails_at_once(installer, monkeypatch, tmp_path):
    _answers(monkeypatch, installer, [404])

    with pytest.raises(urllib.error.HTTPError):
        installer._download("https://example.org/uv.lock", tmp_path / "uv.lock")

    assert installer.waits == []


def test_a_rate_limit_that_never_lifts_is_reported(installer, monkeypatch, tmp_path):
    _answers(monkeypatch, installer, [429] * 4)

    with pytest.raises(urllib.error.HTTPError):
        installer._download("https://example.org/uv.lock", tmp_path / "uv.lock")
