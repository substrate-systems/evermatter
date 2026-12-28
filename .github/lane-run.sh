set -u
B="$RUNNER_TEMP/rel"; mkdir -p "$B"; cd "$B"
uv venv -q --python 3.13 "$B/venv"; PY="$B/venv/bin/python"
for n in $(seq 1 40); do uv pip install -q --refresh --python "$PY" "evermatter[embeddings]==0.265.0" 2> "$B/pip.log" && break; sleep 60; done
"$PY" -c 'import importlib.metadata as m; print("installed", m.version("evermatter"))' || { tail -5 "$B/pip.log"; exit 3; }
one() { local T; T=$(mktemp -d "$B/run.XXXX"); mkdir -p "$T"/{home,cfg,state,cache,ev,lease,work,vault}
  local E=(env -i PATH="$B/venv/bin:/usr/bin:/bin" LANG=C.UTF-8 HOME="$T/home" XDG_CONFIG_HOME="$T/cfg" XDG_STATE_HOME="$T/state" XDG_CACHE_HOME="$T/cache" EVERMATTER_STATE_DIR="$T/ev" EVERMATTER_WRITER_LEASE_STATE_DIR="$T/lease" EVERMATTER_VAULT_PATH="$T/vault" EVERMATTER_DISABLE_EMBEDDINGS=1 VERBOSE=1 T="$T")
  cd "$T/work"; echo "=== $1"
  "${E[@]}" evermatter init --vault "$T/vault" > "$T/init.log" 2>&1 || tail -5 "$T/init.log"
  [ "$1" = files ] || "${E[@]}" evermatter store-mode migrate --apply --why "throwaway test vault" --vault "$T/vault" 2>&1 | tail -4
  "${E[@]}" timeout 600 "$PY" -I "$W/.github/cases.py" 2>&1; echo "exit $?"; tail -3 "$T/server.log" | cut -c1-300; cd "$B"; }
one files; one store
