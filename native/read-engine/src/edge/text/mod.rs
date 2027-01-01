//! Page text: Markdown, frontmatter, the log and the index pages. Nothing outside this folder reads or builds it.
//! A command that writes a page adds its renderer here, as a file of its own.

pub mod append;
pub mod edited;
pub mod evidence;
pub mod fields;
pub mod filed;
pub mod history;
pub mod hub;
pub mod note;
pub mod observation;
pub mod original;
pub mod patched;
pub mod prepared;
pub mod recap;
pub mod registry;
pub mod relocated;
pub mod rotated;
pub mod sensitivity;
pub mod shared;
pub mod superseded;
pub mod take;
mod top_index;
pub mod typed;

/// A page's exact bytes. Only this folder makes one, and `pointer` for a change that it proved, so no other module can
/// put text into a page.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Body(pub(crate) Vec<u8>);

impl Body {
    pub fn bytes(&self) -> &[u8] {
        &self.0
    }

    /// The text that the store has already, for a save that changes only rows of its page.
    pub fn kept(stored: &str) -> Body {
        Body(stored.as_bytes().to_vec())
    }

    /// A page that a proof made elsewhere.
    #[cfg(test)]
    pub fn whole(text: impl Into<Vec<u8>>) -> Body {
        Body(text.into())
    }
}

/// An anchor that a stored page gains for one of its units: `text` comes in at the byte `at`, and no byte goes.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Gain {
    pub at: usize,
    pub text: String,
}

/// A change to a page that every save shares. The transaction applies it to the bytes that it finds in its own turn,
/// so two saves never overwrite each other's line. Each one keeps every other byte (`shared`).
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum SharedEdit {
    /// One entry of `log.md`: a heading line, a blank line and the text. With `names_trim` the entry also names the
    /// lines that `Recent` dropped in this save.
    Log { heading: String, text: String, names_trim: bool },
    /// One line at the top of the capped list below `section`, as `- <date> — <what>`. The cap counts and drops only lines
    /// that a save wrote and nobody added to (`top_index`).
    Recent { section: String, line: String },
    /// One more page in the only row `- <row>: <number>`.
    Count { row: String },
    /// One more page in the count that ends the line `<heading> (<pages>)`, and in the row `- <row> (<pages>)` between it
    /// and the next heading where there is one.
    Heading { heading: String, row: Option<String> },
    /// One line at the top of the section, which holds the capped list first and any other line below it. A section
    /// that has the line `asked` stays as it is: that is `line` before its link is written as the page writes links.
    Capture { section: String, line: String, asked: String },
    /// All rows of a section that holds only rows `- <name> — <what> (<pages>)`, as counted from the store.
    Folders { section: String, rows: Vec<String> },
    /// What the row `- <row>: <number> (<parts>)` says, the one in the section of the counts first.
    Counted { row: String, value: String },
    /// The oldest entries of a log that passes its bound go, last of its edits. The page `into`, which the same plan
    /// creates, holds exactly those entries (`rotated`).
    Rotate { into: Body },
}
