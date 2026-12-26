//! Bounded link recognition at the cuts of the selected preview (Python: preview_links.py).

use super::query::space;

pub const LOOKAROUND: usize = 2048;

#[derive(Clone, Copy)]
struct Link {
    start: usize,
    end: usize,
    label_start: usize,
    label_end: usize,
}

/// Scan each edge on its own, so even a long matching phrase adds no parsing work between the edges.
pub fn trim_edges(
    text: &[char],
    start: usize,
    end: usize,
    focus: Option<(usize, usize)>,
) -> (String, bool, bool) {
    let (left, left_links) = edge(text, start);
    let (right, right_links) = edge(text, end);
    let middle_start = left.map_or(start, |link| end.min(link.end));
    let middle_end = right.map_or(end, |link| middle_start.max(link.start));
    let mut shown = String::new();
    if let Some(link) = left {
        label(
            &mut shown,
            text,
            start,
            middle_start,
            link,
            &left_links,
            focus,
        );
    }
    shown.extend(&text[middle_start..middle_end]);
    if let Some(link) = right {
        label(&mut shown, text, middle_end, end, link, &right_links, focus);
    }
    (shown, left.is_some(), right.is_some())
}

fn edge(text: &[char], cut: usize) -> (Option<Link>, Vec<Link>) {
    if cut == 0 || cut >= text.len() {
        return (None, Vec::new());
    }
    let start = cut.saturating_sub(LOOKAROUND);
    let end = text.len().min(cut + LOOKAROUND);
    let window = &text[..end];
    let mut links = Vec::new();
    let mut brackets = Vec::new();
    let mut at = start;
    let pair = |at, char| window.get(at..at + 2) == Some(&[char, char]);
    while at < end {
        let next = at + 1;
        match text[at] {
            '\\' if next < end && "\\[]()!|<>".contains(text[next]) => {
                at += 2;
                continue;
            }
            '[' if pair(at, '[') => {
                let mut stop = at + 2;
                let mut label = None;
                while stop < end && !pair(stop, '[') && !pair(stop, ']') {
                    if text[stop] == '|' && label.is_none() {
                        label = Some(stop + 1);
                    }
                    stop += 1;
                }
                let closed = pair(stop, ']');
                if closed || (stop == end && end < text.len()) {
                    links.push(Link {
                        start: image_start(text, start, at),
                        end: if closed { stop + 2 } else { end },
                        label_start: label.unwrap_or(stop),
                        label_end: stop,
                    });
                }
                at = if closed { stop + 2 } else { stop };
                continue;
            }
            '[' => brackets.push(at),
            ']' if !brackets.is_empty() => {
                let opening = brackets.pop().unwrap();
                if next < end && matches!(text[next], '(' | '[') {
                    let (limit, closed) = destination(window, next);
                    if closed || (limit == end && end < text.len()) {
                        links.push(Link {
                            start: image_start(text, start, opening),
                            end: limit,
                            label_start: opening + 1,
                            label_end: at,
                        });
                    }
                    at = limit;
                    continue;
                }
            }
            'h' | 'H' | 'o' | 'O' | 'e' | 'E'
                if at == start || !(text[at - 1].is_alphanumeric() || text[at - 1] == '_') =>
            {
                if let Some(address) = address_start(window, at) {
                    let (stop, link) = url(text, start, end, at, address);
                    links.extend(link);
                    at = stop;
                    continue;
                }
            }
            _ => {}
        }
        at = next;
    }
    let link = links
        .iter()
        .filter(|link| link.start < cut && cut < link.end)
        .min_by_key(|link| link.start)
        .copied();
    (link, links)
}

fn image_start(text: &[char], start: usize, opening: usize) -> usize {
    opening - usize::from(opening > start && text[opening - 1] == '!')
}

fn destination(text: &[char], opening: usize) -> (usize, bool) {
    let reference = text[opening] == '[';
    let mut depth = 1;
    let mut at = opening + 1;
    while let Some(&char) = text.get(at) {
        at += 1;
        if char == '\\' && at < text.len() {
            at += 1;
        } else if reference {
            if char == ']' {
                return (at, true);
            }
            if char == '[' {
                return (at - 1, false);
            }
        } else if char == '(' {
            depth += 1;
        } else if char == ')' {
            depth -= 1;
            if depth == 0 {
                return (at, true);
            }
        }
    }
    (text.len(), false)
}

fn address_start(text: &[char], at: usize) -> Option<usize> {
    // These are protocol tokens, not terms drawn from a vault.
    [
        "https://",
        "http://",
        "obsidian://",
        "evermatter://",
        "exomem://",
    ]
    .into_iter()
    .find(|scheme| {
        text.get(at..at + scheme.len()).is_some_and(|head| {
            head.iter()
                .zip(scheme.chars())
                .all(|(a, b)| a.eq_ignore_ascii_case(&b))
        })
    })
    .map(|scheme| at + scheme.len())
}

fn url(
    text: &[char],
    start: usize,
    end: usize,
    at: usize,
    address: usize,
) -> (usize, Option<Link>) {
    let mut stop = address;
    let mut depth = 0;
    while stop < end {
        let char = text[stop];
        if space(char) || "\"'<>[]".contains(char) || (char == ')' && depth == 0) {
            break;
        }
        if char == '(' {
            depth += 1;
        } else if char == ')' {
            depth -= 1;
        }
        stop += 1;
    }
    if stop == address {
        return (stop, None);
    }
    let mut first = at;
    let mut limit = stop;
    if at > start && text[at - 1] == '<' && stop < end && text[stop] == '>' {
        first -= 1;
        limit += 1;
    } else if stop != end || end == text.len() {
        while limit > address && ".,;:!?".contains(text[limit - 1]) {
            limit -= 1;
        }
    }
    (
        stop,
        (limit > address).then_some(Link {
            start: first,
            end: limit,
            label_start: limit,
            label_end: limit,
        }),
    )
}

fn label(
    shown: &mut String,
    text: &[char],
    start: usize,
    end: usize,
    link: Link,
    links: &[Link],
    focus: Option<(usize, usize)>,
) {
    let Some((from, to)) = focus.filter(|&(from, to)| from < end && start < to) else {
        return;
    };
    let mut visible = vec![false; end - start];
    let mut mark = |begin: usize, stop: usize, keep| {
        let begin = start.max(begin);
        let stop = end.min(stop);
        if begin < stop {
            visible[begin - start..stop - start].fill(keep);
        }
    };
    mark(link.label_start, link.label_end, true);
    for inner in links {
        if link.label_start <= inner.start && inner.end <= link.label_end {
            mark(inner.start, inner.label_start, false);
            mark(inner.label_end, inner.end, false);
        }
    }
    mark(from, to, true);
    let mut previous = false;
    let mut kept = false;
    for (&char, keep) in text[start..end].iter().zip(visible) {
        if keep {
            if kept && !previous {
                shown.push('…');
            }
            shown.push(char);
            kept = true;
        }
        previous = keep;
    }
}
