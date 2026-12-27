set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
cargo build --release --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | grep -E "^(error|warning)|-->|Finished" | head -30
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
export PYTHONPATH="$W/src:$W/tests"
python - <<'PY'
def patch(path, *pairs):
    s = open(path).read()
    for a, b in pairs:
        assert s.count(a) == 1, (path, a[:60], s.count(a))
        s = s.replace(a, b)
    open(path, "w").write(s)
say = """open("/tmp/marks.log", "a").write(f"{__import__('os').getpid()} {__import__('time').monotonic():.2f} """
patch("src/evermatter/read_door.py", ("""    text = json.dumps(intent, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return f"{intent""", """    text = json.dumps(intent, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    """ + say + """MARK {text}\\n")
    return f"{intent"""))
patch("src/evermatter/governance/egress.py",
      ("""    if collector is None or collector.sink:
        return
    # `principal` is the one""", """    """ + say + """DECIDED {rel_path} {outcome} collector={collector is not None and not collector.sink} {[f.name for f in __import__('traceback').extract_stack()[-9:-1]]}\\n")
    if collector is None or collector.sink:
        return
    # `principal` is the one"""),
      ("""    owners = _DISCLOSURE_BOUNDARY_OWNERS.get()
    if collector.sink or not owners""", """    owners = _DISCLOSURE_BOUNDARY_OWNERS.get()
    """ + say + """EMIT {collector.command_name} outcomes={len(collector.outcomes)} owner={bool(owners and owners[-1])} write={write}\\n")
    if collector.sink or not owners"""))
patch("src/evermatter/governance/egress.py",
      ("""            for resolved in (path for candidate in candidates for path in _resolve_vault_item(candidate)):
                if not _permitted(resolved):
                    continue
""", """            if location == ():
                """ + say + """WALK keys={list(node)} path={node.get('path')} candidates={candidates} resolved={[_resolve_vault_item(c) for c in candidates]} verdicts={verdicts} policy_empty={policy.empty} writer={writer is not None}\\n")
            for resolved in (path for candidate in candidates for path in _resolve_vault_item(candidate)):
                if not _permitted(resolved):
                    continue
"""))
patch("native/test_read_door_service.py", ("""    receipts = receipt_count(service)
    same_from_both(service, {"header": ("served", header)})
    outcomes = released(service)[receipts:]
""", """    note = lambda what: open("/tmp/marks.log", "a").write(f"TEST {what} {receipt_count(service)}\\n")
    receipts = receipt_count(service)
    note("before")
    service.running(**ON)
    print(service.through(header)[1])
    note("after the door's header")
    print(service.through(lambda: service.post_mcp("read_page", {"page": beside_a_collection["asked for"]}, service.owner))[1])
    note("after the door's whole page")
    print(service.through(header)[1])
    note("after the door's second header")
    service.running()
    header()
    note("after the worker's header")
    outcomes = released(service)[receipts:]
"""))
PY
python -c "import evermatter.read_door" || exit 1
timeout 1200 "$PY" -m pytest -q -rfE --tb=short -p conftest native/test_read_door_service.py -k "header_of_a_collections" 2>&1 | grep -E "^E  |passed|failed" | cut -c1-2500 | head -8
echo "== marks"; grep -n "TEST before" /tmp/marks.log | cut -d: -f1 | { read n; tail -n +$((n - 3)) /tmp/marks.log; } | grep -vE "MARK .*python_(cold|cut|behind)" | cut -c1-420 | head -70
