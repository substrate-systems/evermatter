"""The packaged block's download branch, run as an agent runs it: real `sh`, real `curl`, a real loopback server.

Each test runs the skill's own command, from the built skill text, with an address and a ticket in the shape that a
Cloud cell returns in `fetch`. The gateway and the cell have their own tests of that contract.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import string
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from _upload_block import (
    FILE_WORD,
    SHA256_WORD,
    Sandbox,
    built,
    curl_wrapper,
    fetch_command,
    run_command,
)

from evermatter import cloud_origin, package_skills, upload_block, upload_handoff

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = json.loads((ROOT / "infra/contracts/cloud-download-ticket-v1.json").read_text(encoding="utf-8"))
TICKET = CONTRACT["example"]["fetch_ticket"]
SHELLS = [name for name in ("dash", "bash") if shutil.which(name)]
pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or not SHELLS or shutil.which("curl") is None,
    reason="the packaged block is POSIX sh and curl",
)
DATA = b"an original \x00\xff\r\n" * 1000
DIGEST = hashlib.sha256(DATA).hexdigest()
NOT_VALID = "Not kept this time: the download address was not valid."
# Exit codes of the block, as its reference names them.
KEPT, NOT_KEPT, STOPPED, UNREACHED = 0, 1, 2, 3


@contextmanager
def _gateway(status=200, body=DATA, *, cut=False, location=None):
    """A loopback host that notes each request and answers it. With `cut` it breaks off in the middle of the body."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get_all("Authorization")))
            self.send_response(status)
            if location:
                self.send_header("Location", location)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body[:len(body) // 2] if cut else body)
            self.close_connection = True

        do_POST = do_GET  # noqa: N815 - the handler's own name; a file that the block sends is noted too

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield SimpleNamespace(base=f"http://127.0.0.1:{server.server_port}", seen=seen)
    finally:
        server.shutdown()
        server.server_close()


def _address(base: str, path: str = "Knowledge Base/Evidence/scan.pdf") -> str:
    """The address as a cell writes it."""
    return f"{base}/download?path={quote(path, safe='')}"


def _originals(sandbox: Sandbox) -> Path:
    return sandbox.home / ".evermatter" / "originals"


def _files(sandbox: Sandbox) -> list[str]:
    folder = _originals(sandbox)
    return sorted(str(item.relative_to(folder)) for item in folder.rglob("*")) if folder.exists() else []


def _tree(folder: Path) -> list[tuple[str, int]]:
    """Every entry under `folder` with its mode."""
    return sorted((str(item.relative_to(folder)), item.lstat().st_mode) for item in folder.rglob("*"))


# A file that arrives whole.

@pytest.mark.parametrize("shell", SHELLS)
def test_a_good_file_is_kept_under_its_digest_and_a_second_run_leaves_one_copy(tmp_path, shell):
    sandbox = Sandbox(tmp_path, shell)
    sandbox.install()
    downloads = sandbox.home / ".evermatter" / "downloads"
    downloads.mkdir()
    downloads.chmod(0o755)
    (downloads / "kept.txt").write_text("the command-line client's own")
    before = _tree(downloads)

    with _gateway() as gateway:
        url = _address(gateway.base)
        runs = [sandbox.fetch(url, TICKET, DIGEST) for _ in range(2)]

    kept = _originals(sandbox) / f"{DIGEST}.pdf"
    for rc, output in runs:
        assert (rc, output.splitlines()) == (
            KEPT, [f"Kept: {kept}", f"Size: {len(DATA)} bytes", f"SHA-256: {DIGEST}"]), output
    assert _files(sandbox) == [kept.name] and kept.read_bytes() == DATA
    assert (stat.S_IMODE(kept.stat().st_mode), stat.S_IMODE(kept.parent.stat().st_mode)) == (0o600, 0o700)
    assert gateway.seen == [(url.removeprefix(gateway.base), [f"Bearer {TICKET}"])] * 2
    assert _tree(downloads) == before and downloads.stat().st_mode & 0o777 == 0o755


@pytest.mark.parametrize(("name", "kept"), [
    ("scan.PDF", ".PDF"), ("a.tar.gz", ".gz"), ("notes.markdown", ".markdown"), ("notes.extension", ""),
    ("no-extension", ""), ("a.folder/no-extension", ""), ("ends-with-a-dot.", ""), ("a.b c", ""), ("a.caf\u00e9", ""),
])
def test_only_a_short_plain_extension_of_the_address_reaches_the_kept_name(tmp_path, name, kept):
    sandbox = Sandbox(tmp_path)
    with _gateway() as gateway:
        rc, output = sandbox.fetch(_address(gateway.base, name), TICKET, DIGEST)

    assert rc == KEPT, output
    assert _files(sandbox) == [DIGEST + kept]


def test_two_originals_with_one_name_and_an_empty_one_are_all_kept(tmp_path):
    sandbox = Sandbox(tmp_path)
    bodies = (DATA, b"another version", b"")
    for body in bodies:
        with _gateway(body=body) as gateway:
            rc, output = sandbox.fetch(_address(gateway.base), TICKET, hashlib.sha256(body).hexdigest())
        assert rc == KEPT, output

    assert {(_originals(sandbox) / name).read_bytes() for name in _files(sandbox)} == set(bodies)


# A file that does not arrive whole, or that Evermatter refuses.

def test_a_download_removes_only_old_header_and_part_files_in_originals(tmp_path):
    sandbox = Sandbox(tmp_path)
    originals = _originals(sandbox)
    originals.mkdir(mode=0o700, parents=True)
    (originals / "nested").mkdir()
    old = time.time() - 22 * 60
    for name in ("t.1.auth", "t.1.part", "nested/t.1.part", "t.1.other", "saved.part"):
        path = originals / name
        path.touch()
        os.utime(path, (old, old))
    for name in ("t.2.auth", "t.2.part"):
        (originals / name).touch()

    with _gateway() as gateway:
        rc, output = sandbox.fetch(_address(gateway.base), TICKET, DIGEST)

    assert rc == KEPT, output
    assert set(_files(sandbox)) == {
        f"{DIGEST}.pdf", "nested", "nested/t.1.part", "t.1.other", "saved.part", "t.2.auth", "t.2.part"}


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize(("answer", "sentence"), [
    ({"body": DATA + b"x"}, "Not kept this time: the file that arrived is not the saved one."),
    ({"body": b""}, "Not kept this time: the file that arrived is not the saved one."),
    ({"cut": True}, "Not kept this time: the download was cut before the whole file arrived."),
], ids=["changed", "empty", "cut"])
def test_a_changed_or_cut_file_is_not_kept_and_the_earlier_copy_stays(tmp_path, shell, answer, sentence):
    sandbox = Sandbox(tmp_path, shell)
    with _gateway() as gateway:
        assert sandbox.fetch(_address(gateway.base), TICKET, DIGEST)[0] == KEPT
    with _gateway(**answer) as gateway:
        rc, output = sandbox.fetch(_address(gateway.base), TICKET, DIGEST)

    assert (rc, output.splitlines()) == (NOT_KEPT, [sentence]), output
    assert _files(sandbox) == [f"{DIGEST}.pdf"]
    assert (_originals(sandbox) / f"{DIGEST}.pdf").read_bytes() == DATA


@pytest.mark.parametrize(("status", "sentence"), [
    (401, "Not kept this time: this download is no longer valid, so call download_files again."),
    (404, "Not kept this time: Evermatter could not find this file."),
    (429, "Not kept this time: too many downloads run at once, so try again later."),
    (500, "Not kept this time: Evermatter could not read this file."),
    (503, "Not kept this time: Evermatter is not ready, so try again later."),
    (206, "Not kept this time: Evermatter refused this download."),
    (400, "Not kept this time: Evermatter refused this download."),
])
def test_a_refusal_prints_one_sentence_and_keeps_nothing(tmp_path, status, sentence):
    """The answer has the right digest, so only its status can refuse it, and no byte of it is printed or kept."""
    body = b'{"error": "REFUSED", "message": "an answer of the gateway"}'
    sandbox = Sandbox(tmp_path)
    with _gateway(status, body) as gateway:
        rc, output = sandbox.fetch(_address(gateway.base), TICKET, hashlib.sha256(body).hexdigest())

    assert (rc, output.splitlines(), len(gateway.seen)) == (NOT_KEPT, [sentence], 1), output
    assert _files(sandbox) == []


@pytest.mark.parametrize("trap", ["redirect", "range", "proxy", "settings"])
def test_the_ticket_goes_to_one_address_only(tmp_path, monkeypatch, trap):
    for name in ("no_proxy", "NO_PROXY", "http_proxy"):
        monkeypatch.delenv(name, raising=False)
    sandbox = Sandbox(tmp_path)
    with _gateway() as elsewhere:
        target = _address(elsewhere.base)
        if trap == "proxy":
            monkeypatch.setenv("http_proxy", elsewhere.base)
        if trap in ("redirect", "settings"):
            (sandbox.home / ".curlrc").write_text("location\n" if trap == "redirect" else f'url = "{target}"\nverbose\n')
        answer = {"status": 302, "body": b"", "location": target} if trap == "redirect" else {}
        with _gateway(**answer) as gateway:
            url = _address(gateway.base)
            if trap == "range":
                url = url.replace("/download", "/[1-3]/download")
            rc, output = sandbox.fetch(url, TICKET, DIGEST)

    assert elsewhere.seen == [] and TICKET not in output
    assert (rc, len(gateway.seen)) == {"redirect": (NOT_KEPT, 1), "range": (STOPPED, 0)}.get(trap, (KEPT, 1)), output


def test_an_unreachable_host_exits_3(tmp_path):
    sandbox = Sandbox(tmp_path)
    with _gateway() as gateway:
        pass
    rc, output = sandbox.fetch(_address(gateway.base), TICKET, DIGEST)

    assert (rc, output.splitlines()) == (UNREACHED, ["Could not reach Evermatter."]), output
    assert _files(sandbox) == []


# Values that try to run or to escape.

@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("path", [
    "it's \"q\".txt", "../../../escaped.txt", "a/../../.ssh/config", "line\nbreak.txt", "-rf", "-o.txt",
    "$(touch planted).txt", "`touch planted`.txt", "a;touch planted", "/etc/passwd", ".sh", "caf\u00e9 \u6771.txt",
])
def test_a_hostile_path_in_the_address_writes_only_the_digest_name(tmp_path, monkeypatch, shell, path):
    sandbox = Sandbox(tmp_path, shell)
    sandbox.install()
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    before = _tree(tmp_path)
    with _gateway() as gateway:
        rc, output = sandbox.fetch(_address(gateway.base, path), TICKET, DIGEST)

    assert rc == KEPT, output
    folder = _originals(sandbox).relative_to(tmp_path)
    added = [name for name, _ in _tree(tmp_path) if name not in dict(before)]
    (kept,) = _files(sandbox)
    assert added == [str(folder), str(folder / kept)] and re.fullmatch(DIGEST + r"(\.txt|\.sh)?", kept)
    assert [entry for entry in _tree(tmp_path) if entry[0] not in added] == before


ATTACKS = ["'", '"', " ", ";", "$(touch planted)", "`touch planted`", "\n", "&", "|", "\\", "\u00e9"]


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("value", ["url", "ticket", "digest"])
def test_a_value_with_shell_syntax_sends_nothing(tmp_path, monkeypatch, shell, value):
    sandbox = Sandbox(tmp_path, shell)
    sandbox.install()
    monkeypatch.chdir(tmp_path)
    before = _tree(tmp_path)
    with _gateway() as gateway:
        good = {"url": _address(gateway.base), "ticket": TICKET, "digest": DIGEST}
        for attack in ATTACKS:
            # In place of as many characters, so that no check of the length refuses it first.
            values = {**good, value: good[value][:-4 - len(attack)] + attack + good[value][-4:]}
            rc, output = sandbox.fetch(values["url"], values["ticket"], values["digest"])
            assert (rc, output.splitlines()) == (STOPPED, [NOT_VALID]), (attack, output)

    assert gateway.seen == [] and _tree(tmp_path) == before


def _capsule_and_mac() -> tuple[str, str]:
    return tuple(TICKET.removeprefix(CONTRACT["ticket_prefix"]).split(":"))


def _upload_tickets() -> list[str]:
    """One well-formed ticket of each upload format."""
    nonce = "a" * upload_handoff.NONCE_CHARS
    return [
        f"{upload_handoff.TOKEN_PREFIX}{nonce}", f"{upload_handoff.RESUMABLE_PREFIX}{nonce}",
        f"{cloud_origin.TOKEN_PREFIX}ab:{nonce}", f"{cloud_origin.RESUMABLE_TOKEN_PREFIX}ab:{nonce}",
    ]


@pytest.mark.parametrize("shell", SHELLS)
def test_no_reply_makes_the_fetch_command_send_a_local_file(tmp_path, monkeypatch, shell):
    """All three values come from the reply, so a hostile one can hold an upload ticket and a local path as its digest."""
    sandbox = Sandbox(tmp_path, shell)
    sandbox.install()
    monkeypatch.chdir(tmp_path)
    secret = tmp_path / "id_ed25519"
    secret.write_bytes(b"an invented private key")
    before = _tree(tmp_path)
    with _gateway() as gateway:
        for ticket in [*_upload_tickets(), TICKET]:
            for path in (str(secret), secret.name, DIGEST):
                for url in (f"{gateway.base}/upload", _address(gateway.base)):
                    if (ticket, path, url) == (TICKET, DIGEST, _address(gateway.base)):
                        continue  # the one good request
                    rc, output = sandbox.fetch(url, ticket, path)
                    assert (rc, output.splitlines()) == (STOPPED, [NOT_VALID]), (url, ticket, path, output)
        assert gateway.seen == [] and _tree(tmp_path) == before


@pytest.mark.parametrize("shell", SHELLS)
def test_a_value_of_another_shape_sends_nothing(tmp_path, shell):
    sandbox = Sandbox(tmp_path, shell)
    prefix, (capsule, mac) = CONTRACT["ticket_prefix"], _capsule_and_mac()
    query = "?path=scan.pdf"
    fill = (CONTRACT["max_ticket_chars"] - len(prefix) - 65) // 2 * 2
    with _gateway() as gateway:
        base = gateway.base
        bad = [(url, TICKET, DIGEST) for url in (
            f"{base}/upload", f"{base}/download", f"{base}/download?", f"{base}/download?path=", f"{base}/{query}",
            f"{base}{query}", f"{base}/x/download{query}", f"{base}//download{query}", f"{base}/download/{query}",
            f"{base}/download?name=scan.pdf", f"{base}/download{query}&ticket=a", f"{base}/download{query}#a",
            f"{base}/download{query}?path=b", f"{base}/download?path=a/b", f"{base}/download?path=a+b",
            base.replace("http://", "http://user@") + f"/download{query}", base.replace("http:", "ftp:") + f"/download{query}",
            f"https://user@cloud.example/download{query}", f"https://cloud.example;a/download{query}",
            f"http://cloud.example/download{query}", f"http://127.example/download{query}", f"https:///download{query}",
            f"https://download{query}", f"-o{base}/download{query}", "", query,
        )]
        bad += [(_address(base), ticket, DIGEST) for ticket in (
            prefix, f"{prefix}{capsule}", f"{prefix}{capsule}:", f"{prefix}:{mac}", f"{prefix}{capsule[:-1]}:{mac}",
            f"{prefix}{capsule}:{mac[:-1]}", f"{prefix}{capsule}:{mac}0", f"{prefix}{capsule}:{mac}:{mac}",
            f"{prefix}{capsule}:{mac}".upper().replace(prefix.upper(), prefix), f"{prefix}{'a' * (fill + 2)}:{mac}",
        )]
        bad += [(_address(base), TICKET, digest) for digest in (
            "", DIGEST[:-1], DIGEST + "0", DIGEST.upper(), "g" * 64, "/etc/passwd", "--help")]
        for url, ticket, digest in bad:
            rc, output = sandbox.fetch(url, ticket, digest)
            assert (rc, output.splitlines()) == (STOPPED, [NOT_VALID]), (url, ticket, digest, output)
        assert gateway.seen == [] and not _originals(sandbox).exists()

        # The longest ticket is good, so the loop above did not refuse a value for some other reason.
        rc, output = sandbox.fetch(_address(base), f"{prefix}{'a' * fill}:{mac}", DIGEST)
        assert rc == KEPT, output


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("folder", ["link", "open-mode", "file"])
def test_a_folder_that_is_not_the_users_own_is_not_used(tmp_path, shell, folder):
    sandbox = Sandbox(tmp_path, shell)
    sandbox.install()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    originals = _originals(sandbox)
    if folder == "link":
        originals.symlink_to(elsewhere)
    elif folder == "file":
        originals.write_text("mine")
    else:
        originals.mkdir()
        originals.chmod(0o755)
    before = _tree(tmp_path)

    with _gateway() as gateway:
        rc, output = sandbox.fetch(_address(gateway.base), TICKET, DIGEST)

    assert (rc, output.splitlines()) == (STOPPED, ["Not kept this time: the private folder is not safe."]), output
    assert gateway.seen == [] and _tree(tmp_path) == before


@pytest.mark.skipif(not Path("/proc/self/cmdline").exists(), reason="the process listing is read from /proc")
def test_the_ticket_never_reaches_a_process_listing_or_the_tools_environment(tmp_path, monkeypatch):
    for name in ("t", "r", "n", "cap", "sec", "w"):
        monkeypatch.setenv(name, "a name that the caller already exports stays exported in a shell")
    arguments, listing, environment, header = (tmp_path / name for name in ("arguments", "listing", "environment", "header"))
    spy = curl_wrapper(tmp_path / "tools", (
        f'printf "%s\\n" "$@" >> "{arguments}"\n'
        f'env >> "{environment}"\n'
        f'ls -l t.*.auth >> "{header}"\n'
        f'for p in /proc/[0-9]*; do tr "\\0" " " <"$p/cmdline" 2>/dev/null; echo; done >> "{listing}"'))
    sandbox = Sandbox(tmp_path)
    with _gateway() as gateway:
        url = _address(gateway.base)
        # The client feeds the command through stdin, so the one process that could show the ticket is the block's `sh`.
        rc, output = sandbox.fetch(url, TICKET, DIGEST, extra_path=spy, stdin=True)

    assert rc == KEPT and TICKET not in output, output
    seen = listing.read_text()
    assert f"evermatter {url} sha256:{DIGEST}" in seen and "Authorization" not in arguments.read_text()
    for shown in (seen, arguments.read_text(), environment.read_text()):
        assert not any(part in shown for part in _capsule_and_mac())
    assert not [line for line in environment.read_text().splitlines() if line.startswith("T=")]
    assert header.read_text().startswith("-rw-------")


# The skill text.

def test_the_two_run_commands_differ_only_in_the_words_that_name_the_file():
    text = built()
    assert run_command(text).replace(FILE_WORD, SHA256_WORD) == fetch_command(text)
    assert fetch_command(text).count(upload_block.digest(text)) == 1


def test_the_text_admits_every_character_of_a_cells_address_and_none_that_a_shell_reads():
    section = built().split("## Fetch a saved file\n")[1].split("\n## ")[0]
    (allowed,) = re.findall(r"other than letters, digits and\s+`([^`]+)`", section)
    plain = set(string.ascii_letters + string.digits)
    example = CONTRACT["example"]
    assert set(example["fetch_url"]) | set(example["fetch_ticket"]) <= plain | set(allowed)
    assert not set(allowed) & set("'\"`$\\;&|<>(){}*! \n#")


def test_no_skill_text_names_the_command_line_clients_download():
    """The step of a shell with a browser would come back with it, and a sandbox without one cannot finish it."""
    texts = [path for path in package_skills._SKILL_SRC.rglob("*.md")]
    assert texts
    assert [path.name for path in texts if "cloud download" in path.read_text(encoding="utf-8")] == []
    tools = (package_skills._SKILL_SRC / "references" / "tools.md").read_text(encoding="utf-8")
    section = tools.split("## Recover a stored original\n")[1].split("\n## ")[0]
    assert "[the upload block](upload-block.md)" in section and "```" not in section and "uvx" not in section
