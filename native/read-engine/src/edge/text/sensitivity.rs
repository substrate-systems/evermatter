//! The line of a page's header that names its sensitivity classes (`note._render_note`, `add._render_source`).

use super::note::list;

/// The header field that holds the classes, and the classes in the order in which the page names them.
#[derive(Clone, Copy)]
pub struct Classes<'a> {
    pub field: &'a str,
    pub names: &'a [String],
}

impl Classes<'_> {
    /// Nothing for a page without a class. None where a name does not stand on the line as it is written.
    pub(super) fn line(self) -> Option<Option<String>> {
        if self.names.is_empty() {
            return Some(None);
        }
        list(self.field, self.names).map(Some)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A name that YAML reads as something else than text would leave the page with a class that nobody can read.
    #[test]
    fn the_line_reads_back_as_the_names_of_the_classes() {
        let line = |names: &[&str]| {
            let names: Vec<String> = names.iter().map(|name| (*name).to_owned()).collect();
            Classes { field: "sensitivity", names: &names }.line()
        };
        assert_eq!(line(&[]), Some(None));
        assert_eq!(line(&["tide", "deck-log"]), Some(Some("sensitivity: [tide, deck-log]".to_owned())));
        assert_eq!(line(&["2026", "true"]), Some(Some("sensitivity: [\"2026\", \"true\"]".to_owned())));
    }
}
