//! The proof that `native/test_note_classify.py` runs on what Python itself makes of the same pages.

use std::collections::BTreeSet;
use std::path::PathBuf;

use serde::Deserialize;

use super::{spliced, Declared, PointerWrite};
use crate::derive::pyjson::{dumps, UNICODE_COMPACT};
use crate::json::J;
use crate::save::Refusal;

#[derive(Deserialize)]
struct Page {
    text: String,
    field: String,
    items: Vec<String>,
}

fn made(page: &Page) -> Result<J, Refusal> {
    let after = spliced(&page.text, &page.field, &page.items)?;
    let declared = Declared { fields: &[&page.field], ..Declared::default() };
    let pointers = BTreeSet::from([page.field.clone()]);
    let write = PointerWrite::plan("Quay.md", [&page.text, &after], declared, &pointers, "An invented reason.")?;
    let spans = write.spans.iter().map(super::Span::told);
    Ok(J::obj([("after", J::str(&write.after)), ("spans", J::Arr(spans.collect()))]))
}

#[test]
#[ignore = "native/test_note_classify.py gives the pages and runs it"]
fn change_the_pages() {
    let folder = PathBuf::from(std::env::var_os("EVERMATTER_POINTER_PAGES").expect("the folder of the pages"));
    let pages: Vec<Page> = serde_json::from_slice(&std::fs::read(folder.join("pages.json")).expect("the pages")).expect("JSON");
    let one = |page| made(page).unwrap_or_else(|refusal| J::obj([("refused", J::str(refusal.as_str()))]));
    let made = J::Arr(pages.iter().map(one).collect());
    std::fs::write(folder.join("made.json"), dumps(&made, UNICODE_COMPACT)).expect("the answers are written");
}

/// The whole engine, which dies at one point of its first save. A record beside the store has to be right after each.
#[test]
#[ignore = "native/test_note_classify.py runs it in the place of the engine"]
fn serve_until_a_save_dies() {
    let given = |name: &str| std::env::var(name).expect(name);
    crate::save::proof::die_at(given("EVERMATTER_DIE_AT"));
    let listener = crate::bind(&PathBuf::from(given("EVERMATTER_DIE_SOCKET"))).expect("the socket");
    crate::engine::Engine::new(None).serve(listener).expect("the engine serves");
}
