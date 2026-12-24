"""Bring the raw data out of a machine whose only way out is what a command prints.

``python -m user_cost.bundle pack OUT --to FILE`` packs the folder of the runs into one ``.tar.xz``: the manifest, the
plan, the pairs and the other ``.json`` and ``.jsonl`` files beside it, and every run, void ones too. Two things stay
behind on purpose. Of the replies only a few of those go along that differ from the base's by the judge of the product:
their hashes are in ``requests.jsonl``, and ``bundle.json`` in the archive has the verdict on all of them, found where all
of them were. Of a recording only ``recording.json`` goes along.

``python -m user_cost.bundle print FILE [N]`` prints how many parts there are, or part N.

``python -m user_cost.bundle join PARTS --to DIR`` puts printed parts together, in whatever order they come, checks every
hash of the manifest, and names each file that is missing, changed, or left out on purpose. The report reads ``DIR``.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import itertools
import json
import lzma
import re
import sys
import tarfile
from collections import Counter, defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .report import RUN_NAME, ReportError, check_run, judge_replies, load, read_bundle, read_manifest

#: Characters of base64 in one part, in lines that a terminal does not break. A part has to fit into one output of a session.
PART, LINE = 14_000, 120
#: Ends the name of a packed file whose lines stand as columns: numbers beside their own kind pack smaller.
COLUMNS = ".columns"
#: The two ways in which the lines were written.
_STYLES: tuple[dict[str, Any], ...] = ({}, {"separators": (",", ":")})
REPLIES = "a reply goes along only when the judge found a difference, and then a few for each arm, kind and block"
RECORDED = "only recording.json of a recording is packed"
STRANGE = "none of the agreed files"
_BLOCK = re.compile(
    r"BUNDLE-PART (\d+) of (\d+) whole ([0-9a-f]{64}) part ([0-9a-f]{64})\s*\n([A-Za-z0-9+/=\s]*?)\s*BUNDLE-END \1\b")
_HEAD = re.compile(r"BUNDLE-PART (\d+) of (\d+)")


class BundleError(ValueError):
    """The bundle cannot be made or put together."""


def _verdicts(out: Path) -> tuple[dict[str, Any], set[str]]:
    """The verdict on the replies of every run, and the names of the replies to keep."""
    try:
        judged, keep = judge_replies(load([out])["runs"])
    except ReportError as error:
        # What cannot be judged must still leave the machine.
        return {"judged": None, "not_judged": str(error)}, set()
    return {"judged": judged}, keep


def _choose(out: Path) -> tuple[list[str], dict[str, Any]]:
    """What goes into the archive, and ``bundle.json``: what stays behind, with its reason, and the verdicts."""
    if read_bundle(out) is not None:
        raise BundleError(f"{out} was joined from a bundle: pack the folder of the runs itself")
    verdicts, keep = _verdicts(out)
    taken: list[str] = []
    left: dict[str, str] = {}
    replies = 0
    for entry in sorted(out.iterdir()):
        name = entry.name
        if entry.is_file() and not entry.is_symlink():
            if entry.suffix in (".json", ".jsonl"):
                taken.append(name)
            else:
                left[name] = STRANGE
        elif entry.is_dir() and (RUN_NAME.fullmatch(name) or (entry / "recording.json").is_file()):
            recording = not RUN_NAME.fullmatch(name)
            for path in sorted(entry.rglob("*")):
                inside = path.relative_to(out).as_posix()
                if path.is_symlink() or not path.is_file():
                    continue
                if recording and inside != f"{name}/recording.json":
                    left[inside] = RECORDED
                elif not recording and path.parent == entry / "replies" and inside not in keep:
                    replies += 1
                else:
                    taken.append(inside)
        else:
            left[f"{name}/" if entry.is_dir() else name] = STRANGE
    return taken, {"form": 2, "left_out": left, "replies": {"left_out": replies, "why": REPLIES}, **verdicts}


def _column(values: list[Any]) -> Any:
    if all(type(value) is int for value in values):
        return ["steps", values[0], *(new - old for old, new in zip(values, values[1:], strict=False))]
    if all(isinstance(value, dict) for value in values) and all(list(value) == list(values[0]) for value in values):
        return {name: _column([value[name] for value in values]) for name in values[0]}
    return ["values", *values]


def _values(column: Any, count: int) -> list[Any]:
    if isinstance(column, dict):
        parts = {name: _values(inner, count) for name, inner in column.items()}
        return [{name: part[at] for name, part in parts.items()} for at in range(count)]
    return list(itertools.accumulate(column[1:])) if column[0] == "steps" else column[1:]


def _written(rows: list[Any], style: int) -> bytes:
    return "".join(json.dumps(row, **_STYLES[style]) + "\n" for row in rows).encode()


def fold(data: bytes) -> bytes | None:
    """The lines of a ``.jsonl`` as columns, or None when they would not come back byte for byte."""
    try:
        rows = [json.loads(line) for line in data.decode().splitlines()]
        style = next((style for style in range(len(_STYLES)) if rows and _written(rows, style) == data), None)
        if style is None:
            return None
        made = json.dumps({"rows": len(rows), "style": style, "column": _column(rows)}, separators=(",", ":")).encode()
        return made if unfold(made) == data else None
    except ValueError:
        return None


def unfold(data: bytes) -> bytes:
    found = json.loads(data)
    return _written(_values(found["column"], found["rows"]), found["style"])


def _kind(name: str) -> str:
    parts = name.removesuffix(COLUMNS).split("/")
    return "replies" if "replies" in parts else parts[-1]


def pack(out: Path, target: Path) -> dict[str, Any]:
    """Pack the folder of the runs. The same files give the same bytes."""
    out = Path(out)
    taken, about = _choose(out)
    by_kind: dict[str, list[bytes]] = defaultdict(list)
    plain = io.BytesIO()
    with tarfile.open(fileobj=plain, mode="w", format=tarfile.PAX_FORMAT) as archive:
        def put(name: str, data: bytes) -> None:
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o644
            archive.addfile(info, io.BytesIO(data))
            by_kind[_kind(name)].append(data)

        # Files of one kind stand together: they are alike, and pack better so.
        for name in sorted(taken, key=lambda name: (_kind(name), name)):
            data = (out / name).read_bytes()
            folded = fold(data) if name.endswith(".jsonl") else None
            put(name, data) if folded is None else put(name + COLUMNS, folded)
        put("bundle.json", json.dumps(about, sort_keys=True, ensure_ascii=False).encode())
    data = lzma.compress(plain.getvalue(), preset=9 | lzma.PRESET_EXTREME)
    with Path(target).open("xb") as stream:
        stream.write(data)
    return {
        "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), **about,
        "absent": [name for name in ("plan.jsonl", "pairs.jsonl") if name not in taken],
        "kinds": {kind: {"files": len(files), "bytes": sum(map(len, files)), "packed": len(lzma.compress(b"".join(files)))}
                  for kind, files in by_kind.items()},
    }


def parts(data: bytes) -> list[str]:
    """The parts as they are printed: a number, the hash of the whole, that of the part, and base64."""
    text = base64.b64encode(data).decode()
    whole = hashlib.sha256(data).hexdigest()
    pieces = [text[at:at + PART] for at in range(0, len(text), PART)]
    return ["\n".join([
        f"BUNDLE-PART {number} of {len(pieces)} whole {whole} part {hashlib.sha256(piece.encode()).hexdigest()}",
        *(piece[at:at + LINE] for at in range(0, len(piece), LINE)), f"BUNDLE-END {number}",
    ]) for number, piece in enumerate(pieces, 1)]


def assemble(text: str) -> tuple[bytes, list[str]]:
    """The archive out of whatever holds the printed parts, and remarks. Every part that is wrong is named at once."""
    found: dict[int, set[str]] = defaultdict(set)
    changed, wholes, count = set(), set(), 0
    # A copy can bring other line ends and an indent.
    text = "\n".join(line.strip() for line in text.splitlines())
    times = Counter(int(number) for number, _ in _HEAD.findall(text))
    for number, of, whole, digest, body in _BLOCK.findall(text):
        body = "".join(body.split())
        wholes.add(whole)
        count = max(count, int(of))
        if hashlib.sha256(body.encode()).hexdigest() == digest:
            found[int(number)].add(body)
        else:
            changed.add(int(number))
    count = max([count, *(int(of) for _, of in _HEAD.findall(text))], default=0)
    if not count:
        raise BundleError("there is no part of a bundle in it")
    if len(wholes) > 1:
        raise BundleError(f"the parts are of {len(wholes)} bundles: {', '.join(sorted(whole[:16] for whole in wholes))}")
    problems = [f"part {number} is given in two forms" for number, bodies in sorted(found.items()) if len(bodies) > 1]
    for number in range(1, count + 1):
        if number not in found:
            # One that came broken is changed or cut off; one without a head is not there.
            problems.append(f"part {number} is {'changed or cut off' if number in changed or times[number] else 'missing'}")
    if problems:
        raise BundleError("; ".join(problems))
    data = base64.b64decode("".join(next(iter(found[number])) for number in range(1, count + 1)), validate=True)
    if {hashlib.sha256(data).hexdigest()} != wholes:
        raise BundleError("every part is right and the whole is not: its hash is another one")
    return data, [f"part {number} is given {many} times" for number, many in sorted(times.items()) if many > 1]


def unpack(data: bytes, target: Path) -> dict[str, Any]:
    """Write the files into a new folder and check them against the manifest."""
    target = Path(target)
    if target.exists() and any(target.iterdir()):
        raise BundleError(f"{target} is not empty")
    target.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as archive:
        archive.extractall(target, filter="data")
    for path in sorted(target.rglob("*" + COLUMNS)):
        with path.with_name(path.name.removesuffix(COLUMNS)).open("xb") as stream:
            stream.write(unfold(path.read_bytes()))
        path.unlink()
    return check(target)


def check(folder: Path) -> dict[str, Any]:
    """Every hash of the manifest against the files that are there."""
    bundle = read_bundle(folder) or {"left_out": {}, "replies": {"left_out": 0, "why": REPLIES}}
    out: dict[str, Any] = {"runs": 0, "right": 0, "missing": [], "changed": [], "without_hash": [], "bundle": bundle}
    # A folder of pairs alone has no run and no manifest. The archive as a whole has its hash in any case.
    has_runs = (folder / "manifest.jsonl").is_file() or any(RUN_NAME.fullmatch(entry.name) for entry in folder.iterdir())
    for name, line in read_manifest(folder).items() if has_runs else ():
        found = check_run(folder / name, line, bundle)
        out["runs"] += 1
        if not (folder / name).is_dir():
            out["missing"].append(f"{name}/")
        bad = {file for key in ("missing", "changed") for file in found[key]}
        out["right"] += sum(file not in bad and (folder / name / file).is_file() for file in line.get("files") or {})
        for key in ("missing", "changed", "without_hash"):
            out[key] += [f"{name}/{file}" for file in found[key]]
    return out


def _by_reason(left: dict[str, str]) -> Iterable[str]:
    reasons: dict[str, list[str]] = defaultdict(list)
    for name, reason in sorted(left.items()):
        reasons[reason].append(name)
    for reason, names in reasons.items():
        yield f"left out on purpose, {reason}: {len(names)}"
        yield from (f"  {name}" for name in names)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m user_cost.bundle", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("pack", help="pack the folder of the runs")
    one.add_argument("out", type=Path)
    one.add_argument("--to", type=Path, required=True)
    one = commands.add_parser("print", help="how many parts there are, or one of them")
    one.add_argument("file", type=Path)
    one.add_argument("number", type=int, nargs="?")
    one = commands.add_parser("join", help="put printed parts together and check them")
    one.add_argument("parts", type=Path, nargs="+", help="files that hold printed parts, among whatever else")
    one.add_argument("--to", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        return {"pack": _pack, "print": _print, "join": _join}[args.command](args)
    except (BundleError, ReportError, OSError, lzma.LZMAError, tarfile.TarError) as error:
        print(f"bundle: {error}", file=sys.stderr)
        return 2


def _pack(args: argparse.Namespace) -> int:
    made = pack(args.out, args.to)
    print(f"{args.to}: {made['bytes']} bytes, sha256 {made['sha256']}, {len(parts(args.to.read_bytes()))} parts")
    print("kind of file: files, bytes, bytes when packed alone")
    for kind, row in sorted(made["kinds"].items(), key=lambda item: -item[1]["packed"]):
        print(f"  {kind}: {row['files']}, {row['bytes']}, {row['packed']}")
    for reason, count in sorted(Counter(made["left_out"].values()).items()):
        print(f"left out: {count}, {reason}")
    print(f"left out: {made['replies']['left_out']} replies, {REPLIES}")
    if made["judged"] is None:
        print(f"the replies are not judged: {made['not_judged']}")
    for name in made["absent"]:
        print(f"not there: {name}")
    return 0


def _print(args: argparse.Namespace) -> int:
    data = args.file.read_bytes()
    made = parts(data)
    if args.number is None:
        print(f"{len(made)} parts, {len(data)} bytes, sha256 {hashlib.sha256(data).hexdigest()}")
        return 0
    if not 1 <= args.number <= len(made):
        raise BundleError(f"there is no part {args.number}: they go from 1 to {len(made)}")
    print(made[args.number - 1])
    return 0


def _join(args: argparse.Namespace) -> int:
    data, remarks = assemble("\n".join(path.read_text(encoding="utf-8", errors="replace") for path in args.parts))
    found = unpack(data, args.to)
    for remark in remarks:
        print(remark)
    print(f"{found['runs']} runs in the manifest, {found['right']} files with the right hash")
    for name in found["without_hash"]:
        print(f"no hash in the manifest: {name}")
    print(f"left out on purpose, {found['bundle']['replies']['why']}: {found['bundle']['replies']['left_out']}")
    for line in _by_reason(found["bundle"]["left_out"]):
        print(line)
    for what in ("missing", "changed"):
        for name in found[what]:
            print(f"{what}: {name}")
    return 1 if found["missing"] or found["changed"] else 0


if __name__ == "__main__":
    sys.exit(main())
