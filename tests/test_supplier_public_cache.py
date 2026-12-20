from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier

from evermatter.supplier_public_cache import CacheKey, CachePage, PublicProof, SupplierPublicCache


def _cache(path: Path, **limits) -> SupplierPublicCache:
    config = {
        "max_bytes": 1000, "max_rows": 20, "max_page_bytes": 100,
        "max_pages_per_part": 4, "retention_seconds": 30, "eviction_batch": 2,
    }
    return SupplierPublicCache(path, **(config | limits))


def _publish(cache: SupplierPublicCache, key: CacheKey, page: CachePage, *, expiry: float = 120) -> bool:
    observed = page.acquired_at
    return cache.put(
        key, page, proof=PublicProof(key, page, observed, expiry), fence=cache.snapshot(key.item), now=observed,
    )


def test_public_copy_and_continuation_keep_original_provenance_after_restart(tmp_path: Path):
    path = tmp_path / "cache.sqlite"
    cache = _cache(path)
    key = CacheKey("supplier", "video", "replies", thread="thread-one")
    page = CachePage(b'{"text":"first page"}', 100, next_cursor="bookmark")
    assert _publish(cache, key, page, expiry=125)
    following = replace(key, cursor="bookmark")
    assert _publish(cache, following, CachePage(b'{"text":"next page"}', 104))

    restarted = _cache(path)
    # The cache takes only the already authorized key. Another authorized account
    # can reuse this public page without supplying the first account's identity.
    hit = restarted.get(key, now=115)
    assert hit is not None
    assert (hit.page, hit.expires_at) == (page, 125)
    assert restarted.is_current(hit.fence)
    assert restarted.get(replace(key, thread="thread-two"), now=115) is None
    continuation = restarted.get(replace(key, cursor=hit.page.next_cursor), now=115)
    assert continuation is not None and continuation.page.acquired_at == 104
    assert restarted.get(following, now=120) is None
    assert restarted.get(key, now=125) is None


def test_unknown_or_mismatched_public_proof_cannot_publish(tmp_path: Path):
    path = tmp_path / "cache.sqlite"
    cache = _cache(path)
    key = CacheKey("supplier", "video", "comments")
    page = CachePage(b'{"text":"some text"}', 100, next_cursor="first-page")
    fence = cache.snapshot(key.item)
    proof = PublicProof(key, page, observed_at=100, expires_at=120)
    wrong_proofs = [
        None,
        replace(proof, key=replace(key, item="other-video")),
        replace(proof, key=replace(key, provider="other-supplier")),
        replace(proof, key=replace(key, part="replies", thread="thread-one")),
        replace(proof, key=replace(key, cursor="other-page")),
        replace(proof, page=replace(page, payload=b"another result")),
        replace(proof, page=replace(page, next_cursor="different-continuation")),
        replace(proof, expires_at=105),
        replace(proof, observed_at=106),
    ]
    for candidate in wrong_proofs:
        assert not cache.put(key, page, proof=candidate, fence=fence, now=105)
    assert _cache(path).get(key, now=105) is None


def test_notice_fences_held_pages_and_jobs_across_suppliers_and_restart(tmp_path: Path):
    path = tmp_path / "cache.sqlite"
    cache = _cache(path)
    key = CacheKey("supplier-a", "video", "comments")
    other_provider = replace(key, provider="supplier-b")
    other_video = replace(key, item="other-video")
    page = CachePage(b'{"text":"original"}', 100)
    for stored_key in (key, other_provider, other_video):
        assert _publish(cache, stored_key, page)
    hit = cache.get(key, now=101)
    assert hit is not None
    prior_job = cache.snapshot(key.item)
    assert prior_job is not None

    cache.notice(key.item, now=103)
    restarted = _cache(path)
    assert restarted.snapshot(key.item) is None
    assert restarted.get(key, now=104) is None
    assert restarted.get(other_provider, now=104) is None
    assert restarted.get(other_video, now=104) is not None
    assert not restarted.is_current(hit.fence)
    assert not restarted.put(key, page, proof=PublicProof(key, page, 100, 120), fence=prior_job, now=105)

    restarted.clear_notice(key.item, now=106)
    fresh_job = restarted.snapshot(key.item)
    assert fresh_job is not None and fresh_job != prior_job
    assert restarted.get(key, now=106) is None
    assert not restarted.put(key, page, proof=PublicProof(key, page, 100, 120), fence=fresh_job, now=107)
    fresh_page = CachePage(b'{"text":"refetched"}', 107)
    proof = PublicProof(key, fresh_page, 107, 130)
    assert not restarted.put(key, fresh_page, proof=proof, fence=prior_job, now=107)
    assert restarted.put(key, fresh_page, proof=proof, fence=fresh_job, now=107)
    assert _cache(path).get(key, now=108).page == fresh_page


def test_retention_clamps_proof_and_expires_only_a_bounded_batch(tmp_path: Path):
    path = tmp_path / "cache.sqlite"
    cache = _cache(path, retention_seconds=10, eviction_batch=1)
    keys = [CacheKey("supplier", item, "details") for item in ("video-a", "video-b")]
    for key in keys:
        assert _publish(cache, key, CachePage(b"details", 100), expiry=300)
        assert cache.get(key, now=109).expires_at == 110
        assert cache.get(key, now=110) is None
    shortened = _cache(path, retention_seconds=5, eviction_batch=1)
    assert shortened.get(keys[0], now=105) is None
    assert shortened.expire(now=105) == 1
    assert shortened.expire(now=105) == 1
    assert shortened.expire(now=105) == 0


def test_page_cap_covers_replies_across_threads_and_suppliers(tmp_path: Path):
    cache = _cache(tmp_path / "cache.sqlite", max_pages_per_part=2)
    first = CacheKey("supplier-a", "video", "replies", thread="one")
    second = replace(first, thread="two")
    third = replace(first, provider="supplier-b")
    page = CachePage(b"reply", 100)
    assert _publish(cache, first, page)
    assert _publish(cache, second, page)
    assert not _publish(cache, third, page)
    assert _publish(cache, first, CachePage(b"updated reply", 101))
    assert _publish(cache, CacheKey("supplier-b", "video", "comments"), page)
    assert cache.get(second, now=101) is not None


def test_oversized_pages_and_bounded_eviction_preserve_usable_cache(tmp_path: Path):
    cache = _cache(tmp_path / "cache.sqlite", max_bytes=95, max_page_bytes=70, eviction_batch=1)
    keys = [CacheKey("s", f"video-{index}", "details") for index in range(5)]
    small = CachePage(b"x" * 10, 100)
    for key in keys[:3]:
        assert _publish(cache, key, small)
    assert not _publish(cache, keys[3], CachePage(b"", 100, next_cursor="x" * 71))
    assert not _publish(cache, keys[3], CachePage(b"x" * 54, 100))
    assert all(cache.get(key, now=101) is not None for key in keys[:3])

    hit = cache.get(keys[0], now=101)
    assert _publish(cache, keys[4], CachePage(b"x" * 26, 101))
    assert cache.get(keys[0], now=102) is None
    assert hit is not None and hit.page == small and cache.is_current(hit.fence)
    assert cache.get(keys[4], now=102) is not None


def test_concurrent_publications_respect_the_fleet_row_limit(tmp_path: Path):
    cache = _cache(tmp_path / "cache.sqlite", max_rows=1, eviction_batch=1)
    keys = [CacheKey("supplier", item, "details") for item in ("video-a", "video-b")]
    start = Barrier(2, timeout=5)

    def publish(key: CacheKey) -> bool:
        start.wait()
        return _publish(cache, key, CachePage(b"details", 100))

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(publish, keys)) == [True, True]
    assert sum(cache.get(key, now=101) is not None for key in keys) == 1
