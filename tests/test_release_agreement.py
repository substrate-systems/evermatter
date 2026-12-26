"""One item has one release decision, whichever of its files a caller names and however its bytes are held."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from evermatter import artifact_recovery, preserve
from evermatter.governance import egress, principal

SCOPE = "01ARZ3NDEKTSV4RRFFQ69G5FC0"
RULE = "01ARZ3NDEKTSV4RRFFQ69G5FC1"
RESIDUAL = "01ARZ3NDEKTSV4RRFFQ69G5FC2"
ISSUER = "https://archive.example"
GUEST = "external"
PROSE = "Notes on the trial of the blue kiln."
MARKED = f"---\ntype: note\ntags: [kiln]\n---\n{PROSE}\n".encode()
PLAIN = f"---\ntype: note\ntags: [garden]\n---\n{PROSE}\n".encode()


def _policy(vault: Path, *, rule: bool) -> None:
    governance = vault / "Knowledge Base/_Governance"
    (governance / "scopes").mkdir(parents=True, exist_ok=True)
    (governance / "scopes/kiln.yaml").write_text(
        f"governance_version: 1\nid: {SCOPE}\nname: Kiln\ntags: [kiln]\n", encoding="utf-8")
    if rule:
        (governance / "rules").mkdir(exist_ok=True)
        (governance / "rules/kiln.yaml").write_text(
            f'governance_version: 1\nid: {RULE}\nscope_ids: ["{SCOPE}"]\naudience: {GUEST}\nceiling: 0\n',
            encoding="utf-8")


@pytest.fixture(params=["rule", "ceiling"])
def guest(request, vault, tmp_path, monkeypatch):
    """A caller from whom the marked pages are withheld, once by a rule and once by the ceiling of their client."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    _policy(vault, rule=request.param == "rule")
    if request.param == "rule":
        return principal.RequestPrincipal(audience_id=GUEST)
    config = tmp_path / "boundary.json"
    config.write_text(json.dumps({
        "version": 1, "default_denied_scope_ids": [SCOPE],
        "clients": [{"issuer": ISSUER, "client_id": "limited", "denied_scope_ids": [SCOPE],
                     "writable_scope_ids": []}],
    }), encoding="utf-8")
    monkeypatch.setenv("EVERMATTER_CONNECTOR_BOUNDARY_CONFIG", str(config))
    monkeypatch.setenv("EVERMATTER_BASE_URL", ISSUER)
    from evermatter.activation_manifest import ensure_manifest

    with principal.request_scope(principal.owner_principal(surface="library")):
        ensure_manifest(vault)
    return principal.RequestPrincipal(
        principal.owner_principal().audience_id, surface="oauth", client_binding=principal.ClientBinding(ISSUER, "limited"),
    )


def _held(vault: Path, path: str, who) -> bytes | None:
    try:
        with artifact_recovery.stage(vault, path, who) as (copied, _):
            return artifact_recovery.reserved_paths.read_held(copied, 0, copied.size)
    except artifact_recovery.RecoveryUnavailable:
        return None


def _page(vault: Path, path: str, who) -> bool:
    with principal.request_scope(who):
        return bool(egress.release_level_for(vault, path, principal=who) == egress.LEVEL_FULL)


def _saved(vault: Path, text: bytes, name: str = "kiln.md"):
    with principal.request_scope(principal.owner_principal(surface="library")):
        return preserve.preserve_bytes(vault, scope="work", category="exports", filename=name, data=text)


@pytest.mark.parametrize("text, readable", [
    (MARKED, False), (PLAIN, True), (PROSE.encode(), True),
    (b"---\ntags: [kiln\n---\n" + PROSE.encode(), False),
], ids=["marked", "plain", "bare", "damaged"])
def test_a_stored_page_is_handed_out_only_to_a_caller_who_may_read_it(vault, guest, text, readable):
    path = _saved(vault, text).path
    assert _page(vault, path, guest) is readable
    assert _held(vault, path, guest) == (text if readable else None)
    assert _held(vault, path, principal.owner_principal()) == text


def test_the_held_copy_gives_each_right_that_the_page_gives_and_no_more(vault, guest):
    for text, name, readable in ((MARKED, "kiln.md", False), (PLAIN, "garden.MD", True)):
        path = _saved(vault, text, name).path
        with artifact_recovery.stage(vault, path, principal.owner_principal()) as (copied, _):
            with principal.request_scope(guest):
                assert egress.release_allows_download(vault, path, principal=guest, artifact_copy=copied) is readable
                assert egress.release_allows_frames(vault, path, principal=guest, artifact_copy=copied) is readable


def test_a_page_too_long_to_decide_is_not_handed_out(vault, guest, monkeypatch):
    path = _saved(vault, PLAIN).path
    monkeypatch.setattr(egress, "_MAX_DECIDED_TEXT", len(PLAIN) - 1)
    assert _held(vault, path, guest) is None
    assert _held(vault, path, principal.owner_principal()) == PLAIN


def test_a_file_that_is_no_page_follows_the_page_beside_it(vault, guest):
    path = _saved(vault, MARKED, "kiln.bin").path
    assert _held(vault, path, guest) == MARKED
