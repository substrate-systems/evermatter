"""The two forms of a vault, their copies, and the encoder that made their vectors."""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from user_cost import arms, encoder, plan, stores
from user_cost.box import environment

NOTES = 60
#: The first test that asks for the vaults waits until they are built.
pytestmark = pytest.mark.timeout(400)


@pytest.fixture(scope="session")
def built(tmp_path_factory) -> Path:
    """Both forms of one small vault. Building is slow, so the workers of one session share it."""
    pytest.importorskip("onnxruntime", reason="without the extra `embeddings-onnx` no page gets a vector")
    base = tmp_path_factory.getbasetemp()
    shared = base.parent if "PYTEST_XDIST_WORKER" in os.environ else base
    with (shared / "user-cost.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not (shared / "user-cost/store/store.json").exists():
            stores.build(shared / "user-cost", notes=NOTES, seed=7)
    return shared / "user-cost"


def said(built: Path, mode: str) -> dict:
    return json.loads((built / mode / "store.json").read_text())


def store_file(root: Path) -> Path:
    from evermatter.collection_store import connection

    return stores.state_directory(root) / connection.STORE_FILENAME


def test_both_forms_hold_the_same_pages(built):
    """Catches a migration that leaves a page behind, and a list of pages that the vault does not hold."""
    files, store = said(built, "files"), said(built, "store")
    assert (files["mode"], store["mode"]) == ("files", "store")
    assert {name: files[name] for name in files if name not in ("mode", "vectors")} == {
        name: store[name] for name in store if name not in ("mode", "vectors")}
    listed = {page["path"] for page in files["pages"]}
    assert len(listed) == files["notes"] == NOTES
    lying = {str(path.relative_to(built / "files/root/vault")) for path in (built / "files/root/vault").rglob("*.md")}
    assert listed <= lying
    with closing(sqlite3.connect(f"file:{store_file(built / 'store/root')}?mode=ro", uri=True)) as link:
        held = {path for (path,) in link.execute("SELECT path FROM store_pages")}
    assert listed <= held, sorted(listed - held)[:5]
    # The product takes a save of an insight only in a folder of notes, and Rust only on a page that cites no Source.
    assert {path.removeprefix("Knowledge Base/").rpartition("/")[0] for path in listed} == set(stores.FOLDERS)
    assert [page["cites"] for page in files["pages"]] == [number % 2 == 0 for number in range(NOTES)]


def test_a_plan_asks_for_what_the_vault_holds(built):
    """Catches searches for words that stand in no page, and edits of a line that a page does not have once."""
    told = said(built, "store")
    bodies = {page["path"]: (built / "files/root/vault" / page["path"]).read_text() for page in told["pages"]}
    assert all(bodies[page["path"]].count(page["line"]) == 1 for page in told["pages"])
    asked = [line for line in plan.make(told, 7, burst_each=5) if line["kind"] == "search"]
    assert asked and all(any(word in body for body in bodies.values()) for line in asked
                         for word in line["arguments"]["query"].split())


def test_a_word_stands_in_some_pages_and_rows_and_not_in_all():
    """Catches a vault in which every search and every filter finds nothing, or everything."""
    lines = stores.sentences(3000, 7)
    assert lines == stores.sentences(3000, 7) != stores.sentences(3000, 8) and len(set(lines)) == 3000
    share = {word: sum(word in line for line in lines) / 3000 for word in stores.words()}
    assert 0.02 < min(share.values()) < max(share.values()) < 0.6, share
    for collection in stores.COLLECTIONS:
        made = stores.rows(collection)
        assert sorted(row[collection["number"]] for row in made) == list(range(1, stores.ROWS + 1))
        assert {row[collection["text"]] for row in made} == set(stores.words())


def test_the_line_of_a_page_is_prose_that_stands_once():
    """Catches an edit that would meet a link, a heading, or two places."""
    body = "\n# Walk about\n\nA line that stands twice.\n\nA line that stands once.\n\nA line that stands twice.\nSee [[one page]] too.\n"
    assert stores.line_of(body) == "A line that stands once."
    with pytest.raises(RuntimeError, match="only once"):
        stores.line_of("# Walk about\n\n- a list that has no prose\n")


def test_both_forms_have_a_vector_for_every_page(built):
    """Catches a vault whose vectors are still being made when it is copied: each arm would then do that work anew."""
    for mode in stores.MODES:
        root = built / mode / "root"
        assert stores.owed(root) == {}
        assert said(built, mode)["vectors"] == stores.vectors(root) >= NOTES
        have = set()
        for path in stores.databases(root):
            if path.name.startswith(".embeddings"):
                with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as link:
                    have |= {name for (name,) in link.execute("SELECT DISTINCT file_path FROM chunks")}
        missing = {page["path"] for page in said(built, mode)["pages"]} - have
        assert not missing, (mode, sorted(missing)[:5])


def test_a_page_whose_vectors_were_never_compared_is_owed(tmp_path):
    """Catches a store that seems to rest while a search still says that it is starting up."""
    (tmp_path / "state").mkdir()
    with closing(sqlite3.connect(tmp_path / "state/collections.sqlite")) as link:
        link.execute("CREATE TABLE store_pages (path TEXT)")
        link.executemany("INSERT INTO store_pages VALUES (?)", [
            ("Knowledge Base/Notes/one.md",), ("Knowledge Base/Notes/two.md",), ("Knowledge Base/_Schema/roles.yaml",)])
        link.commit()
    assert stores.owed(tmp_path) == {"unstamped": 2}
    with closing(sqlite3.connect(tmp_path / "state/.embeddings.sqlite")) as link:
        link.execute("CREATE TABLE store_page_vectors (file_path TEXT, owed INTEGER)")
        link.execute("INSERT INTO store_page_vectors VALUES ('Knowledge Base/Notes/one.md', 0)")
        link.commit()
        assert stores.owed(tmp_path) == {"unstamped": 1}
        link.execute("INSERT INTO store_page_vectors VALUES ('Knowledge Base/Notes/two.md', 1)")
        link.commit()
    assert stores.owed(tmp_path) == {"vectors": 1}


def test_only_the_store_form_has_a_store(built):
    assert store_file(built / "store/root").is_file()
    assert not store_file(built / "files/root").exists()


def test_a_copy_begins_with_the_same_bytes_and_belongs_to_its_place(built):
    """Catches a copy whose state still belongs to the built vault: the product would refuse it or build it anew."""
    place = f"test-{os.getpid()}"
    try:
        root = stores.lay_out(built, "store", place)
        assert root == stores.LIVE / place
        first = store_file(root).read_bytes()
        assert first == store_file(built / "store/root").read_bytes()
        bound = json.loads((stores.state_directory(root) / ".state-migration.json").read_text())
        assert bound["vault_identity"] == stores.state_directory(root).name
        (root / "vault/left-by-a-run.md").write_text("a line")
        store_file(root).write_bytes(b"used")
        assert stores.lay_out(built, "store", place) == root
        assert store_file(root).read_bytes() == first and not (root / "vault/left-by-a-run.md").exists()
        server = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", root / "vault"])
        try:
            with pytest.raises(RuntimeError, match="still serves"):
                stores.lay_out(built, "store", place)
        finally:
            server.kill()
            server.wait()
    finally:
        shutil.rmtree(stores.LIVE / place, ignore_errors=True)


def test_a_fresh_store_rests_before_it_is_asked(monkeypatch, tmp_path):
    """Catches a build that asks a store all the time while it still derives: each question delays that, and the build of a
    large vault then gives up."""
    course = []
    arm = SimpleNamespace(root=tmp_path, start=lambda box: course.append("start"), stop=lambda: course.append("stop"),
                          processes=lambda: {})
    monkeypatch.setattr(stores, "rest", lambda root, **more: course.append("rest"))
    monkeypatch.setattr(arms, "answered", lambda arm, request, seconds=0: course.append((request["tool"], seconds)))
    stores._served(arm, stores.warm)
    asked = [(tool, stores.REST_SECONDS) for tool in ("recall_context", "search_memory")]
    assert course == ["start", "rest", *asked, "rest", "stop"]


def test_a_vault_is_never_built_over_another(built):
    with pytest.raises(FileExistsError):
        stores.build(built, notes=NOTES, seed=7)


def test_a_store_that_owes_work_is_not_at_rest(tmp_path):
    """Catches a wait that ends while vectors are owed."""
    (tmp_path / "state/one").mkdir(parents=True)
    (tmp_path / "vault").mkdir()
    with closing(sqlite3.connect(tmp_path / "state/one/.embeddings.sqlite")) as link, link:
        link.execute("CREATE TABLE store_page_vectors (file_path TEXT, owed INTEGER)")
        link.execute("INSERT INTO store_page_vectors VALUES ('a', 1), ('b', 0)")
    assert stores.owed(tmp_path) == {"vectors": 1}
    with pytest.raises(TimeoutError, match="vectors"):
        stores.rest(tmp_path, seconds=0.5, still=0.1)
    with closing(sqlite3.connect(tmp_path / "state/one/.embeddings.sqlite")) as link, link:
        link.execute("UPDATE store_page_vectors SET owed = 0")
    assert stores.rest(tmp_path, seconds=5, still=0.3) >= 0.3


def test_the_module_in_a_release_waits_for_the_program(tmp_path):
    """Catches a module that brings the program's encoder into a process that has none, such as the launcher."""
    encoder.install(tmp_path, encoder.small())
    code = f"""
import site, sys
before = set(sys.modules)
site.addsitedir({str(tmp_path)!r})
print(sorted(name for name in set(sys.modules) - before if name.startswith(("evermatter", "numpy", "onnx"))))
from evermatter import embedding_backend, recall_space
print(recall_space.DECLARED_DIMS[{encoder.model_name(encoder.WIDTH)!r}], "onnx" in sys.modules)
"""
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                          env=environment())
    assert done.stdout.splitlines() == ["[]", "1024 False"]


def test_the_cost_of_a_model_is_the_difference_of_medians(monkeypatch, tmp_path):
    """Catches a cost taken from the wrong process, or with the models the wrong way round."""
    sizes = {("tiny", "worker"): [100, 104, 90], ("tiny", "engine"): [10, 12, 11],
             ("served", "worker"): [700, 650, 710], ("served", "engine"): [610, 612, 611]}
    models = {"tiny": tmp_path / "tiny", "served": tmp_path / "served"}
    for folder in models.values():
        folder.mkdir()
        (folder / "weights").write_text(folder.name)
    from user_cost import sampler

    class Arm:
        def __init__(self, name, root, *, engine, model):
            self.model, self.role = model.name, "engine" if name == "mix" else "worker"
            assert (engine is None) == (name != "mix")

        def start(self, box):
            pass

        stop = lambda self: None  # noqa: E731

        def processes(self):
            return {"worker": ("worker", self.model), "engine": ("engine", self.model)}

        def ask(self, request):
            return {"status": "ok", "by": "python", "why": None, "reply": {"hits": []}}

    def fake_build(out, **given):
        (out / "store").mkdir(parents=True)
        (out / "store/store.json").write_text(json.dumps({"words": ["kelp"]}))

    monkeypatch.setattr(encoder, "WORK", tmp_path)
    monkeypatch.setattr(stores, "build", fake_build)
    monkeypatch.setattr(stores, "lay_out", lambda folder, mode, place: tmp_path)
    monkeypatch.setattr(arms, "make", Arm)
    monkeypatch.setattr(sampler, "process", lambda pid, role: {"private": sizes[(pid[1], role)].pop(0)})
    found = encoder.cost(models["served"], Path("engine"), 3, tiny=models["tiny"])
    assert found["worker"]["more"] == 600 and found["engine"]["more"] == 600
    assert found["encoder_sha256"] == encoder.sha256(models["served"]) != encoder.sha256(models["tiny"])
