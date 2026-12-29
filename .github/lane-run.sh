set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
M=native/read-engine/Cargo.toml
RELEASE="$W/native/read-engine/target/release/evermatter-read" DEBUG="$W/native/read-engine/target/debug/evermatter-read"
export PYTHONPATH="$W/src:$W/tests"
bad=""
stage() { echo "== $(date +%H:%M:%S) $*"; }
# Each step says its exit code, and one that is not 0 decides the exit code of the run.
said() { echo "$1: exit $2"; [ "$2" = 0 ] || bad="$bad $1"; }
shown() {  # FILE: the counts, each red test by name, and what it said
  grep -E "^[0-9]+ (passed|failed)|^(FAILED|ERROR) |^=.*(passed|failed|error).*=$" "$1" | cut -c1-260
  grep -E "^(E  |_____)" "$1" | cut -c1-1400 | head -150
}
tests() {  # NAME SECONDS ARGS
  local name=$1 limit=$2; shift 2
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > "$T/$name.txt" 2>&1; said "$name" $?
  shown "$T/$name.txt"
}
part() {  # NAME SECONDS PART: a part of the engine's Python tests, as CI runs it
  timeout "$2" "$PY" native/run_tests.py "$3" > "$T/$1.txt" 2>&1; said "$1" $?
  shown "$T/$1.txt"
}

stage "it compiles"
if ! cargo check --locked --manifest-path $M --all-targets > "$T/check.txt" 2>&1; then
  grep -E -A14 "^error" "$T/check.txt" | cut -c1-240 | head -400
  echo "STOP: does not compile"; exit 3
fi
grep -E -A8 "^warning" "$T/check.txt" | cut -c1-200 | head -60

stage "every test of the engine"
cargo test --locked --manifest-path $M > "$T/cargo.txt" 2>&1; said "engine tests" $?
grep -E "^test result|FAILED|failed|panicked|error" "$T/cargo.txt" | tail -40
grep -A12 "panicked at" "$T/cargo.txt" | cut -c1-600 | head -80
stage "lint"
bash native/lint.sh > "$T/lint.txt" 2>&1; said "native/lint.sh" $?; tail -90 "$T/lint.txt" | cut -c1-240
cargo build --locked --manifest-path $M 2>&1 | tail -1
cargo build --release --locked --manifest-path $M 2>&1 | tail -1
[ -x "$RELEASE" ] && [ -x "$DEBUG" ] || { echo "STOP: no engine"; exit 3; }
export EVERMATTER_READ_ENGINE_BINARY="$RELEASE" EVERMATTER_READ_ENGINE_DEBUG_BINARY="$DEBUG"

stage "the unit reads, first"
tests units 900 -p conftest native/test_read_units_parity.py

stage "pages and searches, as CI runs them"
part ps 1800 "pages and searches"

stage "the scoreboard"
PYTHONPATH="$W/src:$W/benchmarks" timeout 900 "$PY" -m read_conformance --out "$T/board" --compare benchmarks/read_conformance/baseline.json > "$T/board.txt" 2>&1; said board $?
grep -E "^ratchet|^\\|" "$T/board.txt" | cut -c1-600; tail -25 "$T/board.txt" | cut -c1-900

stage "the guards of the repository"
tests guards 1200 -n auto $(grep '^tests/' tests/pr_guard_modules.txt)

stage "the Python modules of the engine and the stored links"
tests python 1200 -n auto tests/test_read_conformance.py tests/test_read_engine_*.py tests/test_read_page*.py tests/test_page_*.py
stage "without the change: the engine before it must fail the new tests"
cat > "$T/undo.patch" <<'PATCH_END'
diff --git a/native/read-engine/src/read.rs b/native/read-engine/src/read.rs
index 048453be87..dc91745953 100644
--- a/native/read-engine/src/read.rs
+++ b/native/read-engine/src/read.rs
@@ -1928,9 +1928,9 @@ pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Res
         _ => None,
     };
     if let (Part::Unit(asked), Some(units)) = (&admitted.part, &units) {
-        let (mut fields, found) = units.one(&reader, asked, &page.frontmatter)?;
+        let (mut fields, found, named) = units.one(&reader, asked, &page.frontmatter)?;
         fields.extend(evidence_version(&page).filter(|_| raw && found));
-        return Ok(served(request, &page, memory_ref, fields, Vec::new(), false, revision));
+        return Ok(served(request, &page, memory_ref, fields, named, false, revision));
     }
     // A part of a page says nothing of what cites it (`commands._with_cited_by`).
     let cited = match &reference {
@@ -2417,9 +2417,10 @@ pub(crate) mod tests {
         assert_eq!(hashed("Old berth.md"), Err(Reason::NameUnresolved), "a row that an older release moved");
     }
 
-    /// Catches an engine that answers for a unit whose links Python shows, or of which Python says that it cannot tell.
+    /// Catches an engine that does not look for the links of a unit whose links Python shows, or of which Python says
+    /// that it cannot tell.
     #[test]
-    fn a_unit_with_a_stored_link_is_left_to_python() {
+    fn a_unit_that_may_have_a_stored_link_is_looked_up() {
         let conn = Connection::open_in_memory().unwrap();
         let (state, control) = (state(), Control::until(Instant::now() + Duration::from_secs(60)));
         let reader = Reader { conn: &conn, control: &control, state: &state };
diff --git a/native/read-engine/src/stored_links.rs b/native/read-engine/src/stored_links.rs
index 3113af10bd..cdad551445 100644
--- a/native/read-engine/src/stored_links.rs
+++ b/native/read-engine/src/stored_links.rs
@@ -1,5 +1,5 @@
 //! The links that the store keeps between a named unit of one page and another page (`unit_edges.page_links`), as the
-//! field that a page read shows before the frontmatter.
+//! field that a page read shows before the frontmatter. A read of one unit shows the links that start from it.
 //!
 //! The engine serves the owner alone, and only where no policy and no access rule hides a page (`read::admit_owner`). So
 //! a page that the store holds is one that the caller may see, and no total, order, notice or time here can tell of a
@@ -18,7 +18,7 @@ use serde::Deserialize;
 use crate::calendar::{self, Day};
 use crate::fold::is_space;
 use crate::json::J;
-use crate::links::SCHEMES;
+use crate::links::{stored, SCHEMES};
 use crate::protocol::{Reason, Record};
 use crate::read::{self, corrections, Identity, Page, Reader};
 use crate::silence::{marked, Silence};
@@ -45,6 +45,16 @@ pub(crate) struct Rules {
     today: String,
 }
 
+/// `commands._UNASKED_RELATIONSHIPS`: how many links a read of one unit names.
+const UNIT_LISTED: usize = 10;
+
+/// `commands.STORED_RELATIONSHIPS_UNCHECKED`: what a read of one unit says when its links could not be looked for.
+const UNIT_UNCHECKED: &str = "stored links could not be checked, so this unit may have links that are not shown";
+
+/// Whether the store keeps a unit by this name for this page (`relationships.identities_at`).
+const UNIT_ROW: &str = "SELECT EXISTS(SELECT 1 FROM store_unit_ids \
+     WHERE parent_path = ?1 AND anchor = ?2 AND COALESCE(parent_ref, '') = ?3)";
+
 /// The rows of a link, whichever end it is found by. `s` is the unit that it starts from, `t` the unit that it ends on.
 const COLUMNS: &str = "r.id, r.relation_type, s.id, s.parent_path, s.anchor, s.parent_ref, \
      r.target_unit_id, t.parent_path, t.anchor, t.parent_ref, r.target_page_path, r.target_page_ref";
@@ -189,20 +199,115 @@ fn within_time(reader: &Reader, page: &Page) -> Result<Shown, Reason> {
     if !any(&outgoing) && !any(&incoming) {
         return Ok(if outgoing.is_some() && incoming.is_some() { (None, Vec::new()) } else { unchecked() });
     }
+    let records = recorded(reader, lookup.named)?;
+    let shown = J::obj([
+        ("outcome", J::Str(outcome(&outgoing, &incoming))),
+        ("outgoing", shown(outgoing)),
+        ("incoming", shown(incoming)),
+    ]);
+    Ok((Some(("stored_links".to_owned(), shown)), records))
+}
+
+/// The other pages that a reply names, each at the revision that the reply read.
+fn recorded(reader: &Reader, paths: BTreeSet<String>) -> Result<Vec<Record>, Reason> {
     let mut records = Vec::new();
-    for path in lookup.named {
+    for path in paths {
         let revision = reader
             .conn
             .query_row("SELECT revision FROM store_pages WHERE path = ?", [&path], |row| row.get(0))
             .map_err(reader.fail(Reason::StoreError))?;
         records.push(Record { unit: path.clone(), path, revision, fragment: String::new(), whole: false });
     }
+    Ok(records)
+}
+
+/// The stored links that start from the unit that `anchor` names on the page at `path`, as a read of that unit shows
+/// them (`commands._unasked_stored_relationships`, `unit_edges.relationship_page`).
+pub(crate) fn of_unit(reader: &Reader, path: &str, frontmatter: &Y, anchor: &str) -> Result<Shown, Reason> {
+    // Python says of a store without the table that it could not look, which no store of this version lacks.
+    if !reader.has_table("store_relationships")? {
+        return Err(Reason::UnitLinks);
+    }
+    let limit = reader.state.stored_links.as_ref().map_or(Duration::MAX, |rules| Duration::from_millis(rules.limit_ms));
+    reader.control.within(limit.min(Duration::from_secs(3600)), || {
+        match unit_links(reader, path, frontmatter, anchor) {
+            Ok(shown) => Ok(shown),
+            Err(Stop::Unread) => {
+                Ok((Some(("stored_relationships_unchecked".to_owned(), J::str(UNIT_UNCHECKED))), Vec::new()))
+            }
+            Err(Stop::Refuse(reason)) => Err(reason),
+        }
+    })
+}
+
+fn unit_links(reader: &Reader, path: &str, frontmatter: &Y, anchor: &str) -> Result<Shown, Stop> {
+    let none = || Ok((None, Vec::new()));
+    // The store keys a unit by its page's stored reference.
+    let reference = match read::identity(frontmatter, &reader.state.names.identity_keys)? {
+        Identity::Valid(id) => Some(stored(&format!("{}{id}", reader.state.names.ref_prefix))),
+        Identity::Missing => None,
+    };
+    let kept = reader
+        .conn
+        .query_row(UNIT_ROW, [path, anchor, reference.as_deref().unwrap_or("")], |row| row.get::<_, bool>(0))
+        .map_err(|_| Reason::StoreError);
+    if !timed(reader, kept)? {
+        return none();
+    }
+    let silence = timed(reader, Silence::read(reader))?;
+    if silence.covers(path) || read::skipped_path(path, reader.state) {
+        return none();
+    }
+    let rules = reader.state.stored_links.as_ref().ok_or(Reason::LinkVocabulary)?;
+    let mut lookup = Lookup::new(reader, rules, path, silence, BTreeSet::new())?;
+    let Some(from) = lookup.end(path)? else { return none() };
+    if from.reference != reference || !from.units.contains_key(anchor) {
+        return none();
+    }
+    // Python finds the unit by its address (`resolve_fragment`), which reads these two otherwise.
+    if from.shadowed.contains(anchor) || anchor.starts_with(['#', '^']) {
+        return Err(Stop::Refuse(Reason::LinkPage));
+    }
+    let sql = format!("{} ORDER BY r.relation_type, r.id", outgoing_sql());
+    let given = [listed([&anchor.to_owned()])?, path.to_owned(), reference.unwrap_or_default()];
+    let mut statement = timed(reader, reader.conn.prepare_cached(&sql).map_err(|_| Reason::StoreError))?;
+    let mut rows = timed(reader, statement.query(rusqlite::params_from_iter(given)).map_err(|_| Reason::StoreError))?;
+    let (mut total, mut items, mut last) = (0, Vec::new(), J::Null);
+    loop {
+        lookup.in_time()?;
+        let Some(row) = timed(reader, rows.next().map_err(|_| Reason::StoreError))? else { break };
+        let edge = timed(reader, Edge::of(row).map_err(|_| Reason::StoreError))?;
+        let Some((target, dates)) = lookup.standing(&edge, true)? else { continue };
+        total += 1;
+        if items.len() >= UNIT_LISTED {
+            continue;
+        }
+        last = J::Arr(vec![J::str(&edge.kind), J::str(&edge.id)]);
+        if target.path != path {
+            lookup.named.insert(target.path.clone());
+        }
+        let text = |value: Option<String>| value.map_or(J::Null, J::Str);
+        let mut fields = vec![
+            ("id".to_owned(), J::Str(edge.id)),
+            ("kind".to_owned(), J::Str(edge.kind)),
+            ("target_path".to_owned(), J::Str(target.path)),
+            ("target_anchor".to_owned(), text(target.anchor)),
+        ];
+        fields.extend(target.version.map(|version| ("linked_version".to_owned(), J::Str(version))));
+        fields.extend(dates);
+        items.push(J::Obj(fields));
+    }
+    if total == 0 {
+        return none();
+    }
     let shown = J::obj([
-        ("outcome", J::Str(outcome(&outgoing, &incoming))),
-        ("outgoing", shown(outgoing)),
-        ("incoming", shown(incoming)),
+        ("status", J::str("available")),
+        ("total", J::Int(total as i64)),
+        ("next_after", if total > UNIT_LISTED { last } else { J::Null }),
+        ("items", J::Arr(items)),
     ]);
-    Ok((Some(("stored_links".to_owned(), shown)), records))
+    let records = recorded(reader, lookup.named)?;
+    Ok((Some(("stored_relationships".to_owned(), shown)), records))
 }
 
 /// One sentence that says what the store keeps (`unit_edges.PageLinks.fields`).
@@ -357,10 +462,16 @@ impl<'a> Lookup<'a> {
             return Ok(None);
         }
         let rules = reader.state.stored_links.as_ref().ok_or(Reason::LinkVocabulary)?;
-        Ok(Some(Lookup {
+        Lookup::new(reader, rules, &page.path, silence, counted).map(Some)
+    }
+
+    fn new(
+        reader: &'a Reader<'a>, rules: &'a Rules, page: &'a str, silence: Silence, counted: BTreeSet<String>,
+    ) -> Result<Lookup<'a>, Reason> {
+        Ok(Lookup {
             reader,
             rules,
-            page: &page.path,
+            page,
             silence,
             counted,
             today: calendar::iso_date(&rules.today).ok_or(Reason::BadFrame)?,
@@ -368,7 +479,7 @@ impl<'a> Lookup<'a> {
             ends: HashMap::new(),
             current: HashMap::new(),
             named: BTreeSet::new(),
-        }))
+        })
     }
 
     /// `unit_edges._page_direction`.
diff --git a/native/read-engine/src/units.rs b/native/read-engine/src/units.rs
index 3f78778b99..72d7c513eb 100644
--- a/native/read-engine/src/units.rs
+++ b/native/read-engine/src/units.rs
@@ -15,9 +15,10 @@ use crate::calendar;
 use crate::fold::{self, is_space};
 use crate::json::J;
 use crate::links::{quoted, stored, SCHEMES};
-use crate::protocol::Reason;
+use crate::protocol::{Reason, Record};
 use crate::read::Reader;
 use crate::sha256;
+use crate::stored_links;
 use crate::yaml::Y;
 
 /// What opens a unit (`read_engine_unit_state._opens`).
@@ -658,9 +659,13 @@ impl<'a> Units<'a> {
         gone.filter(hex).map_or(Found::Nothing, |fingerprint| Found::Gone(fingerprint.to_owned()))
     }
 
-    /// `SemanticUnitReadResponse.as_dict`: the unit at an address, its page and the text around it. The second value
-    /// says whether the unit was found and its page is current.
-    pub fn one(&self, reader: &Reader, asked: &str, frontmatter: &Y) -> Result<(Vec<(String, J)>, bool), Reason> {
+    /// `SemanticUnitReadResponse.as_dict`: the unit at an address, its page and the text around it, then the links
+    /// that the store keeps from it. The second value says whether the unit was found and its page is current; the
+    /// third holds the other pages that the links name.
+    pub(crate) fn one(
+        &self, reader: &Reader, asked: &str, frontmatter: &Y,
+    ) -> Result<(Vec<(String, J)>, bool, Vec<Record>), Reason> {
+        let (mut links, mut named) = (None, Vec::new());
         let mut fields = vec![("unit_ref", J::str(asked)), ("parent", self.parent(frontmatter)?)];
         let status = match self.found(asked) {
             Found::Unit(at) => {
@@ -671,7 +676,14 @@ impl<'a> Units<'a> {
                 if self.vocabulary.superseded(frontmatter.get("status"))? {
                     "superseded"
                 } else {
-                    unlinked(reader, &self.source, unit.unit.anchor.as_deref())?;
+                    match unlinked(reader, &self.source, unit.unit.anchor.as_deref()) {
+                        // The gate passes a unit with no name.
+                        Err(Reason::UnitLinks) => {
+                            let anchor = unit.unit.anchor.as_deref().ok_or(Reason::UnitLinks)?;
+                            (links, named) = stored_links::of_unit(reader, self.source.path, frontmatter, anchor)?;
+                        }
+                        other => other?,
+                    }
                     "found"
                 }
             }
@@ -683,7 +695,9 @@ impl<'a> Units<'a> {
             Found::Nothing => "missing",
         };
         fields.insert(0, ("status", J::str(status)));
-        Ok((fields.into_iter().map(|(name, value)| (name.to_owned(), value)).collect(), status == "found"))
+        let mut fields: Vec<_> = fields.into_iter().map(|(name, value)| (name.to_owned(), value)).collect();
+        fields.extend(links);
+        Ok((fields, status == "found", named))
     }
 
     /// `semantic_unit_read._parent_citation`.
@@ -1165,10 +1179,10 @@ pub fn direct(reader: &Reader, address: &str) -> Result<(), Reason> {
     if moved(reader, &[address.to_owned()])?.is_empty() { Ok(()) } else { Err(Reason::NameUnresolved) }
 }
 
-/// Refuses a unit of which the store holds a link. Python shows those links in each read of one unit, or says that it
-/// could not look (`commands._unasked_stored_relationships`), and this port does neither. A unit whose links are all
-/// retired passes where Python's look ends too: when the graph has its page as it is now (`unit_edges._current_parent`).
-/// `parser_current` has already refused a store with rows of another parser.
+/// Refuses a unit of which the store holds a link, or may: then `stored_links::of_unit` looks, as Python shows those
+/// links in each read of one unit or says that it could not. A unit whose links are all retired passes where Python's
+/// look ends too: when the graph has its page as it is now (`unit_edges._current_parent`). `parser_current` has already
+/// refused a store with rows of another parser.
 pub(crate) fn unlinked(reader: &Reader, source: &Source, anchor: Option<&str>) -> Result<(), Reason> {
     if !reader.has_table("store_relationships")? {
         return Err(Reason::UnitLinks);
PATCH_END
if git apply -R "$T/undo.patch" && cargo build --release --locked --manifest-path $M --target-dir "$T/target-base" > "$T/basebuild.txt" 2>&1; then
  EVERMATTER_READ_ENGINE_BINARY="$T/target-base/release/evermatter-read" timeout 900 "$PY" -m pytest -q -rfE --tb=line -p conftest native/test_read_units_parity.py > "$T/before.txt" 2>&1
  echo "engine before the change: exit $?"; grep -E "^FAILED|passed|failed" "$T/before.txt" | cut -c1-260 | tail -14
else
  echo "the engine before the change did not build"; tail -20 "$T/basebuild.txt"
fi
stage "end after $SECONDS s; steps that failed:${bad:- none}"
[ -z "$bad" ]
