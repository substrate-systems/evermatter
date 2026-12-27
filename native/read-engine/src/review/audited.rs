//! The reviews of what the audit finds, for each mode that stands for categories of the audit: `relation-debt` and
//! `contradiction` (`attention.attention` over `audit.audit`).
//!
//! The frame carries the audit's own part, by the day of the queue. The checks run once, in the audit's window.

use std::collections::HashMap;
use std::sync::Arc;

use crate::audit::{self, contradictions::CATEGORY as PAIRED};
use crate::json::J;
use crate::protocol::{Reason, Reply, Request};
use crate::resident::Resident;
use crate::store::Window;

use super::queue::{ranking, Called, Found, Pairs};
use super::request::Args;

pub struct Admitted {
    audit: audit::Admitted,
    queue: Called<()>,
}

/// `name` is the mode's part of `state.queue`, whose categories the audit checks.
pub fn admit(request: &Request, args: &Args, name: &str) -> Result<Admitted, Reason> {
    let sent = audit::sent(request)?;
    let queue = Called::<()>::of(request, args, name)?;
    let (categories, today) = queue.stands_for();
    let audit = audit::Admitted::of(request, sent, categories.iter().cloned().collect())?;
    // The day turned while the worker made the frame.
    if audit.today() != today {
        return Err(Reason::BadFrame);
    }
    Ok(Admitted { audit, queue })
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window, resident: &Arc<Resident>) -> Result<Reply, Reason> {
    audit::run(request, &admitted.audit, window, resident, |corpus, mut report| {
        let mut found = Found { beside: report.rests(corpus), ..Found::default() };
        report.hear(corpus);
        let mut versions = HashMap::new();
        for finding in report.findings {
            if finding.category == PAIRED {
                // The last line of a sweep that its cap cut is no item. The queue tells its number instead.
                if let Some(J::Int(cut)) = finding.told("truncated") {
                    *found.cut.entry(PAIRED.to_owned()).or_default() += cut;
                    continue;
                }
                for path in &finding.paths {
                    let page = corpus.page(path)?.ok_or(Reason::PageUnported)?;
                    versions.entry(path.clone()).or_insert_with(|| page.signal_version());
                }
            }
            found.findings.push(ranking(finding).0);
        }
        found.pairs = Some(Pairs { category: PAIRED, versions });
        admitted.queue.answer(corpus.reader, found)
    })
}
