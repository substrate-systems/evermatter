"""Commands and the terminal UI keep the vault folder and the store together (make-vault-store-canonical, design D15).

Each case runs real processes in an empty home. No Evermatter server runs unless the case opens a chat, because a vault
on files needed none either.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest
from test_local_store_lease import Install, install  # noqa: F401

pytestmark = [pytest.mark.timeout(400),
              pytest.mark.skipif(sys.platform != "linux", reason="only a new vault on Linux brings its own coordinator")]


def _done(ran) -> str:
    assert ran.returncode == 0, ran.stdout + ran.stderr
    return ran.stdout


def _script(install: Install, code: str) -> str:  # noqa: F811
    return _done(subprocess.run([sys.executable, "-c", code], env=install.environment("script"), cwd=install.root,
                                capture_output=True, text=True, timeout=180))


def _file_of(install: Install, title: str) -> Path | None:  # noqa: F811
    return next((install.vault / "Sources").rglob(f"*{title.replace(' ', '-')}.md"), None)


def _read(install: Install, path: Path) -> str:  # noqa: F811
    return json.loads(_done(install.command("read_memory", str(path.relative_to(install.vault)))))["body"]


def _edit(path: Path, line: str) -> None:
    path.write_text(path.read_text(encoding="utf-8") + f"\n{line}\n", encoding="utf-8")


def test_a_command_writes_its_page_to_the_folder_and_shows_what_was_edited_by_hand(install):  # noqa: F811
    """Defect: a vault that only commands use kept every page out of its folder, and no command saw a hand edit."""
    _done(install.command("init", "--vault", str(install.vault)))
    install.save_by_command("copper kettle")

    page = _file_of(install, "copper kettle")
    assert page is not None and "The copper kettle is in the hall." in page.read_text(encoding="utf-8")

    _edit(page, "The otter sleeps in the blue canoe.")
    assert "blue canoe" in _read(install, page)
    written = install.vault / "Notes" / "Insights" / "by-hand.md"
    written.parent.mkdir(parents=True, exist_ok=True)
    written.write_text("---\ntype: insight\ntitle: By hand\n---\n\n# By hand\n\nThe walnut violin is upstairs.\n",
                       encoding="utf-8")
    assert "by-hand.md" in _done(install.command("search_memory", "Where is the walnut violin?"))

    # A step of the vault's owner commits pages outside any dispatched command.
    starter = install.vault / "index.md"
    _edit(starter, "A line of my own.")
    assert "A line of my own." in _read(install, starter)
    _done(install.command("init", "--vault", str(install.vault), "--force"))
    assert "A line of my own." not in starter.read_text(encoding="utf-8")


def test_the_next_process_writes_the_files_that_a_killed_one_left(install):  # noqa: F811
    _done(install.command("init", "--vault", str(install.vault)))
    _script(install, """
import os
from evermatter import product_invoke
from evermatter.vault_store import folder_side, projector
projector.Projector.start = lambda self: None  # killed before its first pass
folder_side.FolderSide.stop = lambda self: None
from evermatter.tui.backend import EvermatterBackend
backend = EvermatterBackend(); backend.resolve_vault(); backend.start_runtime()
backend.capture_thought("The green lamp is in the hall.", title="green lamp")
""")
    assert _file_of(install, "green lamp") is None

    _done(install.command("read_memory", "index.md"))

    page = _file_of(install, "green lamp")
    assert page is not None and "The green lamp is in the hall." in page.read_text(encoding="utf-8")


def test_the_terminal_ui_writes_each_page_soon_and_sees_a_hand_edit_while_it_stays_open(install):  # noqa: F811
    _done(install.command("init", "--vault", str(install.vault)))

    told = _script(install, """
import time
from pathlib import Path
from evermatter.tui.backend import EvermatterBackend
backend = EvermatterBackend(); root = backend.resolve_vault().root; backend.start_runtime()
backend.capture_thought("The green lamp is in the hall.", title="green lamp")
deadline = time.monotonic() + 30
while not (found := list((Path(root) / "Sources").rglob("*green-lamp.md"))) and time.monotonic() < deadline:
    time.sleep(0.1)
print("written while open", bool(found))
with found[0].open("a", encoding="utf-8") as page:
    page.write("\\nThe otter sleeps in the blue canoe.\\n")
time.sleep(2.5)
print("edit seen", "blue canoe" in backend.read_page(str(found[0].relative_to(root)))["body"])
""")

    assert "written while open True" in told and "edit seen True" in told, told


def test_the_first_request_of_a_chat_shows_what_was_edited_while_no_server_ran(install, monkeypatch):  # noqa: F811
    """Defect: the file watcher's first sweep ran beside the first requests, which answered without the edit."""
    _done(install.command("init", "--vault", str(install.vault)))
    install.save_by_command("copper kettle")
    page = _file_of(install, "copper kettle")
    _edit(page, "The otter sleeps in the blue canoe.")
    environment = install.environment
    # Without a watcher only the first request itself can take the edit in, however fast this computer is.
    monkeypatch.setattr(install, "environment", lambda role: environment(role) | {
        "EVERMATTER_DISABLE_FILE_WATCHER": "1"})

    async def first() -> str:
        async with install.chat("first") as chat:
            return await chat._call("read_page", {"page": str(page.relative_to(install.vault))})

    assert "blue canoe" in asyncio.run(first())


@pytest.mark.parametrize("service", [False, True], ids=["a command or the terminal UI", "a service"])
def test_a_look_at_the_folder_outlasts_a_job_that_holds_the_vault(install, service):  # noqa: F811
    """Defect: one look gave way to a job that held the vault for a moment, and the request answered without the edit."""
    _done(install.command("init", "--vault", str(install.vault)))
    install.save_by_command("copper kettle")
    _edit(_file_of(install, "copper kettle"), "The otter sleeps in the blue canoe.")

    told = _script(install, f"""
from pathlib import Path
from evermatter.vault_store import folder_side, importer, projector, read
from evermatter.tui.backend import EvermatterBackend
commit, refused = importer.Importer._run_in_turn, []
def busy_at_first(self, work):
    if len(refused) < 3:
        refused.append(1)
        raise projector.BoundaryBusy("another holder has the vault boundary")
    return commit(self, work)
backend = EvermatterBackend(); root = backend.resolve_vault().root
folder_side.of = lambda root, service=False: None  # this test looks itself
backend.start_runtime(); backend.read_page("index.md")  # from here on this process serves the store
importer.Importer._run_in_turn = busy_at_first
folder_side.FolderSide(Path(root), service={service}).take_in()
page = next((Path(root) / "Sources").rglob("*copper-kettle.md")).relative_to(root).as_posix()
print("refused", len(refused), "seen", "blue canoe" in backend.read_page(page)["body"])
""")

    assert "refused 3 seen True" in told, told


def test_an_open_chat_shows_a_hand_edit_while_another_process_holds_the_lease(install):  # noqa: F811
    """Defect: the file watcher did not ask the holder for the lease, so the edit was dropped for as long as it held it."""
    _done(install.command("init", "--vault", str(install.vault)))
    install.save_by_command("copper kettle")
    page = _file_of(install, "copper kettle")
    code = """
import sys
from evermatter.tui.backend import EvermatterBackend
backend = EvermatterBackend(); backend.resolve_vault(); backend.start_runtime()
backend.capture_thought("The green lamp is in the hall.", title="green lamp")
print("saved", flush=True)
sys.stdin.read()
"""

    async def exercise() -> None:
        async with install.chat("open") as chat:
            await chat.save("walnut chair")
            with subprocess.Popen([sys.executable, "-c", code], env=install.environment("idle"), cwd=install.root,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as idle:
                try:
                    assert "saved" in await asyncio.to_thread(idle.stdout.readline)
                    _edit(page, "The otter sleeps in the blue canoe.")
                    for _ in range(60):
                        shown = await chat._call("read_page", {"page": str(page.relative_to(install.vault))})
                        if "blue canoe" in shown:
                            break
                        await asyncio.sleep(0.5)
                    assert "blue canoe" in shown and idle.poll() is None, shown[:900]
                finally:
                    idle.stdin.close()

    asyncio.run(exercise())
