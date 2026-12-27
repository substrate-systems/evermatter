export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
cargo build --release --locked --manifest-path $M > $T/build.txt 2>&1 || { tail -40 $T/build.txt; echo "RED: NO ENGINE"; exit 1; }
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/release/evermatter-read
echo "THE TREE BUILDS, at ${SECONDS} s"
LD_PRELOAD=$(bash native/shared_store_sqlite.sh "$T" 2> "$T/sqlite.txt") || { cat "$T/sqlite.txt"; echo "RED: NO SQLITE"; }
export LD_PRELOAD; python -c 'import sqlite3; print("SQLITE", sqlite3.sqlite_version)'
probe() { TMPDIR=$T timeout -k 30 900 python tests/probe_hosted.py "$@" > "$T/$1-$2.out" 2>&1; echo "== $1 $2 exit $?, at ${SECONDS} s"; }
export -f probe
DUE='STEP|media|item of|follows|queued commit|applied commit|RECOUNT'
NOTE='STEP|asked whose|follows|queued|applied'
MAP='STEP|BUILT|LOOK|TITLES|IMPORTER'
S=save_source_file E=save_evidence_file C=create_note A=add_record
{
printf '%s\0' "due-root" root "" x "$DUE" $S/text $S/odd_bytes $S/plain $S/every_field $S/same_title | base64 -w0; echo
printf '%s\0' "due-evidence" nested "" x "$DUE" $E/text $E/given_back_for_its_kind | base64 -w0; echo
printf '%s\0' "due-refreshed" root "refresh-after-media" x "$DUE" $S/text $S/odd_bytes $S/plain | base64 -w0; echo
for layout in root nested; do for flip in "" ask-first ask-last; do
printf '%s\0' "note${flip:+-$flip}" $layout "$flip" x "$NOTE" $C/typed_types $C/typed_topics $C/own_type | base64 -w0; echo
done; done
for n in 1 2 3; do printf '%s\0' "behind-$n" root "" x "$MAP" shadowed | base64 -w0; echo; done
printf '%s\0' "titles" root "" "Anchor yards" "$MAP" $A/new_collection_meanwhile_page $A/new_fields | base64 -w0; echo
printf '%s\0' "titles-importer" root "importer" "Anchor yards" "$MAP" $A/new_collection_meanwhile_page $A/new_fields | base64 -w0; echo
printf '%s\0' "titles-row" root "" "Sail lofts" "$MAP" $A/new_collection_meanwhile_row | base64 -w0; echo
} > $T/work
xargs -P 3 -I {} bash -c 'mapfile -d "" -t given < <(echo {} | base64 -d); probe "${given[@]}"' < $T/work
for file in $T/*.out; do echo; echo "@@@@ $(basename $file)"; cut -c1-540 $file; done
