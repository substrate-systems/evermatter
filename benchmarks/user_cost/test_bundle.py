from __future__ import annotations

import json
import random

import pytest
from user_cost import bundle, report
from user_cost.test_report import Made, _pairs, _reply


@pytest.fixture
def packed(tmp_path):
    """Two blocks with a void run and one that broke off, a reply of mix that differs, a recording and a stray folder."""
    made = Made(tmp_path / "set")
    made.block(1, change={"mix": {"replies": {3: _reply("page_read", "another text")}},
                          "service": {"more": {"valid": False, "why_not": ["another process ran"]}}})
    made.run("engine", 2, broke=True)
    folder = made.done()
    (folder / "plan.jsonl").write_text('{"n": 1}\n')
    (folder / "pairs.jsonl").write_text("".join(json.dumps(line) + "\n" for line in _pairs({"search": 0.5})))
    recording = folder / "recording-1"
    recording.mkdir()
    (recording / "recording.json").write_text("{}")
    (recording / "frames.jsonl").write_text("frame\n" * 1_000)
    (folder / "vaults").mkdir()
    (folder / "vaults" / "page.md").write_text("a page")
    target = tmp_path / "runs.tar.xz"
    return folder, target, bundle.pack(folder, target)


def _files(folder):
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def _long(count=3):
    """Bytes that no packing makes smaller, for ``count`` parts."""
    return random.Random(1).randbytes(bundle.PART * 3 // 4 * count - 100)


def test_packed_printed_joined_and_equal(tmp_path, packed, capsys):
    folder, target, _ = packed
    assert bundle.main(["print", str(target)]) == 0
    count = int(capsys.readouterr().out.split()[0])
    assert count == len(bundle.parts(target.read_bytes())) >= 1
    printed = []
    for number in range(count, 0, -1):
        assert bundle.main(["print", str(target), str(number)]) == 0
        # As a session shows it: indented, with other line ends, among other words.
        printed.append("Output:\r\n" + capsys.readouterr().out.replace("\n", "\r\n  ") + "done")
        (tmp_path / f"part-{number}").write_text(printed[-1])
    joined = tmp_path / "joined"
    parts = [str(tmp_path / f"part-{number}") for number in range(count, 0, -1)]
    assert bundle.main(["join", *parts, "--to", str(joined)]) == 0
    words = capsys.readouterr().out
    before, after = _files(folder), _files(joined)
    about = json.loads(after.pop("bundle.json"))
    left = about["left_out"]
    assert after and all(before[name] == data for name, data in after.items())
    # Nothing is lost without a word.
    gone = set(before) - set(after)
    replies = {name for name in gone if "/replies/" in name}
    assert gone - replies == {name for name in left if not name.endswith("/")} | {"vaults/page.md"}
    assert len(replies) == about["replies"]["left_out"] == 8 * 100 - 3 and f"{8 * 100 - 3}" in words
    assert left["vaults/"] == bundle.STRANGE and left["recording-1/frames.jsonl"] == bundle.RECORDED
    assert "recording-1/recording.json" in after and "  recording-1/frames.jsonl" in words
    # The void run and the one that broke off are in it.
    assert "1-3-service/samples.jsonl" in after and "2-1-engine/samples.jsonl" in after
    # The judge finds reply 3 of mix wrong, so it is there with those that it was held against, and no other one.
    assert {name for name in after if "/replies/" in name} == {
        f"{run}/replies/3.json" for run in ("1-4-mix", "1-1-worker", "1-6-worker-again")}
    assert about["judged"]["mix"]["page_read"]["wrong"] == 1


def test_the_report_of_the_joined_folder_is_the_report_of_the_first(tmp_path, packed):
    folder, target, _ = packed
    bundle.unpack(target.read_bytes(), tmp_path / "joined")
    node = {"values": {name: 1 for name in ("memory", "cores", "disk_cells", "shared_weights", "job.memory", "job.cores",
                                           "request.cores", "least.memory", "least.cores")}, "sources": {}}
    first, second = (report.make(report.load([place]), node, []) for place in (folder, tmp_path / "joined"))
    assert first["wrong_replies"] == second["wrong_replies"] and first["wrong_replies"]["mix"]["page_read"]["wrong"] == 1
    for name in ("sizes", "decisions", "served"):
        assert first[name] == second[name]


def test_packing_is_repeatable_and_never_writes_over(tmp_path, packed):
    folder, target, made = packed
    assert bundle.pack(folder, tmp_path / "again.tar.xz")["sha256"] == made["sha256"]
    with pytest.raises(FileExistsError):
        bundle.pack(folder, target)
    assert made["absent"] == [] and made["kinds"]["samples.jsonl"]["files"] == 8
    assert made["kinds"]["replies"]["files"] == 3


@pytest.mark.parametrize("text", [
    '{"t": 1, "v": null}\n{"t": 5, "v": 2.5}\n', '{"a":{"b":1,"c":[1]},"d":true}\n{"a":{"b":7,"c":[]},"d":false}\n',
    '{"stat": {"x": 1}}\n{"stat": {"y": 1}}\n', '{"word": "\\u00e4"}\n', '{"n": 1}\n' * 3,
])
def test_lines_come_back_from_columns_byte_for_byte(text):
    folded = bundle.fold(text.encode())
    assert folded is not None and bundle.unfold(folded) == text.encode()


@pytest.mark.parametrize("text", ["", "frame\n", '{"a": 1}', '{"a":  1}\n', '{"word": "\u00e4"}\n', "\xff"])
def test_what_would_not_come_back_stays_as_it_is(text):
    assert bundle.fold(text.encode("latin-1") if text == "\xff" else text.encode()) is None


def test_columns_are_smaller():
    rows = [{"t": n * 100_000_000, "charge": 4096 * (90_000 + n % 7), "same": n % 3} for n in range(3_000)]
    data = "".join(json.dumps(row) + "\n" for row in rows).encode()
    assert len(bundle.lzma.compress(bundle.fold(data))) < len(bundle.lzma.compress(data)) / 1.5


def test_parts_come_in_any_order_and_fit_one_output_of_a_session():
    data = _long()
    made = bundle.parts(data)
    assert len(made) == 3
    assert all(len(part) < 15_000 for part in made)
    assert bundle.assemble("\n".join(reversed(made))) == (data, [])
    assert bundle.assemble("\n".join([*made, made[1]])) == (data, ["part 2 is given 2 times"])


def _one_letter(part):
    head, first, rest = part.split("\n", 2)
    return "\n".join([head, ("B" if first[0] == "A" else "A") + first[1:], rest])


@pytest.mark.parametrize(("break_", "words"), [
    (lambda made: [made[0], made[2]], "part 2 is missing"),
    (lambda made: [made[0], made[1]], "part 3 is missing"),
    (lambda made: [made[0], _one_letter(made[1]), made[2]], "part 2 is changed or cut off"),
    (lambda made: [made[0], made[1][:500], made[2]], "part 2 is changed or cut off"),
    (lambda made: [made[0], made[1], bundle.parts(_long(2))[1]], "of 2 bundles"),
    (lambda made: ["nothing"], "no part"),
])
def test_a_part_that_is_missing_or_changed_is_named(break_, words):
    with pytest.raises(bundle.BundleError, match=words):
        bundle.assemble("\n".join(break_(bundle.parts(_long()))))


def test_a_changed_part_that_came_right_a_second_time_does_no_harm():
    made = bundle.parts(_long())
    assert bundle.assemble("\n".join([made[0], _one_letter(made[1]), made[2], made[1]]))[0] == _long()


def test_missing_and_changed_files_are_named(tmp_path, packed, capsys):
    folder, _, _ = packed
    (folder / "1-1-worker" / "cpu.jsonl").write_text("{}\n")
    (folder / "1-1-worker" / "stat.jsonl").unlink()
    bundle.pack(folder, tmp_path / "bad.tar.xz")
    (tmp_path / "all").write_text("\n".join(bundle.parts((tmp_path / "bad.tar.xz").read_bytes())))
    call = ["join", str(tmp_path / "all"), "--to", str(tmp_path / "joined")]
    assert bundle.main(call) == 1
    words = capsys.readouterr().out
    # What cannot be judged leaves the machine all the same, and says so.
    assert "cpu.jsonl is changed" in json.loads((tmp_path / "joined" / "bundle.json").read_text())["not_judged"]
    assert "changed: 1-1-worker/cpu.jsonl" in words and "missing: 1-1-worker/stat.jsonl" in words
    # A folder that holds something is never written into.
    assert bundle.main(call) == 2
    # A joined folder has too few replies to be judged again, so it is never packed as if it were the first.
    with pytest.raises(bundle.BundleError, match="joined"):
        bundle.pack(tmp_path / "joined", tmp_path / "second.tar.xz")


def test_a_folder_of_pairs_alone_comes_out_and_runs_without_a_manifest_do_not(tmp_path, packed):
    """Catches pairs that a session cannot give out because it made no run, and runs whose manifest is lost unseen."""
    folder, _, _ = packed
    alone = tmp_path / "alone"
    alone.mkdir()
    (alone / "pairs.jsonl").write_bytes((folder / "pairs.jsonl").read_bytes())
    bundle.pack(alone, tmp_path / "alone.tar.xz")
    found = bundle.unpack((tmp_path / "alone.tar.xz").read_bytes(), tmp_path / "joined")
    assert found["runs"] == 0 and (tmp_path / "joined/pairs.jsonl").read_bytes() == (alone / "pairs.jsonl").read_bytes()
    (folder / "manifest.jsonl").unlink()
    bundle.pack(folder, tmp_path / "lost.tar.xz")
    with pytest.raises(report.ReportError, match="manifest"):
        bundle.unpack((tmp_path / "lost.tar.xz").read_bytes(), tmp_path / "lost")
