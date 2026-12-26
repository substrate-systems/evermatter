//! The records of installed packs (`record.py`), one file for each pack, named by the hash of the pack's id.
//!
//! A record that Python cannot read is a warning of the list, so the engine says "unreadable" only where Python surely
//! does. A text that it reads in another way than Python, or cannot be sure of, refuses the call.

use std::io;

use super::{truthy, Packs, UNPORTED};
use crate::json::{float_repr, J};
use crate::protocol::Reason;
use crate::sha256;

/// `record.RECORD_VERSION`.
const VERSION: i64 = 1;
/// `record.PAGE_SIZE`: the records that one page visits.
const PAGE_SIZE: usize = 16;
/// The most bytes of a record that this port reads. Python has no bound.
pub(super) const MAX_RECORD_BYTES: u64 = 16 << 20;
/// The deepest JSON that this port reads. Python stops where its own stack does.
const MAX_DEPTH: usize = 200;

// The closed values of the record format (`record.py`), which the code of both sides implements.
const STATES: [&str; 4] = ["installing", "installed", "upgrading", "disabled"];
const UNFINISHED: [&str; 2] = ["installing", "upgrading"];
const PENDING: [&str; 2] = ["install", "upgrade"];
const CREATE: &str = "create";
const ACTIONS: [&str; 11] =
    [CREATE, "map", "skip", "present", "keep", "apply", "rebase", "hold", "leave_deleted", "resolve", "gone"];
/// The part kinds that the owner gets as a page (`format.KIND_SKILL`, `format.KIND_COLLECTION`).
const PAGES: [&str; 2] = ["skill", "collection"];

/// `re.fullmatch("[0-9a-f]{64}", text)`.
pub fn is_key(text: &str) -> bool {
    text.len() == 64 && is_hex(text)
}

fn is_hex(text: &str) -> bool {
    text.bytes().all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
}

/// `symbols.SLUG.fullmatch`.
pub fn is_slug(text: &str) -> bool {
    text.split('-').all(|word| !word.is_empty() && word.bytes().all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'z')))
}

/// `record.record_key`.
pub fn key_of(id: &str) -> String {
    sha256::hex_digest(id.as_bytes())
}

/// `record._relative`.
pub fn path_of(folder: &str, key: &str) -> String {
    format!("{folder}/{}/{}/{}.json", &key[..2], &key[2..4], &key[4..])
}

/// The two sentences of `record.unreadable`, as a warning joins them.
pub fn unreadable(path: &str) -> String {
    format!("an installed pack record is not valid. Restore {path} from a backup before using the affected pack.")
}

/// One page of record names.
pub struct Keys {
    pub shown: Vec<String>,
    /// The first record that the page does not visit.
    pub more: Option<String>,
}

/// `record.page_keys`. None where the folders of the records are not all folders, which Python says it cannot read.
pub fn page_keys(packs: &Packs, start: &str) -> Result<Option<Keys>, Reason> {
    let folder = &packs.state.records;
    let mut shown = Vec::new();
    match packs.root.look(folder) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(Some(Keys { shown, more: None })),
        Err(_) => return Err(UNPORTED),
        Ok(_) => {}
    }
    if !visit(packs, folder, "", start, &mut shown)? {
        return Ok(None);
    }
    let more = (shown.len() > PAGE_SIZE).then(|| shown.pop()).flatten();
    Ok(Some(Keys { shown, more }))
}

/// `record._keys`: the names in digest order, up to the first that the page does not show. No later folder is opened,
/// because Python opens none. False where Python cannot read a folder.
fn visit(packs: &Packs, folder: &str, prefix: &str, start: &str, found: &mut Vec<String>) -> Result<bool, Reason> {
    packs.go_on()?;
    let entries = match packs.root.list(folder) {
        Ok(entries) => entries,
        // Only a plain file in the place of a folder is an error that surely is Python's too.
        Err(error) => {
            let file =
                error.kind() == io::ErrorKind::NotADirectory && packs.root.look(folder).is_ok_and(|at| at.is_file());
            return if file { Ok(false) } else { Err(UNPORTED) };
        }
    };
    let mut names = Vec::new();
    for entry in entries {
        // A name that is no text is none of the names below.
        if let Ok(name) = entry.map_err(|_| UNPORTED)?.file_name().into_string() {
            names.push(name);
        }
    }
    names.sort_unstable();
    for name in names {
        if found.len() > PAGE_SIZE {
            break;
        }
        if prefix.len() == 4 {
            let key = name.strip_suffix(".json").filter(|stem| stem.len() == 60 && is_hex(stem));
            if let Some(key) = key.map(|stem| format!("{prefix}{stem}")).filter(|key| key.as_str() >= start) {
                found.push(key);
            }
        } else if name.len() == 2 && is_hex(&name) {
            let branch = format!("{prefix}{name}");
            let from = &start[..start.len().min(branch.len())];
            if branch.as_str() >= from && !visit(packs, &format!("{folder}/{name}"), &branch, start, found)? {
                return Ok(false);
            }
        }
    }
    Ok(true)
}

/// `record.read_document`: the pack that the record of `key` holds, or none where the record is not valid.
pub fn read_document(packs: &mut Packs, key: &str) -> Result<Option<J>, Reason> {
    packs.go_on()?;
    let path = path_of(&packs.state.records, key);
    packs.rests_on(&path, key);
    let bytes = packs.file(&path, MAX_RECORD_BYTES)?;
    let record = match load(&bytes) {
        Ok(record) => record,
        Err(Unread::Invalid) => return Ok(None),
        Err(Unread::Unsure) => return Err(UNPORTED),
    };
    // Python counts `true` and `1.0` as 1.
    let known = match record.get("record_version") {
        Some(J::Int(version)) => *version == VERSION,
        Some(J::Float(version)) => *version == VERSION as f64,
        Some(J::Bool(version)) => *version,
        _ => false,
    };
    let J::Obj(entries) = record else { return Ok(None) };
    let pack = entries.into_iter().find(|(name, _)| name == "pack").map(|(_, pack)| pack);
    let valid = |pack: &J| pack_document(pack).is_some() && text(pack, "id").is_some_and(|id| key_of(id) == key);
    Ok(pack.filter(|pack| known && valid(pack)))
}

/// The text at `name` of a mapping, if it is one.
pub fn text<'a>(of: &'a J, name: &str) -> Option<&'a str> {
    match of.get(name) {
        Some(J::Str(text)) => Some(text),
        _ => None,
    }
}

/// `value is None or isinstance(value, str)`, where a missing key is `None`.
fn text_or_none(of: &J, name: &str) -> bool {
    matches!(of.get(name), None | Some(J::Null | J::Str(_)))
}

/// The entries at `name`, none of them for a missing key, or nothing where the value is no mapping.
fn mapping<'a>(of: &'a J, name: &str) -> Option<&'a [(String, J)]> {
    match of.get(name) {
        None => Some(&[]),
        Some(J::Obj(entries)) => Some(entries),
        Some(_) => None,
    }
}

/// The items at `name`, none of them for a missing key, or nothing where the value is no list.
fn items<'a>(of: &'a J, name: &str) -> Option<&'a [J]> {
    match of.get(name) {
        None => Some(&[]),
        Some(J::Arr(items)) => Some(items),
        Some(_) => None,
    }
}

fn is_mapping(value: &J) -> bool {
    matches!(value, J::Obj(_))
}

/// `record.pack_document`: every rule that a record keeps before one of its parts is read.
pub(super) fn pack_document(raw: &J) -> Option<()> {
    let holds = |rule: bool| rule.then_some(());
    let named = ["id", "version", "state", "plan_id", "source"].iter().all(|name| text(raw, name).is_some());
    holds(is_mapping(raw) && named)?;
    let state = text(raw, "state")?;
    holds(STATES.contains(&state))?;
    // A missing list is as wrong as another value.
    raw.get("capabilities")?;
    holds(items(raw, "capabilities")?.iter().all(is_mapping))?;
    let plan = raw.get("plan").filter(|plan| is_mapping(plan))?;
    mapping(raw, "earlier_sources")?;
    let identities = mapping(raw, "creation_ids")?;
    holds(identities.iter().all(|(_, id)| matches!(id, J::Str(id) if !id.is_empty())))?;
    holds(mapping(raw, "completed")?.iter().all(|(_, said)| matches!(said, J::Str(_))))?;
    let parts = items(plan, "parts")?;
    holds(parts.iter().all(|part| plan_part(part).is_some()))?;
    let mut ids: Vec<_> = parts.iter().filter_map(|part| text(part, "id")).collect();
    ids.sort_unstable();
    holds(ids.windows(2).all(|pair| pair[0] != pair[1]))?;
    let pending = |name: &str| text(raw, name).is_some_and(|word| PENDING.contains(&word));
    holds(matches!(raw.get("dropped"), None | Some(J::Null)) || pending("dropped"))?;
    let taking = mapping(raw, "taking")?;
    holds(
        taking.is_empty()
            || ["id", "after", "base"]
                .iter()
                .all(|name| raw.get("taking").and_then(|taking| text(taking, name)).is_some()),
    )?;
    if UNFINISHED.contains(&state) || pending("switch_pending") {
        let reserved = |part: &J| {
            text(part, "action") != Some(CREATE)
                || !text(part, "kind").is_some_and(|kind| PAGES.contains(&kind))
                || identities.iter().any(|(id, _)| text(part, "id") == Some(id))
        };
        holds(parts.iter().all(reserved))?;
        holds(
            !parts.is_empty()
                && ["strategy", "source_digest", "observed_digest"].iter().all(|name| text(plan, name).is_some()),
        )?;
        plan.get("resolutions")?;
        let one = |value: &J| matches!(value, J::Obj(entries) if entries.len() == 1);
        holds(mapping(plan, "resolutions")?.iter().all(|(_, value)| one(value)))?;
    }
    holds(plan.get("observed_digest").is_none() || Some(plan_fingerprint(plan).as_str()) == text(raw, "plan_id"))
}

/// `record._valid_plan_part`.
fn plan_part(part: &J) -> Option<()> {
    let named = ["id", "kind"].iter().all(|name| text(part, name).is_some());
    let action = text(part, "action").is_some_and(|action| ACTIONS.contains(&action));
    let placed = ["target", "page"].iter().all(|name| part.get(name).is_some() && text_or_none(part, name));
    let texts = |name: &&str| items(part, name).is_some_and(|items| items.iter().all(|item| matches!(item, J::Str(_))));
    let listed = ["adds", "accepted", "optional_fields"].iter().all(texts);
    (named && action && placed && listed && text_or_none(part, "before_hash")).then_some(())
}

/// `record.plan_fingerprint`.
fn plan_fingerprint(plan: &J) -> String {
    let mut written = String::new();
    write_ascii(plan, &mut written);
    sha256::hex_digest(written.as_bytes())
}

/// `json.dumps(value, sort_keys=True, separators=(",", ":"))`: every character outside printable ASCII is an escape, and
/// one beyond the first plane is two.
fn write_ascii(value: &J, out: &mut String) {
    let string = |text: &str, out: &mut String| {
        out.push('"');
        for character in text.chars() {
            match character {
                '"' => out.push_str("\\\""),
                '\\' => out.push_str("\\\\"),
                '\n' => out.push_str("\\n"),
                '\r' => out.push_str("\\r"),
                '\t' => out.push_str("\\t"),
                '\u{8}' => out.push_str("\\b"),
                '\u{c}' => out.push_str("\\f"),
                ' '..='~' => out.push(character),
                _ => {
                    for unit in character.encode_utf16(&mut [0; 2]) {
                        out.push_str(&format!("\\u{unit:04x}"));
                    }
                }
            }
        }
        out.push('"');
    };
    match value {
        J::Null => out.push_str("null"),
        J::Bool(value) => out.push_str(if *value { "true" } else { "false" }),
        J::Int(value) => out.push_str(&value.to_string()),
        J::Big(digits) => out.push_str(digits),
        J::Float(value) => out.push_str(&float_repr(*value)),
        J::Str(text) => string(text, out),
        J::Arr(items) => {
            out.push('[');
            for (at, item) in items.iter().enumerate() {
                if at > 0 {
                    out.push(',');
                }
                write_ascii(item, out);
            }
            out.push(']');
        }
        J::Obj(entries) => {
            let mut entries: Vec<_> = entries.iter().collect();
            entries.sort_unstable_by(|left, right| left.0.cmp(&right.0));
            out.push('{');
            for (at, (name, value)) in entries.into_iter().enumerate() {
                if at > 0 {
                    out.push(',');
                }
                string(name, out);
                out.push(':');
                write_ascii(value, out);
            }
            out.push('}');
        }
    }
}

/// `record.part_documents`: the parts by their ids, in the record's own order. None where they are no mapping.
pub fn part_documents(pack: &J) -> Option<&[(String, J)]> {
    mapping(pack, "parts")
}

/// Whether `PackRecord.from_dict` takes the pack beside its parts: a field that the record does not have is an error.
pub fn known_fields(pack: &J, fields: &[String]) -> bool {
    matches!(pack, J::Obj(entries) if entries.iter().all(|(name, _)| fields.contains(name)))
}

/// Whether `PartRecord.from_dict` takes the part. A field that it does not know is left out, and none is no error.
pub fn valid_part(part: &J) -> bool {
    let paths = || {
        mapping(part, "base_skill_paths").is_some_and(|paths| paths.iter().all(|(_, path)| matches!(path, J::Str(_))))
    };
    let bound = |item: &J| text(item, "id").is_some() && text(item, "page").is_some();
    let targets =
        || mapping(part, "base_collections").is_some_and(|targets| targets.iter().all(|(_, item)| bound(item)));
    is_mapping(part)
        && matches!(part.get("held"), None | Some(J::Null | J::Obj(_)))
        && paths()
        && targets()
        && ["id", "kind", "disposition"].iter().all(|name| part.get(name).is_some())
}

/// `PackRecord.part_pages().get(id)`: the page of a part as the plan names it.
pub fn part_page<'a>(pack: &'a J, id: &str) -> Option<&'a str> {
    let parts = items(pack.get("plan")?, "parts")?;
    let part = parts.iter().find(|part| text(part, "id") == Some(id))?;
    part.get("page").filter(|page| truthy(page)).and_then(|_| text(part, "page"))
}

/// Why a text gives no value.
#[derive(Debug, PartialEq)]
pub(super) enum Unread {
    /// `json.loads` surely refuses it.
    Invalid,
    /// Python may read it, in a way that this port does not hold.
    Unsure,
}

/// `json.loads` of a file's bytes, with the keys of each object in the order of the text.
pub(super) fn load(bytes: &[u8]) -> Result<J, Unread> {
    // Another encoding shows by its mark, or by a zero byte among the first ones.
    let marked = [&b"\xef\xbb\xbf"[..], b"\xff\xfe", b"\xfe\xff"].iter().any(|mark| bytes.starts_with(mark));
    if marked || bytes.iter().take(4).any(|byte| *byte == 0) {
        return Err(Unread::Unsure);
    }
    let Ok(text) = std::str::from_utf8(bytes) else {
        // Python reads the three bytes of a lone surrogate, and nothing else that is not UTF-8.
        let surrogate = bytes.windows(2).any(|pair| pair[0] == 0xed && pair[1] >= 0xa0);
        return Err(if surrogate { Unread::Unsure } else { Unread::Invalid });
    };
    let mut reader = Json { text, at: 0 };
    reader.space();
    let value = reader.value(0)?;
    reader.space();
    if reader.at == text.len() {
        Ok(value)
    } else {
        Err(Unread::Invalid)
    }
}

/// The grammar of Python's `json` module.
struct Json<'a> {
    text: &'a str,
    at: usize,
}

impl Json<'_> {
    fn peek(&self) -> Option<u8> {
        self.text.as_bytes().get(self.at).copied()
    }

    fn eat(&mut self, token: &str) -> bool {
        let found = self.text.as_bytes()[self.at..].starts_with(token.as_bytes());
        self.at += if found { token.len() } else { 0 };
        found
    }

    fn space(&mut self) {
        while matches!(self.peek(), Some(b' ' | b'\t' | b'\n' | b'\r')) {
            self.at += 1;
        }
    }

    fn value(&mut self, depth: usize) -> Result<J, Unread> {
        if depth > MAX_DEPTH {
            return Err(Unread::Unsure);
        }
        for (token, value) in [("null", J::Null), ("true", J::Bool(true)), ("false", J::Bool(false))] {
            if self.eat(token) {
                return Ok(value);
            }
        }
        if ["NaN", "Infinity", "-Infinity"].iter().any(|token| self.eat(token)) {
            return Err(Unread::Unsure);
        }
        match self.peek() {
            Some(b'"') => self.string().map(J::Str),
            Some(b'[') => self.array(depth),
            Some(b'{') => self.object(depth),
            Some(b'-' | b'0'..=b'9') => self.number(),
            _ => Err(Unread::Invalid),
        }
    }

    fn array(&mut self, depth: usize) -> Result<J, Unread> {
        self.at += 1;
        let mut items = Vec::new();
        self.space();
        if self.eat("]") {
            return Ok(J::Arr(items));
        }
        loop {
            self.space();
            items.push(self.value(depth + 1)?);
            self.space();
            if self.eat("]") {
                return Ok(J::Arr(items));
            }
            if !self.eat(",") {
                return Err(Unread::Invalid);
            }
        }
    }

    fn object(&mut self, depth: usize) -> Result<J, Unread> {
        self.at += 1;
        let mut entries: Vec<(String, J)> = Vec::new();
        let mut places = std::collections::HashMap::new();
        self.space();
        if self.eat("}") {
            return Ok(J::Obj(entries));
        }
        loop {
            self.space();
            if self.peek() != Some(b'"') {
                return Err(Unread::Invalid);
            }
            let name = self.string()?;
            self.space();
            if !self.eat(":") {
                return Err(Unread::Invalid);
            }
            self.space();
            let value = self.value(depth + 1)?;
            // The last of two equal keys gives the value, at the place of the first.
            match places.get(&name) {
                Some(&place) => {
                    let entry: &mut (String, J) = &mut entries[place];
                    entry.1 = value;
                }
                None => {
                    places.insert(name.clone(), entries.len());
                    entries.push((name, value));
                }
            }
            self.space();
            if self.eat("}") {
                return Ok(J::Obj(entries));
            }
            if !self.eat(",") {
                return Err(Unread::Invalid);
            }
        }
    }

    fn string(&mut self) -> Result<String, Unread> {
        self.at += 1;
        let mut out = String::new();
        loop {
            let from = self.at;
            while self.peek().is_some_and(|byte| byte >= 0x20 && byte != b'"' && byte != b'\\') {
                self.at += 1;
            }
            out.push_str(&self.text[from..self.at]);
            match self.peek() {
                Some(b'"') => {
                    self.at += 1;
                    return Ok(out);
                }
                Some(b'\\') => {
                    self.at += 1;
                    let escape = self.peek().ok_or(Unread::Invalid)?;
                    self.at += 1;
                    out.push(match escape {
                        b'"' | b'\\' | b'/' => char::from(escape),
                        b'b' => '\u{8}',
                        b'f' => '\u{c}',
                        b'n' => '\n',
                        b'r' => '\r',
                        b't' => '\t',
                        b'u' => self.escaped()?,
                        _ => return Err(Unread::Invalid),
                    });
                }
                // The end of the text, or a control character.
                _ => return Err(Unread::Invalid),
            }
        }
    }

    /// The character of `\uXXXX`, or of two of them that are one character. Python keeps a half of such a pair.
    fn escaped(&mut self) -> Result<char, Unread> {
        let first = self.unit()?;
        if !(0xd800..0xe000).contains(&first) {
            return char::from_u32(first).ok_or(Unread::Unsure);
        }
        if first >= 0xdc00 || !self.eat("\\u") {
            return Err(Unread::Unsure);
        }
        let second = self.unit().map_err(|_| Unread::Unsure)?;
        if !(0xdc00..0xe000).contains(&second) {
            return Err(Unread::Unsure);
        }
        char::from_u32(0x10000 + ((first - 0xd800) << 10) + (second - 0xdc00)).ok_or(Unread::Unsure)
    }

    fn unit(&mut self) -> Result<u32, Unread> {
        let digits = self.text.as_bytes().get(self.at..self.at + 4).ok_or(Unread::Invalid)?;
        let digit = |byte: &u8| char::from(*byte).to_digit(16);
        let unit = digits.iter().try_fold(0, |unit, byte| Some(unit * 16 + digit(byte)?)).ok_or(Unread::Invalid)?;
        self.at += 4;
        Ok(unit)
    }

    fn digits(&mut self) -> usize {
        let from = self.at;
        while self.peek().is_some_and(|byte| byte.is_ascii_digit()) {
            self.at += 1;
        }
        self.at - from
    }

    fn number(&mut self) -> Result<J, Unread> {
        let from = self.at;
        self.eat("-");
        if !self.eat("0") && self.digits() == 0 {
            return Err(Unread::Invalid);
        }
        let mut end = self.at;
        // A point or an exponent without a digit is no part of the number.
        if self.eat(".") && self.digits() > 0 {
            end = self.at;
        }
        self.at = end;
        if matches!(self.peek(), Some(b'e' | b'E')) {
            self.at += 1;
            if matches!(self.peek(), Some(b'+' | b'-')) {
                self.at += 1;
            }
            if self.digits() > 0 {
                end = self.at;
            }
        }
        self.at = end;
        let written = &self.text[from..end];
        if written.contains(['.', 'e', 'E']) {
            // A number that is too great is infinite for Python.
            return written.parse().ok().filter(|value: &f64| value.is_finite()).map(J::Float).ok_or(Unread::Unsure);
        }
        match written.parse() {
            Ok(value) => Ok(J::Int(value)),
            // Python stops at 4,300 digits, unless its process was told another number.
            Err(_) if written.len() <= 640 => Ok(J::Big(written.to_owned())),
            Err(_) => Err(Unread::Unsure),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn read(text: &str) -> Result<J, Unread> {
        load(text.as_bytes())
    }

    /// A finished pack, whose plan is `plan` with the hash of it.
    fn pack(state: &str, plan: &str, more: &str) -> J {
        let hash = plan_fingerprint(&read(plan).unwrap());
        read(&format!(
            r#"{{"id":"tool-shelf","version":"1.0.0","state":"{state}","plan_id":"{hash}","source":"a.zip",
            "capabilities":[],"plan":{plan}{more}}}"#
        ))
        .unwrap()
    }

    #[test]
    fn json_reads_as_python_reads_it() {
        assert_eq!(
            read(" {\"b\": 1, \"a\": [ ], \"b\": -0}\r\n"),
            Ok(J::obj([("b", J::Int(0)), ("a", J::Arr(vec![]))]))
        );
        assert_eq!(read(r#""a\u00e9\ud83d\ude00\/""#), Ok(J::str("aé😀/")));
        assert_eq!(read("1.5e3"), Ok(J::Float(1500.0)));
        assert_eq!(read("12345678901234567890"), Ok(J::Big("12345678901234567890".into())));
        for bad in [
            "",
            "{",
            "{\"a\": 1",
            "[1,]",
            "{\"a\":1,}",
            "{a: 1}",
            "01",
            "1.",
            "-",
            "'a'",
            "\"a\nb\"",
            "\"\\x\"",
            "\"\\u12g4\"",
            "1 2",
            "nul",
            "\u{a0}1",
            "+1",
            ".5",
        ] {
            assert_eq!(read(bad), Err(Unread::Invalid), "{bad}");
        }
        for unsure in ["NaN", "[Infinity]", "-Infinity", "1e999", r#""\ud800""#, r#""\udc00\ud800""#, "\u{feff}{}"] {
            assert_eq!(read(unsure), Err(Unread::Unsure), "{unsure}");
        }
        assert_eq!(read(&("[".repeat(MAX_DEPTH) + &"]".repeat(MAX_DEPTH))).map(|_| ()), Ok(()));
        assert_eq!(read(&"[".repeat(MAX_DEPTH + 2)), Err(Unread::Unsure));
        assert_eq!(load(b"{\"a\": \"\xc3"), Err(Unread::Invalid), "cut inside a character");
        assert_eq!(load(b"\"\xed\xa0\x80\""), Err(Unread::Unsure));
        assert_eq!(load(b"{\0}\0"), Err(Unread::Unsure));
    }

    #[test]
    fn the_hash_of_a_plan_is_over_the_ascii_text_that_python_writes() {
        let plan = read(r#"{"b":[1,2.50,1e-5,null,true],"a":"õ😀\u007f\u0001\"\\\n/"}"#).unwrap();
        let mut written = String::new();
        write_ascii(&plan, &mut written);
        assert_eq!(written, r#"{"a":"\u00f5\ud83d\ude00\u007f\u0001\"\\\n/","b":[1,2.5,1e-05,null,true]}"#);
    }

    #[test]
    fn each_rule_of_a_record_is_kept() {
        const PART: &str =
            r#"{"id":"hammers","kind":"collection","action":"create","target":null,"page":"Tools/Hammers.md"}"#;
        let plan = format!(
            r#"{{"parts":[{PART}],"strategy":"install","source_digest":"d","observed_digest":"o","resolutions":{{"hammers":{{"map":"x"}}}}}}"#
        );
        let ids = r#","creation_ids":{"hammers":"one"}"#;
        for (state, plan, more) in [
            ("installed", "{}", ""),
            ("disabled", r#"{"parts":[]}"#, r#","dropped":"install","taking":{},"completed":{"a":"b"},"odd":1"#),
            ("installing", &plan, ids),
            ("upgrading", &plan, ids),
            ("installed", &plan, ""),
            ("installed", &plan, r#","switch_pending":"install","creation_ids":{"hammers":"one"}"#),
            ("installed", &plan, r#","switch_pending":"soon""#),
            ("installed", "{}", r#","taking":{"id":"a","after":"b","base":"c"},"dropped":null"#),
        ] {
            assert!(pack_document(&pack(state, plan, more)).is_some(), "{state} {plan} {more}");
        }
        let changed = |old: &str, new: &str| {
            assert!(plan.contains(old), "{old}");
            plan.replace(old, new)
        };
        for (state, plan, more) in [
            ("gone", "{}", ""),
            ("installed", "[]", ""),
            ("installed", "{}", r#","earlier_sources":null"#),
            ("installed", "{}", r#","creation_ids":{"a":""}"#),
            ("installed", "{}", r#","creation_ids":[]"#),
            ("installed", "{}", r#","completed":{"a":1}"#),
            ("installed", "{}", r#","dropped":"disable""#),
            ("installed", "{}", r#","dropped":false"#),
            ("installed", "{}", r#","taking":null"#),
            ("installed", "{}", r#","taking":{"id":"a","after":"b"}"#),
            ("installed", r#"{"parts":null}"#, ""),
            ("installed", r#"{"parts":[1]}"#, ""),
            ("installing", &plan, ""),
            ("installing", "{}", ""),
            ("installed", &plan, r#","switch_pending":"upgrade""#),
            ("installed", &changed(PART, &format!("{PART},{PART}")), ids),
            ("installed", &changed(r#""create""#, r#""guess""#), ids),
            ("installed", &changed(r#""target":null,"#, ""), ids),
            ("installed", &changed(r#""target":null"#, r#""target":1"#), ids),
            ("installed", &changed(r#""target":null"#, r#""target":null,"adds":null"#), ids),
            ("installed", &changed(r#""target":null"#, r#""target":null,"accepted":[1]"#), ids),
            ("installed", &changed(r#""target":null"#, r#""target":null,"before_hash":1"#), ids),
            ("installing", &changed(r#""strategy":"install""#, r#""strategy":1"#), ids),
            ("installing", &changed(r#"{"map":"x"}"#, "{}"), ids),
            ("installing", &changed(r#""resolutions""#, r#""answers""#), ids),
        ] {
            assert!(pack_document(&pack(state, plan, more)).is_none(), "{state} {plan} {more}");
        }
        let mut other = pack("installed", &plan, "");
        let J::Obj(entries) = &mut other else { unreachable!() };
        entries.iter_mut().find(|(name, _)| name == "plan_id").unwrap().1 = J::str("another");
        assert!(pack_document(&other).is_none(), "a plan that the owner did not confirm");
        for name in ["id", "version", "state", "plan_id", "source", "capabilities", "plan"] {
            let J::Obj(mut entries) = pack("installed", "{}", "") else { unreachable!() };
            entries.retain(|(field, _)| field != name);
            assert!(pack_document(&J::Obj(entries)).is_none(), "without {name}");
        }
    }

    #[test]
    fn a_name_of_a_record_and_a_slug_have_one_form() {
        assert_eq!(path_of("K/_Packs/installed", &key_of("a")).len(), "K/_Packs/installed".len() + 72);
        assert!(is_key(&key_of("a")) && !is_key(&key_of("a").to_uppercase()));
        for (text, slug) in [
            ("a", true),
            ("tool-shelf-2", true),
            ("", false),
            ("a--b", false),
            ("-a", false),
            ("a-", false),
            ("A", false),
            ("a\n", false),
            ("õ", false),
        ] {
            assert_eq!(is_slug(text), slug, "{text:?}");
        }
    }
}
