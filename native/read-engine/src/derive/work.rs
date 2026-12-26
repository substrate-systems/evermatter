//! What a reading costs, counted in characters: the test of hostile pages compares two sizes by it, not by a clock.

#[cfg(test)]
thread_local! {
    static READ: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
}

/// Count `characters` as read. Nothing outside a test.
#[inline(always)]
pub fn add(_characters: usize) {
    #[cfg(test)]
    READ.with(|read| read.set(read.get() + _characters));
}

/// The same for a length that the caller goes on with.
#[inline(always)]
pub fn over(characters: usize) -> usize {
    add(characters);
    characters
}

/// One character at the place `at`, which the caller reads.
#[inline(always)]
pub fn one(at: usize) -> usize {
    add(1);
    at
}

#[cfg(test)]
pub fn count(run: impl FnOnce()) -> usize {
    READ.with(|read| read.set(0));
    run();
    READ.with(std::cell::Cell::get)
}
