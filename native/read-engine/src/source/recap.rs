//! What a call of `save_episode` asks to keep, as one recap (`episode_capture.prepare`).
//!
//! A value that Python refuses, sets aside with a word to the caller or changes gives the call back.

use serde::Deserialize;
use serde_json::Value;

use super::slug;
use super::{back, require};
use crate::derive::carriers;
use crate::derive::pyjson::{dumps, UNICODE_COMPACT};
use crate::derive::unicode::{casefold, split_space, strip};
use crate::json::J;
use crate::protocol::Reason::ArgsUnported;
use crate::save::secrets::Secrets;
use crate::save::Refusal;
use crate::sha256::hex_digest;

/// The caps of `episode_capture`: letters of the subject and of a page's name, items of the Decided list, entries of
/// `about`, pages that they may name, and bytes of the page's own text.
const MAX_SUBJECT: usize = 120;
const MAX_DECIDED: usize = 20;
const MAX_ABOUT: usize = 12;
pub const MAX_PAGES: usize = 3;
const MAX_BYTES: usize = 32 * 1024;
/// The bytes of a digest. They stay as they are, because stored digests derive from them.
const LABEL: &str = "exomem-episode-recap-v1";
/// The headings of the body, in its order (`_SECTIONS` and `_SAID_HEADING`).
const HEADINGS: [&str; 4] = ["Worked on", "Decided", "Open", "Said"];
const DECIDED: usize = 1;
/// The most letters of a subject in a file name, and the name of a subject that has none.
const SLUG: usize = 40;
const UNNAMED: &str = "episode";

/// The public tool's arguments (`public_tools.SaveEpisode`). A field that this engine does not know gives the call back.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Wire {
    episode: Option<String>,
    subject: String,
    summary: String,
    worked_on: Option<Vec<String>>,
    decided: Option<Vec<String>>,
    open: Option<Vec<String>>,
    said: Option<Vec<String>>,
    about: Option<Vec<String>>,
    client: Option<String>,
    sensitivity: Option<Vec<String>>,
    /// How long the reply is. The door makes the reply from the stored terminal.
    #[serde(rename = "detail")]
    _detail: Option<crate::save::wire::Detail>,
}

/// One recap, before it has its key or its place.
pub struct Recap {
    /// The key of the episode that it continues.
    pub key: Option<String>,
    pub title: String,
    pub summary: String,
    lists: [Vec<String>; 4],
    /// What names each page that the recap is about, as written.
    pub about: Vec<String>,
    pub client: Option<String>,
    /// Whether the call names a client that is no label, so that the recap leaves it out.
    pub is_client_omitted: bool,
    /// The sensitivity classes that the caller declares, as written. An empty list says that there are none.
    pub classes: Option<Vec<String>>,
}

pub fn read(args: &Value, secrets: &Secrets) -> Result<Recap, Refusal> {
    let wire = Wire::deserialize(args).map_err(|_| back(ArgsUnported))?;
    require(wire.episode.as_deref().is_none_or(is_key), ArgsUnported)?;
    let one = |text: &String| line(text).ok_or_else(|| back(ArgsUnported));
    let many = |list: Option<Vec<String>>| list.unwrap_or_default().iter().map(one).collect::<Result<Vec<_>, _>>();
    let mut recap = Recap {
        key: wire.episode,
        title: one(&wire.subject)?,
        summary: one(&wire.summary)?,
        lists: [many(wire.worked_on)?, many(wire.decided)?, many(wire.open)?, many(wire.said)?],
        about: many(wire.about)?,
        client: wire.client,
        is_client_omitted: false,
        classes: wire.sensitivity,
    };
    let written = [&recap.title, &recap.summary].into_iter().chain(recap.lists.iter().flatten()).chain(&recap.client);
    for text in written {
        // Python resolves a link in a page's text, and reads an origin comment as attribution.
        let is_plain = !text.contains("[[") && !carriers::may_carry(text);
        require(is_plain && !may_hold_a_secret(text, secrets), ArgsUnported)?;
    }
    // Python looks for a secret in any name of a client, and then keeps only a name that is a label.
    recap.is_client_omitted = recap.client.as_ref().is_some_and(|name| !is_label(name));
    recap.client = recap.client.filter(|name| is_label(name));
    let bytes = recap.summary.len() + recap.body().len();
    let is_short = recap.title.chars().count() <= MAX_SUBJECT && bytes <= MAX_BYTES;
    let is_few = recap.decided().len() <= MAX_DECIDED && recap.about.len() <= MAX_ABOUT;
    require(is_short && is_few && recap.lists.iter().any(|list| !list.is_empty()), ArgsUnported)?;
    Ok(recap)
}

/// `_line`: the text with every run of blanks as one space. None where Python refuses it.
fn line(text: &str) -> Option<String> {
    let is_refused = |c: char| {
        c.is_control() && !matches!(c, '\r' | '\n' | '\t') || matches!(c, '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}')
    };
    let text = strip(text);
    (!text.is_empty() && !text.contains(is_refused)).then(|| split_space(text).collect::<Vec<_>>().join(" "))
}

/// Whether Python might take the text for a credential (`scrubber.scrub_text`), also behind the escapes of a link.
pub(crate) fn may_hold_a_secret(text: &str, secrets: &Secrets) -> bool {
    let is_escape = |at: usize| text.as_bytes().get(at + 1..at + 3).is_some_and(|two| two.iter().all(u8::is_ascii_hexdigit));
    let mut runs = text.split(|c: char| !(c.is_ascii_alphanumeric() || c == '+'));
    // `_is_high_entropy_token` without its count of the letters.
    let is_random = |run: &str| {
        let has = |is: fn(&u8) -> bool| run.as_bytes().iter().any(is);
        run.len() >= 32 && has(u8::is_ascii_lowercase) && has(u8::is_ascii_uppercase) && has(u8::is_ascii_digit)
    };
    secrets.may_be_in(text)
        || text.contains('+') && secrets.may_be_in(&text.replace('+', " "))
        || text.match_indices('%').any(|(at, _)| is_escape(at))
        || runs.any(is_random)
}

fn is_key(key: &str) -> bool {
    let digits = key.strip_prefix("ep-").unwrap_or_default().as_bytes();
    digits.len() == 32 && digits.iter().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

/// `CLIENT_LABEL_RE`.
fn is_label(label: &str) -> bool {
    let is_first = |b: &u8| b.is_ascii_lowercase() || b.is_ascii_digit();
    let bytes = label.as_bytes();
    (1..=32).contains(&bytes.len())
        && is_first(&bytes[0])
        && bytes.iter().all(|b| is_first(b) || matches!(b, b'.' | b'_' | b'-'))
}

impl Recap {
    pub fn decided(&self) -> &[String] {
        &self.lists[DECIDED]
    }

    /// `_render`.
    pub fn body(&self) -> String {
        rendered(&self.lists, "- ", "\n")
    }

    /// The digest that tells this recap from another one of its episode. `pages` are the pages that it is about.
    pub fn digest(&self, pages: &[String]) -> String {
        let list = |items: &[String]| J::Arr(items.iter().map(J::str).collect());
        let [parts @ .., said] = &self.lists;
        let content = J::Arr(vec![
            J::str(LABEL),
            J::str(&self.title),
            J::str(&self.summary),
            J::Arr(parts.iter().map(|items| list(items)).collect()),
            list(said),
            list(pages),
            self.client.as_ref().map_or(J::Null, J::str),
        ]);
        hex_digest(dumps(&content, UNICODE_COMPACT).as_bytes())
    }

    /// The words of the title in the name of the page.
    pub fn stem(&self) -> Result<String, Refusal> {
        let words = slug::of(&self.title, SLUG).ok_or_else(|| back(ArgsUnported))?;
        // Python's word for a title without letters, unless the title says it itself.
        let is_unnamed = words.is_empty() || words == "untitled" && !casefold(&self.title).contains("untitled");
        Ok(if is_unnamed { UNNAMED.to_owned() } else { words })
    }
}

/// The body with these lists. Each item of the last one starts with `mark`, and `gap` parts them.
fn rendered(lists: &[Vec<String>; 4], mark: &str, gap: &str) -> String {
    let blocks = HEADINGS.iter().zip(lists).enumerate().filter(|(_, (_, items))| !items.is_empty());
    let blocks = blocks.map(|(at, (heading, items))| {
        let (mark, gap) = if at + 1 == HEADINGS.len() { (mark, gap) } else { ("- ", "\n") };
        let items: Vec<String> = items.iter().map(|item| format!("{mark}{item}")).collect();
        format!("### {heading}\n\n{}", items.join(gap))
    });
    blocks.collect::<Vec<_>>().join("\n\n")
}

/// What a recorded body says was decided (`episode_coverage.decided_lines`). Nothing for a body in any other form than
/// the recorder's own.
pub fn decided_in(body: &str) -> Vec<String> {
    parsed(body).map(|[_, decided, ..]| decided).unwrap_or_default()
}

/// `episode_capture.parse`.
fn parsed(body: &str) -> Option<[Vec<String>; 4]> {
    let mut lists: [Vec<String>; 4] = Default::default();
    let mut current = None;
    for text in body.split('\n') {
        if let Some(heading) = text.strip_prefix("### ") {
            current = Some(HEADINGS.iter().position(|known| *known == heading)?);
        } else if let Some((list, item)) = current.zip(text.strip_prefix("- ").or_else(|| text.strip_prefix("> "))) {
            lists[list].push(line(item)?);
        } else if !text.is_empty() {
            return None;
        }
    }
    // An older recap quotes each thing that was said.
    let is_own = [rendered(&lists, "- ", "\n"), rendered(&lists, "> ", "\n\n")].iter().any(|form| form == body);
    (body.len() <= MAX_BYTES && is_own && lists.iter().any(|list| !list.is_empty())).then_some(lists)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn asked(fields: Value) -> Result<Recap, Refusal> {
        let mut args = serde_json::json!({"subject": "Rope store", "summary": "Kept.", "worked_on": ["a"]});
        args.as_object_mut().unwrap().extend(fields.as_object().unwrap().clone());
        read(&args, &Secrets::default())
    }

    /// Python answers each of these with a refusal or a warning in its own words. A core that saved one would keep a
    /// secret, or a page that Python never makes.
    #[test]
    fn a_recap_that_python_does_not_take_as_it_stands_goes_back() {
        let digits = "0123456789abcdef".repeat(2);
        for refused in [
            serde_json::json!({"summary": " \n "}),
            serde_json::json!({"worked_on": []}),
            serde_json::json!({"open": ["a\u{0}b"]}),
            serde_json::json!({"open": ["a\u{202e}b"]}),
            serde_json::json!({"open": ["see [[Rope store]]"]}),
            serde_json::json!({"open": [format!("key {digits}AB")]}),
            serde_json::json!({"open": ["https://a.invalid/%6Bey"]}),
            serde_json::json!({"subject": "r".repeat(121)}),
            serde_json::json!({"decided": vec!["a"; 21]}),
            serde_json::json!({"summary": "a".repeat(MAX_BYTES)}),
            serde_json::json!({"episode": format!("ep-{}", digits.to_uppercase())}),
            serde_json::json!({"client": format!("key {digits}AB")}),
            serde_json::json!({"sensitivity": "health"}),
            serde_json::json!({"sensitivity": ["health", null]}),
        ] {
            assert!(asked(refused.clone()).is_err(), "{refused}");
        }
        let kept = asked(serde_json::json!({"episode": format!("ep-{digits}"), "open": [" a\u{2028}\tb\u{a0} c "]})).unwrap();
        assert_eq!(kept.body(), "### Worked on\n\n- a\n\n### Open\n\n- a b c");
    }

    /// Catches a recap that is lost, or that names a client as Python does not, since the name is no label.
    #[test]
    fn a_client_is_named_by_a_label_only() {
        for (client, kept) in [("harbor-desk", Some("harbor-desk")), ("Harbor desk", None), ("harbor-desk\n", None), ("", None)] {
            let recap = asked(serde_json::json!({"client": client})).unwrap();
            assert_eq!((recap.client.as_deref(), recap.is_client_omitted), (kept, kept.is_none()), "{client:?}");
        }
    }

    /// A page that somebody edited holds no decisions that a later note could have taken from this recap.
    #[test]
    fn only_the_recorders_own_body_says_what_was_decided() {
        let recap = asked(serde_json::json!({"decided": ["b", "- c"], "said": ["d", "e"]})).unwrap();
        assert_eq!(decided_in(&recap.body()), ["b", "- c"]);
        assert_eq!(decided_in("### Decided\n\n- b\n\n### Said\n\n> d\n\n> e"), ["b"]);
        for other in ["", "### Decided\n\n- b\n\nmore", "### Decided\n- b", "### Else\n\n- b", "### Decided\n\n-  b"] {
            assert!(decided_in(other).is_empty(), "{other}");
        }
    }
}
