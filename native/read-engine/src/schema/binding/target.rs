//! What a binding names: a repository's remote or a working folder (`project_binding.parse_target`).
//!
//! Only the text is read. Nothing is looked up on the disk, and nothing in a network.

use crate::derive::unicode::strip;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, PageUnported};
use crate::save::Refusal;
use crate::sha256::hex_digest;

/// `repository_identity.WORKSPACE_KEY_LABEL`. Stored keys derive from it, so its bytes never change.
const FOLDER_LABEL: &str = "exomem-workspace-key-v1";
/// `repository_identity.WORKSPACE_KEY_HEX`.
const KEY_HEX: usize = 24;

/// The list of an entry that holds a target, and what a sentence calls such a target.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Repository,
    Folder,
}

impl Kind {
    /// `project_keys.BINDING_REPOSITORIES` and `BINDING_WORKSPACES`.
    pub fn field(self) -> &'static str {
        match self {
            Kind::Repository => "repositories",
            Kind::Folder => "workspaces",
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Kind::Repository => "repository",
            Kind::Folder => "folder",
        }
    }

    /// The value that one text of the list stands for (`_declared_repositories`, `_declared_workspaces`), or None for a
    /// text that names nothing. Python folds other letters than ASCII by its own tables, so those go back.
    pub fn declared(self, written: &str) -> Result<Option<String>, Refusal> {
        require(written.is_ascii(), PageUnported)?;
        Ok(match self {
            Kind::Repository => normalise_remote(written),
            Kind::Folder => {
                let key = strip(written).to_ascii_lowercase();
                (key.len() == KEY_HEX && key.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))).then_some(key)
            }
        })
    }
}

/// `label` is what a sentence calls the target: the remote, or the folder's own path. The path is private, so it stands
/// in the reply alone.
#[derive(Clone)]
pub struct Target {
    pub kind: Kind,
    pub value: String,
    pub label: String,
}

impl Target {
    /// `parse_target`. Python words the refusal of a text that is neither form.
    pub fn parse(text: &str) -> Result<Target, Refusal> {
        let text = strip(text);
        // Python's rules for other letters, and for a control character in a path, are not proven here.
        require(text.bytes().all(|b| matches!(b, b' '..=b'~')), ArgsUnported)?;
        let is_bare = !text.contains(':');
        if let Some(remote) = normalise_remote(text).filter(|remote| !is_bare || is_bare_remote(remote)) {
            return Ok(Target { kind: Kind::Repository, value: remote.clone(), label: remote });
        }
        let root = absolute_folder(text).ok_or_else(|| back(ArgsUnported))?;
        Ok(Target { kind: Kind::Folder, value: folder_key(&root), label: root })
    }

    pub fn noun(&self) -> String {
        format!("the {} {}", self.kind.as_str(), self.label)
    }

    /// `matches`: whether one text of the list is this target, however it was spelled.
    pub fn matches(&self, written: &str) -> Result<bool, Refusal> {
        Ok(self.kind.declared(written)?.as_deref() == Some(self.value.as_str()))
    }
}

/// `repository_identity.normalise_remote` of an ASCII text.
fn normalise_remote(url: &str) -> Option<String> {
    let text = strip(url);
    let after_user = |authority| -> &str { str::rsplit_once(authority, '@').map_or(authority, |(_, host)| host) };
    let (host, path) = if let Some((scheme, rest)) = text.split_once("://") {
        if scheme.eq_ignore_ascii_case("file") {
            return None;
        }
        let (authority, path) = rest.split_once('/').unwrap_or((rest, ""));
        let path = path.split(['?', '#']).next().unwrap_or_default();
        let host = after_user(authority);
        let host = if host.starts_with('[') {
            &host[..=host.find(']')?]
        } else {
            host.split(':').next().unwrap_or_default()
        };
        (host, path)
    } else if let Some((authority, path)) = text.split_once(':') {
        let host = after_user(authority);
        // A one-letter host is a Windows drive, and a slash before the colon is a local path.
        if authority.contains('/') || host.len() < 2 {
            return None;
        }
        (host, path)
    } else {
        let (host, path) = text.split_once('/').unwrap_or((text, ""));
        if !host.contains('.') || host.starts_with('.') {
            return None;
        }
        (host, path)
    };
    let host = strip(host);
    let path = strip(path).trim_matches('/');
    let path = path.strip_suffix(".git").unwrap_or(path).trim_matches('/');
    (!host.is_empty() && !path.is_empty()).then(|| format!("{host}/{path}").to_ascii_lowercase())
}

/// `_BARE_REMOTE`: a host whose last label is letters, then two parts of a path.
fn is_bare_remote(remote: &str) -> bool {
    let Some((host, path)) = remote.split_once('/') else { return false };
    let Some((labels, last)) = host.rsplit_once('.') else { return false };
    let is_label = |label: &str| {
        !label.is_empty() && label.bytes().all(|b| matches!(b, b'a'..=b'z' | b'0'..=b'9' | b'-'))
    };
    let mut parts = path.split('/');
    labels.split('.').all(is_label)
        && last.len() >= 2
        && last.bytes().all(|b| b.is_ascii_lowercase())
        && (0..2).all(|_| parts.next().is_some_and(|part| !part.is_empty()))
}

/// `_absolute_folder`: the normalised path in POSIX form, or in Windows form below a drive letter. Python reads the other
/// Windows forms, such as a share.
fn absolute_folder(text: &str) -> Option<String> {
    if text.starts_with('/') {
        // `posixpath.normpath` keeps two leading slashes, and only two.
        let root = if text.starts_with("//") && !text.starts_with("///") { "//" } else { "/" };
        return Some(format!("{root}{}", below_root(text.split('/')).join("/")));
    }
    let mut start = text.chars();
    let (drive, colon, slash) = (start.next()?, start.next()?, start.next()?);
    if !drive.is_ascii_alphabetic() || colon != ':' || !matches!(slash, '/' | '\\') {
        return None;
    }
    Some(format!("{drive}:\\{}", below_root(start.as_str().split(['/', '\\'])).join("\\")))
}

/// The parts of a path below a root, above which `..` does not lead.
fn below_root<'a>(parts: impl Iterator<Item = &'a str>) -> Vec<&'a str> {
    let mut kept = Vec::new();
    for part in parts {
        match part {
            "" | "." => {}
            ".." => drop(kept.pop()),
            part => kept.push(part),
        }
    }
    kept
}

/// `repository_identity.workspace_key(root, probe=False)`.
fn folder_key(root: &str) -> String {
    let mut key = hex_digest(format!("{FOLDER_LABEL}\0{root}").as_bytes());
    key.truncate(KEY_HEX);
    key
}

#[cfg(test)]
mod tests {
    use super::*;

    /// `native/test_schema_binding.py` compares many more texts with Python itself.
    #[test]
    fn each_spelling_of_a_remote_is_one_target() {
        for text in [
            "https://example.org/tools/lantern",
            "https://keeper:x@example.org:8443/tools/lantern.git?a#b",
            "git@Example.org:tools/Lantern.git",
            " example.org/tools/lantern/ ",
        ] {
            let target = Target::parse(text).unwrap();
            assert_eq!((target.kind, target.value.as_str()), (Kind::Repository, "example.org/tools/lantern"), "{text}");
        }
    }

    #[test]
    fn a_folder_is_told_by_its_absolute_path() {
        for (text, label) in [
            ("/srv//work/./old/../my lantern/", "/srv/work/my lantern"),
            ("//srv/lantern", "//srv/lantern"),
            ("///../srv", "/srv"),
            ("D:/example/lantern/../oar", "D:\\example\\oar"),
            ("d:\\", "d:\\"),
        ] {
            let target = Target::parse(text).unwrap();
            assert_eq!((target.kind, target.label.as_str()), (Kind::Folder, label), "{text}");
            assert!(target.matches(&format!(" {} ", target.value.to_uppercase())).unwrap());
        }
    }

    #[test]
    fn a_text_that_python_words_or_folds_goes_back() {
        for text in ["", "lantern", "notes.d/atlas", "file:///srv/a", "\\\\share\\a\\b", "/srv/höhle", "/srv/a\u{7}b", "D:work"] {
            assert!(Target::parse(text).is_err(), "{text}");
        }
    }
}
