"""Check the replay journal and exercise stop, restart and cleanup on an invented runner fixture."""

import collections
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "tool"))
from evidence import PRIMARY, entries, full, read, selected


def event(message):
    print(message, flush=True)


def until(predicate, seconds, message):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if result := predicate():
            return result
        time.sleep(0.25)
    raise AssertionError(message)


def descendants(parent):
    found = set()
    queue = [parent]
    while queue:
        pid = queue.pop()
        try:
            children = Path(f"/proc/{pid}/task/{pid}/children").read_text()
        except FileNotFoundError:
            continue
        queue.extend(map(int, children.split()))
        found.add(pid)
    return found


def managers(parent):
    for pid in descendants(parent):
        try:
            fields = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if b"--worker-python" in fields and b"read-door-test" in fields:
            yield pid


def install_fault(page):
    # Reuse the release's native integration test's engine-reply injection point.
    source = HERE / "tool" / "replay_boot.py"
    source.write_text(source.read_text() + f"""
if "evermatter.read_door_process" in sys.orig_argv:
    import dataclasses
    from evermatter.read_engine_client import ReadEngineClient
    ask = ReadEngineClient.request

    def request(self, operation, arguments, **options):
        answer = ask(self, operation, arguments, **options)
        if arguments.get("page") == {page!r} and answer.reply is not None and "body" in answer.reply:
            return dataclasses.replace(answer, reply={{**answer.reply, "body": "A planted change in the fixture reply."}})
        return answer

    ReadEngineClient.request = request
""")


def prove(version):
    tool = [str(HERE / "night.sh")]
    work = HERE / "night"
    report = HERE / "night.out"
    active = None
    namespaces = set()

    def night(command, *args, check=True):
        began = time.monotonic()
        done = subprocess.run([*tool, command, version, *args], check=check)
        event(f"DURATION {command} {time.monotonic() - began:.1f} s, exit {done.returncode}")
        return done

    def journal():
        values = list(entries(work, read(work / "cohort.json")["key"]).values())
        originals = [row for row in values if full(row)]
        slots = {(row["command"], row["request"], row["repeat"]) for row in originals}
        assert len(slots) == len(originals), "the same request and repeat slot received credit twice"
        return values, slots

    def counts(values):
        return collections.Counter(row["command"] for row in selected(values)
                                   if full(row) and row["verdict"] == "same")

    def readiness(offset, count):
        return sum(" DOOR_READY " in line for line in report.read_text()[offset:].splitlines()) >= count

    def start():
        process = subprocess.Popen([*tool, "start", version, "8"])
        return process

    def get_manager(process):
        def find():
            if process.poll() is not None:
                raise AssertionError(f"piece exited before its proof checkpoint ({process.returncode})")
            return next(managers(process.pid), None)
        pid = until(find, 100, "manager never appeared")
        namespaces.add(os.readlink(f"/proc/{pid}/ns/pid"))
        return pid

    def reached(process, target):
        if process.poll() is not None:
            raise AssertionError(f"piece ended early ({process.returncode})")
        values, _ = journal()
        return min(counts(values).get(command, 0) for command in PRIMARY) >= target

    def ready_stamp(offset, last=False):
        ready_lines = [line for line in report.read_text()[offset:].splitlines() if " DOOR_READY " in line]
        return ready_lines[-1 if last else 0]

    def clean():
        left = []
        leaked_mounts = []
        for pid_dir in Path("/proc").glob("[0-9]*"):
            try:
                if os.readlink(pid_dir / "ns/pid") in namespaces:
                    left.append(pid_dir.name)
                mounts = (pid_dir / "mountinfo").read_text()
                if any(str(path) in mounts for path in (work, HERE / "rehearsal-work")):
                    leaked_mounts.append(pid_dir.name)
            except OSError:
                continue
        assert not left and not leaked_mounts, (left, leaked_mounts)
        assert not (work / "copy").exists() and not (HERE / "rehearsal-work" / "copy").exists()
        event("CLEANUP 0 replay processes, 0 replay mounts, 0 copy directories")

    def trace():
        for path in (report, HERE / "rehearsal.out"):
            if path.exists():
                event("\n".join(path.read_text().splitlines()[-32:]))
        for path in sorted(work.glob("copy/service/logs/*.log")) + sorted(work.glob("diagnostics/*.log")):
            event(f"=== {path.name}\n" + "\n".join(path.read_text(errors="replace").splitlines()[-20:]))
        for path in sorted(HERE.glob("*/failed-start/*")):
            event(f"=== {path.relative_to(HERE)}\n" + "\n".join(path.read_text(errors="replace").splitlines()[-150:]))

    try:
        night("rehearse")
        first = len(report.read_text())
        waiting_since = time.monotonic()
        start_at = int(time.time()) + 6
        os.environ["NIGHT_START_AT"] = f"@{start_at}"
        active = start()
        time.sleep(2)
        assert active.poll() is None and not list(managers(active.pid)) and not readiness(first, 1)
        killed = get_manager(active)
        assert time.time() >= start_at
        event(f"FOREGROUND WAIT {time.monotonic() - waiting_since:.2f} s from start call to manager, none before the window")
        until(lambda: readiness(first, 1) and reached(active, 12), 150, "first piece did not compare")
        event(ready_stamp(first))
        event(f"BEFORE KILL {dict(counts(journal()[0]))}")
        os.kill(killed, signal.SIGKILL)
        # Wait for the old PID to disappear before looking for the new manager.
        until(lambda: not Path(f"/proc/{killed}").exists(), 80, "killed manager was not reaped")
        restarted = get_manager(active)
        assert restarted != killed and len(namespaces) == 2, "restart must use a fresh namespace"
        until(lambda: readiness(first, 2) and reached(active, 72), 230, "replacement did not continue")
        event(ready_stamp(first, last=True))
        night("watch", check=False)
        night("stop")
        active.wait(timeout=115)
        before, slots_before = journal()
        event(f"AFTER STOP {dict(counts(before))}")
        said = report.read_text()[first:]
        assert (said.count(" RESTART "), said.count(" PIECE_AGAIN ")) == (1, 1), "one refused start, then one restart"

        second = len(report.read_text())
        began = time.monotonic()
        active = start()
        get_manager(active)
        until(lambda: readiness(second, 1) and reached(active, 205), 345, "resumed piece missed comparison targets")
        night("watch", check=False)
        night("stop")
        active.wait(timeout=115)
        elapsed = time.monotonic() - began
        after, slots_after = journal()
        assert slots_before < slots_after, "resumed piece lost committed slots"
        event(ready_stamp(second))
        for command in PRIMARY:
            equal = [row for row in after if row["command"] == command and full(row) and row["verdict"] == "same"]
            variety = len({row["request"] for row in equal})
            assert len(equal) >= 200 and variety >= 50, (command, len(equal), variety)
            assert not [row for row in after if row["command"] == command and row.get("blocks")]
            added = len(equal) - counts(before)[command]
            event(f"PROVEN {command} {len(equal)} full equal, {variety} distinct, "
                  f"{added} added in {elapsed:.2f} s after resume ({added * 60 / elapsed:.2f} / min)")
        event(f"CONTINUITY {len(slots_before)} retained originals, {len(slots_after) - len(slots_before)} new originals, 0 duplicate slots")

        fixture = Path(os.environ["NIGHT_REHEARSAL_FIXTURE"])
        page = json.loads((fixture / "requests.jsonl").read_text().splitlines()[0])["arguments"]["page"]
        install_fault(page)
        fault = night("rehearse", check=False)
        assert fault.returncode != 0, "a planted blocking difference passed rehearsal"
        rehearsal = HERE / "rehearsal-work"
        rows = list(entries(rehearsal, read(rehearsal / "cohort.json")["key"]).values())
        changed = [row for row in rows if row.get("verdict") == "differs"]
        assert len(changed) == 1 and full(changed[0]) and changed[0]["blocks"], changed
        assert sum(bool(row.get("blocks")) for row in rows) == 1
        assert "PRIMARY_BLOCKED" in (HERE / "rehearsal.out").read_text()
        event("PLANTED 1 full difference, 1 blocking, rehearsal failed as expected")

        if baseline := os.environ.get("NIGHT_COUNT_BASELINE"):
            code = """
import runpy, sys
from pathlib import Path
assert runpy.run_path(sys.argv[1])["report"]([Path(sys.argv[2])], minimum=1, distinct=1)
print("RED old counter accepted the real blocking difference")
"""
            old = Path(baseline)
            placed = HERE / "count-before.py"
            placed.write_bytes(old.read_bytes())
            try:
                subprocess.run([sys.executable, "-IB", "-c", code, str(placed), str(rehearsal)], check=True)
            finally:
                placed.unlink()
        night("expire")
        clean()
    except Exception:
        trace()
        raise
    finally:
        if active is not None and active.poll() is None:
            night("stop", check=False)
            try:
                active.wait(timeout=115)
            except subprocess.TimeoutExpired:
                active.terminate()
        night("expire", check=False)


if __name__ == "__main__":
    prove(sys.argv[1])
