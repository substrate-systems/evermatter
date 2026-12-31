//! The point-read route of `source_corrections.resolve_current`. Python still answers when it
//! would have to recover a moved successor by scanning the canonical files.

use super::*;
use std::fs::{File, Metadata};

const RECEIPT_BYTES: u64 = 16 * 1024;
const MAX_HOPS: usize = 32;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Receipt {
    version: i64,
    old_ref: String,
    new_ref: String,
    new_path: String,
    expected_hash: String,
    reason: String,
    timestamp: String,
}

fn ref_id(value: &str) -> Option<&str> {
    let id = value.strip_prefix("evermatter://memory/").or_else(|| value.strip_prefix("exomem://memory/"))?;
    canonical_uuid(id).then_some(id)
}

impl Receipt {
    fn successor(&self, id: &str) -> Option<&str> {
        (self.version == 1
            && ref_id(&self.old_ref) == Some(id)
            && self.expected_hash.len() == 64
            && self.expected_hash.bytes().all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
            && !py_strip(&self.reason).is_empty()
            && self.reason.chars().count() <= 2048
            && crate::calendar::is_iso_datetime(&self.timestamp.replace('Z', "+00:00")) == Some(true))
            .then(|| ref_id(&self.new_ref))?
    }
}

type Stamp = (u64, u64, u64, i64, i64, i64, i64);

fn stamp(meta: &Metadata) -> Stamp {
    (meta.dev(), meta.ino(), meta.size(), meta.mtime(), meta.mtime_nsec(), meta.ctime(), meta.ctime_nsec())
}

fn regular(meta: &Metadata) -> bool {
    meta.is_file() && meta.nlink() == 1
}

fn opened(root: &Root, path: &str) -> Result<Option<File>, Reason> {
    match root.file(path, libc::O_NONBLOCK) {
        Ok(file) => Ok(Some(file)),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(_) => Err(Reason::Replaced),
    }
}

fn read(root: &Root, path: &str, limit: u64) -> Result<Option<(Vec<u8>, Stamp)>, Reason> {
    let Some(mut file) = opened(root, path)? else { return Ok(None) };
    let before = file.metadata().map_err(|_| Reason::Replaced)?;
    if !regular(&before) || before.len() > limit {
        return Err(Reason::Replaced);
    }
    let mut bytes = Vec::new();
    (&mut file).take(limit + 1).read_to_end(&mut bytes).map_err(|_| Reason::Replaced)?;
    let after = file.metadata().map_err(|_| Reason::Replaced)?;
    if bytes.len() as u64 != before.len() || stamp(&before) != stamp(&after) || !regular(&after) {
        return Err(Reason::Replaced);
    }
    Ok(Some((bytes, stamp(&after))))
}

struct Chain {
    root: Root,
    checked: Vec<(String, Option<Stamp>)>,
}

impl Chain {
    fn check(&self, control: &Control) -> Result<(), Reason> {
        for (path, expected) in &self.checked {
            check_time(control)?;
            let found = opened(&self.root, path)?
                .map(|file| file.metadata().map(|meta| stamp(&meta)))
                .transpose().map_err(|_| Reason::Replaced)?;
            if found != *expected {
                return Err(Reason::Replaced);
            }
        }
        Ok(())
    }

    fn page(&mut self, page: &Page) -> Result<(), Reason> {
        let stem = page.path.strip_suffix(".md").ok_or(Reason::Replaced)?;
        // A companion changes which file is canonical. Python's recovery walk owns those pairs.
        for companion in [format!("{stem}-notes.md"), format!("{}.md", page.path)] {
            if opened(&self.root, &companion)?.is_some() {
                return Err(Reason::Replaced);
            }
            self.checked.push((companion, None));
        }
        let length = (page.head.len() + page.body.len()) as u64;
        let (bytes, at) = read(&self.root, &page.path, length)?.ok_or(Reason::Replaced)?;
        if sha256::hex_digest(&bytes) != page.sha256 {
            return Err(Reason::Replaced);
        }
        self.checked.push((page.path.clone(), Some(at)));
        Ok(())
    }
}

fn check_time(control: &Control) -> Result<(), Reason> {
    control.stop_reason().map_or(Ok(()), Err)
}

pub(crate) struct Resolution {
    former: Vec<Record>,
    fields: J,
    proof: Chain,
}

impl Resolution {
    /// The reference of the page that was asked for, when every file on the way still says what was read from it.
    pub(crate) fn requested(&self, control: &Control) -> Result<&str, Reason> {
        self.proof.check(control)?;
        Ok(&self.former[0].unit)
    }

    pub(super) fn finish(self, reply: &mut Reply, control: &Control, header: bool) -> Result<(), Reason> {
        self.proof.check(control)?;
        let J::Obj(fields) = &mut reply.reply else { return Err(Reason::Replaced) };
        let at = fields.iter().position(|(name, _)| name == "cited_by" || name == "ocr_text_available")
            .unwrap_or(fields.len());
        fields.insert(at, ("source_resolution".to_owned(), self.fields));
        let requested = self.former[0].path.clone();
        for record in self.former {
            check_time(control)?;
            if reply.records.iter().any(|other| other.path == record.path) {
                return Err(Reason::Replaced);
            }
            reply.intents.push(J::obj([("kind", J::str("correction_check")), ("path", J::str(&record.path))]));
            reply.records.push(record);
        }
        // Python logs the originally requested read before following it, and then logs the selected read.
        reply.intents.splice(..0, read_intents(&requested, header, false));
        Ok(())
    }
}

/// Read the deterministic receipt slot first. An ordinary raw page without a receipt needs no disk page read.
pub(crate) fn follow(reader: &Reader, mut page: Page, id: &str) -> Result<(Page, Option<Resolution>), Reason> {
    let state = reader.state;
    let root = Path::new(&state.vault.root);
    let folder = Path::new(&state.sources.corrections).strip_prefix(root)
        .ok().and_then(Path::to_str).ok_or(Reason::Replaced)?;
    let root = Root::open(root).map_err(|_| Reason::Replaced)?;
    let mut proof = Chain { root, checked: Vec::new() };
    let mut former = Vec::new();
    let mut seen = BTreeSet::new();
    let mut id = id.to_owned();
    for hop in 0..=MAX_HOPS {
        check_time(reader.control)?;
        let slot = format!("{folder}/{id}.json");
        let entry = read(&proof.root, &slot, RECEIPT_BYTES)?;
        if hop == 0 && entry.is_none() {
            return Ok((page, None));
        }
        let kind = match page.frontmatter.get("type") {
            Some(Y::Str(kind)) => kind,
            _ => return Err(Reason::Replaced),
        };
        if !page.headed
            || !raw_type(&page.frontmatter)?
            || !matches!(pack()?.get(kind), Some(Y::Map(entry)) if frontmatter_role(entry) == Some("source"))
            || state.refuse_keys.iter().any(|key| page.frontmatter.get(key).is_some())
        {
            return Err(Reason::Replaced);
        }
        proof.page(&page)?;
        let Some((bytes, at)) = entry else {
            proof.checked.push((slot, None));
            let original: &Record = &former[0];
            let fields = J::obj([
                ("requested_path", J::str(&original.path)),
                ("requested_ref", J::str(&original.unit)),
                ("selected_path", J::str(&page.path)),
                ("selected_ref", J::str(format!("{}{id}", state.names.ref_prefix))),
                ("corrected", J::Bool(original.path != page.path)),
            ]);
            return Ok((page, Some(Resolution { former, fields, proof })));
        };
        if hop == MAX_HOPS || !seen.insert(id.clone()) {
            return Err(Reason::Replaced);
        }
        proof.checked.push((slot, Some(at)));
        let receipt: Receipt = serde_json::from_slice(&bytes).map_err(|_| Reason::Replaced)?;
        let next = receipt.successor(&id).ok_or(Reason::Replaced)?;
        if !served_path(&receipt.new_path, state) {
            return Err(Reason::Replaced);
        }
        let selected = reader.found(&receipt.new_path).map_err(|_| reader.control.refusal(Reason::Replaced))?;
        let predecessor = match selected.frontmatter.get("supersedes") {
            Some(Y::Str(value)) => ref_id(value),
            _ => None,
        };
        if identity(&selected.frontmatter, &state.names.identity_keys)? != Identity::Valid(next.to_owned())
            || predecessor != Some(id.as_str())
        {
            return Err(Reason::Replaced);
        }
        former.push(Record {
            path: page.path,
            unit: format!("{}{id}", state.names.ref_prefix),
            revision: page.revision,
            fragment: String::new(),
            whole: false,
        });
        (page, id) = (selected, next.to_owned());
    }
    Err(Reason::Replaced)
}

#[cfg(test)]
mod tests {
    use super::*;

    const ORIGINAL: &str = "00000000-0000-4000-8000-0000000000a1";
    const SUCCESSOR: &str = "00000000-0000-4000-8000-0000000000a2";

    fn receipt() -> Receipt {
        Receipt {
            version: 1,
            old_ref: format!("evermatter://memory/{ORIGINAL}"),
            new_ref: format!("exomem://memory/{SUCCESSOR}"),
            new_path: "Knowledge Base/Sources/Fenmere.md".to_owned(),
            expected_hash: "a".repeat(64),
            reason: "The marker moved.".to_owned(),
            timestamp: "2026-01-02T03:04:05Z".to_owned(),
        }
    }

    #[test]
    fn a_receipt_binds_its_slot_and_both_reference_schemes() {
        let receipt = receipt();
        assert_eq!(receipt.successor(ORIGINAL), Some(SUCCESSOR));
        assert_eq!(receipt.successor(SUCCESSOR), None);
    }

    #[test]
    fn a_receipt_of_another_version_does_not_redirect() {
        assert_eq!(Receipt { version: 2, ..receipt() }.successor(ORIGINAL), None);
    }

    #[test]
    fn a_noncanonical_hash_does_not_redirect() {
        assert_eq!(Receipt { expected_hash: "A".repeat(64), ..receipt() }.successor(ORIGINAL), None);
    }

    #[test]
    fn a_reason_of_only_python_whitespace_does_not_redirect() {
        assert_eq!(Receipt { reason: "\u{85} \t".to_owned(), ..receipt() }.successor(ORIGINAL), None);
    }

    #[test]
    fn a_timestamp_that_python_refuses_does_not_redirect() {
        assert_eq!(Receipt { timestamp: "2026-01-02T26:04:05Z".to_owned(), ..receipt() }.successor(ORIGINAL), None);
    }
}
