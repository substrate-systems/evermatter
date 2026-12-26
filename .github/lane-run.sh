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
set +e
PYTHONPATH="$T/base/src" python -c 'import evermatter; print("BEFORE", evermatter.__file__)'
PYTHONPATH="$T/base/src" python -m pytest -q --tb=line tests/test_start_reply_due_list.py -k full_owner_needs_no_release_decision_per_page 2>&1 | tail -6
echo "RED ABOVE: the regression on the source before the change"
python -m pytest -q --tb=short tests/test_start_reply_release.py tests/test_start_reply_due_list.py tests/test_due_state_stale_reuse.py tests/test_due_state_serve_memo.py tests/test_due_state_projection.py::test_a_vault_that_owes_nothing_never_builds_the_release_filter tests/test_recent_promotions.py
status=$?
echo "OWNER TESTS $status"
export PYTHONDONTWRITEBYTECODE=1
mkdir -p "$T/instrument"
cat > "$T/instrument/sitecustomize.py" <<'PY'
import os, time, _thread, importlib._bootstrap as boot
if os.getenv("IMPORT_WINDOWS"):
    main = _thread.get_ident()
    original = boot._find_and_load
    output = open(os.environ["IMPORT_WINDOWS"], "a", buffering=1)
    inside = False
    def track(name, imp):
        global inside
        if inside or _thread.get_ident() != main:
            return original(name, imp)
        inside = True
        t = time.perf_counter()
        try:
            return original(name, imp)
        finally:
            end = time.perf_counter()
            output.write(f"{t} {end}\n")
            inside = False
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
import os, time, subprocess, sys
from pathlib import Path
import pytest
from test_stdio_session_identity import _in_connection, public_call, coordinator_url, store_vault, build_indexes, migrate_apply, stop_writer
from test_vault_store_readers import restrict_external
from test_due_state_stale_reuse import _prediction, INSIGHTS
from evermatter import due_state, find
from evermatter.governance.principal import library_scope
from evermatter.vault_store import mode
T=Path(os.environ["T"])

@pytest.mark.timeout(2600)
@pytest.mark.parametrize("kind",["files","store"])
@pytest.mark.parametrize("n",[1000,2500,10000])
def test_first(request,tmp_path,monkeypatch,kind,n,capsys):
    stored = kind == "store"
    root=request.getfixturevalue("store_vault" if stored else "obligations_only")
    with capsys.disabled():
        print("SETUP",kind,n,time.ctime(),flush=True)
    sample=root/_prediction(root,"p00000",check_by="2026-08-01")
    template=sample.read_text()
    for i in range(1,n):
        title=f"p{i:05}"
        content=template.replace("p00000",title)
        if i%5: content=content.split("## Prediction")[0]+f"Ordinary note {i}.\n"
        (root/INSIGHTS/f"{title}.md").write_text(content)
    find.clear_cache()
    restrict_external(root,"tags: [secret]")
    if stored:
        build_indexes(root)
        assert migrate_apply(root)==0
        stop_writer()
    assert mode.store_mode_active(root)==stored
    with library_scope():
        data=due_state.reconcile(root)
    assert len(data["categories"]["prediction_window"])==n//5
    with capsys.disabled():
        print("READY",kind,n,time.ctime(), due_state.state_path(root).stat().st_size,flush=True)
        for version in ["before","after"]:
            env=dict(os.environ,EVERMATTER_VAULT_PATH=str(root),EVERMATTER_CALL_LEDGER_DIR=str(tmp_path/"ledger"))
            env.pop("EVERMATTER_SYNC_DUE_STATE_WARM",None)
            env["PYTHONPATH"]=os.pathsep.join([str(T/"instrument"),str(T/"base"/"src" if version=="before" else Path.cwd()/"src"),env.get("PYTHONPATH","")])
            subprocess.run([sys.executable,str(T/"rows.py"),kind,version,str(n),str(tmp_path/version)],env=env,check=True,timeout=600)
        assert (tmp_path/"before").read_bytes()==(tmp_path/"after").read_bytes()
        print("IDENTICAL",kind,n,flush=True)
        for version in ["before","after"]:
            windows=tmp_path/(version+".windows")
            env["PYTHONPATH"]=os.pathsep.join([str(T/"instrument"),str(T/"base"/"src" if version=="before" else Path.cwd()/"src"),os.getenv("PYTHONPATH","")])
            env["IMPORT_WINDOWS"]=str(windows)
            async def first(client):
                start=time.perf_counter()
                result=await client.call_tool(*public_call("bootstrap",{}),raise_on_error=False)
                end=time.perf_counter()
                reply=result.structured_content or {}
                return start,end,reply
            begin=time.perf_counter()
            start,end,reply=_in_connection(env,first)
            spans=[tuple(map(float,x.split())) for x in windows.read_text().splitlines()]
            def imports(s): return sum(max(0,min(b,end)-max(a,s)) for a,b in spans)
            print("STDIO",kind,n,version,"launch-reply",round(end-begin,4),"imports",round(imports(begin),4),"call",round(end-start,4),"call-imports",round(imports(start),4),"due",reply.get("due_state",reply.get("due_state_unavailable",str(reply)[:250])),"budget",reply.get("budget"),flush=True)
PY
python -m pytest -vv -s tests/test_lane_measure.py --tb=short
measure=$?; echo "MEASURE $measure"; exit $((status || measure))
