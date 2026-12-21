"""Which stored frame a video hit shows (keep-every-slide-change D10).

A hit shows the frame of the match that found it. The precedence, first that exists:

1. the BM25 lane's highest frame page of the video that holds every query word;
2. the same for the keyword lane;
3. the stored frame nearest the picture match's time;
4. the frame page that the vector lane folded in;
5. the stored frame nearest a speech time that a passage or a matched vector chunk gives;
6. the frame page that a lexical lane folded in without every query word.

A frame page holds every query word when `find_policy.stem_word_coverage` finds each query word among its
stemmed tokens, without its tag paragraph in a picture search (D11). Whole tokens, so a short word never
matches inside a longer one. The stored frames come from one catalogue query per result page
(`lexstore.video_frames_result`); when the catalogue has no complete answer, `scene_frames.nearest_frame`
lists the frames folder, today's degraded path.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: The lanes that fold a frame page into its video's hit, by the name `find_candidates` records them under.
#: A closed set: the candidate lanes that read a frame page's text.
VECTOR_LANE = "vector"
BM25_LANE = "bm25"
KEYWORD_LANE = "keyword"


@dataclass(frozen=True, slots=True)
class FoldedFrame:
    """A frame page that a lane folded into its video's hit."""

    image: str
    seconds: float | None
    page: str


@dataclass(slots=True)
class VideoFrames:
    """The stored frames of a result page's videos and the stems of their lexical frame pages, read once."""

    vault_root: Path
    #: Each video page's frames as `(frame image, seconds, frame page)`; None when the catalogue had no answer.
    frames: dict[str, list[tuple[str, float, str]]] | None = None
    stems: dict[str, frozenset[str]] = field(default_factory=dict)

    @classmethod
    def read(
        cls,
        vault_root: Path,
        videos: Iterable[str],
        stem_paths: Iterable[str] = (),
        *,
        scope: str = "kb",
        freshness: tuple | None = None,
        recall_checkpoint: Any | None = None,
        count_generated: bool = True,
    ) -> VideoFrames:
        """One catalogue query for every video page in `videos` and the stems of `stem_paths`.

        `count_generated=False` reads the stems without a frame's tag paragraph: a picture search (D11).
        """
        from . import lexstore

        wanted, stem_wanted = set(videos), set(stem_paths)
        if not wanted and not stem_wanted:
            return cls(vault_root, {}, {})
        result = lexstore.video_frames_result(
            vault_root, wanted, stem_wanted, scope=scope, freshness=freshness, recall_checkpoint=recall_checkpoint,
            count_generated=count_generated,
        )
        if not result.readiness.complete or result.value is None:
            return cls(vault_root)
        return cls(
            vault_root,
            result.value.frames,
            {path: frozenset(text.split()) for path, text in result.value.stems.items()},
        )

    def nearest(self, video_page: str, video_file: str, seconds: float) -> tuple[str, float] | None:
        """The stored frame nearest `seconds` as `(frame image, seconds)`; the higher index wins a shared time."""
        from . import scene_frames

        if self.frames is None:
            return scene_frames.nearest_frame(self.vault_root, video_file, seconds)
        best: tuple[float, int, str, float] | None = None
        for image, at, _page in self.frames.get(video_page, ()):
            parsed = scene_frames.parse_frame_name(image.rsplit("/", 1)[-1])
            index = parsed[0] if parsed is not None else -1
            key = (abs(at - seconds), -index, image, at)
            if best is None or key < best:
                best = key
        return None if best is None else (best[2], best[3])

    def holds_every_word(self, frame: FoldedFrame, word_groups: Sequence[tuple[list[str], bool, int]]) -> bool:
        """Whether the frame page's stemmed tokens hold every query word, by `find_policy.stem_word_coverage`."""
        from . import find_policy

        stems = self.stems.get(frame.page)
        if stems is None or not word_groups:
            return False
        present, total, _content = find_policy.stem_word_coverage(stems, list(word_groups))
        return present == total


def shown_frame(
    frames: VideoFrames,
    video_page: str,
    video_file: str,
    *,
    lanes: Mapping[str, Sequence[FoldedFrame]],
    word_groups: Sequence[tuple[list[str], bool, int]],
    picture_seconds: float | None,
    speech_seconds: float | None,
) -> tuple[str, float | None] | None:
    """The frame a video hit shows, by D10's precedence, as `(frame image, seconds)`; None when it has none."""
    lexical = [lanes.get(BM25_LANE, ()), lanes.get(KEYWORD_LANE, ())]
    for lane in lexical:
        for frame in lane:
            if frames.holds_every_word(frame, word_groups):
                return frame.image, frame.seconds
    if picture_seconds is not None and (near := frames.nearest(video_page, video_file, picture_seconds)) is not None:
        return near
    vector = lanes.get(VECTOR_LANE, ())
    if vector:
        return vector[0].image, vector[0].seconds
    if speech_seconds is not None and (near := frames.nearest(video_page, video_file, speech_seconds)) is not None:
        return near
    for lane in lexical:
        if lane:
            return lane[0].image, lane[0].seconds
    return None


def lanes_of(frame_lanes: Mapping[str, Mapping[str, Sequence[FoldedFrame]]], video_page: str) -> dict[str, Sequence[FoldedFrame]]:
    """One video's folded frames by lane, from `find_candidates`' frames by lane, then video."""
    return {lane: by_video[video_page] for lane, by_video in frame_lanes.items() if by_video.get(video_page)}


def lexical_frame_pages(frame_lanes: Mapping[str, Mapping[str, Sequence[FoldedFrame]]], videos: Iterable[str]) -> set[str]:
    """The frame pages whose stems the whole-word test reads: the lexical lanes' frames of `videos`."""
    return {
        frame.page
        for lane in (BM25_LANE, KEYWORD_LANE)
        for video in videos
        for frame in frame_lanes.get(lane, {}).get(video, ())
    }
