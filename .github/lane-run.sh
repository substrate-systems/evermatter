export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" M=native/read-engine/Cargo.toml S=native/read-engine/src/save T=$(mktemp -d /tmp/t.XXX) RED=
export TMPDIR=$T
swap() { python - "$@" <<'SWAP'
import sys
from pathlib import Path
file, old, new = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
text = file.read_text(encoding="utf-8")
assert text.count(old) == 1, (str(file), old, text.count(old))
file.write_text(text.replace(old, new), encoding="utf-8")
SWAP
}
crate() { timeout -k 5 400 cargo test --locked --manifest-path $M "$@" > $T/out.txt 2>&1; }
said() { grep -aE "^test .*FAILED|^test result|^error" $T/out.txt | sort -u | cut -c1-200 | head -30; }
fault() { # NAME FILE OLD NEW
  swap $S/$2 "$3" "$4" || { echo "NOT PLANTED: $1"; RED="$RED $1"; return; }
  crate save::; local rc=$?
  if grep -aqE "^error" $T/out.txt && ! grep -aq "^test result" $T/out.txt; then echo "DOES NOT BUILD: $1"; grep -aE -A9 "^error" $T/out.txt | head -20; RED="$RED $1"
  elif [ $rc = 0 ]; then echo "UNNOTICED: $1"
  else echo "NOTICED: $1 (exit $rc)"; fi
  said; echo "-- at ${SECONDS} s"
  git checkout -q HEAD -- $S; touch $S/*.rs
}
crate; rc=$?; echo "SOUND, the whole crate: exit $rc"; said; grep -aE -A9 "^(warning|error)" $T/out.txt | head -60; echo "-- at ${SECONDS} s"
[ $rc = 0 ] || { grep -aE -B2 -A12 "panicked" $T/out.txt | head -80; RED="$RED sound"; }
grep -aq "^test result" $T/out.txt || exit 1
BIN=$(sed -n 's/.*unittests src.main.rs (\(.*\)).*/\1/p' $T/out.txt | tail -1)
bad=0; for n in $(seq 40); do (cd native/read-engine && timeout 100 $BIN save:: > $T/again.txt 2>&1) || { bad=$((bad+1)); grep -aE "FAILED|panicked" $T/again.txt | head -5; }; done; echo "SOUND, save:: 40 times: $bad failed, at ${SECONDS} s"
[ $bad = 0 ] || RED="$RED flaky"
fault lock-always-true boundary.rs 'unsafe { libc::flock(file.as_raw_fd(), how | libc::LOCK_NB) == 0 }' 'let _ = (file.as_raw_fd(), how | libc::LOCK_NB); true'
fault lock-always-false boundary.rs 'unsafe { libc::flock(file.as_raw_fd(), how | libc::LOCK_NB) == 0 }' 'let _ = (file.as_raw_fd(), how | libc::LOCK_NB); false'
fault lock-equal-to-unequal boundary.rs 'libc::LOCK_NB) == 0' 'libc::LOCK_NB) != 0'
fault lock-or-to-and boundary.rs 'how | libc::LOCK_NB' 'how & libc::LOCK_NB'
fault lock-or-to-xor boundary.rs 'how | libc::LOCK_NB' 'how ^ libc::LOCK_NB'
fault take-without-not boundary.rs 'while !lock(' 'while lock('
fault deadline-turned boundary.rs 'Instant::now() >= until {' 'Instant::now() < until {'
fault never-refused boundary.rs 'Instant::now() >= until {' 'Instant::now() >= until + Duration::from_secs(3600) {'
fault advance-does-nothing boundary.rs '        let read = fs::read_to_string(generation)' '        if !generation.as_os_str().is_empty() { return; }
        let read = fs::read_to_string(generation)'
fault counts-down boundary.rs 'read.unwrap_or(0) + 1' 'read.unwrap_or(0) - 1'
fault counts-times boundary.rs 'read.unwrap_or(0) + 1' 'read.unwrap_or(0) * 1'
fault holder-stays boundary.rs '    let _ = fs::remove_file(&files.holder);' ''
fault holder-goes-early boundary.rs '    while !lock(&file, libc::LOCK_EX) {' '    let _ = fs::remove_file(&files.holder);
    while !lock(&file, libc::LOCK_EX) {'
fault waiting-shows-nothing boundary.rs 'file.filter(|file| lock(file, libc::LOCK_SH))' 'file.filter(|_| true)'
fault private-to-all boundary.rs 'mode(0o600)' 'mode(0o644)'
fault private-follows-links boundary.rs 'custom_flags(libc::O_NOFOLLOW)' 'custom_flags(0)'
fault upper-folders-unasked permission.rs 'if !found.insert(Target::Folder(folder))' 'if found.insert(Target::Folder(folder))'
fault old-plan-kept txn.rs 'let mut moved = Point::of(&tx)? != order.planned_at;' 'let mut moved = Point::of(&tx)? != order.planned_at && order.id.is_empty();'
fault kept-times-to-plus token.rs '7 * 86_400_000' '7 + 86_400_000'
fault prune-takes-the-oldest-outcome journal.rs 'expired.min(kept.to_owned())' 'expired.min(format!("{kept}g"))'
fault prune-a-millisecond-early journal.rs 'Token::expired_below(now_ms)' 'Token::expired_below(now_ms + 1)'
fault prune-less-to-less-or-equal journal.rs 'name < expired.as_str()' 'name <= expired.as_str()'
swap $S/boundary.rs '#[cfg(test)]
mod tests {
' '#[cfg(test)]
mod tests {
    #[test]
    fn probe_a_missing_folder() {
        let folder = Folder::new("missing");
        let mut files = files(&folder.0);
        files.generation = folder.0.join("commit-generations/one.txt");
        let held = take(&files, soon()).unwrap();
        held.advance(&files.generation);
        assert_eq!(fs::read_to_string(&files.generation).ok().as_deref(), Some("1"));
    }
' && crate probe_a_missing_folder; echo 'PROBE of a missing folder: '; grep -aE 'panicked|left:|right:|^test ' $T/out.txt | head
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "END OF THE FAULTS"
