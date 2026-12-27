//! The record of a pack as a save writes it (`record.render`): the document that `record.read` gives, changed field by
//! field, and its text.
//!
//! Python loads a record into fields that it knows and writes all of them. So this port takes only a record that Python
//! would write as it stands: then each value that a save leaves alone stays as it is, and the text needs no defaults.

use super::record::{key_of, known_fields, load, pack_document, part_documents, path_of, text, valid_part, MAX_RECORD_BYTES};
use super::yaml_text::holds;
use super::{Packs, UNPORTED};
use crate::derive::pyjson::{dumps, UNICODE_SORTED};
use crate::json::J;
use crate::protocol::Reason;

/// `record.RECORD_VERSION`.
const RECORD_VERSION: i64 = 1;
const VERSION: (&str, J) = ("record_version", J::Int(RECORD_VERSION));
const PACK: &str = "pack";
const PARTS: &str = "parts";

#[derive(Debug, PartialEq)]
pub struct Record {
    key: String,
    pack: J,
}

impl Record {
    /// `record.read` of an installed pack. A pack without a record is Python's to answer.
    pub fn read(packs: &mut Packs, id: &str, part_fields: &[String]) -> Result<Record, Reason> {
        packs.go_on()?;
        let key = key_of(id);
        let path = path_of(&packs.state.records, &key);
        let place = packs.root.look(&path);
        if place.is_err_and(|error| error.kind() == std::io::ErrorKind::NotFound) {
            return Err(Reason::NameUnresolved);
        }
        packs.rests_on(&path, &key);
        let bytes = packs.file(&path, MAX_RECORD_BYTES)?;
        Record::parse(&bytes, key, &packs.state.record_fields, part_fields)
    }

    fn parse(bytes: &[u8], key: String, fields: &[String], part_fields: &[String]) -> Result<Record, Reason> {
        let J::Obj(entries) = load(bytes).map_err(|_| UNPORTED)? else { return Err(UNPORTED) };
        let pack = entries.into_iter().find(|(name, _)| name == PACK).map(|(_, pack)| pack).ok_or(UNPORTED)?;
        let record = Record { key, pack };
        // `asdict` writes every field, and a field of a part that Python does not know is lost.
        let has_all = |of: &J, fields: &[String]| known_fields(of, fields) && fields.iter().all(|name| of.get(name).is_some());
        holds(has_all(&record.pack, fields))?;
        holds(record.parts().iter().all(|(_, part)| has_all(part, part_fields)))?;
        holds(record.render()?.as_bytes() == bytes)?;
        Ok(record)
    }

    /// `record.render`, with the rules that Python checks before it writes.
    pub fn render(&self) -> Result<String, Reason> {
        holds(pack_document(&self.pack).is_some() && self.text("id").is_some_and(|id| key_of(id) == self.key))?;
        holds(part_documents(&self.pack).ok_or(UNPORTED)?.iter().all(|(_, part)| valid_part(part)))?;
        let document = J::obj([VERSION, (PACK, self.pack.clone())]);
        Ok(format!("{}\n", dumps(&document, UNICODE_SORTED)))
    }

    pub fn pack(&self) -> &J {
        &self.pack
    }

    /// The text at `name`, or None where the field holds none.
    pub fn text(&self, name: &str) -> Option<&str> {
        text(&self.pack, name)
    }

    /// The parts in the order in which Python visits them: that of the text, which is the order of their ids.
    pub fn parts(&self) -> &[(String, J)] {
        part_documents(&self.pack).unwrap_or_default()
    }

    /// Give a field of the pack another value. Each field stands in the document, for `parse` takes no other one.
    pub fn set(&mut self, name: &str, value: J) {
        put(&mut self.pack, name, value);
    }

    /// The same for a field of the part at this place of `parts`.
    pub fn set_part(&mut self, at: usize, name: &str, value: J) {
        let J::Obj(entries) = &mut self.pack else { return };
        if let Some((_, J::Obj(parts))) = entries.iter_mut().find(|(field, _)| field == PARTS) {
            put(&mut parts[at].1, name, value);
        }
    }
}

fn put(of: &mut J, name: &str, value: J) {
    let J::Obj(entries) = of else { return };
    if let Some((_, held)) = entries.iter_mut().find(|(field, _)| field == name) {
        *held = value;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const PACK_FIELDS: [&str; 7] = ["capabilities", "id", "parts", "plan", "plan_id", "source", "state"];

    fn read(text: &str) -> Result<Record, Reason> {
        let fields = [&PACK_FIELDS[..], &["version"]].concat().iter().map(|name| (*name).to_owned()).collect::<Vec<_>>();
        let part_fields = ["disposition", "held", "id", "kind"].map(str::to_owned);
        Record::parse(text.as_bytes(), key_of("tool-shelf"), &fields, &part_fields)
    }

    fn document(parts: &str, version: &str) -> String {
        format!(
            "{{\"pack\": {{\"capabilities\": [], \"id\": \"tool-shelf\", \"parts\": {{{parts}}}, \"plan\": {{\"größe\": 1.5}}, \
             \"plan_id\": \"p\", \"source\": \"s\", \"state\": \"installed\"{version}}}, \"record_version\": 1}}\n"
        )
    }

    const PLANE: &str = r#""plane": {"disposition": "created", "held": null, "id": "plane", "kind": "skill"}"#;
    const ADZE: &str = r#""adze": {"disposition": "created", "held": null, "id": "adze", "kind": "skill"}"#;

    /// Catches a save that would bring back a field, an order or a spelling that Python does not write.
    #[test]
    fn only_a_record_that_python_would_write_again_is_taken() {
        let (version, both) = (r#", "version": "1.0.0""#, format!("{ADZE}, {PLANE}"));
        let good = document(&both, version);
        assert_eq!(read(&good).unwrap().render().unwrap(), good);
        for other in [
            document(&format!("{PLANE}, {ADZE}"), version), // another order
            document(&both, ""),                            // a field that Python adds
            document(&both, r#", "version": "1.0.0", "wood": 1"#),
            document(&PLANE.replace("}", r#", "wood": 1}"#), version), // one that Python drops
            document(&PLANE.replace(r#""held": null, "#, ""), version),
            document(&both, r#", "version": "1.0.0", "version": "1.0.0""#),
            good.replace("größe", "gr\\u00f6\\u00dfe"),
            good.replace("1.5", "1.50"),
            good.replace(": 1}", ": 2}"),
            good.trim_end().to_owned(),
            good.replace("tool-shelf", "tool-shelv"),
        ] {
            assert_eq!(read(&other), Err(UNPORTED), "{other}");
        }
    }

    #[test]
    fn a_change_reaches_the_field_that_it_names_alone() {
        let old = document(&format!("{ADZE}, {PLANE}"), r#", "version": "1.0.0""#);
        let mut record = read(&old).unwrap();
        record.set("state", J::str("disabled"));
        record.set_part(1, "held", J::obj([("reason", J::str("é"))]));
        let plane = PLANE.replace("null", r#"{"reason": "é"}"#);
        assert_eq!(record.render().unwrap(), old.replace("installed", "disabled").replace(PLANE, &plane));
        record.set("state", J::str("afloat"));
        assert_eq!(record.render(), Err(UNPORTED), "Python does not write a state that it does not know");
    }
}
