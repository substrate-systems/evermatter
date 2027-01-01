//! Which of the task's leads, and which of their links, the packet has room for (`context_task.compile_context`, from
//! the seats of its leads on). A lead that finds no room is named as missing, never dropped in silence.

use crate::json::J;
use crate::protocol::Reason;
use crate::recall::map::length;

/// A lead's item in the order in which the worker sets its keys.
pub type Item = Vec<(String, J)>;

/// A page that a lead links.
pub struct Link<'a> {
    pub item: Item,
    pub title: String,
    pub reference: String,
    /// Reads why the page is linked. The link that is tried first is the only one of most leads that needs it.
    pub why: Box<dyn FnOnce() -> Result<String, Reason> + 'a>,
}

pub struct Lead<'a> {
    pub item: Item,
    /// The turn slice serves the page already.
    pub covered: bool,
    /// The turn names the page.
    pub named: bool,
    /// The characters of the lead's line without its links.
    pub line: i64,
    pub links: Vec<Link<'a>>,
}

/// The leads that the packet serves.
#[derive(Debug, PartialEq)]
pub struct Packed {
    pub items: Vec<J>,
    /// For each lead that came in, whether its page is served, by the packet or by the turn slice, and how many of its
    /// links are.
    pub served: Vec<(bool, usize)>,
    /// Something found no room.
    pub cut: bool,
    pub chars: i64,
}

/// A served lead.
struct Seat<'a> {
    lead: usize,
    item: Item,
    line: i64,
    links: Vec<J>,
    /// The characters of the listed links, with what stands between them.
    listed: i64,
    rest: Vec<Link<'a>>,
}

/// `packet_chars`: each line and its end, and once the advice on links.
fn chars(seats: &[Seat], advice: i64) -> i64 {
    let lines: i64 = seats.iter().map(|seat| seat.line + seat.listed + 1).sum();
    lines + if seats.iter().any(|seat| !seat.links.is_empty()) { advice + 1 } else { 0 }
}

impl<'a> Seat<'a> {
    /// List the link when `allowance` has room for it.
    fn list(seats: &mut [Seat<'a>], at: usize, link: Link<'a>, allowance: i64, advice: i64) -> Result<bool, Reason> {
        let Link { mut item, title, reference, why } = link;
        let why = why()?;
        let quoted = serde_json::to_string(&title).map_err(|_| Reason::NotPorted)?;
        let mut size = length(&format!("{quoted} [{reference}]"));
        if !why.is_empty() {
            size += length(": ") + length(&why);
        }
        size += length(if seats[at].links.is_empty() { " Links: " } else { "; " });
        item.push(("why".to_owned(), J::Str(why)));
        seats[at].links.push(J::Obj(item));
        seats[at].listed += size;
        let fits = chars(seats, advice) <= allowance;
        let seat = &mut seats[at];
        if !fits {
            seat.links.pop();
            seat.listed -= size;
        } else if seat.links.len() == 1 {
            // The key stands where the worker first sets it, before a count of omitted links that comes later.
            seat.item.push(("links".to_owned(), J::Null));
        }
        Ok(fits)
    }

    fn omit(&mut self, count: usize) {
        if count == 0 {
            return;
        }
        match self.item.iter_mut().find(|(key, _)| key == "links_omitted") {
            Some((_, J::Int(before))) => *before += count as i64,
            _ => self.item.push(("links_omitted".to_owned(), J::Int(count as i64))),
        }
    }
}

/// Seat each lead with its first link, then fill the room that is left with their other links, in the leads' order.
/// Only a page that the turn names may use the `spare` room beyond `allowance`, and it takes no links there.
/// `advice` is the length of the line that a packet with links ends with.
pub fn pack(leads: Vec<Lead>, allowance: i64, spare: i64, advice: i64) -> Result<Packed, Reason> {
    let mut seats: Vec<Seat> = Vec::new();
    let mut named = Vec::new();
    let mut waiting = Vec::new();
    let mut served = vec![(false, 0); leads.len()];
    let mut cut = false;
    for (at, lead) in leads.into_iter().enumerate() {
        let Lead { item, covered, named: asked, line, links } = lead;
        let mut seat = Seat { lead: at, item, line, links: Vec::new(), listed: 0, rest: links };
        served[at].0 = covered;
        if covered {
            // The slice shows no links, so a page of it comes back only to list them.
            if !seat.rest.is_empty() {
                named.push(seat);
            }
            continue;
        }
        let mut rest = std::mem::take(&mut seat.rest).into_iter();
        seats.push(seat);
        if chars(&seats, advice) > allowance {
            match seats.pop().filter(|_| asked) {
                Some(mut seat) => {
                    seat.omit(rest.len());
                    waiting.push(seat);
                }
                None => cut = true,
            }
            continue;
        }
        served[at].0 = true;
        let last = seats.len() - 1;
        if let Some(first) = rest.next() {
            if Seat::list(&mut seats, last, first, allowance, advice)? {
                seats[last].rest = rest.collect();
            } else {
                let left = 1 + rest.len();
                seats[last].omit(left);
            }
        }
    }
    let mut listing: Vec<(usize, Option<Seat>)> = (0..seats.len()).map(|at| (seats[at].lead, None)).collect();
    listing.extend(named.into_iter().map(|seat| (seat.lead, Some(seat))));
    listing.sort_by_key(|(lead, _)| *lead);
    for (lead, seat) in listing {
        let again = seat.is_some();
        if let Some(seat) = seat {
            seats.push(seat);
            if chars(&seats, advice) > allowance {
                seats.pop();
                cut = true;
                continue;
            }
        }
        let at = seats.iter().position(|seat| seat.lead == lead).ok_or(Reason::NotPorted)?;
        let mut rest = std::mem::take(&mut seats[at].rest).into_iter();
        let mut left = rest.len();
        for link in rest.by_ref() {
            if !Seat::list(&mut seats, at, link, allowance, advice)? {
                break;
            }
            left -= 1;
        }
        seats[at].omit(left);
        if again && seats[at].links.is_empty() {
            // Without a link it would only repeat the slice.
            seats.remove(at);
            cut = true;
        }
    }
    for seat in waiting {
        let lead = seat.lead;
        let at = seats.iter().position(|one| one.lead > lead).unwrap_or(seats.len());
        seats.insert(at, seat);
        served[lead].0 = chars(&seats, advice) <= allowance + spare;
        if !served[lead].0 {
            seats.remove(at);
            cut = true;
        }
    }
    let chars = chars(&seats, advice);
    let mut items = Vec::new();
    for Seat { lead, mut item, links, .. } in seats {
        served[lead].1 = links.len();
        if let Some((_, listed)) = item.iter_mut().find(|(key, _)| key == "links") {
            *listed = J::Arr(links);
        }
        items.push(J::Obj(item));
    }
    Ok(Packed { items, served, cut, chars })
}
