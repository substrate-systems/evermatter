//! Ordinary search clamps the retrieval limit before ranking, then slices the released hits with the original limit.

use serde_json::Value;

use crate::protocol::Reason;

pub(super) fn check_more(args: &Value) -> Result<(), Reason> {
    // Only governed projection issues tokens. The worker keeps their authorisation and pinned snapshots in memory.
    if args.get("more").is_some_and(|more| !more.is_null()) {
        return Err(Reason::SearchMoreUnported);
    }
    Ok(())
}

pub(super) fn asked_limit(value: &Value) -> Result<i64, Reason> {
    value.as_i64().ok_or_else(|| {
        // A JSON number may fit only as a float, but the log keeps the worker's exact integer.
        if value.as_f64().is_some_and(|number| number <= 0.0) {
            Reason::SearchLimitUnported
        } else {
            Reason::ArgsUnported
        }
    })
}

pub(super) fn retrieval_limit(asked: i64, spare: i64) -> i64 {
    // egress.pool_limit adds one even at zero or below. Only find clamps the result upwards.
    asked.saturating_add(asked.max(1).min(spare))
}

pub(super) fn release_limit(asked: i64, shown: usize) -> usize {
    // At a negative limit find supplies at most one page and the value lane supplies none.
    // Python's negative slice therefore drops the whole list, just as a zero slice does.
    if asked < 1 { 0 } else { shown }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn null_means_no_continuation_but_empty_text_goes_to_the_worker() {
        use serde_json::json;

        assert_eq!(check_more(&json!({})), Ok(()));
        assert_eq!(check_more(&json!({"more": null})), Ok(()));
        for token in ["", "invented"] {
            assert_eq!(check_more(&json!({"more": token})), Err(Reason::SearchMoreUnported));
        }
    }

    #[test]
    fn nonpositive_limits_release_no_hits_even_after_retrieving_one() {
        assert_eq!(release_limit(-1, 1), 0);
        assert_eq!(release_limit(0, 1), 0);
        assert_eq!(release_limit(1, 1), 1);
    }

    #[test]
    fn an_unrepresentable_negative_limit_keeps_its_own_refusal() {
        let value = serde_json::from_str("-9223372036854775809").unwrap();
        assert_eq!(asked_limit(&value), Err(Reason::SearchLimitUnported));
    }

    #[test]
    fn only_find_clamps_the_pool_before_ranking() {
        assert_eq!(retrieval_limit(i64::MIN, 48), i64::MIN + 1);
        assert_eq!(retrieval_limit(-1, 48), 0);
        assert_eq!(retrieval_limit(0, 0), 0);
        assert_eq!(retrieval_limit(0, 48), 1);
        assert_eq!(retrieval_limit(2, 48), 4);
        assert_eq!(retrieval_limit(i64::MAX, 48), i64::MAX);
    }
}
