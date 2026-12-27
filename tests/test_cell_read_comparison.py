"""Routing and counts for the optional in-worker comparison."""

import pytest


@pytest.fixture
def comparison():
    from evermatter import cell_read_comparison
    return cell_read_comparison


def _driver(module, tmp_path, **runtime):
    counters = module.Counters(tmp_path / module.FILE_NAME, "image-one")
    return module.Driver(counters, **{
        "moment": lambda: (1,),
        "idle": lambda: True,
        "admits": lambda: True,
        "ready": lambda: True,
        "clock": lambda: 10,
        **runtime,
    })


def _pair(module, other="second answer", **kwargs):
    ours = module.packet({"content": "first answer"}, [])
    theirs = module.packet({"content": other}, [])
    return module.Pair(module.PAGE, lambda: (ours, theirs), (1,), 11, **kwargs)


def test_first_difference_blocks_before_qualification(comparison, tmp_path):
    driver = _driver(comparison, tmp_path)
    assert driver.compare(_pair(comparison)).blocks
    assert not driver.counters.activate(comparison.PAGE)
    assert _driver(comparison, tmp_path).counters.closed(comparison.PAGE)
    assert not comparison.Counters(driver.counters.path, "image-two").closed(comparison.PAGE)


@pytest.mark.parametrize("confirm", [False, True])
def test_sample_closes_before_confirmation(comparison, tmp_path, confirm):
    driver = _driver(comparison, tmp_path)
    assert driver.counters.activate(comparison.PAGE)
    assert driver.counters.activate(comparison.RECORDS)

    def check_closed():
        assert not driver.active(comparison.PAGE)
        assert _driver(comparison, tmp_path).counters.closed(comparison.PAGE)
        assert driver.active(comparison.RECORDS)
        return _pair(comparison, "first answer" if confirm else "second answer").run()

    assert driver.compare(_pair(comparison, delivered=True, retry=check_closed)).blocks
    assert driver.active(comparison.PAGE) is confirm
    assert _driver(comparison, tmp_path).counters.active(comparison.PAGE) is confirm


def test_a_failed_block_write_keeps_the_route_closed(comparison, tmp_path, monkeypatch):
    driver = _driver(comparison, tmp_path)
    assert driver.counters.activate(comparison.PAGE)

    def fail(*args):
        raise OSError("synthetic filesystem failure")

    monkeypatch.setattr(comparison, "durable_json", fail)
    driver.compare(_pair(comparison))
    assert not driver.active(comparison.PAGE)


@pytest.mark.parametrize("failure", ["store_moved", "memory", "unavailable", "expired"])
def test_unjudgeable_pairs_never_read(comparison, tmp_path, failure):
    runtime = {
        "store_moved": {"moment": lambda: (2,)},
        "memory": {"admits": lambda: False},
        "unavailable": {"ready": lambda: False},
        "expired": {"clock": lambda: 12},
    }
    driver = _driver(comparison, tmp_path, **runtime[failure])

    def no_read():
        pytest.fail("the optional pair ran without admission")

    pair = comparison.Pair(comparison.PAGE, no_read, (1,), 11)
    assert driver.compare(pair).classes == (failure,)
    assert not driver.active(comparison.PAGE)


def test_sample_waits_for_idle_and_holds_one_slot(comparison, tmp_path):
    idle = False
    driver = _driver(comparison, tmp_path, idle=lambda: idle)
    assert driver.reserve(comparison.PAGE)
    assert not driver.reserve(comparison.RECORDS)
    driver.enqueue(_pair(comparison, "first answer"))
    driver.drain_sample()
    assert driver.pending is not None
    idle = True
    driver.drain_sample()
    assert driver.pending is None
    assert driver.counters.counts[comparison.PAGE, comparison.Verdict.SAME, comparison.Class.NONE] == 1


def test_home_withheld_verdict_blocks(comparison, tmp_path):
    driver = _driver(comparison, tmp_path)
    worker = comparison.packet({"content": "invented"}, [])
    engine = comparison.Copy(None, [], {"internal-mark": "withheld $.content"})
    pair = comparison.Pair(comparison.PAGE, lambda: (worker, engine), (1,), 11)
    assert driver.compare(pair).blocks
    assert "internal-mark" not in driver.counters.path.read_text()


def test_timeout_rest_uses_home_policy(comparison, tmp_path):
    driver = _driver(comparison, tmp_path)
    assert driver.counters.activate(comparison.PAGE)
    for _ in range(3):
        assert driver.active(comparison.PAGE)
        driver.engine_finished(comparison.PAGE, "engine_timeout")
    assert not driver.active(comparison.PAGE)


def test_night_copy_uses_its_own_scope(comparison, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from evermatter import cloud_origin

    observed = []

    def serve(attempt, command, root, arguments, scope):
        assert cloud_origin.current() is None
        assert attempt.shadow and not attempt.rehearsal
        assert scope is worker.owner
        attempt.note_receipt(root, event_type="disclosure", payload={"count": 1})
        observed.append(arguments)
        return {"content": "invented"}

    # Only the image lane's native entry point is supplied by the stand-in.
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    worker = comparison.Worker(
        tmp_path / "vault", None, "image-one", lambda: SimpleNamespace(ready=lambda: True), serve, "test",
    )
    monkeypatch.setattr(comparison.ReadRequest, "valid", lambda self, root: True)
    command = SimpleNamespace(name=comparison.PAGE)
    request = comparison.ReadRequest(command, {"path": "invented"}, object(), None, lambda reply, _: reply, worker.owner)
    result = worker.engine_copy(request)
    assert result.body is not None and len(result.marks) == 1
    assert observed == [{"path": "invented"}]


@pytest.mark.parametrize("night", [False, True])
def test_python_s_copy_has_time_beside_the_reserve_for_a_reply(comparison, tmp_path, monkeypatch, night):
    from time import monotonic
    from types import SimpleNamespace

    from evermatter import cell_traffic, request_budget, writer_lease
    from evermatter.cell_read_night import Night
    from evermatter.collection_store.runtime import StoreServer

    store = SimpleNamespace(manager=SimpleNamespace(_mutation_timeout_seconds=60))
    left = []

    def read(command, root, **arguments):
        # What a record query gets to reach the store (`read_beside`), and a page read to look its page up.
        entry = monotonic()
        left.append(StoreServer._deadlines(store, entry, request_budget.current_checkpoint())[2] - entry)
        with request_budget.leaving(request_budget.DELIVERY_RESERVE_SECONDS):
            left.append(request_budget.nearest_checkpoint().remaining())
        return {}

    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.setattr(comparison.ReadRequest, "valid", lambda self, root: True)
    monkeypatch.setattr(writer_lease, "invoke_command", read)
    traffic = cell_traffic.CellTraffic(tmp_path / "traffic.json")
    worker = comparison.Worker(tmp_path / "vault", traffic, "image-one", lambda: None, None, "test")
    request = comparison.ReadRequest(SimpleNamespace(name=comparison.RECORDS), {}, object(), None,
                                     lambda reply, _: reply, worker.owner)
    if night:
        sweep = Night(worker)
        monkeypatch.setattr(sweep, "_pair", lambda *_: worker.python(request))
        sweep._one(comparison.RECORDS)
    else:
        worker.python(request)
    assert len(left) == 2 and min(left) > 1
