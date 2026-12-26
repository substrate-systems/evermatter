mkdir -p "$T/plug"
cat > "$T/plug/callsites.py" <<'P'
import collections, os, sys, threading, builtins, io
import pytest
seen = {}
@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(items):
    for module in {item.module for item in items}:
        cls = getattr(module, "_FilesystemCalls", None)
        if cls is None or getattr(cls, "_sites", False):
            continue
        cls._sites = True
        install = cls.install
        def patched(self, monkeypatch, install=install):
            install(self, monkeypatch)
            owner, sites = threading.get_ident(), collections.Counter()
            seen["last"] = (self, sites)
            def outer(name, inner):
                def call(*a, **k):
                    if threading.get_ident() == owner:
                        frame, chain = sys._getframe(1), []
                        while frame is not None and len(chain) < 4:
                            file = frame.f_code.co_filename
                            if "/src/" in file:
                                chain.append(os.path.basename(file)[:-3] + "." + frame.f_code.co_name)
                            frame = frame.f_back
                        sites[(name, " < ".join(chain))] += 1
                    return inner(*a, **k)
                return call
            for name in ("scandir", "listdir", "stat", "lstat"):
                monkeypatch.setattr(os, name, outer(name, getattr(os, name)))
            opened = outer("open", builtins.open)
            monkeypatch.setattr(builtins, "open", opened)
            monkeypatch.setattr(io, "open", opened)
            from evermatter import commands
            real = commands.op_activate_context
            def measured(*a, **k):
                out = real(*a, **k)
                seen["end"] = (self.total, dict(self.counts), collections.Counter(sites))
                return out
            monkeypatch.setattr(commands, "op_activate_context", measured)
        cls.install = patched
def pytest_runtest_teardown(item):
    seen.pop("last", None)
    if "end" in seen:
        total, counts, sites = seen.pop("end")
        print("\nCOUNT", item.name[:70], total, counts)
        modules = collections.Counter()
        for (name, chain), n in sites.items():
            modules[chain.split(".")[0]] += n
        print("MODULES", dict(modules.most_common(14)))
        for (name, chain), n in sorted(sites.items(), key=lambda row: -row[1])[:400]:
            print("SITE", n, name, chain)
P
export PYTHONPATH="$T/plug"
one=tests/test_activation_request_path_no_sweep.py
ref=$one::test_a_referential_turn_with_a_full_heat_ring_holds_the_same_ceilings
export UV_PROJECT_ENVIRONMENT="$T/v311"
uv sync --frozen -q --python 3.11
PY="$T/v311/bin/python"; "$PY" --version
B="-p no:cacheprovider --basetemp=/tmp/exomem-pytest/popen-gw0"
mkdir -p /tmp/exomem-pytest
git fetch -q --filter=blob:none origin main --depth=600
run() { "$PY" -m pytest -q -s -p callsites -n 0 --timeout=600 $B "$@" 2>&1; }
git checkout -q c4d3e3a10a1829726ef865ef7a64560dc8198a36 -- src tests
for i in 1 2 3 4 5; do run $ref | grep "^COUNT" | cut -c1-200; done
echo "ALL AT HEAD"; run $one | grep -E "^COUNT|passed|failed" | cut -c1-200
echo "SITES AT HEAD"; run $ref | grep -E "^COUNT|^SITE" | cut -c1-260
last=""
for sha in $(git log --first-parent --reverse --format=%H 893770d98a^..c4d3e3a10a -- src/evermatter); do
  git checkout -q $sha -- src tests || continue
  now=$(run $ref | grep "^COUNT" | head -1 | grep -oE "ceilings? [0-9]+" | grep -oE "[0-9]+$")
  [ "$now" = "$last" ] || echo "STEP $last -> $now $(git log -1 --format='%h %s' $sha | cut -c1-110)"
  last="$now"
done
echo END
true
