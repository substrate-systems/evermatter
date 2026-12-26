set -eu
mkdir -p "$T/base"
cp -a src "$T/base/"
(cd "$T/base" && git apply -R -) <<'END_PRODUCTION_DIFF'
diff --git a/src/evermatter/due_state.py b/src/evermatter/due_state.py
index 6f6a0c8d22..3eb185dc82 100644
--- a/src/evermatter/due_state.py
+++ b/src/evermatter/due_state.py
@@ -4769,7 +4769,7 @@ def _rows_of_build(
 
     with call_spans.span("recall.due_state.verdicts", {"paths": len(build["asked"])}):
         try:
-            keep = egress_module.release_walk_filter(Path(vault_root), principal=who, purpose=purpose)
+            keep = egress_module.due_list_filter(Path(vault_root), principal=who, purpose=purpose)
         except Exception as error:  # noqa: BLE001
             log.debug("release filter unavailable; serving no due state", exc_info=True)
             raise _Undecided from error
@@ -5862,7 +5862,7 @@ def _served_entries_uncached(
         writer = bound_writer(vault_root)
         keep = (role_state.keep if role_state is not None else
                 writer._operation.allows_file if writer is not None else
-                egress_module.release_walk_filter(
+                egress_module.due_list_filter(
                     Path(vault_root), principal=principal, purpose=purpose
                 ))
     except Exception as error:  # noqa: BLE001
diff --git a/src/evermatter/governance/egress.py b/src/evermatter/governance/egress.py
index 9d5672d6dc..0eb9cdb50e 100644
--- a/src/evermatter/governance/egress.py
+++ b/src/evermatter/governance/egress.py
@@ -10657,6 +10657,24 @@ def _marker_owned_paths(vault_root: Path, policy: Policy) -> Callable[[str], boo
     return lambda rel_path: ownership.owned(vault_root, rel_path) is not None
 
 
+def due_list_filter(
+    vault_root: Path, *, principal: RequestPrincipal | None = None, purpose: str | None = None,
+) -> Any:
+    """Keep the strict walk where a stored item can be withheld even from the owner."""
+    from ..vault_store import read
+
+    who = principal if principal is not None else effective_principal()
+    policy = policy_module.load(vault_root)
+    if (policy.blocked or any(rule.audience == OWNER_AUDIENCE for rule in policy.rules)
+            or lifecycle.tombstoned_paths(vault_root)):
+        return release_walk_filter(vault_root, principal=who, purpose=purpose)
+    keep = restricted_release_filter(vault_root, principal=who, purpose=purpose)
+    if keep is not None or policy.empty:
+        return keep
+    # The governed walk also drops missing dependencies of findings that span several pages.
+    return lambda path: read.page_exists(vault_root, path)
+
+
 def restricted_release_filter(
     vault_root: Path,
     *,
diff --git a/src/evermatter/promotions.py b/src/evermatter/promotions.py
index caeb33653e..c04273a2de 100644
--- a/src/evermatter/promotions.py
+++ b/src/evermatter/promotions.py
@@ -668,7 +668,7 @@ def _told(
     from .governance.principal import effective_principal, request_scope
 
     try:
-        keep = egress_module.release_walk_filter(
+        keep = egress_module.due_list_filter(
             Path(vault_root), principal=principal, purpose=purpose
         )
     except Exception:  # noqa: BLE001 - a release plane that cannot decide serves nothing
END_PRODUCTION_DIFF
export PYTHONDONTWRITEBYTECODE=1
check=tests/test_start_reply_due_list.py
selection=full_owner_needs_no_release_decision_per_page
set +e
PYTHONPATH="$T/base/src" python -m pytest -q --tb=line "$check" -k "$selection" > "$T/red" 2>&1
red=$?
set -e
tail -12 "$T/red"
test "$red" -eq 1
test "$(grep -c '^FAILED .*test_full_owner_needs_no_release_decision_per_page.*AssertionError' "$T/red")" -eq 2
python -m pytest -q --tb=short "$check" -k "$selection"
mkdir -p "$T/instrument"
cat > "$T/instrument/sitecustomize.py" <<'PY'
import _thread
import functools
import importlib._bootstrap as boot
import os
import sys
import time

if path := os.environ.get("PROFILE_WINDOWS"):
    clock = time.perf_counter
    main = _thread.get_ident()
    original = boot._find_and_load
    output = open(path, "a", buffering=1)
    stack = []

    def record(kind, name, start, end, self_time):
        output.write(f"{kind} {name} {start:.9f} {end:.9f} {self_time:.9f}\n")

    def instrument(module):
        if getattr(module, "_timed_due_for_probe", False):
            return
        served = module.served

        @functools.wraps(served)
        def timed(*args, **kwargs):
            if not kwargs.get("last_build"):
                return served(*args, **kwargs)
            start = clock()
            try:
                return served(*args, **kwargs)
            finally:
                end = clock()
                record("due", "served", start, end, end - start)

        module.served = timed
        module._timed_due_for_probe = True

    def track(name, imp):
        if _thread.get_ident() != main:
            module = original(name, imp)
            if name == "evermatter.due_state":
                instrument(module)
            return module
        children = [0.0]
        stack.append(children)
        start = clock()
        try:
            module = original(name, imp)
            if name == "evermatter.due_state":
                instrument(module)
            return module
        finally:
            end = clock()
            elapsed = end - start
            stack.pop()
            if stack:
                stack[-1][0] += elapsed
            if elapsed >= 0.00005 or not stack:
                record("nested" if stack else "outer", name, start, end, elapsed - children[0])

    boot._find_and_load = track
PY
cat > "$T/rows.py" <<'PY'
import os, time, json, sys
from pathlib import Path
from evermatter import due_state as ds, request_budget, commands
from evermatter.governance.principal import local_owner_principal, request_scope
from evermatter.vault_store import mode, read
root = Path(os.environ["EVERMATTER_VAULT_PATH"])
assert mode.store_mode_active(root) == (sys.argv[1] == "store")
assert (Path(ds.__file__).resolve().is_relative_to(Path(os.environ["T"]))) == (sys.argv[2] == "before"), ds.__file__
who = local_owner_principal(surface="mcp")
t,c = time.perf_counter(),time.process_time()
with request_scope(who), request_budget.bound_to(600), request_budget.optional_read("due list", at_most=500), read.request_snapshot(root):
    found = ds._start_list(root, today=None, principal=who, purpose=None)
    wall,cpu = time.perf_counter()-t,time.process_time()-c
    print("LIST",*sys.argv[1:4],"wall",round(wall,4),"cpu",round(cpu,4),"rows",len(found.rows),flush=True)
    Path(sys.argv[4]).write_text(json.dumps([found.rows,found.promoted],sort_keys=True))
    assert sum(r["category"]=="prediction_window" for r in found.rows)==int(sys.argv[3])//5
os._exit(0)
PY
cat > tests/test_lane_measure.py <<'PY'
import collections
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from test_stdio_session_identity import (
    _in_connection, public_call, coordinator_url, store_vault, build_indexes, migrate_apply, stop_writer,
)
from test_vault_store_readers import restrict_external
from test_due_state_stale_reuse import _prediction, INSIGHTS
from evermatter import due_state, find
from evermatter.governance.principal import library_scope
from evermatter.vault_store import mode

T = Path(os.environ["T"])
N = 10000
KIND = "store"

def duration(windows):
    return sum(end - start for start, end in windows)

def clip(a, b, lo, hi):
    start, end = max(a, lo), min(b, hi)
    return [(start, end)] if end > start else []

def report(path, launch, start, end):
    rows = []
    for line in path.read_text().splitlines():
        kind, name, a, b, own = line.split()
        rows.append((kind, name, float(a), float(b), float(own)))
    outer = [(a, b) for kind, _, a, b, _ in rows if kind == "outer"]
    due = [
        window for kind, _, a, b, _ in rows if kind == "due"
        for window in clip(a, b, start, end)
    ]
    assert outer and len(due) == 1, (len(outer), due)

    def partition(label, lo):
        imports = duration(w for a, b in outer for w in clip(a, b, lo, end))
        overlap = duration(w for a, b in outer for c, d in due for w in clip(a, b, c, d))
        due_only = duration(due) - overlap
        total = end - lo
        print(f"PHASE {label} total={total:.6f} imports={imports:.6f} "
              f"due={due_only:.6f} rest={total-imports-due_only:.6f} "
              f"due_gross={duration(due):.6f}", flush=True)

    def rank(label, lo):
        times = collections.Counter()
        for kind, name, a, b, own in rows:
            if kind in {"outer", "nested"} and lo <= a <= b <= end:
                times[name] += own
        print("IMPORT_SELF", label, " ".join(
            f"{name}={seconds:.6f}" for name, seconds in times.most_common(10)
        ), flush=True)

    partition("launch", launch)
    partition("call", start)
    rank("launch", launch)
    rank("call", start)

@pytest.mark.timeout(5100)
def test_first(request, tmp_path, capsys):
    stored = KIND == "store"
    root = request.getfixturevalue("store_vault" if stored else "obligations_only")
    with capsys.disabled():
        print("SETUP", KIND, N, time.ctime(), flush=True)
    sample = root / _prediction(root, "p00000", check_by="2026-08-01")
    template = sample.read_text()
    for i in range(1, N):
        title = f"p{i:05}"
        content = template.replace("p00000", title)
        if i % 5:
            content = content.split("## Prediction")[0] + f"Ordinary note {i}.\n"
        (root / INSIGHTS / f"{title}.md").write_text(content)
    find.clear_cache()
    restrict_external(root, "tags: [secret]")
    if stored:
        with capsys.disabled():
            print("INDEX START", time.ctime(), flush=True)
            build_indexes(root)
            print("MIGRATE START", time.ctime(), flush=True)
            assert migrate_apply(root) == 0
            stop_writer()
            print("MIGRATE DONE", time.ctime(), flush=True)
    assert mode.store_mode_active(root) == stored
    with library_scope():
        data = due_state.reconcile(root)
    assert len(data["categories"]["prediction_window"]) == N // 5
    with capsys.disabled():
        print("READY", KIND, N, time.ctime(), due_state.state_path(root).stat().st_size, flush=True)
        for version in ("before", "after"):
            source = T / "base" / "src" if version == "before" else Path.cwd() / "src"
            env = dict(os.environ, EVERMATTER_VAULT_PATH=str(root),
                       EVERMATTER_CALL_LEDGER_DIR=str(tmp_path / f"ledger-{version}"))
            env.pop("EVERMATTER_SYNC_DUE_STATE_WARM", None)
            env["PYTHONPATH"] = str(source)
            subprocess.run([sys.executable, str(T / "rows.py"), KIND, version, str(N),
                            str(tmp_path / version)], env=env, check=True, timeout=600)
            windows = tmp_path / (version + ".windows")
            env["PYTHONPATH"] = os.pathsep.join((str(T / "instrument"), str(source)))
            env["PROFILE_WINDOWS"] = str(windows)

            async def first(client):
                start = time.perf_counter()
                result = await client.call_tool(*public_call("bootstrap", {}), raise_on_error=False)
                end = time.perf_counter()
                return start, end, result.structured_content or {}

            print("STDIO", KIND, N, version, flush=True)
            launch = time.perf_counter()
            start, end, reply = _in_connection(env, first)
            print("REPLY", reply.get("due_state"), reply.get("due_state_unavailable"), flush=True)
            report(windows, launch, start, end)
            if version == "after":
                assert reply["due_state"]["visible_outstanding"]["prediction_window"] == [N // 5, N // 5]
        assert (tmp_path / "before").read_bytes() == (tmp_path / "after").read_bytes()
        print("IDENTICAL", KIND, N, N // 5, flush=True)
PY
python -m pytest -vv -s tests/test_lane_measure.py --tb=short
