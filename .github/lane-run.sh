export T="${T:-$(mktemp -d)}" CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 4500 ))
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
{ cargo build --locked --tests --manifest-path $M && cargo build --release --locked --manifest-path $M && cargo test --no-run --locked --manifest-path $M; } > $T/build.txt 2>&1; rc=$?
export DEBUG=$CARGO_TARGET_DIR/debug/evermatter-read RELEASE=$CARGO_TARGET_DIR/release/evermatter-read EVERMATTER_SAVE_TEST_BINARY=$(sed -n "s/.*unittests src.main.rs (\(.*\)).*/\1/p" $T/build.txt | tail -1 | xargs -r realpath)
[ $rc = 0 ] && [ -x "$RELEASE" ] && [ -x "$EVERMATTER_SAVE_TEST_BINARY" ] || { grep -aE -A14 "^(error|warning)" $T/build.txt | head -150; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
echo "THE TREE BUILDS, at ${SECONDS} s, warnings $(grep -c '^warning' $T/build.txt)"
export EVERMATTER_READ_ENGINE_BINARY=$RELEASE
within() { local left=$((END - $(date +%s))); [ $left -gt 20 ] || { echo "CUT: no time was left for: $*"; return 124; }; TMPDIR="$T/ct" timeout -s INT -k 60 $left "$@"; }
said() { echo "$1 exit $2, at ${SECONDS} s"; [ "$2" = 0 ] || RED="$RED $1"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT| passed| failed" $T/$1.txt | cut -c1-700 | head -${3:-60}; ! grep -aq "^SKIPPED" $T/$1.txt || { echo "$1: A TEST WAS SKIPPED, SO IT PROVES NOTHING"; RED="$RED $1-skipped"; }; }
one() { within python -m pytest -p conftest -q --tb=short -rfs --timeout=3000 "$@"; }
plain() { within python -m pytest -q --tb=short -rfs --timeout=3000 -n 4 --dist worksteal "$@"; }
line() { local out=$T/line-$(printf %s "$*" | tr -c 'a-z0-9A-Z' _ | cut -c1-90).txt rc began=$(date +%s); one "$@" > $out 2>&1; rc=$?; { echo "== $*: exit $rc, $(($(date +%s) - began)) s"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT| passed| failed" $out | cut -c1-600 | head -40; }; return $rc; }
export -f within one line; export T
lines() { xargs -d '\n' -P 4 -I {} bash -c 'line {}' > $T/$1.txt 2>&1; said $1 $? 400; grep -a "^== " $T/$1.txt; }
( cd native/read-engine && timeout 900 "$EVERMATTER_SAVE_TEST_BINARY" -q ) > $T/crate.txt 2>&1; rc=$?; echo "crate exit $rc, at $SECONDS s"; [ $rc = 0 ] || RED="$RED crate"; grep -aE "^test result|panicked|^    [a-z_:]+$|left:|right:" $T/crate.txt | cut -c1-300 | head -40
one -n 4 --dist worksteal native/test_record_child_tables.py native/test_record_control_rows.py native/test_record_create.py native/test_record_documents.py native/test_record_fields.py native/test_record_links.py native/test_record_long_history.py native/test_record_overtaken.py native/test_record_review.py native/test_record_save_calls.py native/test_record_save_history.py native/test_record_saves.py native/test_record_shape_history.py native/test_record_total_calls.py native/test_record_totals.py native/test_save_histories.py native/test_save_chain.py native/test_save_commit.py native/test_save_commit_hostile.py native/test_save_route.py native/test_save_once.py native/test_read_after_a_save.py native/test_read_engine.py > $T/rows.txt 2>&1; said rows $?; tail -2 $T/rows.txt | cut -c1-300
plain tests/test_write_conformance.py tests/test_save_route.py > $T/plain.txt 2>&1; said plain $?; tail -2 $T/plain.txt | cut -c1-300
python - "$T" <<'PY'
import json,sys
from pathlib import Path
from collections import Counter,defaultdict
d=defaultdict(Counter)
for path in sorted(Path(sys.argv[1]).rglob("conformance.json")):
    if path.is_symlink(): continue
    a=json.loads(path.read_text())
    if not isinstance(a,dict) or 'by_save' not in a:continue
    print("REPORT",path.relative_to(sys.argv[1]),a["source"]["candidate"],"steps/matched/diff/uncompared/broken",*(a[k] for k in ("steps","matched","different","uncompared")),len(a["broken"]),list(a["classes"])[:5],flush=True)
    for k,v in a["by_save"].items():
        if "twins-" in str(path): print("ROUTE",path.parent.name,k,v,flush=True)
        else:d[k].update(v)
for cmd,c in sorted(d.items()):print("TOTAL",cmd,dict(c),flush=True)
for path in Path(sys.argv[1]).rglob("histories.json"):
    print("HISTORY",path.relative_to(sys.argv[1]),path.read_text().replace("\n"," ")[:1700])
PY

# The same tests against the engine as it was before this change: here a failure is what is expected.
cat > $T/engine.patch <<'RED_PATCH_END'
diff --git a/native/read-engine/src/record/accumulator.rs b/native/read-engine/src/record/accumulator.rs
index d180e70375..686ca68b1a 100644
--- a/native/read-engine/src/record/accumulator.rs
+++ b/native/read-engine/src/record/accumulator.rs
@@ -149,7 +149,7 @@ fn compare(left: &J, right: &J) -> Option<Ordering> {
 }
 
 /// `scalars.number_key_bytes_v1` in hexadecimal digits.
-fn number_key(value: &J) -> Option<String> {
+pub(super) fn number_key(value: &J) -> Option<String> {
     // The expansion of a double ends within this many places, so all its digits are exact.
     let text = match value {
         J::Int(value) => value.to_string(),
diff --git a/native/read-engine/src/record/create.rs b/native/read-engine/src/record/create.rs
index de71cde061..3816b30229 100644
--- a/native/read-engine/src/record/create.rs
+++ b/native/read-engine/src/record/create.rs
@@ -154,6 +154,9 @@ pub fn record(request: &Request, store: &Connection) -> Result<Decision, Refusal
         made(&mut plan, J::Null);
         return Ok(Decision::Commit(Box::new(plan)));
     }
+    if super::keeps_shapes(store)? {
+        return Err(Refusal::ShapeHistory);
+    }
     // A path or a page that is retired may hide what is there from the caller.
     let retired = request.state.get("records").and_then(|records| records.get("tombstones"));
     require(retired.and_then(Value::as_array).is_some_and(Vec::is_empty), NameUnresolved)?;
@@ -433,6 +436,9 @@ impl Draft {
 
     /// Store the collection, its first row and the intent, and give the answer of the call (`_created_reply`).
     fn commit(self, tx: &Connection, turn: &Turn) -> Result<J, Refusal> {
+        if super::keeps_shapes(tx)? {
+            return Err(Refusal::Conflict);
+        }
         self.is_free(tx).and_then(|()| self.has_room(tx, turn.at_ns)).map_err(|_| Refusal::Conflict)?;
         let taken = "SELECT m.manifest_text FROM collections c JOIN collection_manifests m \
                      ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version LIMIT ?";
diff --git a/native/read-engine/src/record/mod.rs b/native/read-engine/src/record/mod.rs
index 10350e16f2..c8dd2adb1e 100644
--- a/native/read-engine/src/record/mod.rs
+++ b/native/read-engine/src/record/mod.rs
@@ -14,6 +14,7 @@ mod edit;
 mod fields;
 mod governance;
 mod held;
+mod index;
 mod keys;
 mod linked;
 mod links;
@@ -43,7 +44,7 @@ use crate::json::J;
 use crate::note::{back, require};
 use crate::protocol::Reason::{ArgsUnported, BadFrame, CollectionShape, RegistrySkew};
 use crate::records::{self, Collection, Kept, State};
-use crate::rows::{Layout, Stored};
+use crate::rows::Stored;
 use crate::save::plan::{Plan, Stage, Turn};
 use crate::save::{terminal, Decision, Refusal, Request};
 use crate::store::Control;
@@ -51,11 +52,14 @@ use crate::yaml::Y;
 
 use dates::Dates;
 use held::Held;
+use index::Index;
 use row::Before;
 use totals::Moved;
 
 /// `structured_collections.SQLITE_STORAGE`: the rows of a collection that has no files.
 const SQLITE: &str = "sqlite";
+/// `structured_collections.LIFECYCLE_RETIRED`, which Python knows from schema 26 on.
+const RETIRED: &str = "retired";
 /// `records._MAX_WHY_BYTES` and `_MAX_VALUE_BYTES`.
 const MAX_WHY_BYTES: usize = 512;
 const MAX_BODY_BYTES: usize = 32 * 1024;
@@ -124,6 +128,8 @@ struct Target {
     /// Whether the manifest gives each row a file of its own. The store holds the rows of such a collection too, and Python
     /// still proves that the header of a file would give the values of a row back.
     is_filed: bool,
+    /// The index over the rows, where they are kept as documents and a field has one.
+    index: Option<Index>,
 }
 
 type Decided = fn(&Request, &Connection) -> Result<Save, Refusal>;
@@ -218,6 +224,12 @@ fn header_value(manifest: &str, name: &str, control: &Control) -> Result<Option<
     records::header_value(manifest, name, control).ok_or_else(|| back(control.refusal(CollectionShape)))
 }
 
+/// Whether the store keeps the history of each collection's shape, as every store from schema 26 on does.
+fn keeps_shapes(conn: &Connection) -> rusqlite::Result<bool> {
+    let kept = "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type='table' AND name='collection_shape_history')";
+    conn.query_row(kept, [], |row| row.get(0))
+}
+
 /// `records._validate_why`, and no space at the ends.
 fn is_reason(why: &str) -> bool {
     !why.is_empty() && why.trim() == why && why.len() <= MAX_WHY_BYTES && !why.chars().any(char::is_control)
@@ -229,24 +241,24 @@ fn is_plain(body: &str) -> bool {
     body.len() <= MAX_BODY_BYTES && !body.contains("<!--")
 }
 
-/// Whether the collection has totals of a form that this engine does not know, or a change of the layout of its rows under
-/// way, which Python carries on with each row.
-fn is_kept_by_python(conn: &Connection, id: &str) -> rusqlite::Result<bool> {
-    conn.query_row(
-        "SELECT EXISTS(SELECT 1 FROM rollup_definitions WHERE collection_id=?1 \
-                       AND json_extract(definition_json,'$.version') IS NOT 1) \
-         OR EXISTS(SELECT 1 FROM typed_encoding_mappings WHERE collection_id=?1 AND state='building') \
-         OR EXISTS(SELECT 1 FROM query_projection_mappings WHERE collection_id=?1 AND state='building')",
+/// Why the collection is Python's to go on with, if it is: an index or a layout of its rows that is still being built, which
+/// Python carries on with each row, or totals of a form that this engine does not know.
+fn unsettled(conn: &Connection, id: &str) -> rusqlite::Result<Option<Refusal>> {
+    let (is_building, is_unknown): (bool, bool) = conn.query_row(
+        "SELECT EXISTS(SELECT 1 FROM typed_encoding_mappings WHERE collection_id=?1 AND state='building') \
+         OR EXISTS(SELECT 1 FROM query_projection_mappings WHERE collection_id=?1 AND state='building'),\
+         EXISTS(SELECT 1 FROM rollup_definitions WHERE collection_id=?1 AND json_extract(definition_json,'$.version') IS NOT 1)",
         [id],
-        |row| row.get(0),
-    )
+        |row| Ok((row.get(0)?, row.get(1)?)),
+    )?;
+    Ok(if is_building { Some(Refusal::IndexBuilding) } else { is_unknown.then(|| back(CollectionShape)) })
 }
 
 impl Target {
     fn load(
         store: &Connection, control: &Control, found: Collection, profile: Profile, unicode: Unicode,
     ) -> Result<Target, Refusal> {
-        require(found.kept == Kept::Summary && matches!(found.stored, Stored::Native(_)), CollectionShape)?;
+        require(found.kept == Kept::Summary, CollectionShape)?;
         let (manifest_version, audit_head, governance, manifest): (i64, Option<String>, String, String) = store.query_row(
             "SELECT c.manifest_version,c.audit_head,m.governance_json,m.manifest_text FROM collections c \
              JOIN collection_manifests m ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version \
@@ -254,17 +266,26 @@ impl Target {
             [&found.id],
             |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)),
         )?;
-        require(!is_kept_by_python(store, &found.id)?, CollectionShape)?;
+        if let Some(refusal) = unsettled(store, &found.id)? {
+            return Err(refusal);
+        }
+        let index = match found.stored {
+            Stored::Document => Index::ready(store, &found.id)?,
+            Stored::Native(_) => None,
+        };
         let Some(Y::Int(schema_version)) = header_value(&manifest, "schema_version", control)? else {
             return Err(back(CollectionShape));
         };
+        // A store with such a history has collections that take no row any more, and Python says where the row can go.
+        let is_retired = keeps_shapes(store)? && header_value(&manifest, "lifecycle", control)? == Some(Y::Str(RETIRED.into()));
+        require(!is_retired, ArgsUnported)?;
         let storage = header_value(&manifest, "storage", control)?.ok_or_else(|| back(CollectionShape))?;
         Ok(Target {
             is_filed: storage.get("strategy") != Some(&Y::Str(SQLITE.into())),
             pages: views::pages(store, control, &found.id, &found.source, &manifest)?,
             dates: Dates::declared(&manifest, control, &found.fields, profile)?,
             audit_head: audit_head.ok_or_else(|| back(CollectionShape))?,
-            governance, profile, manifest_version, schema_version, unicode, found,
+            governance, profile, manifest_version, schema_version, unicode, found, index,
         })
     }
 
@@ -291,14 +312,20 @@ impl Target {
 
     /// Whether the collection is still in the state that the decision read.
     fn stands(&self, tx: &Connection) -> Result<bool, Refusal> {
-        let now = "SELECT manifest_version=?2 AND generation=?3 AND audit_head=?4 FROM collections WHERE collection_id=?1";
+        let now = "SELECT manifest_version=?2 AND generation=?3 AND audit_head=?4,encoding FROM collections WHERE collection_id=?1";
         let held = params![self.found.id, self.manifest_version, self.found.revision, self.audit_head];
-        if tx.query_row(now, held, |row| row.get(0)).optional()? != Some(true) || is_kept_by_python(tx, &self.found.id)? {
+        let now = tx.query_row(now, held, |row| Ok((row.get::<_, bool>(0)?, row.get::<_, String>(1)?))).optional()?;
+        let Some((true, encoding)) = now else { return Ok(false) };
+        if unsettled(tx, &self.found.id)?.is_some() {
             return Ok(false);
         }
-        let Stored::Native(before) = &self.found.stored else { return Ok(false) };
-        let is_same = |now: Layout| now.generation() == before.generation() && now.table() == before.table();
-        Ok(Layout::ready(tx, &self.found.id)?.is_some_and(is_same))
+        Ok(match (&self.found.stored, Stored::open(tx, &self.found.id, &encoding)?) {
+            (Stored::Native(before), Some(Stored::Native(now))) => {
+                now.generation() == before.generation() && now.table() == before.table()
+            }
+            (Stored::Document, Some(Stored::Document)) => Index::ready(tx, &self.found.id)? == self.index,
+            _ => false,
+        })
     }
 }
 
diff --git a/native/read-engine/src/record/revise.rs b/native/read-engine/src/record/revise.rs
index f12d0f4460..83b1fa96ba 100644
--- a/native/read-engine/src/record/revise.rs
+++ b/native/read-engine/src/record/revise.rs
@@ -16,6 +16,7 @@ use crate::json::J;
 use crate::note::{back, require};
 use crate::protocol::Reason::{ArgsUnported, CollectionShape, StoreError};
 use crate::records::Spec;
+use crate::rows::Stored;
 use crate::save::terminal::dashed;
 use crate::save::{Ids, Refusal, Request};
 use crate::sha256::hex_digest;
@@ -96,6 +97,12 @@ pub fn wanted(
     if added.is_empty() {
         return Ok(None);
     }
+    if super::keeps_shapes(store)? {
+        return Err(Refusal::ShapeHistory);
+    }
+    if matches!(target.found.stored, Stored::Document) {
+        return Err(Refusal::DocumentField);
+    }
     let rules: Rules = super::stated(request, "fields")?;
     require(added.iter().all(|(name, _)| fields::is_plain(name) && !rules.reserved.contains(name)), ArgsUnported)?;
     if request.args.get("item").is_some() && target.profile == Profile::Records {
@@ -327,7 +334,7 @@ impl Revision {
         let target = &save.target;
         // A row that is refused and kept moves no counter of the store, so the plan is not made anew for it.
         let id = &target.found.id;
-        if !target.stands(tx)? || keeps_refused(tx, id)? || has_unknown_page(tx, id)? {
+        if super::keeps_shapes(tx)? || !target.stands(tx)? || keeps_refused(tx, id)? || has_unknown_page(tx, id)? {
             return Err(Refusal::Conflict);
         }
         let at = timeline::written(at_ns);
diff --git a/native/read-engine/src/record/row.rs b/native/read-engine/src/record/row.rs
index faded01d9e..833e6bc3cd 100644
--- a/native/read-engine/src/record/row.rs
+++ b/native/read-engine/src/record/row.rs
@@ -51,13 +51,19 @@ impl Present {
     /// Take the row out of the present state in transaction `txn`, with its natural key and its entries in the indexes.
     /// Its versions stay (`tables.RETRACT_ITEM`, `typed_storage.forget_current`, `index_migrations.forget_item`).
     pub fn retract(&self, tx: &Connection, target: &Target, txn: i64) -> Result<(), Refusal> {
-        let Stored::Native(layout) = &target.found.stored else { return Err(back(CollectionShape)) };
         let left = "UPDATE item_rows SET natural_key=NULL,retracted_txn=? WHERE row_id=? AND row_version=? \
                     AND retracted_txn IS NULL";
         require(tx.execute(left, params![txn, self.row, self.version])? == 1, StoreError)?;
-        // The indexes over the current rows are kept through functions that read the formats that `cells` stored.
-        operand::register_for(tx, layout.table())?;
-        require(tx.execute(&format!("DELETE FROM {} WHERE row_id=?", layout.table()), [self.row])? == 1, StoreError)?;
+        match (&target.found.stored, &target.index) {
+            (Stored::Native(layout), _) => {
+                // The indexes over the current rows are kept through functions that read the formats that `cells` stored.
+                operand::register_for(tx, layout.table())?;
+                let left = format!("DELETE FROM {} WHERE row_id=?", layout.table());
+                require(tx.execute(&left, [self.row])? == 1, StoreError)?;
+            }
+            (Stored::Document, Some(index)) => index.forget(tx, self.row)?,
+            (Stored::Document, None) => {}
+        }
         count(tx, &target.found.id, &[], None)?;
         for index in ["item_references", "item_dates"] {
             tx.execute(&format!("DELETE FROM {index} WHERE row_id=?"), [self.row])?;
@@ -89,7 +95,6 @@ pub struct Before {
 impl Before {
     /// The last version of the row `key`, if there ever was one. A version that cites a source is Python's to go on from.
     pub fn read(conn: &Connection, target: &Target, key: &str) -> Result<Option<Before>, Refusal> {
-        let Stored::Native(layout) = &target.found.stored else { return Err(back(CollectionShape)) };
         let found = conn.query_row(
             "SELECT i.row_id,i.row_version,i.payload_hash,i.governance_json,COALESCE(e.dependency_current_complete,0),\
              EXISTS(SELECT 1 FROM version_source_bindings b WHERE b.row_id=i.row_id AND b.row_version=i.row_version),\
@@ -102,8 +107,8 @@ impl Before {
         type Row = (i64, i64, String, String, bool, bool, bool);
         let found: Option<Row> = found.optional()?;
         let Some((row, version, payload, governance, is_complete, cites, is_retracted)) = found else { return Ok(None) };
-        let (values, body) =
-            read(conn, &target.found.stored, layout, &Memo::default(), row, version)?.ok_or_else(|| back(CollectionShape))?;
+        let read = read(conn, &target.found.stored, &Memo::default(), row, version)?;
+        let (values, body) = read.ok_or_else(|| back(CollectionShape))?;
         require(!cites && super::is_plain(&body), CollectionShape)?;
         Ok(Some(Before { row, key: key.to_owned(), version, payload, values, body, governance, is_complete, is_retracted }))
     }
@@ -126,8 +131,13 @@ impl Version<'_> {
 
     /// Store the version in transaction `txn`, and what the audit says of it. Gives the id of its row.
     pub fn store(&self, tx: &Connection, txn: i64) -> Result<i64, Refusal> {
-        let Stored::Native(layout) = &self.target.found.stored else { return Err(back(CollectionShape)) };
         let id = &self.target.found.id;
+        let values = J::Obj(self.values.to_vec());
+        // A row of cells keeps no document beside them.
+        let (encoding, document) = match &self.target.found.stored {
+            Stored::Native(_) => ("typed-v2", None),
+            Stored::Document => ("json-v1", Some(values.canonical())),
+        };
         let governance = &governance::row_metadata(
             self.target.unicode, &self.target.found.fields, self.values, &self.target.governance,
         )?;
@@ -135,11 +145,11 @@ impl Version<'_> {
             None => {
                 tx.execute(
                     "INSERT INTO item_rows(collection_id,item_key,natural_key,row_version,schema_version,body,\
-                     payload_hash,created_txn,updated_txn,governance_json,encoding) \
-                     VALUES(?,?,?,1,?,?,?,?,?,?,'typed-v2')",
+                     payload_hash,created_txn,updated_txn,governance_json,encoding,values_json) \
+                     VALUES(?,?,?,1,?,?,?,?,?,?,?,?)",
                     params![
                         id, self.key, self.natural_key, self.target.schema_version, self.body, self.payload, txn, txn,
-                        governance,
+                        governance, encoding, document,
                     ],
                 )?;
                 tx.last_insert_rowid()
@@ -152,10 +162,10 @@ impl Version<'_> {
                     tx.execute(stale, [id])?;
                 }
                 let moved = tx.execute(
-                    "UPDATE item_rows SET natural_key=?,row_version=?,values_json=NULL,body=?,payload_hash=?,\
+                    "UPDATE item_rows SET natural_key=?,row_version=?,values_json=?,body=?,payload_hash=?,\
                      updated_txn=?,governance_json=?,retracted_txn=NULL WHERE row_id=? AND row_version=?",
                     params![
-                        self.natural_key, self.number(), self.body, self.payload, txn, governance, before.row,
+                        self.natural_key, self.number(), document, self.body, self.payload, txn, governance, before.row,
                         before.version,
                     ],
                 )?;
@@ -163,7 +173,10 @@ impl Version<'_> {
                 before.row
             }
         };
-        self.payload(tx, layout, row, txn)?;
+        match &self.target.found.stored {
+            Stored::Native(layout) => self.payload(tx, layout, row, txn)?,
+            Stored::Document => self.document(tx, &values, row, txn)?,
+        }
         count(tx, id, self.values, self.replaced().map(|before| before.values.as_slice()))?;
         let (current, prior) = self.complete();
         let (effect, label) = if self.replaced().is_some() { ("update", Some("correction")) } else { ("insert", None) };
@@ -184,6 +197,16 @@ impl Version<'_> {
         Ok(row)
     }
 
+    /// The document of the version, among all of them, and its sort keys. The store itself notes which version it is, as it
+    /// takes the document in (`item_versions_mint_identity`).
+    fn document(&self, tx: &Connection, values: &J, row: i64, txn: i64) -> Result<(), Refusal> {
+        tx.execute(
+            "INSERT INTO item_versions(row_id,row_version,values_json,body,payload_hash,txn_id) VALUES(?,?,?,?,?,?)",
+            params![row, self.number(), values.canonical(), self.body, self.payload, txn],
+        )?;
+        self.target.index.as_ref().map_or(Ok(()), |index| index.put(tx, row, self.key, self.number(), values))
+    }
+
     /// The cells of the version, in the table of the current rows and in the one that keeps every version.
     fn payload(&self, tx: &Connection, layout: &Layout, row: i64, txn: i64) -> Result<(), Refusal> {
         let cells = fields::cells(tx, layout, self.values)?;
@@ -228,11 +251,17 @@ impl Version<'_> {
 /// The values and the body of a stored version.
 type Contents = (Vec<(String, J)>, String);
 
-/// The contents of one stored version, or none where the layout does not hold it.
-pub fn read(
-    conn: &Connection, stored: &Stored, layout: &Layout, memo: &Memo, row: i64, version: i64,
-) -> Result<Option<Contents>, Refusal> {
-    let (columns, versions) = (stored.row_columns(), layout.versions());
+/// The contents of one stored version, or none where the store does not hold it in a way that this engine reads. A version
+/// stays as it was written, so a collection that keeps cells now may have older ones as documents
+/// (`typed_storage.version_values`).
+pub fn read(conn: &Connection, stored: &Stored, memo: &Memo, row: i64, version: i64) -> Result<Option<Contents>, Refusal> {
+    let written = "SELECT encoding FROM version_identity WHERE row_id=? AND row_version=?";
+    let written: Option<String> = conn.query_row(written, [row, version], |row| row.get(0)).optional()?;
+    let is_document = written.as_deref() == Some("json-v1");
+    let (stored, versions, columns) = match stored {
+        Stored::Native(layout) if !is_document => (stored, layout.versions(), stored.row_columns()),
+        _ => (&Stored::Document, "item_versions".to_owned(), "q.values_json".to_owned()),
+    };
     let mut kept = conn.prepare(&format!("SELECT q.body,{columns} FROM {versions} q WHERE q.row_id=? AND q.row_version=?"))?;
     let found = kept
         .query_row([row, version], |row| {
diff --git a/native/read-engine/src/record/timeline.rs b/native/read-engine/src/record/timeline.rs
index 8fe84272c7..a4aac2193f 100644
--- a/native/read-engine/src/record/timeline.rs
+++ b/native/read-engine/src/record/timeline.rs
@@ -319,9 +319,8 @@ pub(super) struct Point {
     txn: i64,
 }
 
-/// `timeline.histories` of one row, whose every version must have the layout that its collection has now.
+/// `timeline.histories` of one row. Every version of cells must have the layout that its collection has now.
 pub(super) fn versions(before: &Before) -> Result<Vec<Version>, Refusal> {
-    let Stored::Native(layout) = before.stored else { return Err(back(CollectionShape)) };
     let time = |text: String| Effective::parse(&text).ok_or_else(|| back(CollectionShape));
     let mut said = before.conn.prepare(
         "SELECT v.row_version,v.txn_id,t.commit_seq,t.committed_at,e.effective_at,t.transition_id FROM version_identity v \
@@ -333,7 +332,7 @@ pub(super) fn versions(before: &Before) -> Result<Vec<Version>, Refusal> {
     let (mut found, memo) = (Vec::new(), Memo::default());
     while let Some(row) = said.next()? {
         let (version, written, stated): (i64, String, Option<String>) = (row.get(0)?, row.get(3)?, row.get(4)?);
-        let values = row::read(before.conn, before.stored, layout, &memo, before.row, version)?;
+        let values = row::read(before.conn, before.stored, &memo, before.row, version)?;
         found.push(Version {
             txn: row.get(1)?,
             transition: row.get(5)?,
diff --git a/native/read-engine/src/record/totals.rs b/native/read-engine/src/record/totals.rs
index 7ae609af48..a86dec9e2a 100644
--- a/native/read-engine/src/record/totals.rs
+++ b/native/read-engine/src/record/totals.rs
@@ -11,7 +11,6 @@ use crate::json::J;
 use crate::note::back;
 use crate::protocol::Reason::{CollectionShape, StoreError};
 use crate::records::Kind;
-use crate::rows::Stored;
 use crate::save::Refusal;
 
 /// The version of a definition that this engine reads (`rollups.decode`).
@@ -181,7 +180,6 @@ impl Rollup {
 
     /// Find the least, the greatest and the latest value among the rows that a bucket still has.
     fn hold_again(&self, tx: &Connection, target: &Target, place: &Place, state: &mut State) -> Result<(), Refusal> {
-        let Stored::Native(layout) = &target.found.stored else { return Err(back(CollectionShape)) };
         state.fields.iter_mut().for_each(Accumulator::clear_extremes);
         let mut members = tx.prepare(
             "SELECT m.row_id,i.item_key,i.row_version FROM rollup_members m JOIN items i ON i.row_id=m.row_id \
@@ -191,7 +189,7 @@ impl Rollup {
         let memo = Memo::default();
         while let Some(member) = members.next()? {
             let (id, key, version): (i64, String, i64) = (member.get(0)?, member.get(1)?, member.get(2)?);
-            let read = row::read(tx, &target.found.stored, layout, &memo, id, version)?;
+            let read = row::read(tx, &target.found.stored, &memo, id, version)?;
             let (values, _) = read.ok_or_else(|| back(CollectionShape))?;
             let current = self.place(&values)?.filter(|current| (&current.bucket, &current.groups) == (&place.bucket, &place.groups));
             let current = current.ok_or_else(|| back(StoreError))?;
@@ -282,8 +280,7 @@ pub fn forget(tx: &Connection, target: &Target, left: &row::Present) -> Result<(
     if declared.is_empty() {
         return Ok(());
     }
-    let Stored::Native(layout) = &target.found.stored else { return Err(back(CollectionShape)) };
-    let read = row::read(tx, &target.found.stored, layout, &Memo::default(), left.row, left.version)?;
+    let read = row::read(tx, &target.found.stored, &Memo::default(), left.row, left.version)?;
     let (values, _) = read.ok_or_else(|| back(CollectionShape))?;
     let moved = Moved { row: left.row, key: &left.key, values: None, previous: Some(&values) };
     declared.iter().try_for_each(|rollup| rollup.carry(tx, target, moved))
diff --git a/native/read-engine/src/record/verify.rs b/native/read-engine/src/record/verify.rs
index bc4b310167..7092e65afa 100644
--- a/native/read-engine/src/record/verify.rs
+++ b/native/read-engine/src/record/verify.rs
@@ -20,7 +20,6 @@ use crate::fold::Unicode;
 use crate::json::J;
 use crate::note::{back, require};
 use crate::protocol::Reason::StoreError;
-use crate::rows::Stored;
 use crate::save::Refusal;
 use crate::sha256::hex_digest;
 
@@ -166,8 +165,7 @@ fn written(tx: &Connection, target: &Target, txn: &J, number: i64) -> Result<Vec
 
 /// The hash of the stored version that an effect names (`tokens.payload_hash`).
 fn payload(tx: &Connection, target: &Target, effect: &J, row: i64, version: i64) -> Result<J, Refusal> {
-    let Stored::Native(layout) = &target.found.stored else { return Err(back(StoreError)) };
-    let stored = row::read(tx, &target.found.stored, layout, &Memo::default(), row, version)?;
+    let stored = row::read(tx, &target.found.stored, &Memo::default(), row, version)?;
     let (mut values, body) = stored.ok_or_else(|| back(StoreError))?;
     values.sort_by(|left, right| left.0.cmp(&right.0));
     let unicode = target.unicode;
diff --git a/native/read-engine/src/save/mod.rs b/native/read-engine/src/save/mod.rs
index 11709d2245..9af231065d 100644
--- a/native/read-engine/src/save/mod.rs
+++ b/native/read-engine/src/save/mod.rs
@@ -140,6 +140,14 @@ pub enum Refusal {
     /// `registry_skew`, `args_unported`, `page_unported`, `store_closed`, `store_schema`, `identity_mismatch` and
     /// `deadline`.
     Engine(Reason),
+    /// The save gives a new field to a collection whose rows are kept as documents. Python builds its index again.
+    DocumentField,
+    /// Python is building an index of the collection, or the layout of its rows, and carries it on with each row.
+    IndexBuilding,
+    /// A value has no sort key in an index of the collection.
+    IndexValue,
+    /// The save changes the shape of a collection in a store that keeps a history of it, which Python alone writes.
+    ShapeHistory,
     /// The save would move a class of the access policy from one page to another.
     ClassScope,
     /// Python has still to derive the names or the classes of a page that the save writes, or could not read its file.
@@ -208,6 +216,10 @@ impl Refusal {
     pub fn as_str(self) -> &'static str {
         match self {
             Refusal::Engine(reason) => reason.as_str(),
+            Refusal::DocumentField => "document_field",
+            Refusal::IndexBuilding => "index_building",
+            Refusal::IndexValue => "index_value",
+            Refusal::ShapeHistory => "shape_history",
             Refusal::ClassScope => "class_scope",
             Refusal::LineageOwed => "lineage_owed",
             Refusal::NameRule => "name_rule",
diff --git a/native/read-engine/src/save/txn.rs b/native/read-engine/src/save/txn.rs
index b31c72b290..f0616b234b 100644
--- a/native/read-engine/src/save/txn.rs
+++ b/native/read-engine/src/save/txn.rs
@@ -28,7 +28,7 @@ use crate::derive::pyjson;
 use crate::engine::thread_cpu_ms;
 use crate::json::J;
 use crate::protocol::{FileIdentity, Reason, StoreRef};
-use crate::store::{hold_gate_under, PROGRESS_STEPS, STORE_FILE, STORE_SCHEMA};
+use crate::store::{hold_gate_under, PROGRESS_STEPS, STORE_FILE, STORE_SCHEMAS};
 
 /// How long a save waits for its turn, and how long it may then keep every other writer out.
 const WAIT: Duration = Duration::from_millis(250);
@@ -303,7 +303,7 @@ fn admitted(tx: &Transaction, store: &StoreRef) -> Result<i64, Refusal> {
     {
         return Err(Reason::IdentityMismatch.into());
     }
-    if meta("schema_version")?.as_deref() != Some(STORE_SCHEMA) {
+    if !meta("schema_version")?.is_some_and(|schema| STORE_SCHEMAS.contains(&schema.as_str())) {
         return Err(Reason::StoreSchema.into());
     }
     unfenced(tx)?;
diff --git a/native/read-engine/src/store.rs b/native/read-engine/src/store.rs
index b751d89cfe..ce61fd346b 100644
--- a/native/read-engine/src/store.rs
+++ b/native/read-engine/src/store.rs
@@ -24,9 +24,10 @@ use crate::protocol::{FileIdentity, Reason, StoreRef};
 /// The worker's collection store, which holds the store identity (`connection.STORE_FILENAME` in Python).
 /// The integration test reads that constant and fails when the two disagree.
 pub const STORE_FILE: &str = "collections.sqlite";
-/// The one store that this engine reads and writes, `schema.SCHEMA_VERSION` as a text. A test compares the two. A store
-/// with another number may hold what the engine does not know, so Python answers there.
-pub const STORE_SCHEMA: &str = "25";
+/// The stores that this engine reads and writes, each a `schema.SCHEMA_VERSION` as a text. A test looks for Python's own.
+/// A store with another number may hold what the engine does not know, so Python answers there. From 26 on the store keeps
+/// the history of each collection's shape (`record::keeps_shapes`).
+pub const STORE_SCHEMAS: [&str; 2] = ["25", "26"];
 /// The table of the custody mark file that holds a row once the worker has seen custody
 /// (`session_emission.CUSTODY_TABLE`).
 const CUSTODY_TABLE: &str = "custody";
@@ -370,7 +371,7 @@ impl Store {
         if store_id != store.store_id || instance_id != store.instance_id {
             return Err(Reason::IdentityMismatch);
         }
-        if schema.as_deref() != Some(STORE_SCHEMA) {
+        if !schema.is_some_and(|schema| STORE_SCHEMAS.contains(&schema.as_str())) {
             return Err(Reason::StoreSchema);
         }
         window.commit_seq = commit_seq;
RED_PATCH_END
cp "$EVERMATTER_SAVE_TEST_BINARY" $T/after-the-change; git apply -R $T/engine.patch && cargo test --no-run --locked --manifest-path $M > $T/before.txt 2>&1; echo "BEFORE: apply and build exit $?"; grep -aE -A8 "^error" $T/before.txt | head -40
export EVERMATTER_SAVE_TEST_BINARY=$(sed -n "s/.*unittests src.main.rs (\(.*\)).*/\1/p" $T/before.txt | tail -1 | xargs -r realpath)
one -n 4 native/test_record_documents.py native/test_record_saves.py::test_a_save_stores_what_python_stores native/test_record_shape_history.py native/test_record_create.py::test_a_create_stores_what_python_stores "native/test_save_commit_hostile.py::test_a_save_is_made_in_a_store_that_keeps_the_history_of_shapes" > $T/before-tests.txt 2>&1; echo "BEFORE THE CHANGE, failures are expected:"; grep -aE "^FAILED|^ERROR| passed| failed" $T/before-tests.txt | cut -c1-300; grep -aE "^E  " $T/before-tests.txt | cut -c1-300 | head -120
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: rows"
