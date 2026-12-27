"""Whether the list's copy of the count depends on which comes first: the page's delta or the question whose it is. A probe."""

from __future__ import annotations

import json

import pytest
from test_foreign_commits import (  # noqa: F401
    PAGE,
    REVISION,
    another_process,
    answer,
    coordinator_url,
    followed,  # noqa: F401
    identified,
    build_indexes,
    migrate_apply,
    put,
    rows,
    served,
    stored,
    store_thread_looks,
    vault,
    writer,
)

from evermatter import due_state, due_state_queue, save_door, save_protocol, save_settle
from evermatter.vault_store import write


@pytest.mark.parametrize("project", [True, False])
@pytest.mark.parametrize("first", ["delta", "question"])
def test_order(followed, writer, monkeypatch, first, project, capsys):  # noqa: F811
    root, _dropped = followed
    due_state.reconcile(root)
    due_state_queue.start(root)
    projection = due_state_queue._held(root)
    kept = []

    def drained() -> tuple:
        with projection.lock:
            assert projection.lock.wait_for(
                lambda: projection.done == projection.next_seq and projection.to_save is None and projection.saved == projection.taken, timeout=30)
        file = json.loads(due_state.state_path(root).read_text(encoding="utf-8"))
        return file["emission"]["writes"], due_state.emission_ledger(root)["writes"], sorted(file["categories"].get("ownership_review") or {})

    try:
        with projection.lock:
            assert projection.lock.wait_for(lambda: projection.publishes and not projection.lost, timeout=60)
        for name in ("Tide table", "Reef chart"):
            page = PAGE.format(name)
            text = identified(name)
            text = text.replace(b"---\n", b"---\nproject: harbour\n", 1) if project else text
            with another_process(monkeypatch, marked=True):
                write.commit(writer, put(page, text))
                with writer.handle.transaction() as tx:
                    [[revision]] = tx.execute(REVISION).fetchall()
                    result = {"terminal": {}, "intents": [{"wrote": [page], "created": [page], "governed": page}], "revision": revision}
                    tx.execute("INSERT INTO store_meta(key, value) VALUES (?, ?)", (
                        f"{save_settle.RESULT}{save_protocol.new_token()}", json.dumps(result)))
            steps = [lambda: (answer(root), store_thread_looks(root)), lambda page=page: save_door._ask_whose(root, page)]
            for step in steps if first == "delta" else reversed(steps):
                step()
                drained()
            kept.append(drained())
    finally:
        due_state_queue.stop(root)
    with capsys.disabled():
        print(f"\nPROBE first={first} project={project}: (copy in the list, count of record, pages asked about) after each save: {kept}")
