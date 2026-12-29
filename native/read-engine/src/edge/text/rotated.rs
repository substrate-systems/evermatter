//! A log past its bound: its oldest entries move to an archive page, byte for byte (`vault.plan_log_content`).

use super::shared::{edited, LOG_SEPARATOR};
use super::{Body, SharedEdit};
use crate::save::Refusal;
use crate::sha256::hex_digest;

/// `vault.LOG_ROTATE_BYTES_DEFAULT`. Python serves each save of a vault that sets a bound of its own.
pub const ROTATE_BYTES: usize = 128 * 1024;
/// `vault.LOG_ROTATE_KEEP_ENTRIES`: how many entries stay, while they fit in half of the bytes. More stay while they fit
/// in a quarter.
const KEEP_ENTRIES: usize = 50;
/// How the line starts that opens an entry (`vault._LOG_ENTRY_START_RE`).
const ENTRY: &str = "## [";
/// How much of the token's hash the archive's name has.
const NAME_CHARS: usize = 20;

/// The archive that this save's log has.
#[derive(Debug, PartialEq, Eq)]
pub struct Archive {
    pub page: String,
    /// What it holds and what Python tells of it. None for a log within its bound.
    pub older: Option<(Body, String)>,
}

/// The archive of the log `path` after `edits` on its bytes `old`, by the save's `token`. Without a token the log's own
/// new text names it, and there is none for a log within its bound. `trim` is that of `shared::apply`.
pub fn archive(
    edits: &[SharedEdit],
    old: &[u8],
    trim: &mut Option<String>,
    path: &str,
    token: Option<&str>,
) -> Result<Option<Archive>, Refusal> {
    let text = edited(edits, old, trim)?;
    let older = older(&text);
    let name = match (token, older) {
        (Some(token), _) => hex_digest(token.as_bytes()),
        (None, Some(_)) => hex_digest(format!("log-content:{}", hex_digest(text.as_bytes())).as_bytes()),
        (None, None) => return Ok(None),
    };
    let folder = path.rfind('/').map_or("", |at| &path[..=at]);
    let page = format!("{folder}_archive/logs/log-{}.md", &name[..NAME_CHARS]);
    let older = older.map(|(from, moved)| {
        let head = format!("# log.md archive segment ({name})\n\nRotated out of `{path}` — {moved} entrie(s), newest first, byte-exact.");
        let body = format!("{head}\n{LOG_SEPARATOR}{}", &text[from..]);
        (Body(body.into_bytes()), format!("log.md rotated: {moved} older entrie(s) → {page}"))
    });
    Ok(Some(Archive { page, older }))
}

/// Where the entries start that the log `text` is to give away, and how many they are. None for a log within its bound.
pub(super) fn older(text: &str) -> Option<(usize, usize)> {
    if text.len() <= ROTATE_BYTES {
        return None;
    }
    let mut at = text.find(LOG_SEPARATOR)? + LOG_SEPARATOR.len();
    let mut starts = Vec::new();
    for line in text[at..].split_inclusive('\n') {
        if line.starts_with(ENTRY) {
            starts.push(at);
        }
        at += line.len();
    }
    let ends = || starts.iter().skip(1).copied().chain([text.len()]);
    let fit = |room: usize| ends().take_while(|end| *end <= room).count();
    let kept = fit(ROTATE_BYTES / 4).max(fit(ROTATE_BYTES / 2).min(KEEP_ENTRIES));
    // One long entry may leave no place for itself.
    starts.get(kept).map(|from| (*from, starts.len() - kept))
}

/// Whether the archive `into` holds exactly the entries `cut` below its own head.
pub(super) fn holds(into: &Body, cut: &str) -> bool {
    let head = into.0.strip_suffix(cut.as_bytes());
    !cut.is_empty() && head.is_some_and(|head| head.ends_with(LOG_SEPARATOR.as_bytes()))
}

#[cfg(test)]
mod tests {
    use super::super::shared::apply;
    use super::*;

    const LOG: &str = "Vault/log.md";
    const HEAD: &str = "# Log\n\n---\n";
    /// How many entries of 400 letters a quarter of the bound holds.
    const SHORT: usize = 77;

    fn entry(name: usize, words: usize) -> String {
        format!("\n## [d] note | {name}\n\n{}\n\n", "x".repeat(words))
    }

    /// The log of these entries, newest first, and one more entry on top of it.
    fn log(sizes: &[usize]) -> (String, SharedEdit) {
        let old = sizes.iter().enumerate().skip(1).map(|(name, words)| entry(name, *words)).collect::<String>();
        let edit =
            SharedEdit::Log { heading: "## [d] note | 0".into(), text: "x".repeat(sizes[0]), names_trim: false };
        (format!("{HEAD}{old}"), edit)
    }

    fn text(body: &Body) -> &str {
        std::str::from_utf8(body.bytes()).unwrap()
    }

    /// The log and its archive after a save, and how many entries went.
    fn rotated(sizes: &[usize], token: Option<&str>) -> Option<(String, Archive)> {
        let (old, edit) = log(sizes);
        let mut edits = vec![edit];
        let archive = archive(&edits, old.as_bytes(), &mut None, LOG, token).unwrap()?;
        let (body, _) = archive.older.clone()?;
        edits.push(SharedEdit::Rotate { into: body });
        let live = apply(&edits, old.as_bytes(), &mut None).unwrap();
        Some((text(&live).to_owned(), archive))
    }

    /// An entry that neither page has is lost, and one that both have reads as two saves.
    #[test]
    fn every_entry_is_in_the_log_or_in_its_archive() {
        let half = ROTATE_BYTES / 2;
        for (what, sizes, stay) in [
            ("many short entries", vec![400; 400], SHORT),
            ("entries of a middle length", vec![1200; 120], KEEP_ENTRIES),
            ("few long entries", vec![half / 4; 9], 3),
            ("a first entry that is too long to stay", vec![half + 1, half, 1], 0),
            ("one entry past the bound alone", vec![ROTATE_BYTES], 0),
        ] {
            let (live, archive) = rotated(&sizes, Some("save")).expect(what);
            let whole: Vec<String> = sizes.iter().enumerate().map(|(name, words)| entry(name, *words)).collect();
            let entries = whole.concat();
            // The blank line above an entry belongs to the one before it.
            let cut = whole[..stay].concat().len() + 1;
            assert_eq!(live, format!("{HEAD}{}", &entries[..cut]), "{what}");
            let (body, told) = archive.older.unwrap();
            let name = hex_digest(b"save");
            let moved = sizes.len() - stay;
            let head = format!(
                "# log.md archive segment ({name})\n\n\
                 Rotated out of `Vault/log.md` — {moved} entrie(s), newest first, byte-exact.\n\n---\n"
            );
            assert_eq!(text(&body), format!("{head}{}", &entries[cut..]), "{what}");
            assert_eq!(archive.page, format!("Vault/_archive/logs/log-{}.md", &name[..20]));
            assert_eq!(told, format!("log.md rotated: {moved} older entrie(s) → {}", archive.page));
        }
    }

    #[test]
    fn a_log_within_its_bound_keeps_its_entries() {
        // The history of a page is read from the log alone, so many short entries stay too.
        for sizes in [vec![1; 300], vec![ROTATE_BYTES / 2, ROTATE_BYTES / 3]] {
            let (old, edit) = log(&sizes);
            let made = |token| archive(std::slice::from_ref(&edit), old.as_bytes(), &mut None, LOG, token).unwrap();
            assert_eq!(made(None), None);
            let named = made(Some("save")).unwrap();
            assert_eq!((named.older, named.page.len()), (None, "Vault/_archive/logs/log-.md".len() + NAME_CHARS));
        }
        // Python has nothing to move from a log without entries, however long it is.
        assert_eq!(older(&format!("{HEAD}{}", "x".repeat(ROTATE_BYTES))), None);
    }

    /// Without a token the archive's name comes from the whole new log, also from the words that a list dropped.
    #[test]
    fn the_new_log_names_the_archive_of_a_save_without_a_token() {
        let (old, _) = log(&[400; 400]);
        let edit = SharedEdit::Log { heading: "## [d] add | 0".into(), text: "why".into(), names_trim: true };
        let made = |trim: Option<&str>| {
            archive(std::slice::from_ref(&edit), old.as_bytes(), &mut trim.map(str::to_owned), LOG, None).unwrap().unwrap()
        };
        let new = old.replacen("---\n", "---\n\n## [d] add | 0\n\nwhy\n\n(gone)\n\n", 1);
        let name = hex_digest(format!("log-content:{}", hex_digest(new.as_bytes())).as_bytes());
        assert_eq!(made(Some("(gone)")).page, format!("Vault/_archive/logs/log-{}.md", &name[..20]));
        assert_ne!(made(Some("(gone)")).page, made(None).page);
    }

    /// The archive is made before the turn. Entries that it does not have must stay in the log.
    #[test]
    fn a_log_that_changed_since_its_archive_was_made_is_refused() {
        let (old, edit) = log(&[400; 400]);
        let made = archive(std::slice::from_ref(&edit), old.as_bytes(), &mut None, LOG, Some("save")).unwrap();
        let (into, _) = made.unwrap().older.unwrap();
        let edits = [edit.clone(), SharedEdit::Rotate { into }];
        let new = |old: &str| apply(&edits, old.as_bytes(), &mut None);
        assert!(new(&old).is_ok());
        let more = old.replacen("---\n", &format!("---\n{}", entry(7, 400)), 1);
        assert_eq!(new(&more), Err(Refusal::BytesUnkept));
        assert_eq!(new(HEAD), Err(Refusal::BytesUnkept));
        assert_eq!(apply(&[edit], old.as_bytes(), &mut None), Err(Refusal::LogRotation));
    }
}
