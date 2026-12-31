//! Page reads need both the logical Markdown and the bytes that a raw read returns.

use super::{display_title, plain_text, split_frontmatter, Page, Reason, Y};

/// `vault.markdown_lf` runs after hashing. Keep the original only when the two differ.
pub(super) fn markdown(text: String) -> Result<(String, Option<String>), Reason> {
    let (text, original) = if text.contains('\r') {
        (text.replace("\r\n", "\n").replace('\r', "\n"), Some(text))
    } else {
        (text, None)
    };
    if !plain_text(text.strip_prefix('\u{feff}').unwrap_or(&text)) {
        return Err(Reason::PageUnported);
    }
    Ok((text, original))
}

/// `vault._FM_PATTERN` permits an empty header and a leading byte-order mark.
/// A horizontal rule with no closing fence is part of the body.
pub(super) fn header(text: &str) -> Option<(&str, &str)> {
    let text = text.strip_prefix('\u{feff}').unwrap_or(text);
    let after = text.strip_prefix("---\n")?;
    let empty = after.strip_prefix('\n').unwrap_or(after);
    if let Some(rest) = empty.strip_prefix("---") {
        if rest.is_empty() || rest.starts_with('\n') {
            let body = rest.strip_prefix('\n').unwrap_or(rest);
            return Some(("", body.strip_prefix('\n').unwrap_or(body)));
        }
    }
    split_frontmatter(text)
}

impl Page {
    /// `vault.authored_title` uses Python's str(), even for a scalar that YAML typed.
    /// Keep the typed value in the frontmatter beside it.
    pub(super) fn title(&self, skill: Option<&str>, body: &str) -> Result<String, Reason> {
        match self.frontmatter.get("title") {
            Some(Y::Int(n)) => Ok(n.to_string()),
            Some(Y::Bool(value)) => Ok(if *value { "True" } else { "False" }.to_owned()),
            Some(Y::Time(stamp)) => Ok(stamp.replace('T', " ").replace('Z', "+00:00")),
            Some(value @ Y::Float(_)) => {
                let mut text = String::new();
                value.to_json().write_compact(&mut text, false);
                Ok(text)
            }
            _ => display_title(&self.path, skill, Some(&self.frontmatter), body),
        }
    }
}
